#!/usr/bin/env python3
"""[R-H67] Free translation check for verse-unit books, before ingest (guide G13).

Why: the 19 Nov audit (F15) found faithful translations with slips a rule can catch (Latin
"Brahman" in Gita Hindi, French "vieillesse" in Devi Gita 5.53, a Prabhupada phrase in Gita
13.28, half-sentence units). Every flag is for a person to look at; nothing is changed here.

  venv/bin/python -m scripts.check_units data/.../gita_v2_units.jsonl [more.jsonl ...]

Exit 1 if any unit is flagged, so it can gate an ingest.
"""
from __future__ import annotations

import json
import re
import statistics
import sys
from pathlib import Path

REQUIRED = ("book", "title", "god", "chapter", "verse", "original", "hi", "en",
            "source_edition", "translation_method", "review_status")
_LATIN_WORD = re.compile(r"[A-Za-z]{2,}")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
# Anything but ASCII, Latin-1/IAST letters, Devanagari (+ extended) and general punctuation.
_OTHER = re.compile(r"[^\x00-\x7F -ɏḀ-ỿऀ-ॿ꣠-ꣿ -⁯]")
# French function words with no English or Sanskrit twin ("la", "die", "para" are both).
_FRENCH = re.compile(r"\b(?:le|les|des|du|et|est|une|avec|pour|dans|qui|sont|mais|aussi|très)\b", re.I)
# Phrases of Prabhupada's Gita that a fresh translation would not use (generic ones like
# "supreme lord" left out). The translate prompt forbids echoing published translations.
PUBLISHED = ("personality of godhead", "living entity", "living entities", "devotional service", "transcendental",
             "krishna consciousness", "krsna consciousness", "spiritual master", "modes of material nature",
             "sense gratification", "demigod", "conditioned soul", "fruitive", "supersoul",
             "degrade himself", "illusory energy")
_MARKER = re.compile(r"\|\||॥")
_EN_END = re.compile(r"[.!?][\"'”’)]*$")
_HI_END = re.compile(r"[।॥.!?][\"'”’)]*$")
_ELLIPSIS_END = re.compile(r"(?:\.\.\.|…)[\"'”’)]*$")   # the translation's "runs on" mark
_ELLIPSIS_START = re.compile(r"^(?:\.\.\.|…)")
LENGTH_BAND = {"en/hi": (0.6, 1.6), "en/sanskrit": (0.4, 2.5)}   # x the book's median
MIN_FOR_LENGTH = 20   # fewer units: no usable median


def _ends(text: str, end: re.Pattern) -> bool:
    return bool(end.search(text)) and not _ELLIPSIS_END.search(text)


def ends_sentence(u: dict) -> bool:
    """Both meanings end a sentence (a verse that doesn't continues into the next one)."""
    return _ends(str(u.get("en") or "").strip(), _EN_END) and _ends(str(u.get("hi") or "").strip(), _HI_END)


def check_unit(u: dict) -> list[str]:
    flags = []
    missing = [k for k in REQUIRED if not str(u.get(k) or "").strip()]
    if missing:
        flags.append(f"missing: {', '.join(missing)}")
    hi, en = str(u.get("hi") or "").strip(), str(u.get("en") or "").strip()
    if latin := _LATIN_WORD.findall(hi):
        flags.append(f"latin in hi: {', '.join(dict.fromkeys(latin))}")
    if _DEVANAGARI.search(en):
        flags.append("devanagari in en")
    if other := _OTHER.findall(hi + en):
        flags.append(f"other script: {''.join(dict.fromkeys(other))}")
    if fr := _FRENCH.findall(en):
        flags.append(f"french in en: {', '.join(dict.fromkeys(fr))}")
    if found := [p for p in PUBLISHED if p in en.lower()]:
        flags.append(f"published phrase: {', '.join(found)}")
    if _MARKER.search(en):
        flags.append("verse marker in en")
    if en and (not _ends(en, _EN_END) or en[0].islower() or _ELLIPSIS_START.match(en)):
        flags.append(f"fragment en: …{en[-25:]}")
    if hi and (not _ends(hi, _HI_END) or _ELLIPSIS_START.match(hi)):
        flags.append(f"fragment hi: …{hi[-20:]}")
    return flags


def _ref(u: dict) -> str:
    return f"{u['chapter']}.{u['verse']}"


def check_book(units: list[dict]) -> dict[str, list[str]]:
    units = [u for u in units if not u.get("never_quote")]   # never stored, never shown
    ratios = {"en/hi": lambda u: len(u.get("en") or "") / max(1, len(u.get("hi") or "")),
              "en/sanskrit": lambda u: len(u.get("en") or "") / max(1, len(u.get("original") or ""))}
    medians = {k: statistics.median(f(u) for u in units) or 1 for k, f in ratios.items()} if units else {}
    out = {}
    for u in units:
        flags = check_unit(u)
        for k, f in ratios.items():
            x = f(u) / medians[k]
            lo, hi = LENGTH_BAND[k]
            if len(units) >= MIN_FOR_LENGTH and u.get("en") and u.get("hi") and not lo <= x <= hi:
                flags.append(f"length {k}: {x:.1f}x the book's")
        if flags:
            out[_ref(u)] = flags
    return out


def main(argv: list[str] | None = None) -> int:
    paths = argv if argv is not None else sys.argv[1:]
    if not paths:
        print(__doc__)
        return 2
    total = 0
    for p in paths:
        units = [json.loads(s) for s in Path(p).read_text(encoding="utf-8").splitlines() if s.strip()]
        for book in dict.fromkeys(u.get("book") for u in units):
            mine = [u for u in units if u.get("book") == book]
            flagged = check_book(mine)
            kinds: dict[str, int] = {}
            for flags in flagged.values():
                for f in flags:
                    kinds[f.split(":")[0]] = kinds.get(f.split(":")[0], 0) + 1
            print(f"\n== {book} ({p}): {len(flagged)} of {len(mine)} units flagged "
                  f"({sum(bool(u.get('never_quote')) for u in mine)} never_quote not checked) {dict(sorted(kinds.items()))}")
            for ref, flags in flagged.items():
                print(f"  {ref:>7}  " + " | ".join(flags))
            total += len(flagged)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
