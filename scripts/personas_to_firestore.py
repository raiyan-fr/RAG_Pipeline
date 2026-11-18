#!/usr/bin/env python3
"""[R-H43 B] Copy each god's code persona text into Firestore, so Firestore is its one home.

Owner decision (18 Nov 2026): every god's whole persona lives in deity_mappings/{god}
(edited in the panel), not split field by field between code and Firestore. This copies
the code text of each field Firestore does not have yet. It never overwrites a field
Firestore has. For every god it checks that the persona the chat composes is identical
before and after, and skips any god where it would not be. The record it replaces is
kept in prompt_history first.

    venv/bin/python -m scripts.personas_to_firestore --project harehare-d441a            # dry run
    venv/bin/python -m scripts.personas_to_firestore --project harehare-d441a --apply
"""
from __future__ import annotations

import argparse
import asyncio
import dataclasses
import sys
from datetime import datetime, timezone

GODS = ("krishna", "shiva", "kali", "ambe_maa", "khatoo_shyam", "sai_baba", "ganesh", "hanuman")


def fields_to_copy(code, record: dict) -> dict[str, str]:
    """The code persona's non-empty text fields that the Firestore record lacks."""
    from app.services.deity_profile_service import _STR_FIELDS  # noqa: PLC0415
    out = {}
    for f in _STR_FIELDS:
        value, have = getattr(code, f, None), record.get(f)
        if isinstance(value, str) and value.strip() and not (isinstance(have, str) and have.strip()):
            out[f] = value
    return out


async def _run(project: str, database: str, apply: bool) -> int:
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    from app.services import prompt_snapshot  # noqa: PLC0415
    from app.services.deity_profile_service import COLLECTION, extract_overrides, overlay_from_record  # noqa: PLC0415
    from app.services.prompt_deities import resolve_persona  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)
    skipped = 0
    for god in GODS:
        code, _ = resolve_persona(god)
        ref = db.collection(COLLECTION).document(god)
        doc = await ref.get()
        record = (doc.to_dict() or {}) if doc.exists else {}
        copy = fields_to_copy(code, record)
        before, _ = overlay_from_record(code, record)
        after, _ = overlay_from_record(code, {**record, **copy})
        changed = [f.name for f in dataclasses.fields(before) if getattr(before, f.name) != getattr(after, f.name)]
        sizes = ", ".join(f"{f} {len(v)}" for f, v in copy.items()) or "nothing to copy"
        if changed:
            skipped += 1
            print(f"{god:<13} SKIP: composed persona would change in {changed}")
            continue
        print(f"{god:<13} copy {sizes}; composed persona identical")
        if apply and copy:
            await prompt_snapshot.record_history(db, "persona", god, extract_overrides(record))
            await ref.set({**copy, "updated_at": datetime.now(timezone.utc).isoformat()}, merge=True)
    print("applied" if apply else "dry run: nothing written", f"({skipped} skipped)")
    return 1 if skipped else 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--database", default="harehare-ai")
    ap.add_argument("--apply", action="store_true", help="write to Firestore (default: dry run)")
    args = ap.parse_args(argv)
    return asyncio.run(_run(args.project, args.database, args.apply))


if __name__ == "__main__":
    sys.exit(main())
