# app/services/prompt_snapshot.py
#
# [R-H43] Copies of the live prompts. (1) A code copy (profile.json, personas.json):
# a backup, and the fallback when Firestore cannot answer. Firestore always wins at
# runtime; these files are only read when it fails. (2) prompt_history in Firestore:
# every panel save of a profile or persona keeps the version it replaced.
# Refresh the code copy from the live records after any panel edit:
#     venv/bin/python -m scripts.snapshot_prompts --project harehare-d441a
#
# Why: the live shared prompt (v26) was written in the admin panel and had no copy in
# code, so an outage served the old V13 fallback with an old chat flow.
"""Load the code snapshot of the live prompts."""
from __future__ import annotations

import functools
import json
import pathlib
from datetime import datetime, timezone

_DIR = pathlib.Path(__file__).resolve().parent / "prompt_snapshot"
PROFILE_FIELDS = ("system_prompt", "augmented_query_template", "greeting_template")
HISTORY_COLLECTION = "prompt_history"


@functools.lru_cache(maxsize=1)
def load_profile() -> dict | None:
    """The live profile as last snapshotted ({id, the three prompt fields, taken_at})."""
    try:
        return json.loads((_DIR / "profile.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def profile_drift(live_id: str, live_rec: dict, snap: dict | None) -> list[str] | None:
    """Prompt fields where the live profile differs from the snapshot; None when the
    snapshot is of another version (or missing)."""
    if not snap or snap.get("id") != live_id:
        return None
    return [f for f in PROFILE_FIELDS if (live_rec.get(f) or "") != (snap.get(f) or "")]


@functools.lru_cache(maxsize=1)
def load_personas() -> dict[str, dict]:
    """{god: persona fields} as last snapshotted from deity_mappings."""
    try:
        return json.loads((_DIR / "personas.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def persona_drift(live: dict[str, dict], snap: dict[str, dict]) -> dict[str, list[str]]:
    """{god: [fields where live and the code copy differ]}, only gods that differ."""
    out: dict[str, list[str]] = {}
    for god in sorted(set(live) | set(snap)):
        a, b = live.get(god) or {}, snap.get(god) or {}
        diff = sorted(f for f in set(a) | set(b) if a.get(f) != b.get(f))
        if diff:
            out[god] = diff
    return out


async def record_history(db, kind: str, key: str, record: dict) -> None:
    """Keep the version a save is about to replace (kind: "profile" | "persona")."""
    now = datetime.now(timezone.utc).isoformat()
    await db.collection(HISTORY_COLLECTION).document(f"{kind}:{key}:{now}").set(
        {"kind": kind, "key": key, "saved_at": now, "record": record})
