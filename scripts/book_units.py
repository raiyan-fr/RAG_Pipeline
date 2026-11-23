#!/usr/bin/env python3
"""Turn each book's translation output into verse units (JSONL) for scripts/ingest_units.py.

  python -m scripts.book_units tulsidas <translation-work>/out/tulsidas.jsonl  OUT.jsonl
  python -m scripts.book_units ttd <translation-work>/out/ttd_hindi  OUT.jsonl
  python -m scripts.book_units ganesh <translation-work>/out/ganesh.jsonl  OUT.jsonl
  python -m scripts.book_units join UNITS.jsonl  OUT.jsonl   # a sentence split over verses -> one passage
"""
from __future__ import annotations

import json
import re
import sys
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from itertools import groupby
from pathlib import Path

from scripts.check_units import ends_sentence

TULSIDAS = {"god": "hanuman", "translation_method": "AI (gpt-4.1), speaker tags by model",
            "review_status": "UNREVIEWED", "source_type": "scripture",
            "source_edition": "Ramcharitmanas, Sundarkand (WirelessAlien/Ramcharitmanas, Unlicense)"}


MAX_LINES = 8


def tulsidas_units(records: list[dict]) -> list[dict]:
    """One unit per run of lines by one speaker inside a doha group. Hanuman's own words go to
    book "sundarkand" (quotable as his), everything else to "sundarkand katha" (like Devi Gita's split)."""
    latest = {r["unit"]: r for r in records if "error" not in r}  # a re-run appends; the last good one wins
    units = []
    for rec in sorted(latest.values(), key=lambda r: r["unit"]):
        for speaker, whole in groupby(rec["lines"], key=lambda x: x["speaker"]):
            whole = list(whole)
            # at most 8 lines (4 chaupais) per unit: big multi-verse blocks are what win every search
            for run in (whole[i:i + MAX_LINES] for i in range(0, len(whole), MAX_LINES)):
                first, last = run[0]["n"], run[-1]["n"]
                mine = speaker == "Hanuman"
                hi, en = " ".join(x["hi"] for x in run), " ".join(x["en"] for x in run)
                units.append({
                    "book": "sundarkand" if mine else "sundarkand katha",
                    "title": "Sundarkand (Tulsidas)" if mine else "Sundarkand (narration)",
                    "chapter": rec["doha"], "verse": str(first) if first == last else f"{first}-{last}",
                    "speaker": speaker,
                    "original": "\n".join(x["awadhi"] for x in run), "hi": hi, "en": en,
                    "never_quote": bool(SELF_HARM.search(hi) or SELF_HARM.search(en)
                                        or any(x.get("never_quote") for x in run)),  # set by review
                    **TULSIDAS,
                })
    return units


TTD = {"god": "hanuman", "book": "sundarakanda retelling", "title": "Sundarakanda retelling (TTD, not scripture)",
       "source_type": "modern_english_retelling_not_scripture", "review_status": "UNREVIEWED",
       "source_edition": "TTD Religious Publications No. 029, tr. Smt. Krishna Kota",
       "translation_method": "Hindi: AI (gpt-4.1-mini) from the English; names corrected by fix_ttd_names.py"}
MIN_PASSAGE = 800   # Hindi chars; shorter paragraphs are grouped
MAX_PASSAGE = 2000  # Hindi chars; longer paragraphs are split at "।" (with the English, stays under the embed limit)
DEVANAGARI = re.compile(r"[ऀ-ॿ]")
# English prose lines always carry one of these; transliterated Sanskrit and "Sargah 55 — 3,4" refs don't.
ENGLISH_WORD = re.compile(
    r"\b(?:the|and|of|to|a|an|is|was|were|are|be|been|he|she|his|her|him|it|its|i|you|your|we|our|they|them|their"
    r"|in|on|at|by|for|from|with|into|out|up|as|that|this|these|those|there|then|than|so|but|or|if|not|no|all"
    r"|my|me|will|would|should|could|shall|can|must|had|has|have|did|do|does|who|what|when|where|which|how"
    r"|one|very|like|said|good|great)\b", re.IGNORECASE)
SENTENCE_END = re.compile(r"[.!?][\"'”’]?(?=\s)")
# Suicide / self-harm in either language (Hanuman's despair, Sita's attempt, the vanaras "ready to die"):
# such a passage is never retrievable, so a god can never hand it to someone in distress.
SELF_HARM = re.compile(
    r"suicid\w*|\bkill(?:ing)? (?:my|her|him|one|them|our) ?sel\w*|\bend (?:my|her|his|their|our) li\w+"
    r"|\bgive up (?:my|her|his|our|this) (?:li\w+|body)|\bhang (?:my|her|him)sel\w*|\bfast(?:ing)? (?:unto|until|till) death"
    r"|\b(?:better|best) that I (?:also )?die|\bI (?:should|will|shall) (?:also )?die\b|\bjump into the fire"
    r"|\bready to die|\bleft her body"
    r"|आत्महत्या|स्वयं को मार|खुद को मार|अपने आप को मार|मर जाऊं|मर जाऊँ|आग में कूद|प्राण त्याग|देह त्याग|शरीर त्याग|जान दे दू|शरीर छोड़",
    re.IGNORECASE,
)


def _clean_english(text: str) -> str:
    """OCR English: drop garbled Devanagari, verse transliteration and page scraps; undo hard wraps."""
    keep = [s.strip() for s in text.splitlines()
            if s.strip() and not DEVANAGARI.search(s) and ENGLISH_WORD.search(s)]
    return " ".join(keep)


def _split_long(p: str) -> list[str]:
    pieces, cur = [], ""
    for sent in re.findall(r"[^।]+।?", p):
        if cur and len(cur) + len(sent) > MAX_PASSAGE:
            pieces.append(cur.strip())
            cur = ""
        cur += sent
    return pieces + ([cur.strip()] if cur.strip() else [])


def _hindi_passages(hi: str) -> list[str]:
    passages, cur = [], ""
    paras = (piece for para in re.split(r"\n\s*\n", hi) for piece in _split_long(para.strip()))
    for p in paras:
        if p and SELF_HARM.search(p):  # alone, so a lesson next to it is not dropped with it
            passages += [cur, p] if cur else [p]
            cur = ""
        elif p:
            cur = f"{cur}\n\n{p}" if cur else p
            if len(cur) >= MIN_PASSAGE:
                passages.append(cur)
                cur = ""
    return passages + ([cur] if cur else [])


def _letters(text: str) -> str:
    """Lowercase a-z only, diacritics dropped: "Hanumān" (PDF text) and "Hanuman" (OCR) compare equal."""
    return re.sub(r"[^a-z]", "", unicodedata.normalize("NFKD", text).lower())


def _attach_verses(units: list[dict], verses: list[dict]) -> None:
    """Each verse the book quotes goes on the passage whose English holds the meaning printed after it."""
    flat = [_letters(u["en"]) for u in units]
    for v in verses:
        key = _letters(v["next_english"])
        for k in (key[:40], key[:25]):
            hit = next((u for u, e in zip(units, flat) if len(k) >= 20 and k in e), None)
            if hit:
                block = f"{v['devanagari']}\n{v['iast']}" + (f"\n({v['ref']})" if v["ref"] else "")
                hit["original"] = f"{hit['original']}\n\n{block}" if hit.get("original") else block
                break


def ttd_units(chapters: list[dict], verses: list[dict] = ()) -> list[dict]:
    """English and Hindi paragraphs don't line up (scan page breaks split the English), so the
    English is cut at the sentence end nearest to where each Hindi passage ends, by share of length.
    ponytail: proportional cut can drift a sentence at the edges; an LLM alignment pass if that matters."""
    units = []
    for ch in chapters:
        en, passages = _clean_english(ch["en"]), _hindi_passages(ch["hi"])
        total, done, start = sum(map(len, passages)), 0, 0
        ends = [m.end() for m in SENTENCE_END.finditer(en)] + [len(en)]
        for i, p in enumerate(passages, start=1):
            done += len(p)
            target = len(en) * done / total
            later = [e for e in ends if e > start]
            cut = len(en) if i == len(passages) or not later else min(later, key=lambda e: abs(e - target))
            part = en[start:cut].strip()
            units.append({**TTD, "chapter": ch["index"], "verse": f"p{i}", "hi": p, "en": part,
                          "never_quote": bool(SELF_HARM.search(p) or SELF_HARM.search(part))})
            start = cut
    _attach_verses(units, list(verses))
    return units


GANESH = {"god": "ganesh", "review_status": "UNREVIEWED", "source_type": "scripture",
          "source_edition": "Ganesh Gita, Khemraj Shrikrishnadas (Venkateshwar Press) edition, Hindi tika by "
                            "Pt. Jwalaprasad Mishra",
          "sanskrit_source": "sanskritdocuments.org ganeshagita.itx (S. Hattangadi); commercial use needs permission",
          "translation_method": "Hindi: read from the book by AI (gpt-4.1); English: AI from that Hindi"}
_VERSE_MARK = re.compile(r"\s*(?:\|\||॥)\s*[0-9०-९]*\s*(?:\|\||॥)?")   # printed "||18||", "॥5॥" (R-H67)
WINDOW = 12  # how far ahead of the last placed verse to look (the page reads skip a verse now and then)


def ganesh_units(pages: list[dict], clean: list[dict]) -> list[dict]:
    """Line the model's page reads up with the clean text. The pages run in verse order, so an item with
    Sanskrit goes to the nearby clean verse its (garbled) wording matches best, the printed number only a
    tie-break. Hindi without usable Sanskrit continues the previous verse (or is the next one by number):
    page reads misread numbers (१ as ९, ११ as २१), so a number alone never moves the line-up."""
    latest = {p["unit"]: p for p in pages if "error" not in p}
    items = [it for p in sorted(latest.values(), key=lambda p: p["unit"]) for it in p["items"]]
    got: dict[int, dict] = {}
    pos, last = 0, None
    for it in items:
        sa, num = (it.get("sanskrit") or "").strip(), it.get("verse")

        def sim(i, sa=sa):
            return SequenceMatcher(None, sa, clean[i]["devanagari"]).ratio() if sa else 0.0

        idx = None
        if sa:  # placed by its wording; the printed number only breaks ties
            window = range(max(0, pos - 2), min(len(clean), pos + WINDOW))
            idx = max(window, key=lambda i: sim(i) + (0.15 if clean[i]["verse"] == num else 0), default=None)
            if idx is not None and sim(idx) < 0.45:  # chapter-end lines, "X uvAcha", unreadable: not a verse
                idx = None
        if idx is None and (it.get("hindi") or "").strip() and last is not None:
            # meaning without usable Sanskrit: never jumps; it continues the last verse, or is the next one
            # when its number says so (a misread number can't move it further)
            nxt = last + 1
            idx = nxt if nxt < len(clean) and num == clean[nxt]["verse"] != clean[last]["verse"] else last
        if idx is None:
            continue
        rec = got.setdefault(idx, {"hi": [], "en": [], "match": 0.0})
        rec["match"] = max(rec["match"], sim(idx))
        rec["hi"] += [it["hindi"].strip()] if (it.get("hindi") or "").strip() else []
        rec["en"] += [it["english"].strip()] if (it.get("english") or "").strip() else []
        pos, last = max(pos, idx), idx
    units = []
    for idx in sorted(got):
        c, rec = clean[idx], got[idx]
        hi, en = " ".join(rec["hi"]), " ".join(rec["en"])
        if not (hi or en):  # no meaning read: its vector would be just the reference
            continue
        mine = c["speaker"] == "Gajanana"
        units.append({**GANESH, "book": "ganesh gita" if mine else "ganesh gita katha",
                      "title": "Ganesh Gita" if mine else "Ganesh Gita (narration)",
                      "chapter": c["chapter"], "verse": str(c["verse"]), "speaker": c["speaker"],
                      "original": c["devanagari"], "hi": hi, "en": _VERSE_MARK.sub("", en).strip(),
                      "sanskrit_match": round(rec["match"], 2),  # book read vs clean text; low = check by eye
                      "never_quote": bool(SELF_HARM.search(hi) or SELF_HARM.search(en))})
    return units


def _joined(run: list[dict], key: str) -> str:
    """The run's meanings in order, without the "..." the translation put at each joint."""
    last = len(run) - 1
    parts = [re.sub(r"\s*(?:\.\.\.|…)\s*$", "", u[key]) if i < last else u[key] for i, u in enumerate(run)]
    return " ".join(re.sub(r"^\s*(?:\.\.\.|…)\s*", "", t) if i else t for i, t in enumerate(parts))


def _span(verse) -> tuple[int, int] | None:
    """"7" -> (7, 7), "20-21" -> (20, 21); anything else -> None."""
    m = re.fullmatch(r"(\d+)(?:-(\d+))?", str(verse))
    return (int(m[1]), int(m[2] or m[1])) if m else None


def join_sentences(units: list[dict]) -> list[dict]:
    """[R-H67] A sentence translated over several verses becomes one passage ("6-7"), so a god never
    quotes half of it. Joins only consecutive stored verses of one chapter, at most MAX_LINES."""
    out, run = [], []

    def flush():
        if len(run) == 1:
            out.append(run[0])
        elif run:
            first, last = run[0], run[-1]
            joined = {**first, "verse": f"{_span(first['verse'])[0]}-{_span(last['verse'])[1]}",
                      "original": "\n".join(u["original"] for u in run),
                      "hi": _joined(run, "hi"), "en": _joined(run, "en"),
                      "kind": Counter(u.get("kind") for u in run).most_common(1)[0][0]}
            if first.get("iast"):
                joined["iast"] = "\n".join(u.get("iast", "") for u in run)
            if first.get("source_ref"):   # the source's own numbering, not ours (Kali: Purana vs Saptashati)
                joined["source_ref"] = f"{first['source_ref']}-{last.get('source_ref', last['verse']).rsplit('.', 1)[-1]}"
            out.append({k: v for k, v in joined.items() if v is not None})
        run.clear()

    for u in units:
        here, prev = _span(u["verse"]), run and _span(run[-1]["verse"])
        follows = (run and u["chapter"] == run[-1]["chapter"] and u.get("book") == run[-1].get("book")
                   and here and prev and here[0] in (prev[1], prev[1] + 1))   # [R-H51] straddling mantras touch
        if run and (u.get("never_quote") or not follows or len(run) == MAX_LINES):
            flush()
        if u.get("never_quote"):
            out.append(u)
            continue
        run.append(u)
        if ends_sentence(u):
            flush()
    flush()
    return out


def main() -> None:
    book, src, out = sys.argv[1], Path(sys.argv[2]), Path(sys.argv[3])
    if book == "join":  # src = any verse-units JSONL (R-H67)
        units = join_sentences([json.loads(x) for x in src.read_text(encoding="utf-8").splitlines() if x.strip()])
    elif book == "ttd":  # src = folder of chapter_XX/{english,hindi}.txt
        vfile = src.parent / "ttd_verses.json"  # from translation-work/scripts/ttd_sanskrit.py
        units = ttd_units([{"index": int(d.name.split("_")[1]),
                            "en": (d / "english.txt").read_text(encoding="utf-8"),
                            "hi": (d / "hindi.txt").read_text(encoding="utf-8")}
                           for d in sorted(src.glob("chapter_*"))],
                          verses=json.loads(vfile.read_text(encoding="utf-8")) if vfile.exists() else ())
    else:
        recs = [json.loads(s) for s in src.read_text(encoding="utf-8").splitlines() if s.strip()]
        if book == "ganesh":  # clean Sanskrit from translation-work/scripts/ganesh_sanskrit.py
            units = ganesh_units(recs, json.loads((src.parent / "ganesh_sanskrit.json").read_text(encoding="utf-8")))
        else:
            units = tulsidas_units(recs)
    out.write_text("".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units), encoding="utf-8")
    print(f"{len(units)} units -> {out}")


if __name__ == "__main__":
    main()
