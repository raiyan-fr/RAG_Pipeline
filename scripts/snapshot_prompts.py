#!/usr/bin/env python3
"""[R-H43] Refresh the code copy of the live prompts from Firestore (backup + fallback).

Firestore always wins at runtime; the copy in app/services/prompt_snapshot/ is read
only when Firestore cannot answer. Run this after any panel edit, then commit the
files (they are JSON, so `git add -f`):

    venv/bin/python -m scripts.snapshot_prompts --project harehare-d441a

Read-only on Firestore; writes local files only.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import sys
from datetime import datetime, timezone

_ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT_DIR = _ROOT / "app" / "services" / "prompt_snapshot"
PROFILE_FIELDS = ("system_prompt", "augmented_query_template", "greeting_template")


def build_persona_snapshot(docs: dict[str, dict]) -> dict[str, dict]:
    """{god: persona fields} from deity_mappings docs; retrieval fields and gods
    with no persona text are left out."""
    from app.services.deity_profile_service import extract_overrides  # noqa: PLC0415
    out = {god: extract_overrides(rec) for god, rec in sorted(docs.items())}
    return {god: fields for god, fields in out.items() if fields}


def build_profile_snapshot(profile_id: str, rec: dict, taken_at: str) -> dict:
    """The snapshot record of one live profile: its id, the prompt fields, when."""
    return {"id": profile_id, **{f: rec.get(f) or "" for f in PROFILE_FIELDS}, "taken_at": taken_at}


async def _run(project: str, database: str) -> int:
    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)
    ptr = await db.collection("runtime_config").document("active_profile").get()
    profile_id = (ptr.to_dict() or {}).get("profile_id") if ptr.exists else None
    doc = await db.collection("config_profiles").document(profile_id or "-").get()
    if not profile_id or not doc.exists:
        print(f"no live profile to snapshot (pointer={profile_id!r})", file=sys.stderr)
        return 1
    taken_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    snap = build_profile_snapshot(profile_id, doc.to_dict() or {}, taken_at)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / "profile.json").write_text(json.dumps(snap, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"profile {profile_id}: " + ", ".join(f"{f} {len(snap[f])} chars" for f in PROFILE_FIELDS))

    docs = {d.id: d.to_dict() or {} async for d in db.collection("deity_mappings").stream()}
    personas = build_persona_snapshot(docs)
    (OUT_DIR / "personas.json").write_text(json.dumps(personas, ensure_ascii=False, indent=1, default=str) + "\n",
                                           encoding="utf-8")
    print("personas: " + ", ".join(f"{g} {len(f)} fields" for g, f in personas.items()))
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--project", required=True)
    ap.add_argument("--database", default="harehare-ai")
    args = ap.parse_args(argv)
    return asyncio.run(_run(args.project, args.database))


if __name__ == "__main__":
    sys.exit(main())
