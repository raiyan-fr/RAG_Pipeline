#!/usr/bin/env python3
"""[R-H51] Kali's Devi Mahatmya, one verse at a time, with who speaks it, from Sanskrit Wikisource.

Why: Kali's live book ("devi mahatmya") is 338 Hindi blocks with no Sanskrit and no speaker, so
she quotes King Suratha, the merchant and the sage as her own words (audit F7). Sanskrit
Wikisource's Markandeya Purana ch. 81-93 (the Devi Mahatmya, CC BY-SA) numbers every verse
(॥८१.१॥) and puts a speaker line ("ऋषिरुवाच", "श्रीदेव्युवाच", "देवा ऊचुः") before each change
of voice. GRETIL's copy is non-commercial and not proof-read, so it is not used.

Chapters are stored as devotees number them (Markandeya 81 -> 1 ... 93 -> 13). Each verse also
gets its Durga Saptashati number ("saptashati": "11.49", "5.14-16"), the 700-mantra count devotees
know (owner, 20 Nov: "we don't show a wrong number"). Only the numbers are read from a numbered
Saptashati (sanskritdocuments' proofread durga700.itx); none of its text is kept. A verse with no
clear Saptashati match gets none, and translate_verses holds it back.

Output: data/translated_corpus/kali/devi_mahatmya/sanskrit_verses.json
    {"source": ..., "verses": {"<chapter>-<verse>": {"speaker": "श्रीदेव्युवाच", "sa": "..."}}}
for scripts/translate_verses.py --book "devi mahatmya v2" (her words) / "devi mahatmya hymns".
data/ is not in git: back the file up to GCS with the units.

Needs `pip install indic-transliteration` (scripts only; not in the server image).

Usage:
    venv/bin/python -m scripts.devi_mahatmya_spine --fetch     # download the 3 pages, then parse
    venv/bin/python -m scripts.devi_mahatmya_spine             # parse the pages already downloaded
"""
from __future__ import annotations

import argparse
import collections
import difflib
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from indic_transliteration import sanscript

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "translated_corpus" / "kali" / "devi_mahatmya" / "sanskrit_verses.json"
PAGES = OUT.parent / "wikisource_pages"
TITLES = ["मार्कण्डेयपुराणम्/अध्यायः ०८१-०८५", "मार्कण्डेयपुराणम्/अध्यायः ०८६-०९०",
          "मार्कण्डेयपुराणम्/अध्यायः ९१-९३"]
SOURCE = ("Devi Mahatmya (Markandeya Purana ch. 81-93), typed by Sanskrit Wikisource contributors, "
          "CC BY-SA 4.0: https://sa.wikisource.org/wiki/मार्कण्डेयपुराणम्; chapters numbered 1-13, "
          "verse numbers as in the Markandeya Purana")
FIRST_CHAPTER = 81
# sanskritdocuments.org's durga700.itx (proofread; the site blocks scripts), via a GitHub copy.
# Checked 20 Nov: 700 mantras, chapter totals = the Gita Press edition; numbers agree with
# Peter Freund's independent typing (sanskrit/raw_etexts) on every verse Kali's books use.
SAPTASHATI_URL = "https://raw.githubusercontent.com/HarshBardhann/MaaDurga-AI/main/saptashati/corpus/durga700.itx"
SAPTASHATI = PAGES / "durga700.itx"
_ITX_END = re.compile(r"\|\|\s*(\d+)\\\.(\d+)(?:\\-(\d+))?\s*\|\|")         # "|| 1\.21||", "|| 5\.14\-16||"
_MIN_COVER = 0.9         # share of a verse's letters found in the Saptashati span
_MIN_UNIT_SHARE = 0.25   # every mantra in the span holds at least this much of the verse
_CLEAR_MARGIN = 0.05     # the best place must beat any other place by this much ...
_EXACT, _EXACT_MARGIN = 0.995, 0.005   # ... unless it is exact: क्षान्ति vs कान्ति differ by one letter
_WHOLE = 0.8             # a mantra this much used by two verses goes to the closer one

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


def _letters(text: str, scheme: str) -> str:
    """Bare IAST letters, so typing, sandhi spacing and anusvara-vs-nasal differences don't count."""
    s = sanscript.transliterate(text, scheme, sanscript.IAST).lower().replace("ṁ", "ṃ")
    s = re.sub(r"[ṅñṇnm](?=[kgcjṭḍtdpb])", "ṃ", s)
    return re.sub(r"[^a-zāīūṛṝḷḹṃḥśṣṭḍṇñṅ]", "", s)


def saptashati_units(itx: str) -> list[dict]:
    units, buf = [], []
    for line in itx.splitlines():
        if line.lstrip().startswith(("%", "\\", "#")):
            continue
        m = _ITX_END.search(line)
        buf.append(line[:m.start()] if m else line)
        if m:
            last_line = _letters(line[:m.start()], sanscript.ITRANS)
            units.append({"chapter": int(m[1]), "first": int(m[2]), "last": int(m[3] or m[2]),
                          "text": _letters(" ".join(buf), sanscript.ITRANS),
                          "speaker": len(last_line) < 30 and last_line.endswith(("uvāca", "ūcuḥ"))})
            buf = []
    return units


def _cover(verse: str, texts: list[str]) -> tuple[float, list[float]]:
    """Share of the verse's letters found in the joined mantras, and each mantra's share used."""
    owner = [i for i, t in enumerate(texts) for _ in t]
    used = [0] * len(texts)
    matched = 0
    for _a, b, size in difflib.SequenceMatcher(None, verse, "".join(texts), autojunk=False).get_matching_blocks():
        if size >= 3:
            matched += size
            for j in range(b, b + size):
                used[owner[j]] += 1
    return matched / max(1, len(verse)), [u / max(1, len(t)) for u, t in zip(used, texts)]


def saptashati_numbers(verses: dict[str, dict], units: list[dict]) -> dict[str, str | None]:
    """{"ch-v": "ch.first[-last]" or None}: the Saptashati mantras each verse's text sits in."""
    found: dict[str, tuple] = {}
    for ch in sorted({int(k.split("-")[0]) for k in verses}):
        us = [u for u in units if u["chapter"] == ch and not u["speaker"]]
        pos = 0
        for key in (k for k in verses if int(k.split("-")[0]) == ch):
            v = _letters(verses[key]["sa"], sanscript.DEVANAGARI)
            fits = []                                   # (score, start, n, shares)
            for s in range(max(0, pos - 2), min(len(us), pos + 10)):
                for n in (1, 2, 3):
                    if s + n <= len(us):
                        cover, shares = _cover(v, [u["text"] for u in us[s:s + n]])
                        if cover >= _MIN_COVER and min(shares) >= _MIN_UNIT_SHARE:
                            # one mantra: its unused letters count too (कान्ति sits inside क्षान्ति)
                            fits.append((cover * (shares[0] if n == 1 else 1), -n, s, shares))
            if not fits:
                continue
            score, neg_n, s, shares = max(fits)
            span = range(s, s - neg_n)
            # rivals anywhere in the chapter, not just near the last match: a stanza the Saptashati
            # lacks (धृति) fits several "या देवी" stanzas about equally
            singles = (_cover(v, [u["text"]]) for i, u in enumerate(us) if i not in span)
            rival = max([f[0] for f in fits if not set(range(f[2], f[2] - f[1])) & set(span)]
                        + [c * sh[0] for c, sh in singles], default=0)
            if score - rival < (_EXACT_MARGIN if score >= _EXACT else _CLEAR_MARGIN):   # two places fit: no number
                continue
            found[key] = (score, [id(us[i]) for i in span], shares, us[s], us[s - neg_n - 1])
            pos = s - neg_n - 1                         # the next verse may start in this one's last mantra
    whole = collections.defaultdict(list)               # a mantra two verses each use almost whole
    for key, (cover, ids, shares, _f, _l) in found.items():
        for i, share in zip(ids, shares):
            if share >= _WHOLE:
                whole[i].append((cover, key))
    for claims in whole.values():
        for _c, key in sorted(claims)[:-1]:
            found.pop(key, None)
    out = {}
    for key in verses:
        if key in found:
            first, last = found[key][3], found[key][4]
            out[key] = f"{first['chapter']}.{first['first']}" + (
                f"-{last['last']}" if last["last"] != first["first"] else "")
        else:
            out[key] = None
    return out


def fetch_pages(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    q = urllib.parse.urlencode({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                                "titles": "|".join(TITLES), "format": "json", "formatversion": "2"})
    req = urllib.request.Request(f"https://sa.wikisource.org/w/api.php?{q}",
                                 headers={"User-Agent": "sanskrit-text-check/1.0"})
    for p in json.load(urllib.request.urlopen(req, timeout=60))["query"]["pages"]:
        (dest / f"{TITLES.index(p['title'])}.wiki").write_text(p["revisions"][0]["slots"]["main"]["content"],
                                                                 encoding="utf-8")
    req = urllib.request.Request(SAPTASHATI_URL, headers={"User-Agent": "sanskrit-text-check/1.0"})
    SAPTASHATI.write_bytes(urllib.request.urlopen(req, timeout=60).read())


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--fetch", action="store_true", help="download the pages first")
    args = ap.parse_args(argv)
    if args.fetch:
        fetch_pages(PAGES)
    verses = parse("\n".join((PAGES / f"{i}.wiki").read_text(encoding="utf-8") for i in range(len(TITLES))))
    numbers = saptashati_numbers(verses, saptashati_units(SAPTASHATI.read_text(encoding="utf-8")))
    for key, v in verses.items():
        v["saptashati"] = numbers[key]
    print(f"Saptashati numbers: {sum(n is not None for n in numbers.values())} of {len(verses)}")
    per_ch = collections.Counter(k.split("-")[0] for k in verses)
    print(f"{len(verses)} verses; per chapter {dict(per_ch)}")
    print("speakers:", dict(collections.Counter(v["speaker"] for v in verses.values())))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({"source": SOURCE, "verses": verses}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"→ {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
