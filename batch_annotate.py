#!/usr/bin/env python3
"""
Batch ROR Annotation Script

Processes affiliation strings through Claude API to extract and match
institution names to ROR IDs. Uses tool use for local ROR lookups and
web search for disambiguation.

Usage:
    export ANTHROPIC_API_KEY=your_key
    python batch_annotate.py

    # Or with options:
    python batch_annotate.py --concurrency 10 --model claude-sonnet-4-20250514
"""

import asyncio
import csv
import json
import argparse
import time
from pathlib import Path
from typing import Any

from anthropic import AsyncAnthropic, RateLimitError

# Import existing lookup functions
from ror_lookup import lookup, lookup_corporate, get_ror_data


# Pre-load ROR data at module level for efficiency
print("Loading ROR data...")
get_ror_data()
print("ROR data loaded.")


# Pricing per million tokens (Claude Opus 4.5 as of Dec 2025)
MODEL_PRICING = {
    "claude-opus-4-5-20251101": {"input": 5.00, "output": 25.00},
    "claude-sonnet-4-5-20250929": {"input": 3.00, "output": 15.00},
    "claude-sonnet-4-20250514": {"input": 3.00, "output": 15.00},
    "claude-haiku-3-5-20241022": {"input": 0.25, "output": 1.25},
}
WEB_SEARCH_COST_PER_1K = 10.00  # $10 per 1,000 searches


class UsageTracker:
    """Track token usage and costs across all requests."""

    def __init__(self, model: str):
        self.model = model
        self.total_input_tokens = 0
        self.total_output_tokens = 0
        self.total_web_searches = 0
        self.request_count = 0
        self.lock = asyncio.Lock()

        # Get pricing for this model
        self.pricing = MODEL_PRICING.get(model, {"input": 5.00, "output": 25.00})

    async def add_usage(self, response):
        """Add usage from a response."""
        async with self.lock:
            if hasattr(response, 'usage'):
                self.total_input_tokens += response.usage.input_tokens
                self.total_output_tokens += response.usage.output_tokens
                # Track web searches from server_tool_use (Anthropic handles these server-side)
                if hasattr(response.usage, 'server_tool_use') and response.usage.server_tool_use:
                    web_searches = getattr(response.usage.server_tool_use, 'web_search_requests', 0) or 0
                    self.total_web_searches += web_searches
            self.request_count += 1

    async def add_web_search(self):
        """Record a web search."""
        async with self.lock:
            self.total_web_searches += 1

    def calculate_cost(self) -> dict:
        """Calculate estimated costs."""
        input_cost = (self.total_input_tokens / 1_000_000) * self.pricing["input"]
        output_cost = (self.total_output_tokens / 1_000_000) * self.pricing["output"]
        search_cost = (self.total_web_searches / 1_000) * WEB_SEARCH_COST_PER_1K
        total_cost = input_cost + output_cost + search_cost

        return {
            "input_tokens": self.total_input_tokens,
            "output_tokens": self.total_output_tokens,
            "web_searches": self.total_web_searches,
            "input_cost": input_cost,
            "output_cost": output_cost,
            "search_cost": search_cost,
            "total_cost": total_cost,
        }

    def format_progress(self) -> str:
        """Format usage for progress display."""
        costs = self.calculate_cost()
        return (
            f"tokens: {self.total_input_tokens:,} in / {self.total_output_tokens:,} out | "
            f"cost: ${costs['total_cost']:.2f}"
        )


class RateLimitTracker:
    """Track rate limits from API response headers and throttle accordingly."""

    def __init__(self, initial_concurrency: int = 20):
        self.requests_remaining = None
        self.tokens_remaining = None
        self.reset_time = None
        self.lock = asyncio.Lock()
        self.initial_concurrency = initial_concurrency
        self._current_concurrency = initial_concurrency
        self._semaphore = asyncio.Semaphore(initial_concurrency)

    async def update_from_response(self, response, verbose: bool = False):
        """Update rate limit info from response headers."""
        async with self.lock:
            # Access headers from the raw response
            if hasattr(response, '_raw_response') and response._raw_response:
                headers = response._raw_response.headers
            else:
                return

            # Parse rate limit headers
            if 'anthropic-ratelimit-requests-remaining' in headers:
                self.requests_remaining = int(headers['anthropic-ratelimit-requests-remaining'])
            if 'anthropic-ratelimit-tokens-remaining' in headers:
                self.tokens_remaining = int(headers['anthropic-ratelimit-tokens-remaining'])
            if 'anthropic-ratelimit-requests-reset' in headers:
                self.reset_time = headers['anthropic-ratelimit-requests-reset']

            if verbose and self.requests_remaining is not None:
                tokens_str = f", {self.tokens_remaining:,} tokens" if self.tokens_remaining else ""
                print(f"  [Rate limit] {self.requests_remaining} requests remaining{tokens_str}")

    async def get_delay(self) -> float:
        """Calculate delay based on remaining quota."""
        async with self.lock:
            if self.requests_remaining is None:
                return 0

            # If running low on requests, add delay
            if self.requests_remaining < 10:
                return 2.0  # Slow down significantly
            elif self.requests_remaining < 50:
                return 0.5  # Moderate slowdown
            elif self.requests_remaining < 100:
                return 0.1  # Slight slowdown
            return 0

    async def wait_if_needed(self):
        """Wait if we're running low on quota."""
        delay = await self.get_delay()
        if delay > 0:
            print(f"  [Rate limit] {self.requests_remaining} requests remaining, waiting {delay}s...")
            await asyncio.sleep(delay)

    async def handle_rate_limit_error(self, error: RateLimitError) -> float:
        """Handle 429 error and return wait time."""
        # Check for retry-after header
        retry_after = 60  # Default wait
        if hasattr(error, 'response') and error.response:
            headers = error.response.headers
            if 'retry-after' in headers:
                retry_after = float(headers['retry-after'])

        print(f"  [Rate limit] Hit 429, waiting {retry_after}s before retry...")
        return retry_after


SYSTEM_PROMPT = """You are annotating research affiliation strings with ROR (Research Organization Registry) IDs.

For each affiliation string, you will:
1. Extract all institution names (universities, hospitals, research centers, government agencies, national laboratories, companies)
2. For each institution, use the ror_lookup tool to find matches
3. For companies, use ror_lookup_corporate which handles suffix stripping and country-specific lookups
4. Use web_search if needed to verify mergers, name changes, or disambiguate between candidates
5. Output structured JSON with your annotations

IMPORTANT RULES:
- Only use ROR IDs returned by the lookup tools. NEVER invent or guess ROR IDs.
- If lookup returns no results and web search doesn't help, leave ror_id as null.
- Extract institutions, NOT departments, schools, faculties, job titles, or addresses.
- If string says "Center X, University Y" - extract BOTH as separate institutions.

Output ONLY valid JSON in this exact format:
{
  "annotations": [
    {
      "extracted_name": "Johns Hopkins University",
      "ror_id": "https://ror.org/00za53h95",
      "confidence": "high",
      "notes": "Name and location match Baltimore, MD"
    }
  ]
}

Confidence levels:
- high: Name + location match clearly
- medium: Name matches, location unverified, or known merger
- low: Ambiguous between candidates
- null ror_id with notes: No plausible match exists
"""


def create_tools() -> list[dict]:
    """Define the tools available to Claude."""
    return [
        {
            "type": "web_search_20250305",
            "name": "web_search",
            "max_uses": 3,
        },
        {
            "name": "ror_lookup",
            "description": "Look up an institution name in the ROR database. Returns matching records with ROR ID, name, country, city, and organization type. Use this for universities, research institutes, hospitals, and government agencies.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Institution name to look up (e.g., 'Johns Hopkins University', 'MIT', 'CNRS')"
                    }
                },
                "required": ["query"]
            }
        },
        {
            "name": "ror_lookup_corporate",
            "description": "Look up a company/corporate name in ROR with special handling. Automatically strips corporate suffixes (Inc., Ltd., GmbH, etc.) and tries country-specific lookups (e.g., 'IBM (United States)'). Use this for pharmaceutical companies, tech companies, and other corporations.",
            "input_schema": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Company name to look up (e.g., 'IBM Corporation', 'Pfizer Inc.')"
                    },
                    "country": {
                        "type": "string",
                        "description": "Country hint from affiliation context (e.g., 'USA', 'Germany', 'Japan')"
                    }
                },
                "required": ["query"]
            }
        }
    ]


def handle_tool_call(tool_name: str, tool_input: dict) -> str:
    """Execute a tool call locally and return the result as JSON string."""
    if tool_name == "ror_lookup":
        results = lookup(tool_input["query"])
        return json.dumps(results, ensure_ascii=False)

    elif tool_name == "ror_lookup_corporate":
        results = lookup_corporate(
            tool_input["query"],
            country=tool_input.get("country")
        )
        return json.dumps(results, ensure_ascii=False)

    else:
        return json.dumps({"error": f"Unknown tool: {tool_name}"})


async def process_row(
    client: AsyncAnthropic,
    row_id: str,
    affiliation_string: str,
    model: str,
    tools: list[dict],
    rate_limiter: RateLimitTracker,
    usage_tracker: UsageTracker,
    verbose: bool = False,
) -> list[dict]:
    """
    Process a single affiliation string through Claude API.
    Returns list of annotation dicts.
    """
    messages = [
        {
            "role": "user",
            "content": f"Annotate this affiliation string:\n\n{affiliation_string}"
        }
    ]

    max_iterations = 10  # Safety limit for tool use loops
    max_retries = 5  # Max retries for rate limit errors

    for _ in range(max_iterations):
        # Check rate limits before making request
        await rate_limiter.wait_if_needed()

        # Retry loop for rate limit errors
        for retry in range(max_retries):
            try:
                response = await client.messages.create(
                    model=model,
                    max_tokens=4096,
                    system=SYSTEM_PROMPT,
                    tools=tools,
                    messages=messages,
                )
                # Update rate limit tracker and usage from response
                await rate_limiter.update_from_response(response, verbose=verbose)
                await usage_tracker.add_usage(response)
                break  # Success, exit retry loop

            except RateLimitError as e:
                wait_time = await rate_limiter.handle_rate_limit_error(e)
                if retry < max_retries - 1:
                    await asyncio.sleep(wait_time)
                else:
                    raise  # Re-raise after max retries

        # Check if we're done (no more tool use)
        if response.stop_reason != "tool_use":
            break

        # Process tool calls (only our custom tools - web_search is handled server-side by Anthropic)
        assistant_content = response.content
        tool_results = []

        for block in assistant_content:
            if block.type == "tool_use":
                # Skip server-handled tools (web_search) - we don't need to fulfill these
                if block.name == "web_search":
                    continue

                result = handle_tool_call(block.name, block.input)
                tool_results.append({
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": result
                })

        # If no local tool calls to handle, we're done
        if not tool_results:
            break

        # Add assistant response and tool results to conversation
        messages.append({"role": "assistant", "content": assistant_content})
        messages.append({"role": "user", "content": tool_results})

    # Extract JSON from final response
    final_text = ""
    for block in response.content:
        if hasattr(block, "text"):
            final_text += block.text

    # Parse annotations from response
    try:
        # Find JSON in response
        start = final_text.find("{")
        end = final_text.rfind("}") + 1
        if start >= 0 and end > start:
            data = json.loads(final_text[start:end])
            return data.get("annotations", [])
    except json.JSONDecodeError:
        pass

    # Fallback: return empty with error note
    return [{
        "extracted_name": "",
        "ror_id": None,
        "confidence": "",
        "notes": f"Failed to parse response: {final_text[:200]}"
    }]


async def main():
    parser = argparse.ArgumentParser(description="Batch ROR annotation using Claude API")
    parser.add_argument("--input", default="affiliation_strings.txt", help="Input CSV file")
    parser.add_argument("--output", default="ror_annotations.csv", help="Output CSV file")
    parser.add_argument("--model", default="claude-opus-4-5-20251101", help="Claude model to use")
    parser.add_argument("--concurrency", type=int, default=5, help="Number of concurrent requests (start low, increase if no rate limits)")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of rows to process")
    parser.add_argument("--verbose", "-v", action="store_true", help="Show detailed rate limit info after each request")
    args = parser.parse_args()

    input_path = Path(args.input)
    output_path = Path(args.output)

    # Load already-processed IDs
    done_ids = set()
    if output_path.exists():
        with open(output_path) as f:
            # Check if first line is a header
            first_line = f.readline()
            f.seek(0)

            if first_line.startswith("id,"):
                # Has header row
                reader = csv.DictReader(f)
                done_ids = {row["id"] for row in reader}
            else:
                # No header - first column is the ID
                reader = csv.reader(f)
                done_ids = {row[0] for row in reader if row}
        print(f"Resuming: {len(done_ids)} unique IDs already processed")

    # Load input data
    with open(input_path) as f:
        reader = csv.DictReader(f)
        rows = list(reader)

    # Filter to unprocessed rows
    unprocessed = [
        (str(i + 1), row["raw_affiliation_string"])
        for i, row in enumerate(rows)
        if str(i + 1) not in done_ids
    ]

    if args.limit:
        unprocessed = unprocessed[:args.limit]

    print(f"Processing {len(unprocessed)} rows (of {len(rows)} total)")

    if not unprocessed:
        print("Nothing to process!")
        return

    # Initialize client and tools
    # Support both ANTHROPIC_API_KEY and CLAUDE_API_KEY
    import os
    api_key = os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("CLAUDE_API_KEY")
    if not api_key:
        print("Error: Set ANTHROPIC_API_KEY or CLAUDE_API_KEY environment variable")
        return
    client = AsyncAnthropic(api_key=api_key)
    tools = create_tools()
    rate_limiter = RateLimitTracker(initial_concurrency=args.concurrency)
    usage_tracker = UsageTracker(model=args.model)
    start_time = time.time()

    # Track annotations for final report
    all_annotations = []

    # Ensure output file has header
    if not output_path.exists():
        with open(output_path, "w", newline="") as f:
            writer = csv.writer(f)
            writer.writerow(["id", "affiliation_string", "ror_id", "extracted_org_name", "confidence", "notes"])

    # Process with concurrency control
    semaphore = asyncio.Semaphore(args.concurrency)
    completed = 0

    async def process_and_write(row_id: str, affiliation: str):
        nonlocal completed

        async with semaphore:
            try:
                annotations = await process_row(client, row_id, affiliation, args.model, tools, rate_limiter, usage_tracker, args.verbose)

                # Track for final report
                all_annotations.append({
                    "row_id": row_id,
                    "affiliation": affiliation,
                    "annotations": annotations
                })

                # Write results immediately (checkpoint)
                with open(output_path, "a", newline="") as f:
                    writer = csv.writer(f)
                    for ann in annotations:
                        writer.writerow([
                            row_id,
                            affiliation,
                            ann.get("ror_id") or "",
                            ann.get("extracted_name", ""),
                            ann.get("confidence", ""),
                            ann.get("notes", ""),
                        ])

                completed += 1
                if completed % 10 == 0:
                    elapsed = time.time() - start_time
                    rate = completed / elapsed if elapsed > 0 else 0
                    eta_seconds = (len(unprocessed) - completed) / rate if rate > 0 else 0
                    eta_str = f"{int(eta_seconds // 60)}m {int(eta_seconds % 60)}s" if eta_seconds < 3600 else f"{eta_seconds / 3600:.1f}h"

                    rate_info = ""
                    if rate_limiter.requests_remaining is not None:
                        rate_info = f" | {rate_limiter.requests_remaining} req left"

                    print(f"Progress: {completed}/{len(unprocessed)} ({100*completed/len(unprocessed):.1f}%) | "
                          f"{usage_tracker.format_progress()}{rate_info} | ETA: {eta_str}")

            except Exception as e:
                print(f"Error processing row {row_id}: {e}")
                # Write error row
                with open(output_path, "a", newline="") as f:
                    writer = csv.writer(f)
                    writer.writerow([row_id, affiliation, "", "", "", f"Error: {str(e)}"])

    # Create tasks for all rows
    tasks = [
        process_and_write(row_id, affiliation)
        for row_id, affiliation in unprocessed
    ]

    # Run all tasks
    await asyncio.gather(*tasks)

    # Generate final report
    elapsed = time.time() - start_time
    costs = usage_tracker.calculate_cost()

    # Analyze annotations
    total_affiliations = len(all_annotations)
    total_entities = sum(len(a["annotations"]) for a in all_annotations)
    entities_with_ror = sum(
        1 for a in all_annotations
        for ann in a["annotations"]
        if ann.get("ror_id")
    )
    entities_without_ror = total_entities - entities_with_ror

    # Count RORs per affiliation
    ror_counts = {}
    for a in all_annotations:
        count = sum(1 for ann in a["annotations"] if ann.get("ror_id"))
        ror_counts[count] = ror_counts.get(count, 0) + 1

    # Confidence breakdown
    confidence_counts = {"high": 0, "medium": 0, "low": 0, "none": 0}
    for a in all_annotations:
        for ann in a["annotations"]:
            conf = (ann.get("confidence") or "").lower()
            if conf in confidence_counts:
                confidence_counts[conf] += 1
            else:
                confidence_counts["none"] += 1

    # Print report
    print("\n" + "=" * 70)
    print("                        ANNOTATION REPORT")
    print("=" * 70)

    print(f"\n## Summary")
    print(f"   Affiliations processed:    {total_affiliations:,}")
    print(f"   Entities extracted:        {total_entities:,}")
    print(f"   Entities with ROR ID:      {entities_with_ror:,} ({100*entities_with_ror/total_entities:.1f}%)" if total_entities > 0 else "   Entities with ROR ID:      0")
    print(f"   Entities without ROR ID:   {entities_without_ror:,} ({100*entities_without_ror/total_entities:.1f}%)" if total_entities > 0 else "   Entities without ROR ID:   0")
    print(f"   Avg entities/affiliation:  {total_entities/total_affiliations:.2f}" if total_affiliations > 0 else "   Avg entities/affiliation:  0")

    print(f"\n## ROR IDs per Affiliation")
    for count in sorted(ror_counts.keys()):
        pct = 100 * ror_counts[count] / total_affiliations if total_affiliations > 0 else 0
        bar = "#" * int(pct / 2)
        print(f"   {count} RORs: {ror_counts[count]:>5} ({pct:>5.1f}%) {bar}")

    print(f"\n## Confidence Levels")
    for level in ["high", "medium", "low", "none"]:
        count = confidence_counts[level]
        pct = 100 * count / total_entities if total_entities > 0 else 0
        bar = "#" * int(pct / 2)
        print(f"   {level:>6}: {count:>5} ({pct:>5.1f}%) {bar}")

    print(f"\n## API Usage")
    print(f"   Input tokens:     {costs['input_tokens']:>12,}")
    print(f"   Output tokens:    {costs['output_tokens']:>12,}")
    print(f"   Web searches:     {costs['web_searches']:>12,}")
    print(f"   API requests:     {usage_tracker.request_count:>12,}")

    print(f"\n## Estimated Cost")
    print(f"   Input tokens:     ${costs['input_cost']:>10.2f}  (${usage_tracker.pricing['input']}/M)")
    print(f"   Output tokens:    ${costs['output_cost']:>10.2f}  (${usage_tracker.pricing['output']}/M)")
    print(f"   Web searches:     ${costs['search_cost']:>10.2f}  ($10/1K)")
    print(f"   ─────────────────────────────")
    print(f"   TOTAL:            ${costs['total_cost']:>10.2f}")

    print(f"\n## Performance")
    print(f"   Elapsed time:     {elapsed/60:.1f} minutes")
    print(f"   Rate:             {total_affiliations/elapsed*60:.1f} affiliations/minute" if elapsed > 0 else "   Rate:             N/A")
    print(f"   Avg time/row:     {elapsed/total_affiliations:.2f} seconds" if total_affiliations > 0 else "   Avg time/row:     N/A")

    print("\n" + "=" * 70)
    print(f"Output written to: {output_path}")
    print("=" * 70 + "\n")


if __name__ == "__main__":
    asyncio.run(main())
