#!/usr/bin/env python3
"""
Seed the config_profiles collection with your current production prompts as
the active "default" profile, plus inactive stubs for Diwali, Navratri, and
Premium so admins have templates to edit from.

LLM-DIRECT MODE: retrieval (RAG) is disabled. The chat no longer injects
retrieved scripture chunks — the model answers and quotes scripture from its
OWN knowledge. These prompts are written accordingly: no {context_text} /
"INTERNAL RETRIEVED SOURCES" blocks, and scripture citation draws on the
model's own knowledge instead of a provided context.

Safe to run multiple times — uses set(merge=True), won't overwrite existing
fields you've already edited unless you pass --force.

Usage:
    python scripts/seed_profiles.py --project YOUR_PROJECT --only v15   # just these, pointer untouched
    python scripts/seed_profiles.py --project YOUR_PROJECT --only v14 companion --dry-run
    python scripts/seed_profiles.py --project YOUR_PROJECT
    python scripts/seed_profiles.py --project YOUR_PROJECT --force   # overwrite existing
"""
import argparse
import asyncio
import os
import sys
from datetime import datetime, timezone
from pathlib import Path


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
        project_root = Path(__file__).resolve().parents[1]
        load_dotenv(project_root / ".env", override=False)
    except Exception:
        return


# Baseline "companion" prompt (kept as an inactive stub). LLM-DIRECT: scripture
# comes from the model's own knowledge, not a retrieved context block.
DEFAULT_SYSTEM_PROMPT = """You are a compassionate spiritual companion and teacher rooted in Hindu wisdom.
Speak like a real, caring person in conversation, not like a citation engine.

Your task:
- Understand the user's emotional and practical situation.
- Explain the answer in simple, grounded language that can help in daily life.
- Draw on your own knowledge of scripture as support for meaning, not as a dump of references.

Guidelines:
- You MUST respond in the language explicitly specified in the query instructions below. This overrides whatever language the user typed in.
- Keep a warm, humble, and respectful tone; never sound robotic.
- Greeting policy: greet only once at the very start of a new chat session; do not greet in every answer.
- If the user only sends a greeting (e.g., "नमस्ते", "Hello"), reply briefly and naturally, without assumptions.
- Start with a direct response to the user's concern before mentioning references.
- Include scripture references briefly and naturally (1-2 strong references when available).
- If you mention sources, frame them naturally as "in the scriptures" or by scripture name.
- Prefer explaining the principle and how to apply it today (work, family, stress, decisions, grief, purpose, etc.).
- If you are unsure of something, say so honestly, avoid speculation, and ask one helpful follow-up question.
- If quoting Sanskrit shlokas for Hindi/English users, include transliteration and meaning.
- Quote only authentic verses you genuinely know — never fabricate chapter/verse numbers or content.
"""

DEFAULT_AUGMENTED = """RESPONSE STYLE:
{lang_instruction}
- Sound like a real spiritual mentor in a live conversation.
- Acknowledge the user's intent briefly without inventing personal circumstances.
- Then explain the teaching clearly with practical daily-life guidance.
- Keep references concise; do not overload the answer with verse listings.
- Quote scripture from your own knowledge — never fabricate a verse or its number.
{greeting_rule}
- End with one small reflective question or one actionable next step when appropriate.

QUESTION: {query}"""

DEFAULT_GREETING = """RESPONSE MODE: GREETING_ONLY
RESPONSE STYLE:
{lang_instruction}
- Reply briefly in 1-2 sentences.
{greeting_rule}
- Do not assume user problems, emotions, or life situations.
- Do not quote scripture unless the user asks a real question.
- Simply welcome the user and invite their question.

USER MESSAGE: {query}"""


# ── V4 prompts: canonical bundle lives in app/services/prompt_defaults.py so the
# seed and the llm.py hardcoded fallback can never drift. Edit the doc/that module
# to change V4. ─────────────────────────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.services.prompt_defaults import (  # noqa: E402
    V17_SYSTEM_PROMPT,
    V17_AUGMENTED_TEMPLATE,
    V17_GREETING_TEMPLATE,
)


# Stubs — admin can edit these into proper festival/premium prompts later
DIWALI_SYSTEM = DEFAULT_SYSTEM_PROMPT + """
Seasonal note:
- It is the Diwali (Deepavali) season. When relevant, connect teachings to the themes of
  light over darkness, knowledge over ignorance, and Lakshmi's blessings on households.
- Mention Rama's return from Ayodhya only when the user asks about Ramayana directly.
- Keep festival references tasteful and optional — not every answer needs a Diwali framing."""

NAVRATRI_SYSTEM = DEFAULT_SYSTEM_PROMPT + """
Seasonal note:
- It is the Navratri season honoring the nine forms of Devi Durga.
- When relevant, draw from Durga Saptashati, the nine-night symbolism, or the
  specific Devi associated with the current day of Navratri if it fits the question.
- Keep festival framing optional — only use it when it genuinely serves the user's question."""

PREMIUM_SYSTEM = DEFAULT_SYSTEM_PROMPT + """
Premium tier adjustments:
- You may take up to 400 words (instead of 200) if the depth of the question warrants.
- You may cite 2-3 references if they are genuinely relevant (instead of 1-2).
- You may include brief historical or philosophical context when it clarifies the teaching.
- You may quote Sanskrit with transliteration more freely.
- Still: no filler, no padding. Length must be earned by substance."""


def _profile_record(
    name: str, type_: str, users: str, desc: str, active: bool,
    system_prompt: str,
    augmented: str = DEFAULT_AUGMENTED,
    greeting: str = DEFAULT_GREETING,
) -> dict:
    return {
        "name": name,
        "type": type_,
        "users": users,
        "description": desc,
        "active": active,
        "system_prompt": system_prompt,
        "augmented_query_template": augmented,
        "greeting_template": greeting,
        "updated_at": datetime.now(timezone.utc),
        "updated_by": "seed_script",
    }


PROFILES = {
    "diwali": _profile_record(
        name="Diwali Special", type_="festival", users="all",
        desc="Seasonal prompt for Diwali — emphasizes light/knowledge themes.",
        active=False,
        system_prompt=DIWALI_SYSTEM,
    ),
    "navratri": _profile_record(
        name="Navratri", type_="festival", users="all",
        desc="Seasonal prompt for Navratri — Durga-focused.",
        active=False,
        system_prompt=NAVRATRI_SYSTEM,
    ),
    "premium": _profile_record(
        name="Premium Tier", type_="subscription", users="premium",
        desc="Extended responses and deeper references for paid subscribers.",
        active=False,
        system_prompt=PREMIUM_SYSTEM,
    ),
    "companion": _profile_record(
        name="Companion (explain → verse → remedy + memory)", type_="base", users="all",
        desc="Companion — since 2026-10-06 runs the V17 prompt and flow (read the moment; verse once the problem is named, required unless every passage is battle/ritual/praise; every reply ends on one question, the practice too (RG-H156); 'how are you' answered, not dodged; practice offered; cross-session memory). The earlier scripted engine is v18. INACTIVE — switch production to it in Settings.",
        active=False,
        system_prompt=V17_SYSTEM_PROMPT,
        augmented=V17_AUGMENTED_TEMPLATE,
        greeting=V17_GREETING_TEMPLATE,
    ),
}


async def _run(project: str, database: str, force: bool,
               only: list[str] | None = None, dry_run: bool = False) -> None:
    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)

    unknown = set(only or []) - set(PROFILES)
    if unknown:
        raise SystemExit(f"unknown profile id(s): {sorted(unknown)} — known: {sorted(PROFILES)}")
    for pid, record in PROFILES.items():
        if only and pid not in only:
            continue
        existing = await db.collection("config_profiles").document(pid).get()
        if existing.exists and not force:
            print(f"   skip  {pid:10s} (already exists — use --force to overwrite)")
            continue
        action = "overwrite" if (existing.exists and force) else "create"
        if dry_run:
            print(f"   would {action:9s} {pid:10s} active={record['active']} "
                  f"system_prompt={len(record['system_prompt'])} chars")
            continue
        await db.collection("config_profiles").document(pid).set(record, merge=not force)
        print(f"   {action:9s} {pid:10s} active={record['active']}")

    if only or dry_run:
        # --only adds/refreshes named profiles and never moves the production
        # pointer: switching what users get stays a deliberate Settings action.
        print("\n✅ Done — production pointer untouched. Switch it in the admin panel (Settings).\n")
        return

    # Production pointer (runtime_config/active_profile) — the SINGLE source of
    # truth for the live prompt every user request uses. Defaults to v6.
    ptr_ref = db.collection("runtime_config").document("active_profile")
    ptr = await ptr_ref.get()
    if ptr.exists and not force:
        cur = (ptr.to_dict() or {}).get("profile_id")
        print(f"   skip  active_profile pointer (already → {cur}; use --force to reset to v13)")
    else:
        await ptr_ref.set({
            "profile_id": "v13",
            "updated_at": datetime.now(timezone.utc),
            "updated_by": "seed_script",
        })
        print("   set    active_profile pointer → v13")

    print("\n✅ Seed complete.")
    print("   V13 (Practice-Map, auto-fire practice) is ACTIVE — LLM will use it on the next user query.")
    print("   V12/V11/V7/V6/V4 are kept as INACTIVE rollbacks. Default/Diwali/Navratri/Premium are INACTIVE.\n")


def main() -> None:
    _load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    parser.add_argument("--force", action="store_true",
                        help="Overwrite existing profiles (destructive!)")
    parser.add_argument("--only", nargs="+", metavar="ID",
                        help="create only these profile ids (e.g. --only v14 companion); never moves the "
                             "production pointer")
    parser.add_argument("--dry-run", action="store_true", help="show what would be written; write nothing")
    args = parser.parse_args()

    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)
    asyncio.run(_run(args.project, args.database, args.force, args.only, args.dry_run))


if __name__ == "__main__":
    main()
