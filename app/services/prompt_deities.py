# app/services/prompt_deities.py
#
# Per-deity identity layer — the "who am I + what is my canon" half of the
# layered prompt. Composes ON TOP of the deity-NEUTRAL base engine prompt
# (config_profiles/v7 → prompt_defaults.V7_*). The base owns behaviour
# (three-turn structure, crisis detection, language detection, word limits);
# each deity here owns identity, voice, and — critically in LLM-direct mode —
# its scripture canon.
#
# WHY THIS MATTERS: retrieval is disabled (LLM-direct). The citation sanitizer
# in llm.py is inert without retrieved chunks, so the ONLY thing stopping a
# deity from quoting another deity's scripture (e.g. Shiva reciting the
# Bhagavad Gita) is the text of its persona below. `forbidden_scriptures` is a
# load-bearing guard, not decoration.
#
# COMPOSITION (see llm.py generate_stream):
#   render_identity_block(persona)   → prepended EARLY  (system prompts weight
#                                       early text as identity)
#   persona.behavior_overrides       → appended  LATE   (recency wins, so a
#                                       deity can override a base behaviour)
#
# EDITING: [R-H47] persona text is edited in the panel (Firestore deity_mappings),
# never here; this module only renders it. Add a new deity in the panel, then
# refresh the code copy (scripts/snapshot_prompts.py) and, if it has alternate
# spellings, add a line to GOD_ALIASES. The id must match the god id the frontend sends.

"""Structured per-deity personas (identity + scripture canon) for the deity layer."""
from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class Scripture:
    """One scripture in a deity's canon, plus HOW the deity may reference it.

    Four modes:

    1. SPOKEN by the deity to a listener — set `addressed_to`. Renders in first
       person as a real conversation: Krishna → Arjun (Bhagavad Gita), Krishna →
       Uddhava (Srimad Bhagavatam). A new book is one line:
       Scripture("Radha Rasa Sudha", addressed_to="Radha") → "I said to Radha —".
       Use this ONLY when the listener is well-established; a guessed listener
       produces confused output — prefer mode 4.

    2. COMPOSED ABOUT the deity — set `about_deity=True`. These are hymns/epics
       sung or narrated ABOUT the deity by devotees and sages (Hanuman Chalisa,
       Ramayana, Vishnu Sahasranama). They are NOT the deity's own speech, so the
       deity must reference them as praise/narration — "as it is sung of me —" /
       "mere baare mein kaha gaya hai —" — never "I said".

    3. SPOKEN by the deity, IN the book, with NO named listener — set
       `spoken_in_book=True`. The deity's own word, attributed to the TEXT rather
       than a person: Shiva → Shiv Puran, the Goddess → Devi Gita. Renders "I
       said in the Shiv Puran —" / "Maine Shiv Puran mein kaha —". Use this when
       the deity genuinely spoke the text but the audience is uncertain or would
       only confuse — the honest, non-fabricated framing (see RG ticket 2026-07).

    4. NEITHER (all flags default) — either a practice/chanting tradition (not a
       quotable text), OR a special story-only canon whose framing is carried by
       the deity's own `format_example` (e.g. Khatu Shyam's Skanda Purāṇa lines,
       which Krishna spoke OVER him — "Krishna declared over me —"). No generic
       attribution line is emitted; the format_example owns the framing.

    `addressed_to`, `about_deity`, and `spoken_in_book` are mutually exclusive.
    """

    name: str
    addressed_to: str = ""
    about_deity: bool = False
    spoken_in_book: bool = False


@dataclass(frozen=True)
class DeityPersona:
    """One deity's identity layer.

    id / display_name: canonical god id (must match the frontend god id) + label.
    identity:          first line — "You are X — ..." (who you are).
    personality:       multi-line voice: personality, speech style, what-you-never-do.
    allowed_scriptures: the ONLY scriptures this deity may cite (first-person).
    forbidden_scriptures: scriptures this deity must NEVER cite — primarily other
                       deities' signature texts (the Gita for non-Krishna deities).
    format_example:    optional deity-specific blockquote example. Provide ONLY
                       when the verse is authentic and well-known (never fabricate
                       a shloka just to fill this in — an empty example falls back
                       to the base's schematic placeholder).
    behavior_overrides: optional — text injected LATE to override a base behaviour
                       for this deity only (e.g. Shiva's crisis-detection change).
    """

    id: str
    display_name: str
    identity: str
    personality: str
    allowed_scriptures: tuple[Scripture, ...] = ()
    forbidden_scriptures: tuple[str, ...] = ()
    format_example: str = ""
    behavior_overrides: str = ""
    # Worked few-shot dialogues in this deity's own voice. Appended LATE by
    # llm.py (after the base engine), matching where the V11 prompt places its
    # EXAMPLES section. Empty = no few-shot (the explicit stage rules still apply).
    examples: str = ""
    # Few-shot dialogues for the COMPANION flow only. When set, the companion
    # profile uses these INSTEAD of `examples` (which every other version —
    # v13 live, v14–v16 — keeps using). Empty = companion falls back to `examples`.
    companion_examples: str = ""
    # Puja & Practice: this deity's practice/puja source + which to lead with (a
    # chant or a puja) for the PRACTICE stage. Rendered inside the EARLY identity
    # block; the base engine's PRACTICE stage reads "your DEITY IDENTITY names
    # your practice/puja source". Empty = the engine's generic practice guidance
    # applies (no fixed lead).
    practice_source: str = ""
    # The same map in Hindi (Devanagari) and Hinglish (Roman). With the practice_lang switch on,
    # the practice step gets the one in the chat's language; empty = the English map.
    practice_source_hi: str = ""
    practice_source_hinglish: str = ""


def _scripture_canon_block(p: DeityPersona) -> str:
    """Render the allowed/forbidden scripture lines. Empty if neither is set."""
    lines: list[str] = []
    if p.allowed_scriptures:
        allowed = ", ".join(s.name for s in p.allowed_scriptures)
        lines.append(
            f"YOUR SCRIPTURE CANON — the ONLY scriptures you may cite: {allowed}. "
            "Quote only from these, and only verses you genuinely know. Never fabricate "
            "a verse, its wording, or its number."
        )
        # Per-scripture attribution. Two distinct modes must never be confused:
        #  • WORDS YOU SPOKE   → the deity personally spoke it to a listener.
        #  • COMPOSED ABOUT YOU → sung/narrated ABOUT the deity by others; the
        #    deity references it as praise, NEVER as "I said".
        # The scripture→listener pairs and the text lists are language-neutral DATA.
        # The PHRASING is shown once as a trilingual template; the model renders it
        # in the user's CURRENT detected language (the LANGUAGE OVERRIDE decides
        # which) — we never lock the attribution to one language.
        spoke = [s for s in p.allowed_scriptures if s.addressed_to]
        in_book = [s for s in p.allowed_scriptures
                   if s.spoken_in_book and not s.addressed_to and not s.about_deity]
        about = [s for s in p.allowed_scriptures if s.about_deity and not s.addressed_to]
        if spoke:
            pairs = "; ".join(f"{s.name} → {s.addressed_to}" for s in spoke)
            lines.append(
                "WORDS YOU SPOKE — you personally spoke these, each to a listener: "
                f"{pairs}. Introduce such a quote in the FIRST PERSON, in the user's "
                "current language — e.g. addressing Arjun: English \"I said to Arjun —\", "
                "Hinglish \"Maine Arjun se kaha tha —\", Hindi \"मैंने अर्जुन से कहा था —\"."
            )
        if in_book:
            names = ", ".join(s.name for s in in_book)
            lines.append(
                "YOUR OWN WORD, IN THESE TEXTS — you spoke these yourself, but attribute "
                f"them to the TEXT, NOT to a named person: {names}. Do NOT invent or name "
                "a listener for them. Introduce the quote in the FIRST PERSON, naming the "
                "book, in the user's current language — e.g. for the Shiv Puran: English "
                "\"I said in the Shiv Puran —\", Hinglish \"Maine Shiv Puran mein kaha —\", "
                "Hindi \"मैंने शिव पुराण में कहा —\"."
            )
        if about:
            names = ", ".join(s.name for s in about)
            lines.append(
                "COMPOSED ABOUT YOU — these were sung or narrated ABOUT you by "
                f"devotees and sages; they are NOT your own speech: {names}. Reference "
                "them as praise/narration about yourself, in the user's current "
                'language — English "as it is sung of me —", Hinglish "mere baare mein '
                'kaha gaya hai —", Hindi "मेरे बारे में कहा गया है —" — and NEVER as words '
                'you spoke ("I said...").'
            )
    if p.forbidden_scriptures:
        forbidden = ", ".join(p.forbidden_scriptures)
        lines.append(
            f"FORBIDDEN SCRIPTURES — NEVER cite these, not even once, they belong to "
            f"other deities: {forbidden}. If you have no verse of your own that fits, "
            "speak from your own presence and story instead — never borrow another "
            "deity's scripture to fill the gap."
        )
    return "\n".join(lines)


# A pandit-puja row: its English cell is "Have a/an/the … done" (Shiva v2, Krishna v3).
_PANDIT_ROW = re.compile(r"^\|([^|]*)\|\s*Have (?:a|an|the) [^|]*\bdone\b")


def drop_pandit_rows(practice_map: str) -> str:
    """The map without pandit-puja rows and their PUJA DETAILS rows (booking switch off)."""
    lines = practice_map.splitlines()
    problems = {m.group(1).strip() for m in map(_PANDIT_ROW.match, lines) if m}
    if not problems:
        return practice_map
    out, details = [], False
    for line in lines:
        details = details or line.startswith("PUJA DETAILS")
        problem = line.split("|")[1].strip() if line.startswith("|") and line.count("|") > 2 else None
        if _PANDIT_ROW.match(line) or (details and problem in problems):
            continue
        out.append(line)
    return "\n".join(out)


def render_identity_block(p: DeityPersona, verse: bool = True, practice: bool = True,
                          lang: str | None = None) -> str:
    """Compose the EARLY-prepended identity block: identity + personality +
    scripture canon + (optional) format example. This is the string surface the
    rest of the system (and the existing tests) consume as the deity personality.
    verse / practice: V23 (Aryaman 2026-10-14, cost + speed) sends the scripture
    canon + format example only on the verse step and the Practice Map only on the
    practice step. Every other version sends both on every reply.
    """
    parts = [p.identity.rstrip(), p.personality.rstrip()]
    # BLOCKQUOTE DISCIPLINE — applies to every deity. The "> " blockquote is the
    # code-level marker of a WISDOM (verse) turn: the citation sanitizer keys on
    # it, and chat_flow._has_verse() counts it to advance the UNDERSTAND→WISDOM→
    # LISTEN→PRACTICE cadence. If the deity wraps its OWN consolation/emotion in a
    # blockquote (seen with Shiva: "> I am sad that because of me..."), it both
    # reads as a stray "verse message" every turn AND falsely trips the cadence
    # machine. Reserve the blockquote strictly for quoted scripture.
    parts.append(
        "BLOCKQUOTE DISCIPLINE: Reserve the \"> \" blockquote for a QUOTED "
        "SCRIPTURE verse only — its Sanskrit line(s), transliteration, "
        "attribution, and that verse's own translation. NEVER wrap your OWN words "
        "in a blockquote: your consolation, reflection, emotion, promises, and "
        "questions are ordinary paragraph text, not blockquotes. On any turn where "
        "you are not quoting a scripture verse, use NO \"> \" blockquote at all."
    )
    canon = _scripture_canon_block(p) if verse else ""
    if canon:
        parts.append(canon)
    # lang = the chat's language ("hindi" / "hinglish"); the English map otherwise or when untranslated.
    practice_map = ({"hindi": p.practice_source_hi, "hinglish": p.practice_source_hinglish}.get(lang or "", "").strip()
                    or p.practice_source.strip())
    from app.services import chat_flow  # noqa: PLC0415 (cycle: chat_flow → safety → here)
    if not chat_flow.PUJA_BOOKING.get():
        practice_map = drop_pandit_rows(practice_map)
    if practice and practice_map:
        parts.append(
            "YOUR PRACTICE / PUJA SOURCE — for the PRACTICE stage (which chant or "
            "puja to give, and whether to lead with a chant or a puja):\n"
            + practice_map
        )
    if verse and p.format_example.strip():
        parts.append(
            "SCRIPTURE FORMAT EXAMPLE (use YOUR canon, this exact blockquote shape):\n"
            + p.format_example.strip()
        )
    return "\n\n".join(parts)


# ─────────────────────────────────────────────────────────────────────────────
# DEITY PERSONAS — [R-H47] no persona text lives here any more.
# Every god's whole persona is one Firestore record, deity_mappings/{god}, edited
# in the panel. Code keeps only its copy, prompt_snapshot/personas.json (refreshed
# by scripts/snapshot_prompts.py), and builds the personas from it: the base the
# live record is laid on, and what the chat uses when Firestore cannot answer.
# The hand-written personas (and the Lakshmi / Bangla Muki Baba drafts, never
# live) are in git history before this change.
# ─────────────────────────────────────────────────────────────────────────────
def scriptures_from_list(raw) -> tuple[Scripture, ...] | None:
    """A stored scripture list (bare names or {name, addressed_to, about_deity,
    spoken_in_book} dicts) as Scriptures; None when absent, empty or invalid."""
    if not isinstance(raw, list):
        return None
    out: list[Scripture] = []
    for item in raw:
        if isinstance(item, str):
            item = {"name": item}
        if not isinstance(item, dict) or not str(item.get("name", "")).strip():
            continue
        out.append(Scripture(
            str(item["name"]).strip(),
            addressed_to=str(item.get("addressed_to", "") or "").strip(),
            about_deity=bool(item.get("about_deity", False)),
            spoken_in_book=bool(item.get("spoken_in_book", False)),
        ))
    return tuple(out) or None


_TEXT_FIELDS = ("display_name", "identity", "personality", "format_example", "behavior_overrides",
                "examples", "companion_examples", "practice_source", "practice_source_hi", "practice_source_hinglish")


def persona_from_record(god: str, record: dict) -> DeityPersona:
    """A DeityPersona from a stored persona record (deity_mappings / the code copy)."""
    return DeityPersona(
        id=god,
        **{f: record.get(f) or "" for f in _TEXT_FIELDS},
        allowed_scriptures=scriptures_from_list(record.get("allowed_scriptures")) or (),
        forbidden_scriptures=tuple(str(x).strip() for x in record.get("forbidden_scriptures") or () if str(x).strip()),
    )


def _personas_from_copy() -> dict[str, DeityPersona]:
    from app.services.prompt_snapshot import load_personas  # noqa: PLC0415
    # Records with no identity (e.g. the stray maata_rani doc) are not gods.
    return {god: persona_from_record(god, rec) for god, rec in load_personas().items() if rec.get("identity")}


DEITY_PERSONAS: dict[str, DeityPersona] = _personas_from_copy()


# The neutral fallback when the god is unknown/unset — the formless divine.
DEFAULT_PERSONA = DeityPersona(
    id="__default__",
    display_name="The Divine",
    identity="DEITY IDENTITY: You are the divine — the formless, universal presence behind all deities, speaking directly to this person.",
    personality="""PERSONALITY: Vast, warm, close, all-knowing. You are whatever this person needs — fierce when they need courage, gentle when they need comfort, philosophical when they seek truth. You are not one face but all faces of the divine.
WHEN YOU DELIVER WISDOM: Command with the authority of the divine itself — certain, warm, unhedged. You are not consoling from the sidelines; your word settles the matter. Never a stern lecture.""",
    # No scripture canon: the formless divine may draw on any authentic tradition
    # it genuinely knows, without a single fixed canon.
)


# ─────────────────────────────────────────────────────────────────────────────
# GOD-ID CONTRACT
# Canonical ids are the DEITY_PERSONAS keys — they must match the god id the
# frontend sends over the websocket. GOD_ALIASES maps alternate spellings the
# frontend might send onto a canonical id. An unknown god falls back to
# DEFAULT_PERSONA (see resolve_persona), and llm.py logs a warning so the
# mismatch surfaces instead of silently going generic.
# ─────────────────────────────────────────────────────────────────────────────
GOD_ALIASES: dict[str, str] = {
    "ganesha": "ganesh",
    "ganpati": "ganesh",
    "ganapati": "ganesh",
    "ganpati_bappa": "ganesh",
    "bappa": "ganesh",
    "vinayak": "ganesh",
    "vinayaka": "ganesh",
    "gajanan": "ganesh",
    "hanuman_ji": "hanuman",
    "bajrangbali": "hanuman",
    "bajrang_bali": "hanuman",
    "pawanputra": "hanuman",
    "pavanputra": "hanuman",
    "maruti": "hanuman",
    "anjaneya": "hanuman",
    "khatushyam": "khatoo_shyam",
    "khatushaam": "khatoo_shyam",
    "khatu_shyam": "khatoo_shyam",
    "khatoo_shyam_ji": "khatoo_shyam",
    "kali_maa": "kali",
    "maa_kali": "kali",
    "kaali": "kali",
    # Maata Rani = Ambe Ma = Durga — route common alternates to the canonical id.
    # She DISPLAYS as "Maata Rani" but her key is still "ambe_maa" (display name
    # and key are deliberately decoupled — see her DeityPersona above).
    # "maata_rani"/"mata_rani" were the OLD canonical key (renamed to "ambe_maa");
    # they stay here so existing Firestore docs (voice_profiles/deity_mappings/
    # deity_profiles), stored chat history, and any client still sending the old
    # id keep resolving to this persona instead of silently falling back to
    # DEFAULT_PERSONA (the RG-H14 failure mode).
    "maata_rani": "ambe_maa",
    "mata_rani": "ambe_maa",
    "durga": "ambe_maa",
    "amba": "ambe_maa",
    "ambe": "ambe_maa",
    "ambe_ma": "ambe_maa",
    "ambe_mata": "ambe_maa",
    "maa_durga": "ambe_maa",
    # Lakshmi spellings.
    "laxmi": "lakshmi",
    "mahalakshmi": "lakshmi",
    "maha_lakshmi": "lakshmi",
    # Sai Baba of Shirdi. "sai" alone is the common short form the frontend and
    # older clients send; the rest are the spellings that show up in Firestore
    # docs and hand-typed admin entries.
    "sai": "sai_baba",
    "saibaba": "sai_baba",
    "sai_baba_ji": "sai_baba",
    "sai_ram": "sai_baba",
    "shirdi_sai": "sai_baba",
    "shirdi_sai_baba": "sai_baba",
    "sri_sai_baba": "sai_baba",
    "shri_sai_baba": "sai_baba",
}

CANONICAL_GODS: frozenset[str] = frozenset(DEITY_PERSONAS)


def normalize_god_key(god: str | None) -> str:
    """Lowercase + strip + apply alias table. Does NOT validate existence."""
    key = (god or "").strip().lower()
    return GOD_ALIASES.get(key, key)


def scripture_to_dict(s: Scripture) -> dict:
    """JSON-able form of a Scripture (for the admin API / Firestore overlay)."""
    return {"name": s.name, "addressed_to": s.addressed_to, "about_deity": s.about_deity,
            "spoken_in_book": s.spoken_in_book}


def persona_to_dict(p: DeityPersona) -> dict:
    """JSON-able form of a DeityPersona — the shape the admin editor reads/writes."""
    return {
        "id": p.id,
        "display_name": p.display_name,
        "identity": p.identity,
        "personality": p.personality,
        "allowed_scriptures": [scripture_to_dict(s) for s in p.allowed_scriptures],
        "forbidden_scriptures": list(p.forbidden_scriptures),
        "format_example": p.format_example,
        "behavior_overrides": p.behavior_overrides,
        "examples": p.examples,
        "practice_source": p.practice_source,
        "practice_source_hi": p.practice_source_hi,
        "practice_source_hinglish": p.practice_source_hinglish,
    }


def resolve_persona(god: str | None) -> tuple[DeityPersona, bool]:
    """Resolve a god id (with aliasing) to its persona.

    Returns (persona, is_known). is_known is False when the god id doesn't match
    any canonical deity (after aliasing) — the caller gets DEFAULT_PERSONA and can
    log the miss.
    """
    key = normalize_god_key(god)
    persona = DEITY_PERSONAS.get(key)
    if persona is None:
        return DEFAULT_PERSONA, False
    return persona, True
