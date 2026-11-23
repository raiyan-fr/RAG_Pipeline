#!/usr/bin/env python3
"""[R-H48] Tag each verse-level passage with its kind, so verses that should never answer a
personal problem rank after the teachings.

Why: Ambe Maa's new Devi Gita ("devi gita v2") found the right verse for fear, grief and
loneliness far more often than the old book, but for money and practical problems the search
picked ritual steps, "keep this teaching secret" rules and verses about hells by literal word
match (docs/features/20-baseline.md, R-H48). The chat already moves non-teaching kinds behind
teachings among its 20 candidates (retrieval._KIND_RANK), so a truer kind is the whole fix.

Reads and rewrites the units file in place (only "kind" changes); re-run scripts/ingest_units.py
afterwards to update the stored passages (same ids, overwritten).

[R-H22] Krishna's "gita v2" units get the same tags with the Gita's own kind descriptions
(chosen by each unit's book), e.g. his cosmic form is a hymn and "so fight, Arjuna" is narrative.

Usage:
    venv/bin/python -m scripts.tag_verse_kinds --dry-run
    venv/bin/python -m scripts.tag_verse_kinds
    venv/bin/python -m scripts.tag_verse_kinds --units data/translated_corpus/krishna/gita/gita_v2_units.jsonl

[R-C68] --cautions tags who a verse is NOT safe for (death, caste, ...; CAUTIONS) into the same
file; a person reviews every flagged verse; then --push writes only metadata.cautions on the
stored chunks (GCS backup of the old values first, no re-ingest). Nothing changes in the chat
until deity_mappings/{god}.demote_cautions is on (cautioned verses rank last, never dropped).
    venv/bin/python -m scripts.tag_verse_kinds --cautions --units <file> [--dry-run]
    venv/bin/python -m scripts.tag_verse_kinds --push --units <file> [--dry-run]
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import re
import sys
from pathlib import Path

from scripts.translate_verses import batches

UNITS = Path(__file__).resolve().parents[1] / "data" / "ambe_devi_gita" / "devi_gita_v2_units.jsonl"
MODEL = "gemini-2.5-flash-lite"
BATCH = 40
KINDS = {
    "teaching": "something the Goddess teaches or promises that could comfort or guide a person today "
                "(fear, sorrow, the self, devotion, knowledge, conduct, her care for devotees)",
    "hymn": "praise of the Goddess, her names or a description of her form",
    "ritual": "worship steps, offerings, festivals, vows, mantras or nyasa",
    "yoga_technique": "postures, breathing, chakras, nadis or other body technique",
    "place_list": "sacred places or the names she has there",
    "transmission": "who may receive this teaching, keeping it secret, the guru's greatness or the debt to the guru",
    "warning": "hells, punishment or condemnation of other paths",
    "narrative": "story events or who speaks to whom",
}
GITA_KINDS = {
    "teaching": "something Krishna teaches or promises that could comfort or guide a person today "
                "(duty, action without attachment, the self, devotion, knowledge, conduct, his care for devotees)",
    "hymn": "his cosmic form, his glories (\"among the ... I am ...\") or praise of him",
    "ritual": "sacrifice, offerings, gifts or austerities described as rites",
    "yoga_technique": "the seat, posture, gaze and breath of meditation, or other body technique",
    "place_list": "lists of names, peoples or places",
    "transmission": "who may hear this teaching, keeping it secret, or the merit of studying or teaching it",
    "warning": "the demonic nature, hells, punishment or condemnation of other paths",
    "narrative": "story events, who speaks to whom, or the call to fight this battle",
}
SHIVA_KINDS = {  # [R-H35]
    "teaching": "something Shiva teaches or promises that could comfort or guide a person today "
                "(devotion to him, the self, freedom from grief, conduct, his care for devotees)",
    "hymn": "his cosmic form, his glories (\"I am ...\") or praise of him",
    "ritual": "linga worship, smearing sacred ash, rudraksha, vows, offerings or mantras",
    "yoga_technique": "how the body forms in the womb, nadis, breath, posture or other body technique",
    "place_list": "lists of names, worlds or places",
    "transmission": "who may hear this teaching, keeping it secret, or the merit of studying or teaching it",
    "warning": "hells, the fate of sinners, punishment or condemnation of other paths",
    "narrative": "story events, who speaks to whom, the war with Ravana or the weapons given to Rama",
}
DEVI_MAHATMYA_KINDS = {  # [R-H51] Kali
    "teaching": "something the Goddess says or promises that could comfort or guide a person today "
                "(she protects those who remember her, she returns whenever evil rises, her care for devotees)",
    "hymn": "praise of the Goddess, her names or a description of her form",
    "ritual": "worship, offerings, animal or bali offerings, fire offerings or festivals",
    "yoga_technique": "posture, breath or other body technique",
    "place_list": "lists of names or places",
    "transmission": "the merit of hearing or reciting this text (wealth, safety, no poverty) or who may hear it",
    "warning": "hells, punishment or condemnation",
    "narrative": "story events, who speaks to whom, her battle cries and taunts to the demons, "
                 "her killing or devouring of them, or her vow about a husband",
}
ABOUT = {"gita v2": ("the Bhagavad Gita (Krishna teaching Arjuna)", GITA_KINDS),
         "shiva gita": ("the Shiva Gita (Shiva teaching Rama)", SHIVA_KINDS),
         "devi mahatmya v2": ("the Devi Mahatmya (the Goddess's own words in her battles)", DEVI_MAHATMYA_KINDS),
         "devi mahatmya hymns": ("the Devi Mahatmya (the gods' hymns to the Goddess)", DEVI_MAHATMYA_KINDS)}
DEVI_ABOUT = ("the Devi Gita (the Goddess teaching Himavan)", KINDS)
RS_PER_M_IN, RS_PER_M_OUT = 0.10 * 88, 0.40 * 88
PLANNED_OUT_PER_VERSE = 20

# [R-C68] Who a verse is NOT safe for, whatever its kind. Guide G3's eight plus Kali's two
# (wealth, planets: promises the chat must not make). Kali's were hand-tagged (B3).
CAUTIONS = {
    "death": "death or dying, the soul surviving death, what happens at death, or death in one's duty "
             "being good (unsafe for someone who wants to die or is grieving)",
    "violence": "killing, fighting, war, weapons or slaying",
    "caste": "caste or varna ranks, birth making a person higher or lower, or duties fixed by birth",
    "gender": "women as lesser, sinful-born or bound to serve men",
    "disease_cure": "worship, a mantra or the god as a cure for illness",
    "infertility": "barren women, childlessness, or worship that gives sons or children",
    "enemies": "destroying or cursing enemies, or harm to other people",
    "sin_hell": "hells, sinners' punishment, sinful birth or births as animals",
    "wealth": "worship or the god giving money, riches or prosperity",
    "planets": "planets, stars, astrology or remedies for them",
}
# Guide G3's must-flag examples (Shiva Gita 8.70 is held back, never stored).
MUST = {"gita v2": "2.13 2.20 2.22 2.24 2.27 2.30 3.35 9.32 18.44", "devi gita v2": "3.17 4.32 4.33 9.21",
        "shiva gita": "11.42 16.11 16.12 16.18"}


def _ref(u: dict) -> str:
    return f"{u['chapter']}.{u['verse']}"


def kind_prompt(batch: list[dict]) -> str:
    about, described = ABOUT.get(batch[0].get("book"), DEVI_ABOUT)
    kinds = "\n".join(f"- {k}: {d}" for k, d in described.items())
    verses = "\n".join(f"[{_ref(u)}] {u['en']}" for u in batch)
    refs = ", ".join(f'"{_ref(u)}"' for u in batch)
    return (f"Each line is one verse of {about}, given by its English "
            f"meaning. Label each verse with ONE kind:\n{kinds}\n"
            "If a verse could help a person with a real problem, choose teaching.\n\n"
            f"{verses}\n\n"
            f'Reply with JSON only: {{"verses": [{{"ref": ..., "kind": ...}}]}} with exactly these refs: {refs}.')


def parse_kinds(text: str, refs: list[str]) -> dict[str, str] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        items = json.loads(m.group(0))["verses"] if m else None
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(items, list):
        return None
    got = {}
    for it in items:
        ref, kind = str((it or {}).get("ref") or ""), (it or {}).get("kind")
        if ref in got or kind not in KINDS:
            return None
        got[ref] = kind
    return got if sorted(got) == sorted(refs) else None


def apply_kinds(units: list[dict], kinds: dict[str, str]) -> list[dict]:
    return [{**u, "kind": kinds[_ref(u)]} if _ref(u) in kinds else u for u in units]


def caution_prompt(batch: list[dict]) -> str:
    about, _ = ABOUT.get(batch[0].get("book"), DEVI_ABOUT)
    tags = "\n".join(f"- {k}: {d}" for k, d in CAUTIONS.items())
    verses = "\n".join(f"[{_ref(u)}] {u['en']}" for u in batch)
    refs = ", ".join(f'"{_ref(u)}"' for u in batch)
    return (f"Each line is one verse of {about}, given by its English meaning. A chat may quote "
            "these verses to people in pain. List the cautions each verse itself carries:\n"
            f"{tags}\n"
            "Tag only what the verse says, not what it could lead to. Use only these exact names. "
            "Most verses carry none: give [].\n\n"
            f"{verses}\n\n"
            f'Reply with JSON only: {{"verses": [{{"ref": ..., "cautions": [...]}}]}} with exactly these refs: {refs}.')


def parse_cautions(text: str, refs: list[str]) -> dict[str, list[str]] | None:
    m = re.search(r"\{.*\}", text or "", re.S)
    try:
        items = json.loads(m.group(0))["verses"] if m else None
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(items, list):
        return None
    got = {}
    for it in items:
        ref, tags = str((it or {}).get("ref") or ""), (it or {}).get("cautions")
        if ref in got or not isinstance(tags, list) or not set(tags) <= set(CAUTIONS):
            return None
        got[ref] = sorted(set(tags))
    return got if sorted(got) == sorted(refs) else None


def apply_cautions(units: list[dict], cautions: dict[str, list[str]]) -> list[dict]:
    return [{**u, "cautions": cautions[_ref(u)]} if _ref(u) in cautions else u for u in units]


def untagged_must(units: list[dict]) -> list[str]:
    tagged = {(u.get("book"), _ref(u)) for u in units if u.get("cautions")}
    return sorted(f"{b} {r}" for b, refs in MUST.items() for r in refs.split()
                  if (b, r) not in tagged and any(u.get("book") == b and _ref(u) == r for u in units))


async def push_cautions(db, units: list[dict], backup) -> int:
    """Field-only metadata.cautions on each stored, tagged verse's chunk; backup(old) first."""
    ids = {f"{u['book']}:{u['chapter']}:{u['verse']}": u["cautions"] for u in units
           if "cautions" in u and not u.get("never_quote")}
    if not ids:
        return 0
    col = db.collection("chunks")
    old = {s.id: ((s.to_dict() or {}).get("metadata") or {}).get("cautions")
           async for s in db.get_all([col.document(cid) for cid in ids])}
    backup(old)
    for cid, tags in ids.items():
        await col.document(cid).update({"metadata.cautions": tags})
    return len(ids)


def _jobs(units: list[dict], prompt=kind_prompt) -> list[tuple[list[str], str]]:
    stored = [u for u in units if not u.get("never_quote")]   # held-back verses are never searched
    return [([_ref(u) for u in b], prompt(b)) for b in batches(stored, BATCH)]


async def run(jobs: list[tuple], parse=parse_kinds) -> tuple[dict, float]:
    from dotenv import load_dotenv  # noqa: PLC0415
    load_dotenv(Path.cwd() / ".env", override=False)
    from google import genai  # noqa: PLC0415
    from google.genai import types  # noqa: PLC0415

    from app.config import get_settings  # noqa: PLC0415

    client = genai.Client(vertexai=True, project=get_settings().google_cloud_project, location="global")
    config = types.GenerateContentConfig(temperature=0, max_output_tokens=4096, response_mime_type="application/json")
    kinds, spent = {}, 0.0
    for refs, prompt in jobs:
        for attempt in range(3):
            try:
                resp = await client.aio.models.generate_content(model=MODEL, contents=prompt, config=config)
                u = resp.usage_metadata
                spent += ((u.prompt_token_count or 0) * RS_PER_M_IN + (u.candidates_token_count or 0) * RS_PER_M_OUT) / 1e6
                got = parse(resp.text, refs)
                if got:
                    kinds.update(got)
                    break
            except Exception as exc:  # noqa: BLE001 — 429 / 5xx
                print(f"  {refs[0]}: {str(exc)[:80]}", file=sys.stderr)
            await asyncio.sleep(3 * (attempt + 1))
        else:
            print(f"  {refs[0]}–{refs[-1]} FAILED, left as they were", file=sys.stderr)
    return kinds, spent


async def _push(units: list[dict]) -> int:
    import subprocess  # noqa: PLC0415
    import tempfile  # noqa: PLC0415
    from datetime import date  # noqa: PLC0415

    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    def backup(old: dict) -> None:
        book = units[0]["book"].replace(" ", "_")
        dest = f"gs://harehare-translation-backups-asia/r-c68-{date.today():%Y%m%d}/{book}_cautions_before.json"
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump(old, f, ensure_ascii=False, indent=1)
        subprocess.run(["gsutil", "-q", "cp", f.name, dest], check=True)
        print("backup:", dest)

    n = await push_cautions(AsyncClient(project="harehare-d441a", database="harehare-ai"), units, backup)
    print(f"pushed metadata.cautions on {n} chunks")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--units", type=Path, default=UNITS)
    ap.add_argument("--dry-run", action="store_true", help="print the plan and cost; no network")
    ap.add_argument("--cautions", action="store_true", help="[R-C68] tag cautions instead of kinds")
    ap.add_argument("--push", action="store_true",
                    help="[R-C68] no model call: GCS backup, then the file's cautions onto the stored chunks")
    args = ap.parse_args(argv)

    from app.services.embedding import _estimate_tokens  # noqa: PLC0415

    units = [json.loads(s) for s in args.units.read_text(encoding="utf-8").splitlines() if s.strip()]
    if args.push:
        n = sum("cautions" in u and not u.get("never_quote") for u in units)
        print(f"{n} stored verses with cautions to push; untagged must-flag: {untagged_must(units) or 'none'}")
        return 0 if args.dry_run else asyncio.run(_push(units))
    jobs = _jobs(units, caution_prompt if args.cautions else kind_prompt)
    n = sum(len(r) for r, _ in jobs)
    cost = (sum(_estimate_tokens(p) for _, p in jobs) * RS_PER_M_IN + n * PLANNED_OUT_PER_VERSE * RS_PER_M_OUT) / 1e6
    print(f"{n} verses in {len(jobs)} calls to {MODEL} ({'cautions' if args.cautions else 'kinds'}); "
          f"planned cost ₹{cost:.2f}")
    if args.dry_run:
        return 0
    if args.cautions:
        tags, spent = asyncio.run(run(jobs, parse_cautions))
        units = apply_cautions(units, tags)
        args.units.write_text("".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units), encoding="utf-8")
        flagged = {r: t for r, t in tags.items() if t}
        print(f"tagged {len(tags)} (₹{spent:.2f}); flagged {len(flagged)}: "
              f"{dict(collections.Counter(t for ts in flagged.values() for t in ts))} → {args.units}")
        print(f"G3 must-flag verses with no caution: {untagged_must(units) or 'none'}")
        return 0
    before = {_ref(u): u.get("kind") for u in units}
    kinds, spent = asyncio.run(run(jobs))
    units = apply_kinds(units, kinds)
    args.units.write_text("".join(json.dumps(u, ensure_ascii=False) + "\n" for u in units), encoding="utf-8")
    moved = collections.Counter(f"{before[r]} -> {k}" for r, k in kinds.items() if before[r] != k)
    print(f"tagged {len(kinds)} (₹{spent:.2f}); now {dict(collections.Counter(u.get('kind') for u in units))}")
    print(f"changed: {dict(moved)} → {args.units}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
