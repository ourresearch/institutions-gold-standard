#!/usr/bin/env python3
"""
ROR Lookup Script

Looks up institution names against the ROR (Research Organization Registry) database.
Handles normalization: lowercasing, diacritic removal, whitespace collapsing.

Usage:
    python ror_lookup.py "Massachusetts Institute of Technology"
    python ror_lookup.py "Université de Montréal"
    python ror_lookup.py "MIT"
"""

from __future__ import annotations
import gzip
import sys
import unicodedata
from pathlib import Path
from typing import Optional


def normalize(text: str) -> str:
    """
    Normalize text for matching:
    - Lowercase
    - Remove diacritics (é → e, ü → u, etc.)
    - Collapse whitespace
    - Strip leading/trailing whitespace
    """
    # Lowercase
    text = text.lower()
    
    # Remove diacritics using Unicode normalization
    # NFD decomposes characters (é → e + combining accent)
    # Then we filter out the combining marks
    text = unicodedata.normalize('NFD', text)
    text = ''.join(c for c in text if unicodedata.category(c) != 'Mn')
    
    # Collapse whitespace
    text = ' '.join(text.split())
    
    return text


def load_ror_data(data_path: Path) -> dict[str, list[dict]]:
    """
    Load ROR data from TSV (gzipped or plain).
    Returns a dict mapping normalized_name -> list of matching records.
    """
    lookup = {}
    
    # Handle both .tsv.gz and .tsv
    if data_path.suffix == '.gz':
        opener = gzip.open
        mode = 'rt'
    else:
        opener = open
        mode = 'r'
    
    with opener(data_path, mode, encoding='utf-8') as f:
        for line in f:
            line = line.rstrip('\r\n')
            if not line:
                continue
            
            parts = line.split('\t')
            if len(parts) < 7:
                continue
            
            ror_id, normalized_name, original_name, name_type, country, city, types = parts[:7]
            
            record = {
                'ror_id': ror_id,
                'normalized_name': normalized_name,
                'original_name': original_name,
                'name_type': name_type,
                'country': country,
                'city': city,
                'types': types,
            }
            
            if normalized_name not in lookup:
                lookup[normalized_name] = []
            lookup[normalized_name].append(record)
    
    return lookup


# Global cache for loaded data
_ror_data: dict[str, list[dict]] | None = None
_data_path: Path | None = None


def get_ror_data(data_path: Path | None = None) -> dict[str, list[dict]]:
    """Get ROR data, loading from disk if needed. Caches for reuse."""
    global _ror_data, _data_path
    
    if data_path is None:
        # Look for data file in same directory as script
        script_dir = Path(__file__).parent
        candidates = [
            script_dir / 'ror_names.tsv.gz',
            script_dir / 'ror_names.tsv',
            script_dir / 'assets' / 'ror_names.tsv.gz',
            script_dir / 'assets' / 'ror_names.tsv',
        ]
        for candidate in candidates:
            if candidate.exists():
                data_path = candidate
                break
        else:
            raise FileNotFoundError(
                f"Could not find ror_names.tsv or ror_names.tsv.gz in {script_dir}"
            )
    
    if _ror_data is None or _data_path != data_path:
        _ror_data = load_ror_data(data_path)
        _data_path = data_path
    
    return _ror_data


def lookup(query: str, data_path: Path | None = None) -> list[dict]:
    """
    Look up an institution name in ROR.

    Args:
        query: Institution name to look up
        data_path: Optional path to ror_names.tsv.gz

    Returns:
        List of matching records, each with keys:
        - ror_id
        - normalized_name
        - original_name
        - name_type (ror_display, acronym, alias, label)
        - country
        - city
        - types
    """
    ror_data = get_ror_data(data_path)
    normalized_query = normalize(query)
    return ror_data.get(normalized_query, [])


# Corporate suffixes to strip when looking up company names
CORPORATE_SUFFIXES = [
    # English
    'Corporation', 'Corp.', 'Corp',
    'Incorporated', 'Inc.', 'Inc',
    'Limited', 'Ltd.', 'Ltd',
    'Company', 'Co.', 'Co',
    'LLC', 'L.L.C.', 'L.L.C',
    'PLC', 'P.L.C.', 'P.L.C',
    # German
    'GmbH', 'AG',
    # French/Spanish
    'S.A.', 'SA',
    # Dutch
    'B.V.', 'BV', 'N.V.', 'NV',
    # Japanese
    'K.K.', 'KK',
    # Other
    'Pty', 'Pty.', 'Pty Ltd', 'Pty. Ltd.',
]

# Map common country abbreviations/names to ROR's country format
COUNTRY_NORMALIZATIONS = {
    # United States
    'usa': 'United States',
    'us': 'United States',
    'u.s.': 'United States',
    'u.s.a.': 'United States',
    'united states of america': 'United States',
    # United Kingdom
    'uk': 'United Kingdom',
    'u.k.': 'United Kingdom',
    'england': 'United Kingdom',
    'scotland': 'United Kingdom',
    'wales': 'United Kingdom',
    'great britain': 'United Kingdom',
    'britain': 'United Kingdom',
    # Netherlands
    'netherlands': 'The Netherlands',
    'holland': 'The Netherlands',
    # Germany
    'germany': 'Germany',
    'deutschland': 'Germany',
    'fed. rep. ger.': 'Germany',
    'federal republic of germany': 'Germany',
    # Common others
    'japan': 'Japan',
    'france': 'France',
    'switzerland': 'Switzerland',
    'china': 'China',
    'india': 'India',
    'canada': 'Canada',
    'australia': 'Australia',
    'italy': 'Italy',
    'spain': 'Spain',
    'brazil': 'Brazil',
    'south korea': 'South Korea',
    'korea': 'South Korea',
}


def strip_corporate_suffix(name: str) -> str:
    """
    Strip corporate suffixes from a company name.

    Example: "IBM Corporation" -> "IBM"
    """
    result = name.strip()

    # Sort by length descending to match longer suffixes first
    for suffix in sorted(CORPORATE_SUFFIXES, key=len, reverse=True):
        # Check if name ends with suffix (case-insensitive)
        if result.lower().endswith(' ' + suffix.lower()):
            result = result[:-(len(suffix) + 1)].strip()
        elif result.lower().endswith(',' + suffix.lower()):
            result = result[:-(len(suffix) + 1)].strip()

    return result


def normalize_country(country: str) -> str:
    """
    Normalize country name to ROR's format.

    Example: "USA" -> "United States"
    """
    country_lower = country.lower().strip()
    return COUNTRY_NORMALIZATIONS.get(country_lower, country.strip())


def lookup_corporate(query: str, country: str | None = None, data_path: Path | None = None) -> list[dict]:
    """
    Look up a corporate/company name in ROR with special handling.

    This function:
    1. First tries a direct lookup
    2. If no match, strips corporate suffixes and tries again
    3. If still no match and country is provided, tries "CompanyName (Country)"

    Args:
        query: Company name to look up (e.g., "IBM Corporation")
        country: Optional country hint from affiliation context (e.g., "USA", "Germany")
        data_path: Optional path to ror_names.tsv.gz

    Returns:
        List of matching records (same format as lookup())

    Example:
        >>> lookup_corporate("IBM Corporation", country="USA")
        [{'ror_id': 'https://ror.org/05hh8d621', 'original_name': 'IBM (United States)', ...}]
    """
    ror_data = get_ror_data(data_path)

    # Step 1: Try direct lookup
    normalized_query = normalize(query)
    results = ror_data.get(normalized_query, [])
    if results:
        return results

    # Step 2: Strip corporate suffix and try again
    stripped = strip_corporate_suffix(query)
    if stripped != query:
        normalized_stripped = normalize(stripped)
        results = ror_data.get(normalized_stripped, [])
        if results:
            return results
    else:
        stripped = query  # Use original if no suffix was stripped

    # Step 3: Try with country suffix if provided
    if country:
        normalized_country = normalize_country(country)
        with_country = f"{stripped} ({normalized_country})"
        normalized_with_country = normalize(with_country)
        results = ror_data.get(normalized_with_country, [])
        if results:
            return results

    return []


def main():
    if len(sys.argv) < 2:
        print("Usage: python ror_lookup.py <institution_name>", file=sys.stderr)
        sys.exit(1)
    
    query = ' '.join(sys.argv[1:])
    results = lookup(query)
    
    if not results:
        # No output for no matches (matches shell script behavior)
        sys.exit(0)
    
    # Output as TSV
    for r in results:
        print('\t'.join([
            r['ror_id'],
            r['normalized_name'],
            r['original_name'],
            r['name_type'],
            r['country'],
            r['city'],
            r['types'],
        ]))


if __name__ == '__main__':
    main()
