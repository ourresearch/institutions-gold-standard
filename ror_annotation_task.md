# ROR Annotation Task

## CRITICAL REQUIREMENTS — READ FIRST

1. **USE THE PROVIDED LOOKUP SCRIPT.** Use `ror_lookup.py` for all ROR lookups. Do not write your own. Import it: `from ror_lookup import lookup`

2. **CHECKPOINT EVERY ROW.** Append each result to the output CSV immediately after processing. Do not batch in memory.

3. **RESUME FROM WHERE YOU LEFT OFF.** On startup, read the output CSV and skip any `id` values already present.

4. **ONLY USE ROR IDs RETURNED BY THE LOOKUP.** Never invent, guess, or recall ROR IDs from memory. If `lookup()` returns no results, the `ror_id` field must be empty. ROR IDs are opaque identifiers — there is no way to derive them without querying the database.

## Files

- **Input:** `affiliation_strings.txt` — CSV file with `raw_affiliation_string` column (one per line)
- **Output:** `ror_annotations.csv` — columns: `id`, `affiliation_string`, `ror_id`, `extracted_org_name`, `confidence`, `notes`
- **Lookup:** `ror_lookup.py` + `~/Documents/datasets/ror_names.tsv`

## The Task

For each affiliation string:

1. **Extract** all institution names (universities, research centers, hospitals, agencies). Ignore departments, job titles, addresses.

2. **Normalize** names: expand abbreviations, fix typos, infer full names from acronyms.

3. **Look up** each in ROR:
   ```python
   from ror_lookup import lookup
   results = lookup("Institution Name")
   ```

4. **Evaluate** matches against context (location, org type). Assign confidence: `high`, `medium`, `low`, or leave `ror_id` empty if no match.

5. **Write** result row(s) immediately to output CSV. One row per institution found.

6. **Use web search proactively:** to expand abbreviations, verify mergers/name changes, and disambiguate institutions.

## What to Extract

| Extract | Ignore |
|---------|--------|
| Universities, colleges | Departments, schools, faculties |
| Research centers/institutes | Job titles |
| Hospitals | Building names, addresses |
| Government agencies | Postal codes |
| National laboratories | Funding acknowledgments |
| Companies/corporations | Postal codes |

If string says "Center X, University Y" — extract BOTH.

## Handling Corporate/Company Names

ROR stores company names in a specific format that requires special handling:

### 1. Strip Corporate Suffixes Before Lookup

Many company names include suffixes that aren't in ROR. Strip these before looking up:

```
Corporation, Corp., Corp
Incorporated, Inc., Inc
Limited, Ltd., Ltd
Company, Co., Co
LLC, L.L.C.
GmbH, AG (German)
S.A., SA (French/Spanish)
B.V., BV, N.V., NV (Dutch)
PLC, P.L.C. (UK)
K.K., KK (Japanese)
Pty, Pty Ltd (Australian)
```

**Example:** "IBM Corporation" → look up "IBM"

### 2. Multinationals Use Country-Specific Names

ROR stores multinational companies with country suffixes: `"CompanyName (Country)"`

**Examples in ROR:**
- `IBM (United States)` — https://ror.org/05hh8d621
- `IBM (France)` — different ROR ID
- `Takeda (Germany)` — https://ror.org/...
- `Pfizer (United States)` — https://ror.org/...

**Lookup workflow for "IBM Corporation, Cary, NC":**
1. Strip suffix → "IBM"
2. `lookup("IBM")` → no exact match
3. Extract country from location "Cary, NC" → United States
4. `lookup("IBM (United States)")` → ✓ match

### 3. Country Name Normalization

ROR uses specific country name formats. Normalize before appending:

| Input | ROR Format |
|-------|------------|
| USA, US, U.S., U.S.A. | United States |
| UK, U.K., England, Britain | United Kingdom |
| Netherlands, Holland | The Netherlands |
| Germany, Deutschland | Germany |

### 4. Use `lookup_corporate()` for Companies

The `ror_lookup.py` script provides a convenience function:

```python
from ror_lookup import lookup_corporate

# Handles suffix stripping and country lookup automatically
results = lookup_corporate("IBM Corporation", country="USA")
# Returns: [{'ror_id': 'https://ror.org/05hh8d621', 'original_name': 'IBM (United States)', ...}]
```

### 5. Identifying Companies vs Institutions

Look for these indicators that an organization is a company:
- Corporate suffixes (Inc., Ltd., GmbH, etc.)
- Pharmaceutical companies (Pfizer, Merck, Novartis, etc.)
- Tech companies (IBM, Google, Microsoft, etc.)
- Location patterns like "Company Name, City, State" without university keywords

## Confidence Levels

- **high:** Name + location match clearly
- **medium:** Name matches, location unverified, or known merger
- **low:** Ambiguous between candidates
- **empty ror_id:** No plausible match exists

## Checkpointing Logic

```python
import csv
from pathlib import Path

output_path = Path("ror_annotations.csv")

# Load already-processed IDs
done_ids = set()
if output_path.exists():
    with open(output_path) as f:
        reader = csv.DictReader(f)
        done_ids = {row['id'] for row in reader}

# Process input, skipping done rows
with open("affiliation_strings.csv") as f:
    reader = csv.DictReader(f)
    for row in reader:
        if row['id'] in done_ids:
            continue
        
        # ... process row ...
        
        # Append result immediately
        with open(output_path, 'a') as out:
            writer = csv.writer(out)
            writer.writerow([id, affiliation_string, ror_id, extracted_org_name, confidence, notes])
```

## Example

**Input row:**
```
id: 42
affiliation_string: "Laboratoire I3S, CNRS/Université de Nice-Sophia Antipolis, France"
```

**Output rows (3 institutions found):**
```
42, "Laboratoire I3S, CNRS/...", https://ror.org/01215r597, Laboratoire I3S, high, "Location matches"
42, "Laboratoire I3S, CNRS/...", https://ror.org/02feahw73, CNRS, high, "French CNRS based on context"
42, "Laboratoire I3S, CNRS/...", https://ror.org/019tgvf94, Université Côte d'Azur, high, "Nice-Sophia Antipolis merged into Côte d'Azur"
```

## Start Command

```
Process affiliation_strings.csv and create ROR annotations.

Use ror_lookup.py for lookups (already in this directory).
Write results to ror_annotations.csv.
Save after EVERY row — do not batch.
Skip rows already in the output file.
Report progress every 50 rows.
```
