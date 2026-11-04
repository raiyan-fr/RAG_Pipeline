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
    V4_SYSTEM_PROMPT,
    V4_AUGMENTED_TEMPLATE,
    V4_GREETING_TEMPLATE,
    V6_SYSTEM_PROMPT,
    V6_AUGMENTED_TEMPLATE,
    V6_GREETING_TEMPLATE,
    V7_SYSTEM_PROMPT,
    V7_AUGMENTED_TEMPLATE,
    V7_GREETING_TEMPLATE,
    V11_SYSTEM_PROMPT,
    V11_AUGMENTED_TEMPLATE,
    V11_GREETING_TEMPLATE,
    V12_SYSTEM_PROMPT,
    V12_AUGMENTED_TEMPLATE,
    V12_GREETING_TEMPLATE,
    V13_SYSTEM_PROMPT,
    V13_AUGMENTED_TEMPLATE,
    V13_GREETING_TEMPLATE,
    V14_SYSTEM_PROMPT,
    V14_AUGMENTED_TEMPLATE,
    V14_GREETING_TEMPLATE,
    V15_SYSTEM_PROMPT,
    V15_AUGMENTED_TEMPLATE,
    V15_GREETING_TEMPLATE,
    V16_SYSTEM_PROMPT,
    V16_AUGMENTED_TEMPLATE,
    V16_GREETING_TEMPLATE,
    V17_SYSTEM_PROMPT,
    V17_AUGMENTED_TEMPLATE,
    V17_GREETING_TEMPLATE,
    V18_SYSTEM_PROMPT,
    V18_AUGMENTED_TEMPLATE,
    V18_GREETING_TEMPLATE,
    V20_SYSTEM_PROMPT,
    V20_AUGMENTED_TEMPLATE,
    V20_GREETING_TEMPLATE,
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
    "default": _profile_record(
        name="Default", type_="base", users="all",
        desc="Standard spiritual Q&A — the production prompt.",
        active=False,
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
    "v4": _profile_record(
        name="V4 (Divine Presence)", type_="base", users="all",
        desc="V4 — LLM-direct (no RAG), three-turn structure, crisis protocol, word limits 100/130/150, deity-first persona. Superseded by v6 (kept as rollback).",
        active=False,
        system_prompt=V4_SYSTEM_PROMPT,
        augmented=V4_AUGMENTED_TEMPLATE,
        greeting=V4_GREETING_TEMPLATE,
    ),
    "v6": _profile_record(
        name="V6 (Divine Presence v6)", type_="base", users="all",
        desc="V6 — refined identity/tone/language-detection examples, full-picture exception in the three-turn structure, consolidated Turn 3 triggers. Superseded by v7 (kept as rollback).",
        active=False,
        system_prompt=V6_SYSTEM_PROMPT,
        augmented=V6_AUGMENTED_TEMPLATE,
        greeting=V6_GREETING_TEMPLATE,
    ),
    "v7": _profile_record(
        name="V7 (Deity-neutral base v7)", type_="base", users="all",
        desc="V7 — V6 with all Krishna-specific examples stripped so the base is deity-neutral (three-turn structure). Superseded by v11 (kept as rollback).",
        active=False,
        system_prompt=V7_SYSTEM_PROMPT,
        augmented=V7_AUGMENTED_TEMPLATE,
        greeting=V7_GREETING_TEMPLATE,
    ),
    "v11": _profile_record(
        name="V11 (Stage-machine, deity-neutral)", type_="base", users="all",
        desc="V11 — deity-neutral 5-stage state machine (UNDERSTAND/WISDOM/PRACTICE/LISTEN/ANSWER) genericized from the Krishna V11 / Shiva V2 engine. Identity, canon, verse example, worked examples + practice preference come from the per-deity layer (prompt_deities.py). Superseded by v12 (kept as rollback).",
        active=False,
        system_prompt=V11_SYSTEM_PROMPT,
        augmented=V11_AUGMENTED_TEMPLATE,
        greeting=V11_GREETING_TEMPLATE,
    ),
    "v12": _profile_record(
        name="V12 (Two-check gate, deity-neutral)", type_="base", users="all",
        desc="V12 — deity-neutral engine genericized from Universal Deity Prompt V2-cap3 (inline Krishna/Shiva sample profiles stripped). Two-check understanding gate (EVENT + WEIGHT) replacing v11's four checks; wisdom allowed on the first reply for a true outpouring; UNDERSTAND capped at 3 replies; invitation-style questions; UNDERSTAND 35 / PRACTICE 60 word caps. Identity, canon, verse example, worked examples + practice/puja source come from the per-deity layer (prompt_deities.py). Superseded by v13 (kept as rollback).",
        active=False,
        system_prompt=V12_SYSTEM_PROMPT,
        augmented=V12_AUGMENTED_TEMPLATE,
        greeting=V12_GREETING_TEMPLATE,
    ),
    "v13": _profile_record(
        name="V13 (Practice-Map, auto-fire practice)", type_="base", users="all",
        desc="V13 — deity-neutral engine genericized from Universal Deity Prompt V2-cap4. Derived from v12; understanding gate unchanged. THE SEED removed — after wisdom the practice AUTO-FIRES (wisdom → follow-up 1 → follow-up 2 → practice). PRACTICE is sourced from the deity's embedded PRACTICE MAP (per-deity layer), not a generic instruction. Two puja guardrails: ACCESSIBILITY (lead with the accessible form, no priest/setup) + THE DEVOTEE WHO WANTS MORE (repeated asking → give the high-effort puja/vrat). Whole session treated as one problem (new-problem detector not built). TUNING 2026-07-16: UNDERSTAND questions are MACRO (outward at the situation / forward to a way through), never micro (dissecting the feeling); UNDERSTAND cap 3 → 2 so the verse lands by the 3rd reply (enforced by chat_flow.UNDERSTAND_TURNS); the WISDOM promise is commanding/declarative with explicit assurance, scoped to the person and the deity's presence and never to an external or dated outcome; a PRACTICE reply ends on a statement of presence, never a return invitation. V3.1 2026-07-20: THE ARC NO LONGER REPEATS — after the one practice it ends in OPEN CONVERSATION for the rest of the session (flow step 5 + STAGE: OPEN CONVERSATION), fixing the post-puja restart loop where the cycle reset to UNDERSTAND and a second puja got prescribed. In the open phase: no new UNDERSTAND invitation, no self-initiated second practice, LISTEN uncapped, ANSWER as normal, and a FRESH verse may return sparingly; if the user ASKS for another puja it is warmly affirmed rather than deflected. Enforced code-side by chat_flow.OPEN. Active production prompt.",
        active=True,
        system_prompt=V13_SYSTEM_PROMPT,
        augmented=V13_AUGMENTED_TEMPLATE,
        greeting=V13_GREETING_TEMPLATE,
    ),
    "v14": _profile_record(
        name="V14 (Read the moment)", type_="base", users="all",
        desc="V14 — replaces v13's fixed turn-count arc with READ THE MOMENT: each reply meets what the devotee needs now (a way forward, to be heard, or the deity's word). Closing questions optional (max one, never two in a row — code-enforced); counsellor template questions removed; shorter length ceilings. Kept from live v13: identity, language, verse format, safety, the PRACTICE block and one practice per problem. Code runs the mood flow for this profile id (llm._MOOD_FLOW_PROFILES): practice on request or at the arc's usual point, ACK, crisis. INACTIVE until approved — activate by pointing production at v14; roll back by pointing at v13.",
        active=False,
        system_prompt=V14_SYSTEM_PROMPT,
        augmented=V14_AUGMENTED_TEMPLATE,
        greeting=V14_GREETING_TEMPLATE,
    ),
    "v15": _profile_record(
        name="V15 (Read the moment + always ask)", type_="base", users="all",
        desc="V15 — v14 verbatim (READ THE MOMENT mood flow, memory, practice point, ACK, crisis) plus one change from the CEO (2026-10-02): EVERY reply ends with exactly ONE short, easy question about their situation, so the devotee always has something to answer and the chat keeps going — the practice reply too. Code (llm._ASK_FLOW_PROFILES) drops v14's 'never two questions in a row' note, tells each turn to end on a question, and appends a fallback question if the model forgets (log v15_question_appended). Greeting and crisis turns are left alone. INACTIVE — switch production to it in Settings; back to v13/v14 anytime.",
        active=False,
        system_prompt=V15_SYSTEM_PROMPT,
        augmented=V15_AUGMENTED_TEMPLATE,
        greeting=V15_GREETING_TEMPLATE,
    ),
    "v16": _profile_record(
        name="V16 (Read the moment, light replies)", type_="base", users="all",
        desc="V16 — v15 made light to read (2026-10-05, RG-H130). Lengths: most replies 20–45 words, verse 60, practice 40, greeting one line ≤12 words; code restates the ceiling at the end of every turn. Plain words — no metaphors or poetic lines. No 'verse by the third message' push — a verse only when it fits. Every reply still ends on one short question, as in v15 (llm._ASK_FLOW_PROFILES); length note via llm._LIGHT_FLOW_PROFILES. Practice: one short plain opener, no extra consoling line. INACTIVE — switch production to it in Settings; back to v13/v15 anytime.",
        active=False,
        system_prompt=V16_SYSTEM_PROMPT,
        augmented=V16_AUGMENTED_TEMPLATE,
        greeting=V16_GREETING_TEMPLATE,
    ),
    "v17": _profile_record(
        name="V17 (Best of v15/v16/companion)", type_="base", users="all",
        desc="V17 — v16 plus the whole-conversation eval fixes (2026-10-05, RG-H139): the verse comes once the devotee has said what is wrong (companion's timing, code-marked); every reply ends on one question, the practice too (RG-H156); 'how are you' answered, not dodged; speak as God, not a helper; one concrete real-world step once the problem is known; presence-line and repeated-question guards; practice offered, not forced; reply language locked. INACTIVE — switch production to it in Settings.",
        active=False,
        system_prompt=V17_SYSTEM_PROMPT,
        augmented=V17_AUGMENTED_TEMPLATE,
        greeting=V17_GREETING_TEMPLATE,
    ),
    "companion": _profile_record(
        name="Companion (explain → verse → remedy + memory)", type_="base", users="all",
        desc="Companion — since 2026-10-06 runs the V17 prompt and flow (read the moment; verse once the problem is named, required unless every passage is battle/ritual/praise; every reply ends on one question, the practice too (RG-H156); 'how are you' answered, not dodged; practice offered; cross-session memory). The earlier scripted engine is v18. INACTIVE — switch production to it in Settings.",
        active=False,
        system_prompt=V17_SYSTEM_PROMPT,
        augmented=V17_AUGMENTED_TEMPLATE,
        greeting=V17_GREETING_TEMPLATE,
    ),
    "v18": _profile_record(
        name="V18 (Scripted companion: find → confirm → verse → practice)", type_="base", users="all",
        desc="V18 — the scripted companion engine (PR #55, ran as 'companion' until 2026-10-06): code picks one move per reply (find the problem → 'So…' check → verse → talk + offer → practice → stay), the model writes only that move; fixed lines and chips from code; cross-session memory. INACTIVE — switch production to it in Settings.",
        active=False,
        system_prompt=V18_SYSTEM_PROMPT,
        augmented=V18_AUGMENTED_TEMPLATE,
        greeting=V18_GREETING_TEMPLATE,
    ),
    "v20": _profile_record(
        name="V20 (Companion + drawn flow)", type_="base", users="all",
        desc="V20 — Companion (V17) exactly: same prompt, voice, greeting, personas, memory and verse search. Only the chat flow changes, to Aryaman's drawing (2026-10-08): understand the problem (what happened / who / what they want) → 'So …' + 'Is that right?' → verse → two 'make it theirs' replies → practice offered (3 wordings, one re-offer) → practice → plan → keep talking; or keep talking on a no. INACTIVE — switch production to it in Settings.",
        active=False,
        system_prompt=V20_SYSTEM_PROMPT,
        augmented=V20_AUGMENTED_TEMPLATE,
        greeting=V20_GREETING_TEMPLATE,
    ),
    # v21 to v24 are not defined in this file: they are copies made in the admin panel. v25 is the same, so
    # this entry is only a placeholder that holds the id and the description. Do not run it for real: copy v23
    # in the panel to make the v25 prompt text, then keep this description.
    "v25": _profile_record(
        name="V25 (V23 + return chat)", type_="base", users="all",
        desc="V25 (Aryaman 2026-11-04) = V23 exactly for a first chat. When the person comes back to a problem the god already knows (records in devotee_issues, Phase A), a small reader runs BEFORE the reply and code picks the step: ask how things are, a new verse each visit, ask how their practice is going, invite them back, then keep helping. A new problem goes back to the first-chat flow. Code: llm._V25_PROFILES, return_flow.py, chat_flow.decide_return_stage. INACTIVE; the prompt text is a placeholder, copy v23 in the panel.",
        active=False,
        system_prompt=V20_SYSTEM_PROMPT,
        augmented=V20_AUGMENTED_TEMPLATE,
        greeting=V20_GREETING_TEMPLATE,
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
