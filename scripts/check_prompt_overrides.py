#!/usr/bin/env python3
"""
Pre-flight drift check before editing ANY prompt (universal engine or deity
persona). Answers one question in one command:

    "Will my code change actually reach production, or is Firestore shadowing it?"

WHY THIS EXISTS
---------------
Both prompt surfaces are admin-editable from the RAG panel, and in BOTH cases
Firestore WINS over code at runtime:

  1. UNIVERSAL PROMPT — config_profiles/{active}.system_prompt is what every
     chat turn actually uses. Its code copy is the snapshot in
     app/services/prompt_snapshot/ ([R-H43]), refreshed by scripts/snapshot_prompts.py
     and used only when Firestore cannot answer. A panel edit since the last
     snapshot shows here as DRIFTED: run the snapshot script and commit.

  2. DEITY PERSONAS — deity_mappings/{god} overlays code personas PER FIELD
     (see deity_profile_service). A field edited in the panel (personality,
     examples, practice_source, identity, format_example, behavior_overrides)
     permanently shadows prompt_deities.py for that deity. Editing the code
     field changes nothing for that god, with no error and no warning — the
     deity just keeps its old behaviour while every other deity changes.

Run this BEFORE editing, so you know which surface to edit, and AFTER seeding,
to confirm the change actually landed.

Usage:
    python scripts/check_prompt_overrides.py --project YOUR_PROJECT
    python scripts/check_prompt_overrides.py --project YOUR_PROJECT --verbose

Exit code 1 if any drift/override is found (0 = code is the whole truth).
"""
import argparse
import asyncio
import os
import sys
from pathlib import Path


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        project_root = Path(__file__).resolve().parents[1]
        load_dotenv(project_root / ".env", override=False)
    except Exception:
        return


def _fingerprint(text: str) -> str:
    import hashlib
    return hashlib.sha256((text or "").encode("utf-8")).hexdigest()[:12]


async def _run(project: str, database: str, verbose: bool) -> int:
    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    from app.services import deity_profile_service  # noqa: PLC0415
    from app.services import prompt_snapshot  # noqa: PLC0415
    from app.services.prompt_deities import DEITY_PERSONAS  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)
    drift = False

    # ── 1. Universal prompt: live Firestore text vs the code seed ────────────
    ptr = await db.collection("runtime_config").document("active_profile").get()
    profile_id = (ptr.to_dict() or {}).get("profile_id") if ptr.exists else None
    print("UNIVERSAL PROMPT")
    if not profile_id:
        print("  ! no runtime_config/active_profile pointer — cannot tell what is live")
        drift = True
    else:
        doc = await db.collection("config_profiles").document(profile_id).get()
        if not doc.exists:
            print(f"  ! active pointer -> {profile_id}, but config_profiles/{profile_id} does NOT exist")
            drift = True
        else:
            rec = doc.to_dict() or {}
            # [R-H43] Compare with the code snapshot of the live profile
            # (app/services/prompt_snapshot), not with V13 as before.
            snap = prompt_snapshot.load_profile()
            drifted = prompt_snapshot.profile_drift(profile_id, rec, snap)
            print(f"  active profile: {profile_id}")
            if drifted is None:
                drift = True
                print(f"    no code snapshot of {profile_id} "
                      f"(snapshot is of {snap.get('id') if snap else 'nothing'}) -> run scripts/snapshot_prompts.py")
            for field in prompt_snapshot.PROFILE_FIELDS:
                if drifted is None:
                    break
                live_text, code_text = rec.get(field) or "", snap.get(field) or ""
                if field not in drifted:
                    print(f"    {field:26s} in sync with the code snapshot")
                else:
                    drift = True
                    print(f"    {field:26s} DRIFTED  live={_fingerprint(live_text)} "
                          f"snapshot={_fingerprint(code_text)} "
                          f"({len(live_text)} vs {len(code_text)} chars)")
                    print("        -> panel edits since the last snapshot: run scripts/snapshot_prompts.py")

    # ── 2. Deity personas: Firestore is their one home ([R-H43]) ─────────────
    print("\nDEITY PERSONAS (Firestore deity_mappings is the one home; code copy in prompt_snapshot)")
    docs = {d.id: d.to_dict() or {} for d in await db.collection(deity_profile_service.COLLECTION).get()}
    live = {god: deity_profile_service.extract_overrides(rec) for god, rec in docs.items()}
    live = {god: fields for god, fields in live.items() if fields}
    for god in sorted(set(DEITY_PERSONAS) & set(docs)):   # drafts with no record (Lakshmi, ...) skipped
        code = DEITY_PERSONAS[god]
        from_code = [f for f in deity_profile_service._STR_FIELDS
                     if isinstance(getattr(code, f, None), str) and getattr(code, f).strip()
                     and f not in live.get(god, {})]
        if from_code:
            drift = True
            print(f"  {god}: still read from code: {', '.join(from_code)} -> scripts/personas_to_firestore.py")
    behind = prompt_snapshot.persona_drift(live, prompt_snapshot.load_personas())
    for god, fields in behind.items():
        drift = True
        print(f"  {god}: code copy differs from live in {', '.join(fields)} -> run scripts/snapshot_prompts.py")
    if not behind:
        print(f"  {len(live)} gods: code copy in sync with live")
    if verbose:
        for god, fields in sorted(live.items()):
            print(f"  {god}: " + ", ".join(f"{f} ({len(v)})" for f, v in fields.items()))

    print()
    if drift:
        print("RESULT: drift found. Code is NOT the whole truth — read the notes above")
        print("        before editing prompts or seeding.")
    else:
        print("RESULT: clean. Firestore (the live home) and the code copy agree; edit prompts in the panel.")
    return 1 if drift else 0


def main() -> None:
    _load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    parser.add_argument("--verbose", action="store_true",
                        help="Show a preview of each overridden field's live text")
    args = parser.parse_args()

    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)
    sys.exit(asyncio.run(_run(args.project, args.database, args.verbose)))


if __name__ == "__main__":
    main()
