# app/services/prompt_snapshot.py
#
# [R-H43] Code copy of the live prompts: a backup, and the fallback when Firestore
# cannot answer. Firestore always wins at runtime; these files are only read when it
# fails. Refresh them from the live records after any panel edit:
#     venv/bin/python -m scripts.snapshot_prompts --project harehare-d441a
#
# Why: the live shared prompt (v26) was written in the admin panel and had no copy in
# code, so an outage served the old V13 fallback with an old chat flow.
"""Load the code snapshot of the live prompts."""
from __future__ import annotations

import functools
import json
import pathlib

_DIR = pathlib.Path(__file__).resolve().parent / "prompt_snapshot"
PROFILE_FIELDS = ("system_prompt", "augmented_query_template", "greeting_template")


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
