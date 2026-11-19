# app/services/verse_check.py
#
# V22 verse check (Aryaman 2026-10-10, mission: "only what the books say").
# The citation sanitizer only checks that the attribution names an allowed book;
# it never checks the verse WORDS. Gemini could print a real-looking shloka from
# memory, or pair a Sanskrit line with another verse's translation. This check
# runs on the held verse reply: every "> " block must be found in the passages the
# search actually returned this turn. A block that is not found is removed with
# its lead-in line and its quoted translation, so the user never sees it. The
# flow then retries the verse once on the next reply (chat_flow: verse not landed).
#
# Matching is deliberately forgiving about form (spaces, punctuation, dandas,
# diacritics, case) and strict about content: one line of the block must appear in
# a passage, as a near-exact run of characters. Khatu Shyam has his own check
# (khatu_teachings.fix_reply) and does not come here.
"""Keep a quoted verse only if its words are in the retrieved passages."""
from __future__ import annotations

import difflib
import re
import unicodedata

# A line must be at least this long (after normalising) to count as evidence.
_MIN_CHARS = 12
# How close a quoted line must be to some run of a passage (0..1).
_THRESHOLD = 0.85
_REF_LINE = re.compile(r"^\s*[—–-]")          # "> — Bhagavad Gita 2.47"
_QUOTE_OPEN = ("\"", "“", "'", "‘")
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")


def _norm(text: str) -> str:
    """Lowercase, strip diacritics (Roman), punctuation, dandas, digits and spaces."""
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(c for c in text if not unicodedata.combining(c) or "ऀ" <= c <= "ॿ")
    text = text.lower()
    text = re.sub(r"[\s\d\.,;:!?\"'“”‘’()\[\]{}|।॥\-—–_*~`>/\\]+", "", text)
    return text


def _found(line: str, haystack: str) -> bool:
    needle = _norm(line)
    if len(needle) < _MIN_CHARS:
        return False
    if needle in haystack:
        return True
    # Near-exact: slide a window of the needle's length over the passages.
    n = len(needle)
    step = max(1, n // 4)
    best = 0.0
    for i in range(0, max(1, len(haystack) - n + 1), step):
        window = haystack[i:i + n + n // 5]
        r = difflib.SequenceMatcher(None, needle, window, autojunk=False).ratio()
        if r > best:
            best = r
            if best >= _THRESHOLD:
                return True
    return False


def _blocks(lines: list[str]) -> list[tuple[int, int]]:
    """(start, end_exclusive) index ranges of consecutive '> ' lines."""
    out, i = [], 0
    while i < len(lines):
        if lines[i].lstrip().startswith(">"):
            j = i
            while j < len(lines) and lines[j].lstrip().startswith(">"):
                j += 1
            out.append((i, j))
            i = j
        else:
            i += 1
    return out


def check_reply(text: str, passages: list[str]) -> tuple[str, dict]:
    """Return (text with unfound verse blocks removed, report). [R-M20] report
    "quoted_index" = index of the passage holding the first verse found, else None."""
    lines = (text or "").split("\n")
    blocks = _blocks(lines)
    report = {"blocks": len(blocks), "kept": 0, "removed": 0, "quoted_index": None}
    if not blocks:
        return text, report
    joined = " ".join(passages or [])
    haystack = _norm(joined)
    has_devanagari = bool(_DEVANAGARI.search(joined))
    report["unverifiable"] = 0
    drop: set[int] = set()
    for start, end in blocks:
        body = [ln.lstrip()[1:].strip() for ln in lines[start:end]]
        evidence = [b for b in body if b and not _REF_LINE.match(b)]
        if haystack and any(_found(b, haystack) for b in evidence):
            report["kept"] += 1
            if report["quoted_index"] is None:
                report["quoted_index"] = next(
                    (i for i, p in enumerate(passages)
                     if any(_found(b, _norm(p)) for b in evidence)), None)
            continue
        if haystack and not has_devanagari and any(_DEVANAGARI.search(b) for b in evidence):
            # The passages carry no Sanskrit at all (a translation-only corpus), so a
            # Sanskrit line cannot be checked here. Keep it and log it, never guess.
            report["unverifiable"] += 1
            report["kept"] += 1
            continue
        report["removed"] += 1
        drop.update(range(start, end))
        # its lead-in ("I told Arjun —") just above, skipping blank lines
        k = start - 1
        while k >= 0 and not lines[k].strip():
            k -= 1
        if k >= 0 and lines[k].rstrip().endswith(("—", "–", "-", ":")):
            drop.add(k)
        # its quoted translation just below, skipping blank lines
        k = end
        while k < len(lines) and not lines[k].strip():
            k += 1
        if k < len(lines) and lines[k].lstrip().startswith(_QUOTE_OPEN):
            drop.add(k)
    if not drop:
        return text, report
    kept = [ln for i, ln in enumerate(lines) if i not in drop]
    out = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip("\n")
    return out, report
