"""
Standalone, SELF-CONTAINED script: translate an existing .txt file to English.

Deliberately imports NOTHING from services/ — so it is immune to venv mix-ups,
missing PIL, or import-order bugs in the main pipeline. It only needs `openai`.

The chunking, prompt, and translation logic here mirror the main pipeline's
English path, but are inlined so this script stands alone.

Usage:
    python translate_to_english.py <input.txt> --api-key sk-... [--model gpt-4.1]
                                   [--pages N]

Output:
    <input_stem>_english.txt  (written next to the input file)
"""

import argparse
import asyncio
import logging
import os
import re
import sys
from pathlib import Path

try:
    from openai import AsyncOpenAI
except ImportError:
    print("ERROR: openai not installed in this Python. Run: pip install openai")
    sys.exit(1)


# ─── Config ─────────────────────────────────────────────────────
CHUNK_SIZE = 8000
CHUNK_OVERLAP = 100
MAX_RETRIES = 3
RETRY_DELAY = 2.0
REQUEST_TIMEOUT = 120
MAX_CONCURRENT = 5

# gpt-4.1 pricing per 1M tokens
PRICING = {
    "gpt-4.1":      {"input": 2.00, "output": 8.00},
    "gpt-4.1-mini": {"input": 0.40, "output": 1.60},
    "gpt-4o":       {"input": 2.50, "output": 10.00},
    "gpt-4o-mini":  {"input": 0.150, "output": 0.600},
}


# ─── Text cleaning + chunking (mirrors services/processor.py) ────
def clean(text: str) -> str:
    lines = text.splitlines()
    cleaned = []
    for line in lines:
        line = line.strip()
        if not line:
            continue
        if re.match(r"^\d+$", line):
            continue
        if len(line) < 3 and not any(c.isalpha() for c in line):
            continue
        cleaned.append(line)
    return "\n".join(cleaned)


def chunk(text: str) -> list:
    if len(text) <= CHUNK_SIZE:
        return [text]
    chunks = []
    start = 0
    while start < len(text):
        end = start + CHUNK_SIZE
        if end < len(text):
            search_start = start + CHUNK_SIZE // 2
            complete_verse_end = -1
            for m in re.finditer(r'॥[^॥]*॥', text[search_start:end]):
                complete_verse_end = search_start + m.end()
            if complete_verse_end > search_start:
                end = complete_verse_end
            else:
                for delim in ["\n\n", "॥", "।।", "।", "||", ".", "\n"]:
                    pos = text.rfind(delim, search_start, end)
                    if pos != -1:
                        end = pos + len(delim)
                        break
        chunk_text = text[start:end].strip()
        if chunk_text:
            chunks.append(chunk_text)
        start = end - CHUNK_OVERLAP
        if start <= (end - CHUNK_SIZE):
            start = end
    return chunks


def slice_pages(text: str, max_pages: int) -> str:
    """Keep only the first max_pages page sections. Handles both:
       --- Page N ---  and  --- Page N [LEFT]/[RIGHT] ---
       Each marker counts as one unit."""
    parts = re.split(r"(--- Page \d+[^-]*---)", text)
    kept = []
    page_count = 0
    for part in parts:
        if re.match(r"--- Page \d+[^-]*---", part):
            page_count += 1
            if page_count > max_pages:
                break
        kept.append(part)
    return "".join(kept)


# ─── Prompt (mirrors services/translator.py English path) ────────
SYSTEM_PROMPT = (
    "You are a master translator specializing in ancient Indian religious scriptures. "
    "Your task is to translate text faithfully, verse by verse, into English.\n\n"
    "CRITICAL: Output ONLY the translation. No explanations, no commentary, no questions.\n"
    "You are a translation function, not a chatbot. Output the translation and STOP."
)

ENGLISH_RULES = [
    "Format each verse as: NUMBER - translation",
    "Example: 1 - He saw a great mansion standing on the hill.",
    "Write each verse as ONE paragraph - do not break across lines",
    "BLANK LINE between each numbered verse",
    "Keep verse numbers matching the source exactly",
    "If source has verses 1-5, output must have verses 1,2,3,4,5",
    "Do NOT skip any verse from the source",
    "Do NOT add commentary, stage directions, or notes like [continue]",
    "Never ask questions like 'Should I continue?' or '(continuing...)'",
]


def build_messages(text: str) -> list:
    rules_text = "\n".join(f"  - {r}" for r in ENGLISH_RULES)
    user_prompt = f"""TRANSLATE TO ENGLISH

Target language: english
Target script: English/Latin script only
Tone: Clear, natural, modern English that any reader can understand
Source language: hindi/sanskrit (mixed Devanagari)

RULES:
{rules_text}

SOURCE TEXT TO TRANSLATE:
─────────────────────────
{text}
─────────────────────────

Now translate the above text following all rules.
Output ONLY the translation, nothing else.
"""
    return [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": user_prompt},
    ]


# ─── Translation engine ─────────────────────────────────────────
class Translator:
    def __init__(self, api_key: str, model: str, log):
        self.model = model
        self.log = log
        self.client = AsyncOpenAI(api_key=api_key, timeout=REQUEST_TIMEOUT)
        self.pricing = PRICING.get(model, PRICING["gpt-4.1"])
        self.sem = asyncio.Semaphore(MAX_CONCURRENT)
        self.stats = {"tokens_in": 0, "tokens_out": 0, "cost": 0.0, "errors": 0}

    def _cost(self, tin, tout):
        return tin / 1_000_000 * self.pricing["input"] + tout / 1_000_000 * self.pricing["output"]

    async def translate(self, text: str, idx: int, total: int) -> str:
        messages = build_messages(text)
        for attempt in range(1, MAX_RETRIES + 1):
            try:
                async with self.sem:
                    resp = await self.client.chat.completions.create(
                        model=self.model,
                        messages=messages,
                        temperature=0.3 + 0.1 * (attempt - 1),
                        max_tokens=32000,
                    )
                result = resp.choices[0].message.content.strip()
                if resp.usage:
                    tin = resp.usage.prompt_tokens or 0
                    tout = resp.usage.completion_tokens or 0
                    self.stats["tokens_in"] += tin
                    self.stats["tokens_out"] += tout
                    c = self._cost(tin, tout)
                    self.stats["cost"] += c
                    self.log.info(f"  ✓ chunk {idx+1}/{total}: {tin} in / {tout} out | ~${c:.4f}")
                return result
            except Exception as e:
                msg = str(e)
                if "insufficient_quota" in msg or "exceeded your current quota" in msg:
                    self.log.error("OpenAI quota exhausted — top up billing and re-run.")
                    raise
                self.log.warning(f"  attempt {attempt} failed: {e}")
                self.stats["errors"] += 1
                if attempt < MAX_RETRIES:
                    await asyncio.sleep(RETRY_DELAY * attempt)
        self.log.error(f"  chunk {idx+1} failed after {MAX_RETRIES} attempts")
        return "[TRANSLATION FAILED]"


# ─── Main run ───────────────────────────────────────────────────
async def run(input_path: Path, api_key: str, model: str, max_pages: int):
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s │ %(levelname)-7s │ %(message)s",
        datefmt="%H:%M:%S",
        handlers=[
            logging.FileHandler("translate_to_english.log", encoding="utf-8"),
            logging.StreamHandler(),
        ],
    )
    log = logging.getLogger("translate_to_english")

    log.info(f"Reading: {input_path.name}")
    raw = input_path.read_text(encoding="utf-8")

    if max_pages > 0:
        raw = slice_pages(raw, max_pages)
        log.info(f"Test mode: using first {max_pages} page-blocks only")

    cleaned = clean(raw)
    chunks = chunk(cleaned)
    log.info(f"Split into {len(chunks)} chunks")

    translator = Translator(api_key, model, log)

    # Per-chunk cache for crash recovery. Each completed chunk is written to
    # disk immediately; a re-run skips chunks already cached (no re-payment).
    cache_dir = input_path.parent / f".{input_path.stem}_cache"
    cache_dir.mkdir(exist_ok=True)

    results = []
    resumed = 0
    for i, ch in enumerate(chunks):
        cache_file = cache_dir / f"chunk_{i:04d}.txt"
        if cache_file.exists():
            results.append(cache_file.read_text(encoding="utf-8"))
            resumed += 1
            continue
        log.info(f"Translating chunk {i+1}/{len(chunks)}...")
        translated = await translator.translate(ch, i, len(chunks))
        # Only cache successful chunks so failures get retried on re-run
        if "[TRANSLATION FAILED]" not in translated:
            cache_file.write_text(translated, encoding="utf-8")
        results.append(translated)

    if resumed:
        log.info(f"Resumed {resumed} chunk(s) from cache (skipped, no re-payment)")

    full_english = "\n\n".join(results)
    out_path = input_path.parent / f"{input_path.stem}_english.txt"
    out_path.write_text(full_english, encoding="utf-8")

    # Clean up cache only if the whole run succeeded with no failed chunks
    if "[TRANSLATION FAILED]" not in full_english:
        for f in cache_dir.glob("chunk_*.txt"):
            f.unlink()
        try:
            cache_dir.rmdir()
        except OSError:
            pass
        log.info("All chunks succeeded — cache cleared.")
    else:
        log.warning(f"Some chunks failed. Cache kept at {cache_dir} — re-run to retry only the failed ones.")

    s = translator.stats
    log.info(
        f"\nDone.\n"
        f"  Output : {out_path}\n"
        f"  Chunks : {len(chunks)}\n"
        f"  Tokens : {s['tokens_in']:,} in / {s['tokens_out']:,} out\n"
        f"  Errors : {s['errors']}\n"
        f"  Cost   : ~${s['cost']:.4f}"
    )


def main():
    parser = argparse.ArgumentParser(description="Translate a .txt file to English (self-contained).")
    parser.add_argument("input", help="Path to the input .txt file")
    parser.add_argument("--api-key", default=os.getenv("OPENAI_API_KEY", ""),
                        help="OpenAI API key (or set OPENAI_API_KEY env var)")
    parser.add_argument("--model", default="gpt-4.1", help="Model (default: gpt-4.1)")
    parser.add_argument("--pages", type=int, default=0,
                        help="Only translate first N page-blocks (testing). 0 = all.")
    args = parser.parse_args()

    input_path = Path(args.input)
    if not input_path.exists():
        print(f"ERROR: File not found: {input_path}")
        sys.exit(1)
    if not args.api_key:
        print("ERROR: No API key. Pass --api-key or set OPENAI_API_KEY.")
        sys.exit(1)

    asyncio.run(run(input_path, args.api_key, args.model, args.pages))


if __name__ == "__main__":
    main()
