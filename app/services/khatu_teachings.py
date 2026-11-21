"""Khatu Shyam's 40 teachings (V21, Aryaman 2026-10-09).

Khatu Shyam has no Sanskrit verses; his word is one of the 40 teachings in
"Khatu Shyam — Knowledge Base v3" (rag_prompt_versions/present/; extracted to
app/services/khatu_shyam_teachings.json by scripts/build_khatu_teachings.py).

Gemini chooses the teaching. The code only checks that what it quoted really is
one of the 40 ("only from here"), and writes the credit from that teaching's
SOURCE label:
  VERIFIED (his recorded words in the Skanda Puran)      → Skanda Puran
  ADAPTED  (built from a Skanda Puran story, retold)     → Skanda Puran (katha)
  KATHA    (Khatu oral tradition, no verse exists)       → Khatu Shyam katha
A quote that is not one of the 40 is removed (with its lead-in line).
"""
from __future__ import annotations

import json
import pathlib
import re
import unicodedata
from difflib import SequenceMatcher

_DATA = pathlib.Path(__file__).resolve().parent / "khatu_shyam_teachings.json"
TEACHINGS: list[dict] = json.loads(_DATA.read_text(encoding="utf-8"))

_CREDIT = {
    "VERIFIED": {"en": "Skanda Puran", "hi-en": "Skanda Puran", "hi": "स्कन्द पुराण"},
    "ADAPTED": {"en": "Skanda Puran (katha)", "hi-en": "Skanda Puran (katha)", "hi": "स्कन्द पुराण (कथा)"},
    "KATHA": {"en": "Khatu Shyam katha", "hi-en": "Khatu Shyam katha", "hi": "खाटू श्याम कथा"},
}
# Every credit fix_reply can write; the post-stream citation sanitizer must let them through (R-H78).
CREDIT_LABELS = frozenset(label.lower() for labels in _CREDIT.values() for label in labels.values())


def _norm(text: str) -> str:
    """Lowercase, no accents, no punctuation, single spaces (Devanagari kept)."""
    t = unicodedata.normalize("NFKD", text or "")
    t = "".join(ch for ch in t if not unicodedata.combining(ch) or "ऀ" <= ch <= "ॿ")
    t = re.sub(r"[^\w\sऀ-ॿ]", " ", t.lower())
    return " ".join(t.replace("।", " ").split())


_INDEX = [(t, _norm(t[k])) for t in TEACHINGS for k in ("en", "roman", "hi") if t.get(k)]


def match(quote: str) -> dict | None:
    """The teaching this quote comes from, or None. Allows small spelling slips
    ("walo"/"walon", "hu"/"hoon"), never a different line."""
    q = _norm(quote)
    if not q:
        return None
    best, best_ratio = None, 0.0
    for teaching, line in _INDEX:
        if q == line or (len(q) >= 12 and (q in line or line in q)):
            return teaching
        ratio = SequenceMatcher(None, q, line).ratio()
        if ratio > best_ratio:
            best, best_ratio = teaching, ratio
    return best if best_ratio >= 0.88 else None


def credit(teaching: dict, lang: str) -> str:
    labels = _CREDIT.get(teaching.get("source", ""), _CREDIT["KATHA"])
    return labels.get(lang, labels["en"])


def _is_credit_line(body: str) -> bool:
    return body.lstrip().startswith(("—", "–", "-", "~"))


def fix_reply(text: str, lang: str) -> tuple[str, list[str]]:
    """Check every '> ' quote block in a Khatu Shyam reply against the 40 teachings.
    Returns the fixed text and what happened to each block ("kept #n", "removed")."""
    lines = (text or "").split("\n")
    out: list[str] = []
    report: list[str] = []
    i = 0
    while i < len(lines):
        if not lines[i].lstrip().startswith(">"):
            out.append(lines[i])
            i += 1
            continue
        block = []
        while i < len(lines) and lines[i].lstrip().startswith(">"):
            block.append(lines[i])
            i += 1
        bodies = [b.lstrip()[1:].strip() for b in block]
        quote_lines = [b for b in bodies if b and not _is_credit_line(b)]
        quote = " ".join(q.strip("\"“”'") for q in quote_lines)
        teaching = match(quote) if quote else None
        if teaching:
            out.extend("> " + q for q in quote_lines)
            out.append("> — " + credit(teaching, lang))
            report.append(f"kept #{teaching['n']} ({teaching['source']})")
        elif quote_lines:
            while out and not out[-1].strip():
                out.pop()
            if out and out[-1].rstrip().endswith(("—", "–", ":", "-")):
                out.pop()                         # its lead-in ("Maine kaha tha —")
            report.append("removed: " + quote[:80])
        else:
            out.extend(block)
    return "\n".join(out), report


def quoted_chunk_id(report: list[str], chunks) -> str | None:
    """[R-M53] The passage of the first teaching fix_reply kept ("kept #13 (...)"), so chat.py
    saves it as quoted_ids. Block "13" (one passage per teaching, R-M65) or "a13"/"b13" (the
    old one-language blocks). None when nothing was kept or the teaching wasn't retrieved."""
    n = next((m[1] for r in report if (m := re.match(r"kept #(\d+)", r))), None)
    if n is None:
        return None
    return next((c.chunk_id for c in chunks or []
                 if str(c.metadata.get("block", "")).lstrip("ab") == n), None)
