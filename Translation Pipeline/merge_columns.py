"""
Standalone script: merge two column-split txt files back into reading order.

Takes the two files produced by preprocess_bilingual.py and interleaves them
page by page:  page 1 left → page 1 right → page 2 left → page 2 right ...

Usage:
    python merge_columns.py <left_file.txt> <right_file.txt> [--out merged.txt]

Example:
    python merge_columns.py Ambe_Ma_Devi_Bhagavata_sanskrit.txt \\
                            Ambe_Ma_Devi_Bhagavata_hindi.txt

Output:
    Ambe_Ma_Devi_Bhagavata_merged.txt  (written next to the left file)
"""

import argparse
import re
import sys
from pathlib import Path


def split_by_page(text: str) -> dict:
    """
    Split text into {page_number: content} using '--- Page N ---' markers
    inserted by preprocess_bilingual.py.
    """
    parts = re.split(r"--- Page (\d+) ---", text)
    # parts: ['pre-text', '1', 'content1', '2', 'content2', ...]
    pages = {}
    i = 1
    while i < len(parts) - 1:
        page_num = int(parts[i])
        content = parts[i + 1].strip()
        pages[page_num] = content
        i += 2
    return pages


def merge(left_path: Path, right_path: Path, out_path: Path):
    left_text  = left_path.read_text(encoding="utf-8")
    right_text = right_path.read_text(encoding="utf-8")

    left_pages  = split_by_page(left_text)
    right_pages = split_by_page(right_text)

    all_page_nums = sorted(set(left_pages) | set(right_pages))

    print(f"Left file  : {len(left_pages)} pages")
    print(f"Right file : {len(right_pages)} pages")
    print(f"Total      : {len(all_page_nums)} unique pages → merging...")

    merged_blocks = []
    for n in all_page_nums:
        if n in left_pages and left_pages[n]:
            merged_blocks.append(f"--- Page {n} [LEFT] ---\n{left_pages[n]}")
        if n in right_pages and right_pages[n]:
            merged_blocks.append(f"--- Page {n} [RIGHT] ---\n{right_pages[n]}")

    merged_text = "\n\n".join(merged_blocks)
    out_path.write_text(merged_text, encoding="utf-8")

    print(f"\nDone. Merged file: {out_path}")
    print(f"Total blocks : {len(merged_blocks)}")
    print(f"Total chars  : {len(merged_text):,}")
    print("\nNext step: feed this file into translate_to_english.py")


def main():
    parser = argparse.ArgumentParser(
        description="Merge two column-split txt files into reading order."
    )
    parser.add_argument("left",  help="Left-column txt file  (e.g. *_sanskrit.txt)")
    parser.add_argument("right", help="Right-column txt file (e.g. *_hindi.txt)")
    parser.add_argument(
        "--out", default="",
        help="Output filename (default: <left_stem>_merged.txt next to left file)"
    )
    args = parser.parse_args()

    left_path  = Path(args.left)
    right_path = Path(args.right)

    for p in (left_path, right_path):
        if not p.exists():
            print(f"ERROR: File not found: {p}")
            sys.exit(1)

    if args.out:
        out_path = Path(args.out)
    else:
        # strip _sanskrit / _hindi suffix if present, add _merged
        stem = re.sub(r"_(sanskrit|hindi)$", "", left_path.stem, flags=re.IGNORECASE)
        out_path = left_path.parent / f"{stem}_merged.txt"

    merge(left_path, right_path, out_path)


if __name__ == "__main__":
    main()
