"""
Standalone script: translate an existing .txt file to English only.

Use this when you already have a clean Hindi/Sanskrit .txt file and just
need the English translation — without running the full 3-language pipeline.

Usage:
    python translate_to_english.py <input.txt> --api-key sk-... [--model gpt-4.1-mini]

Output:
    <input_stem>_english.txt  (written next to the input file)

This script does NOT touch the main Translation Pipeline in any way.
"""

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

from services.config import PipelineConfig
from services.processor import TextProcessor
from services.translator import TranslationEngine


def slice_pages(text: str, max_pages: int) -> str:
    """Return only the first max_pages page sections (--- Page N --- markers)."""
    import re
    parts = re.split(r"(--- Page \d+ ---)", text)
    # parts: ['pre', '--- Page 1 ---', 'content', '--- Page 2 ---', ...]
    kept = []
    page_count = 0
    for part in parts:
        if re.match(r"--- Page \d+ ---", part):
            page_count += 1
            if page_count > max_pages:
                break
        kept.append(part)
    return "".join(kept)


async def run(input_path: Path, api_key: str, model: str, max_pages: int = 0):
    config = PipelineConfig(
        api_key=api_key,
        model=model,   # gpt-4.1 by default for highest quality
        languages=["english"],   # the only change that matters
        log_level="INFO",
        log_file="translate_to_english.log",
    )

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s │ %(levelname)-7s │ %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.FileHandler(config.log_file, encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    log = logging.getLogger("translate_to_english")

    processor = TextProcessor(config, log)
    engine = TranslationEngine(config, log)

    log.info(f"Reading: {input_path.name}")
    raw = input_path.read_text(encoding="utf-8")

    if max_pages > 0:
        raw = slice_pages(raw, max_pages)
        log.info(f"Test mode: using first {max_pages} pages only")

    cleaned = processor.clean(raw)
    chunks = processor.chunk(cleaned)
    log.info(f"Split into {len(chunks)} chunks")

    translated_chunks = []
    for i, chunk in enumerate(chunks):
        log.info(f"Translating chunk {i+1}/{len(chunks)}...")
        result = await engine.translate(
            chunk,
            target_lang="english",
            source_lang="hindi",
            chunk_idx=i,
            total_chunks=len(chunks),
        )
        translated_chunks.append(result)

    full_english = "\n\n".join(translated_chunks)

    out_path = input_path.parent / f"{input_path.stem}_english.txt"
    out_path.write_text(full_english, encoding="utf-8")

    stats = engine.stats
    log.info(
        f"\nDone.\n"
        f"  Output : {out_path}\n"
        f"  Chunks : {len(chunks)}\n"
        f"  Tokens : {stats['tokens_in']:,} in / {stats['tokens_out']:,} out\n"
        f"  Cost   : ~${stats['cost_dollars']:.4f}"
    )


def main():
    parser = argparse.ArgumentParser(
        description="Translate a .txt file to English only."
    )
    parser.add_argument("input", help="Path to the input .txt file (e.g. Ambe_Ma_Devi_Bhagavata_hindi.txt)")
    parser.add_argument("--api-key", default=os.getenv("OPENAI_API_KEY", ""),
                        help="OpenAI API key (or set OPENAI_API_KEY env var)")
    parser.add_argument("--model", default="gpt-4.1",
                        help="Model to use (default: gpt-4.1)")
    parser.add_argument("--pages", type=int, default=0,
                        help="Only translate the first N pages (for testing). 0 = all pages.")
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"ERROR: File not found: {input_path}")
        sys.exit(1)

    if not args.api_key:
        print("ERROR: No API key. Pass --api-key or set OPENAI_API_KEY env var.")
        sys.exit(1)

    asyncio.run(run(input_path, args.api_key, args.model, args.pages))


if __name__ == "__main__":
    main()
