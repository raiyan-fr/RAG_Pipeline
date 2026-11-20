#!/usr/bin/env python3
"""[R-H51] Kali's Devi Mahatmya, one verse at a time, with who speaks it, from Sanskrit Wikisource.

Why: Kali's live book ("devi mahatmya") is 338 Hindi blocks with no Sanskrit and no speaker, so
she quotes King Suratha, the merchant and the sage as her own words (audit F7). Sanskrit
Wikisource's Markandeya Purana ch. 81-93 (the Devi Mahatmya, CC BY-SA) numbers every verse
(॥८१.१॥) and puts a speaker line ("ऋषिरुवाच", "श्रीदेव्युवाच", "देवा ऊचुः") before each change
of voice. GRETIL's copy is non-commercial and not proof-read, so it is not used.

Chapters are stored as devotees number them (Markandeya 81 -> 1 ... 93 -> 13); verse numbers
are the Markandeya Purana's as printed there (the Saptashati counts differently).

Output: data/translated_corpus/kali/devi_mahatmya/sanskrit_verses.json
    {"source": ..., "verses": {"<chapter>-<verse>": {"speaker": "श्रीदेव्युवाच", "sa": "..."}}}
for scripts/translate_verses.py --book "devi mahatmya v2" (her words) / "devi mahatmya hymns".
data/ is not in git: back the file up to GCS with the units.

Usage:
    venv/bin/python -m scripts.devi_mahatmya_spine --fetch     # download the 3 pages, then parse
    venv/bin/python -m scripts.devi_mahatmya_spine             # parse the pages already downloaded
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "translated_corpus" / "kali" / "devi_mahatmya" / "sanskrit_verses.json"
PAGES = OUT.parent / "wikisource_pages"
TITLES = ["मार्कण्डेयपुराणम्/अध्यायः ०८१-०८५", "मार्कण्डेयपुराणम्/अध्यायः ०८६-०९०",
          "मार्कण्डेयपुराणम्/अध्यायः ९१-९३"]
SOURCE = ("Devi Mahatmya (Markandeya Purana ch. 81-93), typed by Sanskrit Wikisource contributors, "
          "CC BY-SA 4.0: https://sa.wikisource.org/wiki/मार्कण्डेयपुराणम्; chapters numbered 1-13, "
          "verse numbers as in the Markandeya Purana")
FIRST_CHAPTER = 81

_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_VERSE_END = re.compile(r"\s*॥\s*([०-९]+)\s*\.\s*([०-९]+)\s*॥")              # "॥८१.१॥", "॥८६. ६॥"
_SPEAKER = re.compile(r"^(\S*(?:उवाच|ुवाच|ोवाच)|\S+\s+(?:उवाच|ऊचुः))$")    # "ऋषिरुवाच", "देवा ऊचुः"
_NOT_VERSE = re.compile(r"ऽध्यायः?\s*-|^इति\s*श्रीमार्कण्डेय|^[|{}]|^\[http")  # titles, chapter ends, header
# Speaker lines Wikisource leaves out (the Saptashati has them): the sage resumes after the gods' hymn.
MISSING_SPEAKER = {"5-40": "ऋषिरुवाच"}


def _clean(line: str) -> str:
    s = re.sub(r"<[^>]+>", "", line).replace("﻿", "")
    return re.sub(r"\s+", " ", s).strip().lstrip("; ").strip()


def parse(text: str) -> dict[str, dict]:
    """{"ch-v": {"speaker", "sa"}} in book order; a speaker line holds until the next one."""
    verses: dict[str, dict] = {}
    speaker, buf = "", []
    text = re.sub(r"<ref[^>]*>.*?</ref>", "", text, flags=re.S)     # editors' notes, sometimes inside a verse line
    for raw in text.splitlines():
        line = _clean(raw)
        if not re.search(r"[ऀ-ॿ]", line) or _NOT_VERSE.search(line):
            continue
        if _SPEAKER.match(line):
            speaker, buf = line, []
            continue
        m = _VERSE_END.search(line)
        if not m:
            buf.append(line)
            continue
        buf.append(line[:m.start()] + " ॥")
        ch, v = (int(g.translate(_DIGITS)) for g in m.groups())
        key = f"{ch - FIRST_CHAPTER + 1}-{v}"
        speaker = MISSING_SPEAKER.get(key, speaker)
        if key in verses:
            print(f"  duplicate {key}, kept the first", file=sys.stderr)
        else:
            verses[key] = {"speaker": speaker, "sa": "\n".join(buf)}
        buf = []
    return verses


def fetch_pages(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    q = urllib.parse.urlencode({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                                "titles": "|".join(TITLES), "format": "json", "formatversion": "2"})
    req = urllib.request.Request(f"https://sa.wikisource.org/w/api.php?{q}",
                                 headers={"User-Agent": "sanskrit-text-check/1.0"})
    for p in json.load(urllib.request.urlopen(req, timeout=60))["query"]["pages"]:
        (dest / f"{TITLES.index(p['title'])}.wiki").write_text(p["revisions"][0]["slots"]["main"]["content"],
                                                                 encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fetch", action="store_true", help="download the pages first")
    args = ap.parse_args(argv)
    if args.fetch:
        fetch_pages(PAGES)
    verses = parse("\n".join((PAGES / f"{i}.wiki").read_text(encoding="utf-8") for i in range(len(TITLES))))
    per_ch = collections.Counter(k.split("-")[0] for k in verses)
    print(f"{len(verses)} verses; per chapter {dict(per_ch)}")
    print("speakers:", dict(collections.Counter(v["speaker"] for v in verses.values())))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"source": SOURCE, "verses": verses}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"→ {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
