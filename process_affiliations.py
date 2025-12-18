#!/usr/bin/env python3
"""Helper script to process affiliations and test lookups"""
from __future__ import annotations
import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from ror_lookup import lookup

DATA_PATH = Path("/Users/jasonpriem/Documents/datasets/ror_names.tsv")

def do_lookup(name: str) -> list:
    """Look up a name and return results"""
    return lookup(name, DATA_PATH)

def show_results(name: str):
    """Show lookup results for a name"""
    results = do_lookup(name)
    print(f"\nLookup: '{name}'")
    if not results:
        print("  No results")
    else:
        for r in results[:5]:
            print(f"  - {r['ror_id']}: {r['original_name']} ({r['name_type']}, {r['city']}, {r['country']})")
    return results

if __name__ == "__main__":
    if len(sys.argv) > 1:
        show_results(' '.join(sys.argv[1:]))
    else:
        # Test some common lookups
        show_results("Johns Hopkins University")
        show_results("Johns Hopkins School of Medicine")
        show_results("Hopkins Bayview Medical Center")
        show_results("Los Alamos National Laboratory")
