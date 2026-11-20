#!/usr/bin/env python3
"""[R-H35] The Shiva Gita's Sanskrit, one verse at a time, from Sanskrit Wikisource.

Why: Shiva's only live book ("shiv purana") is a modern English retelling with machine-made
Hindi and Sanskrit, so his quotes are never real verses. The Shiva Gita (Padma Purana, Shiva
teaching Rama) is a verse book in his own voice. Its cleanest typed copy is Sanskrit
Wikisource's, from the 1929 Nirnaya Sagar print (177 scan pages, 176 proofread or validated;
the same scan is public domain on archive.org). Each page holds the root verses in
<poem>{{bold|...}}</poem> and the Bālānandinī commentary below, which is never read here.

Output: data/translated_corpus/shiva/shiva_gita/sanskrit_verses.json
    {"source": ..., "verses": {"<chapter>-<verse>": {"speaker": "ईश्वर उवाच", "sa": "..."}}}
for scripts/translate_verses.py --book "shiva gita" (which keeps only Shiva's verses).
data/ is not in git: back the file up to GCS with the units.

Usage:
    venv/bin/python -m scripts.shiva_gita_spine --fetch            # download the 177 pages, then parse
    venv/bin/python -m scripts.shiva_gita_spine                    # parse the pages already downloaded
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "data" / "translated_corpus" / "shiva" / "shiva_gita" / "sanskrit_verses.json"
PAGES = OUT.parent / "wikisource_pages"
PAGE_COUNT = 177
SOURCE = ("Shiva Gita (Padma Purana), 1929 Nirnaya Sagar print (Pandurang Jawaji), typed and proofread by "
          "Sanskrit Wikisource contributors, CC BY-SA 4.0: https://sa.wikisource.org/wiki/शिवगीता "
          "(same scan, public domain: archive.org Shiva.Gita.with.Bal.Nandini.Vyakhya)")

CHAPTERS = 16                      # the Kalabhairava Ashtakam printed after chapter 16 is not the Gita
_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
# "॥ १ ॥", typed variants "। २२ ॥", "॥ २७ ।।", "॥.५१ ॥"; can sit inside a line. A bare number
# at the end of a line ("...अनाथम् २२") also ends a verse: digits are never verse text.
_VERSE_END = re.compile(r"[।॥][.\s]*([०-९0-9]+)[.\s]*(?:।।|॥|।)")
_BARE_NUMBER_END = re.compile(r"\s([०-९0-9]+)$")
# "सूत उवाच ।", "श्रीभगवानुवाच", or the speaker leading the verse line: "श्रीभगवानुवाच । पञ्चभूतैः ..."
_SPEAKER = re.compile(r"^(\S+(?:\s\S+)?\s*(?:उवाच|ुवाच|ऊचुः|ूचुः))\s*(?:[।॥]+\s*(.*))?$")   # + "ऋषय ऊचुः"
_CHAPTER_END = re.compile(r"^इति\s*श्री\s*पद्म")
# title block ("॥ ॐ ॥", "शिवगीता ।", "...व्याख्यासंवलिता ।") and chapter headings ("अष्टमोऽध्यायः ८",
# typed "द्वादशोऽध्याय; १२")
_NOT_VERSE = re.compile(r"^॥\s*ॐ\s*॥$|^शिवगीता\s*।?$|संवलिता\s*।?$|^\S*ऽध्याय\S?\s*[०-९0-9]*\s*[।॥]*$")


def _clean(line: str) -> str:
    s = line.replace("﻿", "")
    s = re.sub(r"\{\{\s*(?:gap|rule)[^{}]*\}\}", " ", s, flags=re.I)   # spacing and the decorative rule line
    s = re.sub(r"\{\{[^{}|]*\|", "", s)                                 # unwrap {{bold|..}}, {{c|..}}, {{block center|..}}
    s = s.replace("}}", "").replace("{{", "").replace("'''", "").replace("''", "")
    s = re.sub(r"<[^>]+>", "", s)
    s = s.replace("'", "").replace("|", "।")                           # stray quote; ASCII bar typed for a danda
    return re.sub(r"\s+", " ", s).strip()


def _lines(page: str):
    """(line, inside a verse block) in page order; the page header and footer are dropped."""
    body = re.sub(r"<noinclude>.*?</noinclude>", "", page, flags=re.S)
    body = re.sub(r"<br\s*/?>", "\n", body)
    for part in re.split(r"(<poem>.*?</poem>)", body, flags=re.S):
        inside = part.startswith("<poem>")
        for raw in part.splitlines():
            if line := _clean(raw):
                yield line, inside


def parse_pages(pages: list[str]) -> dict[str, dict]:
    """{"ch-v": {"speaker", "sa"}} in book order. Outside the verse blocks only speaker and
    chapter-end lines are read (the commentary lives there)."""
    verses: dict[str, dict] = {}
    unnumbered: set[str] = set()         # keys given to text that had no number (a real numbered verse wins)
    st = {"chapter": 1, "last": 0, "speaker": "", "buf": [], "buf_speaker": "", "closing": False}

    def add(text: str) -> None:
        if not st["buf"]:
            st["buf_speaker"] = st["speaker"]
        st["buf"].append(text)

    def close(n: int | None) -> None:
        if n == 1 and st["last"] > 1:                       # numbering restarted with no chapter-end line
            st["chapter"] += 1
        key = f"{st['chapter']}-{n or st['last'] + 1}"
        if key in verses and key not in unnumbered:
            print(f"  duplicate {key}, kept the first; dropped {chr(10).join(st['buf'])[:70]!r}", file=sys.stderr)
        else:
            if key in unnumbered:
                print(f"  unnumbered text at {key} replaced by the numbered verse: {verses[key]['sa'][:70]!r}",
                      file=sys.stderr)
                unnumbered.discard(key)
            verses[key] = {"speaker": st["buf_speaker"], "sa": "\n".join(st["buf"])}
            if n is None:
                unnumbered.add(key)
        st["last"], st["buf"] = n or st["last"] + 1, []

    for page in pages:
        for line, inside in _lines(page):
            if st["chapter"] > CHAPTERS:
                return verses
            if st["closing"] or _CHAPTER_END.match(line):  # "इति श्रीपद्मपुराणे ... अध्यायः ॥ N ॥", maybe over 2 lines
                st["closing"] = not _VERSE_END.search(line)
                if not st["closing"]:
                    st.update(chapter=st["chapter"] + 1 if st["last"] else st["chapter"], last=0, buf=[])
                continue
            if m := _SPEAKER.match(line):
                if len(st["buf"]) >= 2:                     # the speaker changes after a whole verse with no number
                    close(None)
                elif st["buf"]:                             # ... or in the middle of a numbered verse
                    st["buf_speaker"] += f" / {m.group(1)}"
                st["speaker"], line = m.group(1), (m.group(2) or "").strip()
                if not line:
                    continue
            if not inside or _NOT_VERSE.search(line):
                continue
            pos = 0
            for m in _VERSE_END.finditer(line):
                add(line[pos:m.end()].strip())
                close(int(m.group(1).translate(_DIGITS)))
                pos = m.end()
            if rest := line[pos:].strip():
                add(rest)
                if m := _BARE_NUMBER_END.search(rest):
                    close(int(m.group(1).translate(_DIGITS)))
    return verses


def fetch_pages(dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    titles = [f"पृष्ठम्:शिवगीता.djvu/{n}" for n in range(1, PAGE_COUNT + 1)]
    for i in range(0, len(titles), 50):
        q = urllib.parse.urlencode({"action": "query", "prop": "revisions", "rvprop": "content", "rvslots": "main",
                                    "titles": "|".join(titles[i:i + 50]), "format": "json", "formatversion": "2"})
        req = urllib.request.Request(f"https://sa.wikisource.org/w/api.php?{q}",
                                     headers={"User-Agent": "sanskrit-text-check/1.0"})
        for p in json.load(urllib.request.urlopen(req, timeout=60))["query"]["pages"]:
            n = int(p["title"].rsplit("/", 1)[1])
            (dest / f"{n:03d}.wiki").write_text(p["revisions"][0]["slots"]["main"]["content"], encoding="utf-8")
        time.sleep(1)


def report(verses: dict[str, dict]) -> list[str]:
    by_ch = collections.defaultdict(list)
    for key in verses:
        ch, v = map(int, key.split("-"))
        by_ch[ch].append(v)
    out = [f"{len(verses)} verses in {len(by_ch)} chapters"]
    for ch, vs in sorted(by_ch.items()):
        gaps = sorted(set(range(1, max(vs) + 1)) - set(vs))
        out.append(f"  ch {ch}: {len(vs)} verses, last {max(vs)}" + (f", missing {gaps}" if gaps else ""))
    out.append(f"speakers: {dict(collections.Counter(v['speaker'] for v in verses.values()))}")
    return out


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--pages", type=Path, default=PAGES, help="folder of downloaded page wikitext")
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--fetch", action="store_true", help="download the pages first")
    args = ap.parse_args(argv)
    if args.fetch:
        fetch_pages(args.pages)
    files = sorted(args.pages.glob("*.wiki"))
    verses = parse_pages([f.read_text(encoding="utf-8") for f in files])
    print("\n".join(report(verses)))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps({"source": SOURCE, "verses": verses}, ensure_ascii=False, indent=1), encoding="utf-8")
    print(f"→ {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
