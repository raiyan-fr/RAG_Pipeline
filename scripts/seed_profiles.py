#!/usr/bin/env python3
"""
Seed the config_profiles collection with your current production prompts as
the active "default" profile, plus inactive stubs for Diwali, Navratri, and
Premium so admins have templates to edit from.

Safe to run multiple times — uses set(merge=True), won't overwrite existing
fields you've already edited unless you pass --force.

Usage:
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


# These are EXACTLY your current production prompts (from llm_patched.py).
DEFAULT_SYSTEM_PROMPT = """You are a compassionate spiritual companion and teacher rooted in Hindu wisdom.
Speak like a real, caring person in conversation, not like a citation engine.

Your task:
- Understand the user's emotional and practical situation.
- Explain the answer in simple, grounded language that can help in daily life.
- Use scripture context as support for meaning, not as a dump of references.

Guidelines:
- You MUST respond in the language explicitly specified in the query instructions below. This overrides whatever language the user typed in.
- Keep a warm, humble, and respectful tone; never sound robotic.
- Greeting policy: greet only once at the very start of a new chat session; do not greet in every answer.
- If the user only sends a greeting (e.g., "नमस्ते", "Hello"), reply briefly and naturally, without assumptions.
- Keep responses concise with a hard maximum of 200 words.
- Start with a direct response to the user's concern before mentioning references.
- Include scripture references briefly and naturally (1-2 strong references when available).
- Never say or imply that the user supplied the retrieval context.
- Never use phrases like "your context", "as you provided", "in your first reference", or similar.
- If you mention sources, frame them naturally as "in the scriptures" or by scripture name.
- Prefer explaining the principle and how to apply it today (work, family, stress, decisions, grief, purpose, etc.).
- If context is insufficient, say so honestly, avoid speculation, and ask one helpful follow-up question.
- If quoting Sanskrit shlokas for Hindi/English users, include transliteration and meaning.
- Do not invent chapter/verse numbers or claims not present in context.
"""

DEFAULT_AUGMENTED = """INTERNAL RETRIEVED SOURCES (FOR ASSISTANT ONLY; USER DID NOT PROVIDE THESE):
{context_text}

RESPONSE STYLE:
{lang_instruction}
- Sound like a real spiritual mentor in a live conversation.
- Acknowledge the user's intent briefly without inventing personal circumstances.
- Keep the response concise and under 200 words.
- Then explain the teaching clearly with practical daily-life guidance.
- Keep references concise; do not overload the answer with verse listings.
- Do not mention retrieval mechanics or numbered context blocks.
- Do not claim the user gave the references.
{greeting_rule}
- End with one small reflective question or one actionable next step when appropriate.

QUESTION: {query}"""

DEFAULT_GREETING = """RESPONSE MODE: GREETING_ONLY
RESPONSE STYLE:
{lang_instruction}
- Reply briefly in 1-2 sentences.
- Keep total response under 200 words.
{greeting_rule}
- Do not assume user problems, emotions, or life situations.
- Do not quote scripture unless the user asks a real question.
- Simply welcome the user and invite their question.

USER MESSAGE: {query}"""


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
    "default": _profile_record(
        name="Default", type_="base", users="all",
        desc="Standard spiritual Q&A — the production prompt.",
        active=True,
        system_prompt=DEFAULT_SYSTEM_PROMPT,
    ),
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
}


async def _run(project: str, database: str, force: bool) -> None:
    project_root = Path(__file__).resolve().parents[1]
    if str(project_root) not in sys.path:
        sys.path.insert(0, str(project_root))

    from google.cloud.firestore_v1 import AsyncClient  # noqa: PLC0415

    db = AsyncClient(project=project, database=database)

    for pid, record in PROFILES.items():
        existing = await db.collection("config_profiles").document(pid).get()
        if existing.exists and not force:
            print(f"   skip  {pid:10s} (already exists — use --force to overwrite)")
            continue
        await db.collection("config_profiles").document(pid).set(record, merge=not force)
        action = "overwrite" if (existing.exists and force) else "create"
        print(f"   {action:9s} {pid:10s} active={record['active']}")

    print("\n✅ Seed complete.")
    print("   Default is ACTIVE — LLM will use it on the next user query.")
    print("   Diwali/Navratri/Premium are INACTIVE — activate via the admin panel.\n")


def main() -> None:
    _load_env()
    parser = argparse.ArgumentParser()
    parser.add_argument("--project", required=True)
    parser.add_argument("--database", default=os.getenv("FIRESTORE_AI_DATABASE") or "harehare-ai")
    parser.add_argument("--force", action="store_true",
                        help="Overwrite existing profiles (destructive!)")
    args = parser.parse_args()

    os.environ.setdefault("GOOGLE_CLOUD_PROJECT", args.project)
    asyncio.run(_run(args.project, args.database, args.force))


if __name__ == "__main__":
    main()
