#!/usr/bin/env python3
"""
ROR Annotation Script - Prints the next row to process
"""

import csv
import sys
from pathlib import Path

INPUT_FILE = Path(__file__).parent / "affiliation_strings.txt"
OUTPUT_FILE = Path(__file__).parent / "ror_annotations.csv"

def get_done_ids():
    """Get set of IDs already processed."""
    done = set()
    if OUTPUT_FILE.exists():
        with open(OUTPUT_FILE, 'r', encoding='utf-8') as f:
            reader = csv.DictReader(f)
            for row in reader:
                done.add(row['id'])
    return done

def main():
    done_ids = get_done_ids()
    
    with open(INPUT_FILE, 'r', encoding='utf-8') as f:
        reader = csv.DictReader(f)
        
        row_num = 0
        for row in reader:
            row_num += 1
            row_id = str(row_num)
            
            if row_id in done_ids:
                continue
            
            affiliation = row['raw_affiliation_string']
            print(f"ROW_ID: {row_id}")
            print(f"AFFILIATION: {affiliation}")
            break
    
    remaining = 1016 - len(done_ids)
    print(f"REMAINING: {remaining}")

if __name__ == '__main__':
    main()
