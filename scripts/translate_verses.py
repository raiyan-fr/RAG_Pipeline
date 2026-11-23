#!/usr/bin/env python3
"""[R-H48] [R-H22] Our own Hindi + English for each verse a god speaks in their book.

Why: 298 of her 397 verses carry only the Sanskrit, and the 99 with a meaning often carry a
whole paragraph of the 1921 English for a range of verses; those paragraphs win her search
for unrelated problems (R-M38). Here each verse is translated on its own from the Sanskrit
(GRETIL, public domain), so no one else's translation is used and the verse number cannot
drift. The model also says who speaks each verse: one it says is not the Devi, or that
reads as self-harm, is held back (never_quote) for review instead of going into her book.

[R-H22] --book "gita v2" does the same for Krishna's Bhagavad Gita: 1 of 141 of his quotes was
found in our books, because the old "gita" blocks mostly lack each verse's Sanskrit. Source: the
verse-indexed Sanskrit spine from data/translation-corpus (a5aca99), whose speaker lines
("श्रीभगवानुवाच", "अर्जुन उवाच") say who speaks each verse; only Krishna's 574 are translated.

Output: verse units for scripts/ingest_units.py under a NEW book key ("devi gita v2", "gita v2"),
beside the old passages, so the live chat is unchanged until a switch points at it.
Each finished batch is appended to --out at once; a rerun skips verses already there.

Usage:
    venv/bin/python -m scripts.translate_verses --dry-run
    venv/bin/python -m scripts.translate_verses --out data/ambe_devi_gita/devi_gita_v2_units.jsonl
    venv/bin/python -m scripts.translate_verses --book "gita v2" --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import difflib
import json
import re
import sys
from pathlib import Path

from scripts.book_units import SELF_HARM
from scripts.check_units import PUBLISHED
from scripts.ingest_ambe_devi_gita import DEFAULT_KB, parse_blocks

BOOK, TITLE, GOD = "devi gita v2", "Devi Gita", "ambe"
GITA_SPINE = Path(__file__).resolve().parents[1] / "data" / "translated_corpus" / "krishna" / "gita" / "sanskrit_verses.json"
SHIVA_SPINE = GITA_SPINE.parents[2] / "shiva" / "shiva_gita" / "sanskrit_verses.json"   # scripts/shiva_gita_spine.py
DM_SPINE = GITA_SPINE.parents[2] / "kali" / "devi_mahatmya" / "sanskrit_verses.json"  # scripts/devi_mahatmya_spine.py
MODEL = "gemini-2.5-pro"
BATCH, CONTEXT = 8, 3              # verses per call; earlier verses shown as context only
THINKING = 1024                    # thinking-token cap per call
REQUEST_TIMEOUT_S = 180            # a call that never answers goes to the normal retry (19 Nov: runs hung)
METHOD = f"Hindi + English: AI ({MODEL}) from the Sanskrit, one verse at a time"
# Vertex prices (Nov 2026) at ₹88/$; output includes thinking tokens.
RS_PER_M_IN, RS_PER_M_OUT = 1.25 * 88, 10.0 * 88
PLANNED_OUT_PER_VERSE = 250
_DEVANAGARI = re.compile(r"[ऀ-ॿ]")
# The KB build put the previous chapter's end line ("iti devigitayam ... adhyayah") where
# verse 1 of chapters 2, 3, 4, 6, 10 should be; a translation could not match that text.
_COLOPHON = re.compile(r"adhyāyaḥ|_{5,}")
COLOPHON_HOLD = "Sanskrit stored here is the chapter-end line, not this verse"


def devi_gita_units(kb_text: str) -> list[dict]:
    units = []
    for b in parse_blocks(kb_text):
        if not b.quotable:          # narration stays in "devi gita katha"
            continue
        units.append({"book": BOOK, "title": TITLE, "god": GOD, "chapter": str(b.chapter), "verse": str(b.verse),
                      "speaker": b.fields.get("SPEAKER", ""), "addressed_to": b.fields.get("ADDRESSED-TO", ""),
                      "source_ref": b.fields.get("SOURCE-REF", ""), "iast": b.fields.get("IAST", ""),
                      "original": "\n".join(b.devanagari), "source_type": "scripture",
                      "source_edition": "Devi Gita (Devi Bhagavata Purana 7.31-40), GRETIL text (U. Honegger)"})
        if _COLOPHON.search(units[-1]["iast"]):
            units[-1]["hold"] = COLOPHON_HOLD
    return sorted(units, key=lambda u: (int(u["chapter"]), int(u["verse"])))


_SPEAKER_LINE = re.compile(r"^\s*\S+(?:\s\S+)?\s*वाच\s*[।|]?\s*$")   # "श्रीभगवानुवाच ।", "अर्जुन उवाच ।"


def gita_units(spine: dict) -> list[dict]:
    """One unit per verse Krishna speaks; a speaker line holds until the next one."""
    units, speaker = [], ""
    for key in sorted(spine["gita"], key=lambda k: tuple(map(int, k.split("-")))):
        lines = spine["gita"][key].splitlines()
        speaker = next((x for x in reversed(lines) if _SPEAKER_LINE.match(x)), speaker)
        if "भगवान" not in speaker:
            continue
        ch, v = map(int, key.split("-"))
        if ch == 13:    # the spine's 13.1 is Arjuna's question, not in the 700-verse Gita (Gita Press numbering)
            v -= 1
        units.append({"book": "gita v2", "title": "Bhagavad Gita", "god": "krishna", "chapter": str(ch),
                      "verse": str(v), "speaker": "Krishna", "addressed_to": "Arjuna",
                      "original": "\n".join(x for x in lines if not _SPEAKER_LINE.match(x)),
                      "source_type": "scripture",
                      "source_edition": "Bhagavad Gita, verse-indexed Sanskrit spine (data/translation-corpus a5aca99)"})
    return units


_SHIVA_SPEAKS = re.compile(r"ईश्वर|भगवान|शिव")    # "ईश्वर उवाच", "श्रीभगवानुवाच", "श्रीशिव उवाच"


def shiva_gita_units(spine: dict) -> list[dict]:
    """[R-H35] One unit per verse Shiva speaks; Rama, Suta, Agastya and Vyasa are left out."""
    units = []
    for key, v in spine["verses"].items():
        if not all(_SHIVA_SPEAKS.search(part) for part in v["speaker"].split(" / ")):   # shared verse: not his own
            continue
        ch, n = key.split("-")
        units.append({"book": "shiva gita", "title": "Shiva Gita", "god": "shiva", "chapter": ch, "verse": n,
                      "speaker": "Shiva", "addressed_to": "Rama", "original": v["sa"], "source_type": "scripture",
                      "source_edition": "Shiva Gita (Padma Purana), 1929 Nirnaya Sagar print, "
                                        "typed by Sanskrit Wikisource (CC BY-SA 4.0)"})
    return sorted(units, key=lambda u: (int(u["chapter"]), int(u["verse"])))


# [R-H51] Arm A = the Devi's own words; arm B = the hymns Brahma and the gods sing to her.
_DM_SPEAKERS = {"devi mahatmya v2": {"देव्युवाच": "Devi", "श्रीदेव्युवाच": "Devi"},
                "devi mahatmya hymns": {"ब्रह्मोवाच": "Brahma", "देवा ऊचुः": "the gods"}}
_FIX_MIN_SIMILARITY = 0.85    # a "typing fix" further from the typed verse than this is a rewrite: hold it


def devi_mahatmya_units(spine: dict, book: str) -> list[dict]:
    """Numbered as the Durga Saptashati (owner, 20 Nov: never a wrong number); a verse with no
    clear Saptashati match (half narration, a stanza the Saptashati lacks) is left out."""
    units = []
    for key, v in spine["verses"].items():
        speaker = _DM_SPEAKERS[book].get(v["speaker"])
        if not speaker or not v.get("saptashati"):
            continue
        ch, n = v["saptashati"].split(".")
        mp_ch, mp_v = key.split("-")
        units.append({"book": book, "title": "Devi Mahatmya", "god": "kali", "chapter": ch, "verse": n,
                      "speaker": speaker, "addressed_to": "" if speaker == "Devi" else "Devi",
                      "source_ref": f"Markandeya Purana {int(mp_ch) + 80}.{mp_v}",
                      "original": v["sa"], "source_type": "scripture",
                      "source_edition": "Devi Mahatmya, the Markandeya Purana text typed by Sanskrit Wikisource "
                                        "(CC BY-SA 4.0), numbered as the Durga Saptashati (700 mantras); "
                                        "typing slips fixed, see original_typed"})
    return sorted(units, key=lambda u: (int(u["chapter"]), int(u["verse"].split("-")[0])))


_DM = {"work": "the Devi Mahatmya (Markandeya Purana, chapters 81-93)",
       "story": "In it the sage Medhas tells King Suratha and the merchant Samadhi how the Goddess slew the demons",
       "names": "Chandika, Ambika, Mahishasura, Shumbha, Nishumbha", "kb": DM_SPINE, "fix_sa": True}

BOOKS = {
    "devi gita v2": {
        "work": "the Devi Gita (Devi Bhagavata Purana, book 7, chapters 31-40)",
        "story": "In it the Goddess (Devi) teaches Himavan and the gods", "names": "Himavan, Brahman, Maya",
        "speaker": '"devi" if the Goddess herself speaks this verse; otherwise who speaks it '
                   '(for example "the gods", "himavan", "vyasa")',
        "mine": ("devi", "the devi", "goddess", "the goddess"),
        "kb": DEFAULT_KB, "out": DEFAULT_KB.parent / "devi_gita_v2_units.jsonl", "units": devi_gita_units,
    },
    "gita v2": {
        "work": "the Bhagavad Gita", "story": "In it Krishna teaches Arjuna on the battlefield of Kurukshetra",
        "names": "Arjuna, Brahman, Yoga",
        "speaker": '"krishna" if Krishna himself speaks this verse; otherwise who speaks it '
                   '(for example "arjuna", "sanjaya")',
        "mine": ("krishna", "sri krishna", "shri krishna", "lord krishna", "bhagavan", "sri bhagavan", "the lord"),
        "kb": GITA_SPINE, "out": GITA_SPINE.parent / "gita_v2_units.jsonl",
        "units": lambda text: gita_units(json.loads(text)),
    },
    "shiva gita": {
        "work": "the Shiva Gita (Padma Purana)", "story": "In it Shiva teaches Rama in the Dandaka forest",
        "names": "Rama, Brahman, Maya",
        "speaker": '"shiva" if Shiva himself speaks this verse; otherwise who speaks it '
                   '(for example "rama", "suta", "agastya")',
        "mine": ("shiva", "lord shiva", "sri shiva", "shri shiva", "ishvara", "ishwara", "the lord", "bhagavan",
                 "sri bhagavan", "mahadeva", "shankara"),
        "kb": SHIVA_SPINE, "out": SHIVA_SPINE.parent / "shiva_gita_units.jsonl",
        "units": lambda text: shiva_gita_units(json.loads(text)),
    },
    "devi mahatmya v2": {
        **_DM, "out": DM_SPINE.parent / "devi_mahatmya_v2_units.jsonl",
        "speaker": '"devi" if the Goddess herself speaks this verse; otherwise who speaks it '
                   '(for example "the sage", "the gods", "the messenger")',
        "mine": ("devi", "the devi", "goddess", "the goddess", "chandika", "ambika", "durga", "kali"),
        "units": lambda text: devi_mahatmya_units(json.loads(text), "devi mahatmya v2"),
    },
    "devi mahatmya hymns": {
        **_DM, "out": DM_SPINE.parent / "devi_mahatmya_hymns_units.jsonl",
        "speaker": '"the gods" or "brahma" if they praise the Goddess in this verse; otherwise who speaks it '
                   '(for example "the sage", "devi")',
        "mine": ("the gods", "gods", "the devas", "devas", "brahma", "lord brahma"),
        "units": lambda text: devi_mahatmya_units(json.loads(text), "devi mahatmya hymns"),
    },
}


def _ref(u: dict) -> str:
    return f"{u['chapter']}.{u['verse']}"


def batches(units: list[dict], size: int = BATCH) -> list[list[dict]]:
    out: list[list[dict]] = []
    for u in units:
        if out and len(out[-1]) < size and out[-1][-1]["chapter"] == u["chapter"]:
            out[-1].append(u)
        else:
            out.append([u])
    return out


def translate_prompt(batch: list[dict], context: list[dict]) -> str:
    def show(u):
        return f"[{_ref(u)}]\n{u['original']}" + (f"\n({u['iast']})" if u.get("iast") else "")

    b = BOOKS[batch[0]["book"]]

    ctx = "\n\n".join(show(u) for u in context) or "(start of the chapter)"
    verses = "\n\n".join(show(u) for u in batch)
    refs = ", ".join(f'"{_ref(u)}"' for u in batch)
    sa_field = ', "sa": ...' if b.get("fix_sa") else ""     # no backslash in the f-string: CI runs Python 3.11
    return (
        f"You translate {b['work']} from the Sanskrit. {b['story']}.\n\n"
        f"Context only, do not translate:\n{ctx}\n\n"
        f"Translate each of these verses on its own:\n{verses}\n\n"
        "For every verse give:\n"
        '- "hi": a faithful translation in simple modern Hindi (Devanagari) that a devotee understands; '
        f"keep names ({b['names']}) as they are, written in Devanagari: the Hindi has no Latin letters at all; "
        "add nothing the verse does not say.\n"
        '- "en": the same meaning in plain English.\n'
        f'- "speaker": {b["speaker"]}.\n'
        + ('- "sa": the verse\'s Sanskrit exactly as given, except fix each plain typing slip (a wrong, missing '
           "or extra letter, a word broken by a stray space) to the standard reading of the text; change "
           "nothing else.\n" if b.get("fix_sa") else "")
        + "\n"
        "Write both in your own words from the Sanskrit; never copy or closely echo a published translation "
        "(for example Prabhupada's, Gita Press or Easwaran), and never use these phrases: "
        f"{', '.join(PUBLISHED)}.\n\n"
        f'Reply with JSON only: {{"verses": [{{"ref": ..., "hi": ..., "en": ..., "speaker": ...'
        f"{sa_field}}}]}} "
        f"with exactly these refs, in order: {refs}."
    )


def parse_translation(text: str, refs: list[str]) -> dict[str, dict] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        items = json.loads(m.group(0))["verses"] if m else None
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(items, list):
        return None
    got = {}
    for it in items:
        if not isinstance(it, dict):
            return None
        ref, hi, en, sp = (str(it.get(k) or "").strip() for k in ("ref", "hi", "en", "speaker"))
        if ref in got or not (_DEVANAGARI.search(hi) and re.search(r"[A-Za-z]", en) and sp):
            return None
        got[ref] = {"hi": hi, "en": en, "speaker": sp}
        if _DEVANAGARI.search(sa := str(it.get("sa") or "").strip()):
            got[ref]["sa"] = sa
    return got if sorted(got) == sorted(refs) else None


def keep_lines(typed: str, fixed: str) -> str:
    """The typed verse with only the model's changed words swapped in, so its line breaks stay."""
    parts = re.split(r"(\s+)", typed.strip())          # words at even indexes, the gaps between at odd
    words, new = parts[0::2], fixed.split()
    out, pos = [], 0                                    # pos: next index of parts to copy
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, words, new, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        out += parts[pos:2 * i1]
        out.append(" ".join(new[j1:j2]))
        if i1 == i2:                                    # inserted: its own gap, then the next word
            out.append(" ")
            pos = 2 * i1
        else:                                           # replaced or deleted: keep the gap after it
            pos = 2 * i2 - 1
    out += parts[pos:]
    return re.sub(r"[ \t]*\n[ \t]*", "\n", re.sub(r"[ \t]+", " ", "".join(out))).strip()


def apply(unit: dict, t: dict, method: str) -> dict:
    notes = [unit["hold"]] if unit.get("hold") else []
    if t["speaker"].strip().lower() not in BOOKS[unit["book"]]["mine"]:
        notes.append(f"speaker? model says {t['speaker']}")
    if SELF_HARM.search(t["hi"]) or SELF_HARM.search(t["en"]):
        notes.append("self-harm wording")
    out = {**unit, "hi": t["hi"], "en": t["en"], "translation_method": method}
    typed, fixed = (re.sub(r"\s+", "", x) for x in (unit.get("original", ""), t.get("sa") or ""))
    if fixed and typed != fixed:
        if difflib.SequenceMatcher(None, typed, fixed, autojunk=False).ratio() < _FIX_MIN_SIMILARITY:
            notes.append("sanskrit rewritten by the model, typed text kept")
        else:
            out |= {"original": keep_lines(unit["original"], t["sa"]), "original_typed": unit["original"]}
            return {**out, "review_status": "; ".join(["UNREVIEWED", "sanskrit fixed", *notes]),
                    "never_quote": bool(notes)}
    return {**out, "review_status": "; ".join(["UNREVIEWED", *notes]), "never_quote": bool(notes)}


def finalize(lines: list[dict], units: list[dict]) -> list[dict]:
    """The output as ingest needs it: book order, the latest line per verse, holds re-applied
    to lines written before a hold existed; lines for verses not in the book are dropped."""
    latest = {_ref(x): x for x in lines}
    out = []
    for u in units:
        x = latest.get(_ref(u))
        if x is None:
            continue
        if u.get("hold") and u["hold"] not in x.get("review_status", ""):
            x = {**x, "hold": u["hold"], "never_quote": True,
                 "review_status": f"{x.get('review_status', 'UNREVIEWED')}; {u['hold']}"}
        out.append(x)
    return out


# ── the run ───────────────────────────────────────────────────────────────────

def _estimate(jobs: list[tuple]) -> float:
    from app.services.embedding import _estimate_tokens  # noqa: PLC0415

    tin = sum(_estimate_tokens(p) for _, p in jobs)
    tout = sum(len(b) * PLANNED_OUT_PER_VERSE + THINKING for b, _ in jobs)
    return (tin * RS_PER_M_IN + tout * RS_PER_M_OUT) / 1e6


def plan(units: list[dict], done: set[str]) -> list[tuple[list[dict], str]]:
    jobs, by_ref = [], {_ref(u): i for i, u in enumerate(units)}
    for b in batches(units):
        todo = [u for u in b if _ref(u) not in done]
        if todo:
            first = by_ref[_ref(b[0])]
            ctx = [u for u in units[max(0, first - CONTEXT):first] if u["chapter"] == b[0]["chapter"]]
            jobs.append((todo, translate_prompt(todo, ctx)))
    return jobs


async def run(args, jobs: list[tuple]) -> tuple[int, float]:
    from dotenv import load_dotenv  # noqa: PLC0415
    load_dotenv(Path.cwd() / ".env", override=False)
    from google import genai  # noqa: PLC0415
    from google.genai import types  # noqa: PLC0415

    from app.config import get_settings  # noqa: PLC0415

    client = genai.Client(vertexai=True, project=get_settings().google_cloud_project, location="global")
    config = types.GenerateContentConfig(temperature=0, max_output_tokens=8192, response_mime_type="application/json",
                                         thinking_config=types.ThinkingConfig(thinking_budget=THINKING))
    spent, written, gate, lock = [0.0], [0], asyncio.Semaphore(4), asyncio.Lock()

    async def one(batch, prompt):
        refs = [_ref(u) for u in batch]
        async with gate:
            for attempt in range(3):
                if spent[0] > args.max_rs:
                    print(f"  stopped before {refs[0]}: ₹{spent[0]:.2f} spent", file=sys.stderr)
                    return
                try:
                    resp = await asyncio.wait_for(
                        client.aio.models.generate_content(model=MODEL, contents=prompt, config=config),
                        timeout=REQUEST_TIMEOUT_S)
                    u = resp.usage_metadata
                    spent[0] += ((u.prompt_token_count or 0) * RS_PER_M_IN + ((u.candidates_token_count or 0)
                                 + (u.thoughts_token_count or 0)) * RS_PER_M_OUT) / 1e6
                    got = parse_translation(resp.text, refs)
                    if got:
                        async with lock:
                            with args.out.open("a", encoding="utf-8") as f:
                                f.writelines(json.dumps(apply(x, got[_ref(x)], METHOD), ensure_ascii=False) + "\n"
                                             for x in batch)
                            written[0] += len(batch)
                        print(f"  {refs[0]}–{refs[-1]} done (₹{spent[0]:.2f})", flush=True)
                        return
                    print(f"  {refs[0]}: bad answer, retry", file=sys.stderr)
                except Exception as exc:  # noqa: BLE001 — 429 / 5xx under shared quota
                    print(f"  {refs[0]}: {str(exc)[:80] or type(exc).__name__}", file=sys.stderr)
                await asyncio.sleep(5 * (attempt + 1))
            print(f"  {refs[0]}–{refs[-1]} FAILED, rerun to retry", file=sys.stderr)

    await asyncio.gather(*(one(b, p) for b, p in jobs))
    return written[0], spent[0]


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--book", choices=list(BOOKS), default=BOOK)
    ap.add_argument("--kb", type=Path, help="the book's source text (default per --book)")
    ap.add_argument("--out", type=Path, help="units JSONL (default per --book)")
    ap.add_argument("--max-rs", type=float, default=200.0, help="stop starting calls above this")
    ap.add_argument("--dry-run", action="store_true", help="print the plan and cost; no network")
    args = ap.parse_args(argv)

    book = BOOKS[args.book]
    args.kb, args.out = args.kb or book["kb"], args.out or book["out"]
    units = book["units"](args.kb.read_text(encoding="utf-8"))
    done = set()
    if args.out.exists() and not args.dry_run:
        done = {_ref(json.loads(s)) for s in args.out.read_text(encoding="utf-8").splitlines() if s.strip()}
    jobs = plan(units, done)
    est = _estimate(jobs)
    print(f"{len(units)} verses ({len(done)} already done), {len(jobs)} calls to {MODEL}; "
          f"planned cost ₹{est:.2f} (cap ₹{args.max_rs:g})")
    if args.dry_run:
        return 0
    if jobs:
        if est > args.max_rs:
            raise SystemExit("over budget")
        written, spent = asyncio.run(run(args, jobs))
        print(f"wrote {written} verses (₹{spent:.2f})")
    if not args.out.exists():
        return 0
    lines = finalize([json.loads(s) for s in args.out.read_text(encoding="utf-8").splitlines() if s.strip()], units)
    args.out.write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in lines), encoding="utf-8")
    print(f"file has {len(lines)} of {len(units)} verses; held back for review: "
          f"{sum(x['never_quote'] for x in lines)} → {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
