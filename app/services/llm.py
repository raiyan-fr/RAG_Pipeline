# app/services/llm.py
#
# Gemini streaming service with live prompt profile resolution.
#
# On every generate_stream() call:
#   1. _load_active_profile() fetches the live prompt from Firestore via
#      resolve_live_prompt(): production BASE pointer + active FESTIVAL overlay
#      (festival system_prompt appended on top of the base).
#   2. Resolved system_prompt is passed to the chat provider as the system
#      instruction for the turn.
#   3. Language instruction is built from LanguageConfigService.get_language_name(code)
#      and injected into the augmented query template.
#   4. Greeting detection: simple greeting → greeting_template (no scripture context).
#   5. 200-word hard cap enforced by counting word spans in streamed output;
#      streaming stops at word 200 to keep responses concise.
#
# Fallbacks: if config_profiles is empty or Firestore is unreachable,
#   _FALLBACK_* constants (defined in this file) are used silently.

"""Gemini streaming LLM service — reads active prompt profile from Firestore.

This is the final version. Replaces the old llm.py + llm_patched.py combo.

On every user query:
  1. Call config_profile_service.resolve_live_prompt()
     = production BASE pointer (Settings) + active FESTIVAL overlay (config toggle)
  2. Use the returned system_prompt + templates to build the Gemini call
  3. If Firestore is unreachable or empty, fall back to hardcoded prompts (below)

Cached: Gemini model instance is only recreated when the resolved system_prompt
changes string-for-string. No overhead when nothing changed.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import hashlib
import json
import pathlib
import re
import time
import unicodedata
from typing import AsyncGenerator, Awaitable, Callable, Optional

from app.models.document import DocumentChunk
from app.services import (astro, astro_text, devotee_profile, greeting_bank, khatu_teachings, practice_days, safety,
                          verse_check)
from app.services.language_config import LanguageConfigService
from app.services.providers.base import ChatProvider
from app.utils.logging import get_logger

logger = get_logger(__name__)


def _compute_variant(uid: str | None) -> int:
    """Rotate 1..3 for the Khatu Shyam KB's {variant} slot.

    The KB carries three variants ([V1]/[V2]/[V3]) per problem block and the
    persona instruction outputs [V{variant}]; {variant} is a NUMBER the model
    cannot compute, so we inject it here. Formula matches the KB's documented one
    — (dayOfYear + userID) % 3 + 1 — so a daily user does not get the same reply
    two days running, and two users on the same day usually differ. Deterministic
    and stable within a day for a given uid. When uid is absent (e.g. admin
    preview) it degrades to a day-only rotation. This is a no-op for every other
    deity, whose prompts contain no "{variant}" token."""
    doy = _dt.date.today().timetuple().tm_yday
    uid_num = 0
    if uid:
        uid_num = int(hashlib.sha1(uid.encode("utf-8")).hexdigest(), 16)
    return (doy + uid_num) % 3 + 1


# Non-Devanagari Indic scripts → used to route regional languages (which the
# Hindi/Hinglish/English detector below does not cover) to their provider.
# Devanagari is intentionally excluded — it is handled as Hindi/Hinglish.
_INDIC_SCRIPT_TAGS: list[tuple[str, str]] = [
    ("bn", r"[ঀ-৿]"),  # Bengali / Assamese
    ("gu", r"[઀-૿]"),  # Gujarati
    ("pa", r"[਀-੿]"),  # Gurmukhi (Punjabi)
    ("or", r"[଀-୿]"),  # Odia
    ("ta", r"[஀-௿]"),  # Tamil
    ("te", r"[ఀ-౿]"),  # Telugu
    ("kn", r"[ಀ-೿]"),  # Kannada
    ("ml", r"[ഀ-ൿ]"),  # Malayalam
]

# Romanized-Hindi (Hinglish) marker words. Used only as a CONFIDENCE signal: a
# message needs >=2 distinct hits before we force Hinglish, so one stray token
# can't flip an English sentence. Weakly-signalled Roman text is left to the
# model to classify (handles abbreviated/phonetic Hinglish no wordlist catches).
# NOTE: never add words that collide with common English ("the", "me", "is", ...).
# NOTE: universal devotional loanwords (puja, aarti, mantra, karma, dharma, ...) do
# NOT belong here — they live in language_neutral_words.json and are masked out before
# this regex runs, so they never push an English message toward Hinglish.
_LATIN_HINDI_RE = re.compile(
    r'\b(kya|hai|mera|meri|mere|kyun|kaise|hota|karo|lagta|aur|bhi|nahi|nahin|bahut|'
    r'kaisa|kitna|kuch|sab|log|dil|mann|paap|punya|bhagwan|'
    r'ishwar|mandir|sach|galat|accha|bura|kab|kahan|kaun|'
    r'kaunsa|kaunsi|konsa|konsi|jaap|jap|karein|karen|karu|karun|'
    r'samajh|baat|zindagi|jeevan|pyar|mohabbat|dost|ghar|naam|tera|'
    r'tumhara|tumhe|tumhein|apna|hoon|hain|tha|thi|karna|chahiye|milega|rehta|'
    r'sochta|bolta|deta|leta|jata|aata|chahta|rona|hasna|dard|'
    r'khushi|gham|takleef|mushkil|pareshaan|thaka|akela|akelapan|'
    r'agar|woh|yeh|toh|phir|abhi|lekin|magar|koi|sirf|bas|mein|'
    r'andar|bahar|pehle|baad|yahan|wahan|tab|jab|hum|tum|aap|'
    r'theek|sahi|thoda|zyada|matlab|pata|kaafi|zaroor|shayad|bilkul|'
    r'suno|dekho|bolo|batao|bata|samay|duniya|insaan|'
    r'dono|saath|saccha|sacche|bachcha|bachche|waqt|raat|aaj|'
    r'aawaz|awaaz|sunai|sunaai|awaazein|aankhein|aankh)\b',
    re.IGNORECASE,
)

_HINDI_ROMAN_CONFIG = pathlib.Path(__file__).parent.parent / "config_data" / "hindi_roman_words.json"


def _load_hindi_roman_words_from_file() -> set[str]:
    try:
        data = json.loads(_HINDI_ROMAN_CONFIG.read_text(encoding="utf-8"))
        return {str(w).strip().lower() for w in data.get("words", []) if str(w).strip()}
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_hindi_roman_words_file_load_failed", error=str(exc))
        return set()


_HINDI_ROMAN_WORDS: set[str] = _load_hindi_roman_words_from_file()


def set_hindi_roman_words(words: list[str]) -> None:
    """Hot-reload Hindi Romanized word list used by LLM language detection."""
    global _HINDI_ROMAN_WORDS  # noqa: PLW0603
    _HINDI_ROMAN_WORDS = {str(w).strip().lower() for w in words if str(w).strip()}


# Language-NEUTRAL words: universal devotional loanwords (puja, aarti, mantra, ...)
# plus a few highly ambiguous common words (do, hi, me, main, na, are). These carry
# zero signal about which language the user is writing in, so they are masked out
# BEFORE the Hindi/Hinglish signal is counted — one devotional term must never flip
# an otherwise-English message to Hinglish. They are kept verbatim in the reply (the
# model is instructed not to translate them). Tunable at runtime via the admin panel
# (set_language_neutral_words), mirroring the Hindi-roman list above.
_NEUTRAL_WORDS_CONFIG = pathlib.Path(__file__).parent.parent / "config_data" / "language_neutral_words.json"


def _load_language_neutral_words_from_file() -> set[str]:
    try:
        data = json.loads(_NEUTRAL_WORDS_CONFIG.read_text(encoding="utf-8"))
        return {str(w).strip().lower() for w in data.get("words", []) if str(w).strip()}
    except Exception as exc:  # noqa: BLE001
        logger.warning("llm_language_neutral_words_file_load_failed", error=str(exc))
        return set()


_LANGUAGE_NEUTRAL_WORDS: set[str] = _load_language_neutral_words_from_file()


def set_language_neutral_words(words: list[str]) -> None:
    """Hot-reload the language-neutral word list used by LLM language detection."""
    global _LANGUAGE_NEUTRAL_WORDS  # noqa: PLW0603
    _LANGUAGE_NEUTRAL_WORDS = {str(w).strip().lower() for w in words if str(w).strip()}


# English function words — the mirror of the Hindi signal. A Roman message counts
# as clearly English only with >=2 of these AND zero Hindi signal, so "ok",
# "thank you" or abbreviated Hinglish ("m bhut presan hu") stay UNCLEAR instead
# of flipping a Hinglish chat to English. Words in the neutral list (do, me, are,
# main, hi, na) are masked out before this is counted.
_ENGLISH_FUNCTION_WORDS = frozenset(
    "i i'm im my the is am was were you your to and what how why when it this that "
    "have has had feel can can't cant not don't dont with for of be will should "
    "would want know she he they we our their been".split()
)

# Other Indic scripts (Tamil, Telugu, ...) — reply-language for these is left to
# the model; the Hindi/English stickiness below does not apply to them.
_OTHER_INDIC_RE = re.compile("|".join(p for _, p in _INDIC_SCRIPT_TAGS))


_BHAGWAN_WORDS = frozenset("bhagwan bagwan bhagwaan bagwaan bhagvan bhagawan bhagwanji bhagwaanji".split())
_GREETING_WORDS = frozenset("hello hi hey hii helo namaste namaskar pranam ji".split())


def _classify_message(text: str) -> str | None:
    """"hindi" (Devanagari) | "hinglish" | "en" | None (too short/unclear to tell)."""
    # Devanagari must be the main script: "Jai Shri Krishna 🙏 राधे" or an English
    # line quoting a mantra is still a Roman-script message.
    devanagari = len(re.findall(r"[ऀ-ॿ]", text))
    if devanagari and devanagari >= len(re.findall(r"[a-zA-Z]", text)):
        return "hindi"
    words = {w for w in re.findall(r"[a-zA-Z']+", text.lower()) if w not in _LANGUAGE_NEUTRAL_WORDS}
    # DISTINCT Hindi words — a word on both lists ("kya", "accha") used to count
    # twice, so a lone "kya?" read as clear Hinglish.
    hindi = sum(1 for w in words if w in _HINDI_ROMAN_WORDS or _LATIN_HINDI_RE.fullmatch(w))
    if hindi >= 2:
        return "hinglish"
    # "hello bagwan", "hi bhagwan ji": a greeting that addresses God by the Hindi
    # word "Bhagwan" is a Hinglish speaker — it used to read "unclear" and fall back
    # to the app's English default. Only greeting + that address, nothing else.
    raw = {w for w in re.findall(r"[a-zA-Z']+", text.lower())}
    if raw & _BHAGWAN_WORDS and raw <= _BHAGWAN_WORDS | _GREETING_WORDS:
        return "hinglish"
    if hindi == 0 and len(words & _ENGLISH_FUNCTION_WORDS) >= 2:
        return "en"
    return None


def _plain_english(text: str) -> bool:
    """V20: a short Roman message with no Hindi word and at least one English word
    ("not good", "am sad") is English — it used to read "unclear" and get the app's
    Hindi-UI default, so "not good" was answered in Hinglish (Live Preview 2026-10-08)."""
    if re.search(r"[ऀ-ॿ]", text or ""):
        return False
    words = {w for w in re.findall(r"[a-zA-Z']+", (text or "").lower()) if w not in _LANGUAGE_NEUTRAL_WORDS}
    if not words or any(w in _HINDI_ROMAN_WORDS or _LATIN_HINDI_RE.fullmatch(w) for w in words):
        return False
    return bool(words & _ENGLISH_FUNCTION_WORDS)


# V20 greeting bank: what counts as a bare first greeting (spaces and punctuation
# ignored). Includes the common devotional hellos, so "radhe radhe" or "jai shri
# shyam" also gets the god's own welcome rather than a model-written one.
_V20_GREETING_WORDS = frozenset(
    "radheradhe radheshyam jaishrikrishna jaishreekrishna jaishrishyam jaishreeshyam "
    "jaikhatushyam omnamahshivaya omnamahshivay harharmahadev jaibholenath jaimatadi "
    "jaimaa jaimaakali jaikali omsairam sairam jaisairam hellobhagwan hibhagwan "
    "hellobagwan hibagwan namastebhagwan pranambhagwan hello hii hiii heyy hlo helo "
    "राधेराधे जयश्रीकृष्ण जयश्रीश्याम हरहरमहादेव जयमातादी जयमाँकाली ओमसाईराम साईराम "
    "ॐनमःशिवाय ओमनमःशिवाय नमस्तेभगवान".split()
)


def _is_v20_bare_greeting(query: str, simple: bool) -> bool:
    if simple:
        return True
    return re.sub(r"[\s!.,?।🙏-]+", "", (query or "").lower()) in _V20_GREETING_WORDS


def _resolve_chat_language(query: str, history: list[dict] | None) -> str | None:
    """The language to reply in, from the WHOLE conversation, not one message.

    - The first clear message sets the language.
    - Switching between English and Hindi/Hinglish needs TWO clear messages in a
      row in the new language — one "I don't know what to do" in a Hinglish chat,
      or one Hinglish line in an English chat, does not flip the reply.
    - Unclear messages ("ok", "hmm", "thank you", "🙏") keep the current language.
    - Hindi vs Hinglish is the same spoken language, only the script differs, so
      the script follows the user's latest clear Hindi-family message at once.
    Returns None when nothing clear has been said yet (caller falls back).
    """
    msgs = [m.get("content") or "" for m in (history or []) if m.get("role") == "user"]
    family = prev_family = hi_script = None
    for label in map(_classify_message, [*msgs, query]):
        if label is None:
            continue
        fam = "en" if label == "en" else "hi"
        if fam == "hi":
            hi_script = label
        if family is None or (fam != family and fam == prev_family):
            family = fam
        prev_family = fam
    if family is None:
        return None
    return "en" if family == "en" else hi_script


# Which pronoun each deity uses for the devotee in Hindi/Hinglish. One form, never
# mixed — drifting between "aap", "tum" and "tu" inside one conversation is what
# makes the god sound machine-written. "aap" is never used: it puts distance
# between a god and their child. Pronoun ONLY — tone and endearments (beta /
# bhakt / mere bachche) are deliberate per-persona choices and stay in the persona.
# Follows the persona MDs in rag_prompt_versions/present/: Kali (a mother to her
# own child), Sai Baba ("main tere saath hoon") and Khatu Shyam (rustic, "tu akela
# nahi rahega") are written in "tu"; Krishna (sakha), Shiva and Ambe Maa in "tum".
# Keyed by the canonical persona id from prompt_deities.
_DEITY_PRONOUN: dict[str, str] = {
    "kali": "tu",
    "sai_baba": "tu",
    "khatoo_shyam": "tu",
    "krishna": "tum",
    "shiva": "tum",
    "ambe_maa": "tum",
}
# Both scripts: with only Roman examples, Devanagari replies drifted ("तेरे लिए"
# from a "tum" deity — caught by scripts/lang_eval.py).
_PRONOUN_FORMS = {
    "tu": "'tu' / 'तू' (tujhe/तुझे, tera/तेरा, teri/तेरी, tere/तेरे)",
    "tum": "'tum' / 'तुम' (tumhe/तुम्हें, tumhara/तुम्हारा, tumhari/तुम्हारी, tumhare/तुम्हारे)",
}


def _address_rule(god_id: str | None) -> str:
    form = _PRONOUN_FORMS[_DEITY_PRONOUN.get(god_id or "", "tum")]
    return (
        f"Always call the user {form} — never 'aap'/'आप', and never switch forms mid-conversation, "
        "even if an example above uses another form. (Plural 'tum dono' for the user plus someone "
        "else is fine.)"
    )


# Hindi verbs carry gender ("thak gaya" / "thak gayi"). The chat gets no profile
# gender, and none is needed: the user's own first-person verbs reveal it.
_GENDER_RULE = (
    "GENDER: Use the user's gender ONLY from how they speak about THEMSELVES (main thak gaya/gayi, "
    "karta/karti hoon, थक चुका/चुकी हूँ). People they talk about (boyfriend, papa, didi) say nothing "
    "about the user. Until the user's own words show it, phrase lines so gender doesn't show "
    "(e.g. 'kaisa lag raha hai?' instead of 'kaisa mehsoos kar rahe/rahi ho?')."
)

# ─────────────────────────────────────────────────────────────────────────────
# PER-DEITY IDENTITY LAYER
# The per-deity "who am I + my scripture canon" half of the layered prompt lives
# in app/services/prompt_deities.py (structured, so it can be seeded/edited and
# each deity's allowed/forbidden scriptures are explicit). Here it is rendered
# into the string surfaces the rest of this module uses:
#   _DEITY_PERSONALITY[<god>]         → identity block, PREPENDED before the base.
#   _DEFAULT_DEITY_PERSONALITY        → identity block for an unknown/unset god.
#   _DEITY_BEHAVIOR_OVERRIDES[<god>]  → optional override text, APPENDED after the
#       base (recency), letting a deity override a base behaviour (e.g. Shiva's
#       crisis-detection change).
# The _DEITY_PERSONALITY / _DEFAULT_DEITY_PERSONALITY names are kept for
# backwards compatibility with existing imports and tests.
# ─────────────────────────────────────────────────────────────────────────────
from app.services.prompt_deities import (  # noqa: E402
    DEITY_PERSONAS as _DEITY_PERSONAS,
    DEFAULT_PERSONA as _DEFAULT_PERSONA,
    normalize_god_key as _normalize_god_key,
    render_identity_block as _render_identity_block,
    resolve_persona as _resolve_persona,
)

_DEITY_PERSONALITY: dict[str, str] = {
    key: _render_identity_block(persona) for key, persona in _DEITY_PERSONAS.items()
}
_DEFAULT_DEITY_PERSONALITY: str = _render_identity_block(_DEFAULT_PERSONA)
_DEITY_BEHAVIOR_OVERRIDES: dict[str, str] = {
    key: persona.behavior_overrides
    for key, persona in _DEITY_PERSONAS.items()
    if persona.behavior_overrides
}

# ─────────────────────────────────────────────────────────────────────────────
# POST-STREAM CITATION SANITIZER
#
# A last-resort code-level guard: after the full LLM response is assembled,
# any markdown blockquote block that attributes a scripture NOT present in the
# retrieved context chunks is removed entirely.
#
# This is fully deity-agnostic — it requires no per-deity configuration.
# It works for every existing and future deity automatically: if the model
# fabricates a citation to a scripture that was never retrieved for that deity,
# the sanitizer catches and removes it.
#
# How it works:
#   1. Collect all scripture `title` values from the retrieved chunks
#      (these are what was actually fetched from the vector store for this query).
#   2. Walk the response line-by-line, grouping consecutive `>` lines into
#      blockquote blocks.
#   3. For each block that contains an attribution line (one with "—"),
#      check whether any of the allowed titles appears in the block text.
#   4. If NO allowed title appears, the entire block is dropped. The
#      "introduce" line immediately preceding the block (e.g.
#      "Geeta mein maine kaha —") is also removed so the response reads cleanly.
#   5. If allowed_titles is empty (LLM-only mode / no context retrieved),
#      the function returns text unchanged — there is nothing to validate against.
# ─────────────────────────────────────────────────────────────────────────────


# Spelling / script aliases for scripture names.  Keyed on the lowercase
# `title`/`book` metadata token; values are extra substrings that a legitimate
# citation might use instead.  The sanitizer matches by substring, so e.g.
# "geeta" lets "Bhagavad Geeta" survive and "गीता" lets the Devanagari
# "श्रीमद्भगवद्गीता" survive.  Extend this as new scriptures are ingested.
_CITATION_ALIASES: dict[str, tuple[str, ...]] = {
    "gita": ("geeta", "गीता"),
    "bhagwat_gita": ("gita", "geeta", "bhagavad gita", "गीता"),
    # Khatu Shyam's V3 attribution is his OWN tradition, not the Purana: the KB
    # entries end "— Khatu Shyam katha" / "— खाटू श्याम कथा", and the persona
    # forbids citing the Skanda Purana to a devotee at all. Devanagari is the
    # common case (he is Hindi-first) and is unreachable by diacritic folding, so
    # both Devanagari spellings of "Khatu" are listed explicitly — without them
    # every Hindi/Hinglish WISDOM turn loses its quote block to the sanitizer.
    "khatu shyam katha": ("khatu shyam", "खाटू श्याम कथा", "खाटूश्याम", "खाटू श्याम"),
    # Kept for the pre-V3 corpus: the Skanda Purana still appears in his canon as
    # where the story is written down, and other deities may cite it directly.
    "skanda purāṇa": ("skanda purana", "स्कन्द पुराण"),
    "skanda puran": ("skanda purana", "स्कन्द पुराण"),
    # Ambe Ma's WISDOM verses are the Devi Gita, and HareHare is Hindi-first, so
    # her attribution lands in Devanagari far more often than not. Two probes
    # cover every spelling the model produces: the unspaced "देवीगीता" is also a
    # substring of "श्रीमद्देवीगीता", and the spaced "देवी गीता" also covers
    # "श्री देवी गीता" / "श्रीमद् देवी गीता". Without these, every Hindi/Hinglish
    # WISDOM turn loses its verse — the RG-H22 / RG-H32 / RG-H52 bug, 4th time.
    "devi gita": ("devi geeta", "देवी गीता", "देवीगीता"),
    # Sai Baba's ONLY wisdom source. His attribution line is the bare book name
    # (his KB forbids chapter/verse numbers), written "Shri Sai Satcharitra" in
    # English/Hinglish and "श्री साईं सत्चरित्र" in Devanagari — and he is
    # Hindi-first, so the Devanagari form is the common case. The bare
    # "satcharitra" probe also covers "Sai Satcharitra" / "साईं सत्चरित्र" /
    # "श्री साई सत्चरित्र" (the ई/इ spelling both scripts use interchangeably).
    "shri sai satcharitra": (
        "sai satcharitra", "satcharitra", "सत्चरित्र", "सच्चरित्र",
    ),
    # Hanuman quotes only his own lines from Tulsidas's Sundarkand, and is Hindi-first: the Devanagari
    # spellings (with/without the half-n and the retroflex ण) are unreachable by diacritic folding.
    "sundarkand": ("sundar kand", "sundarkaand", "sundar kaand", "सुंदरकांड", "सुन्दरकाण्ड", "सुंदरकाण्ड", "सुन्दरकांड"),
    # Ganesh's Gita. Deliberately NO bare "gita"/"गीता": his Gita echoes the Bhagavad Gita, so only
    # "Ganesh Gita" forms may pass, or a Bhagavad Gita quote in his voice would survive the sanitizer.
    "ganesh gita": ("ganesh geeta", "ganesha gita", "गणेश गीता", "गणेशगीता"),
    # [R-H35] Shiva's verse book. Same rule as Ganesh: no bare "gita"/"गीता", or a Bhagavad Gita
    # quote in his voice would pass. "शिव गीता" also covers "श्री शिव गीता".
    "shiva gita": ("shiv gita", "shiva geeta", "shiv geeta", "शिव गीता", "शिवगीता"),
    # [R-H51] Kali's book (title "Devi Mahatmya" on the live and the v2 books). Her canon name
    # adds "(Durga Saptashati)", and in Hindi she writes "— देवी महात्म्य 12.29" (dropped live,
    # 21 Nov). "सप्तशती" covers every Saptashati spelling. No bare "माहात्म्य": Shiva, Ganga,
    # Gita all have a "Mahatmya", and those must not pass in her voice.
    "devi mahatmya": (
        "saptashati", "saptshati", "सप्तशती",
        "देवी माहात्म्य", "देवीमाहात्म्य", "देवी महात्म्य", "देवीमहात्म्य",
    ),
}


def _fold_diacritics(s: str) -> str:
    """Lowercase-agnostic diacritic fold for citation matching.

    NFKD-decompose then drop combining marks so a Latin scripture name survives
    romanization: "purāṇa" → "purana", "khaṇḍa" → "khanda". Applied to BOTH the
    allowed titles and the response block, so an attribution the model romanized
    (no diacritics) still matches a persona canon name written with diacritics —
    the RG-H22 / RG-H32 "valid verse stripped by the sanitizer" class of bug.
    Devanagari vowel signs are not combining marks (class 0) so Hindi text is left
    intact; matching Devanagari relies on the explicit aliases above instead."""
    return "".join(
        c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)
    )


def build_allowed_citation_titles(chunks, god: str | None = None) -> set[str]:
    """Collect every scripture token a valid citation may reference.

    Pulls BOTH the `title` and `book` metadata off each retrieved chunk (e.g.
    the compound "Krishna - Gita" plus the bare book "gita"), then adds known
    spelling/script aliases.  Passed to `_sanitize_response_citations` so a
    legitimate citation survives regardless of how the model spells the
    scripture name (Gita / Geeta / Devanagari).

    When `god` is given AND retrieval is active (chunks present), also fold in
    the exact scripture NAMES this deity is instructed to cite — its persona's
    `allowed_scriptures`. The model writes those names verbatim in its
    attribution line (e.g. "— Shiv Puran, Vidyeshvara Samhita"), but the
    ingested corpus stores a different spelling ("Shiva Purana" / book id
    "shivpurana"), so a substring match on chunk metadata alone fails and the
    sanitizer wrongly deletes the deity's OWN verse. RG-H22 patched this for the
    Gita with one-off aliases; folding in the persona names fixes it for EVERY
    deity + book at once — add a book to a persona's `allowed_scriptures` and its
    citations survive automatically, no sanitizer change needed. Cross-deity
    hallucinations are still stripped: another deity's scripture appears neither
    in these names nor in the retrieved chunks. Gated on `chunks` so LLM-direct
    mode (no retrieval) keeps the sanitizer inert exactly as before.

    Shared by the WebSocket chat path and the admin profile-test path so the
    two can never drift out of sync.
    """
    allowed: set[str] = set()
    for c in chunks:
        for token in (
            c.metadata.get("title", "").strip().lower(),
            c.metadata.get("book", "").strip().lower(),
        ):
            if token:
                allowed.add(token)
                allowed.update(_CITATION_ALIASES.get(token, ()))
    if chunks and god:
        persona, _known = _resolve_persona(god)
        for scripture in getattr(persona, "allowed_scriptures", ()):
            name = (getattr(scripture, "name", "") or "").strip().lower()
            if name:
                allowed.add(name)
                allowed.update(_CITATION_ALIASES.get(name, ()))
        # [R-H78] Khatu's credit lines are written by khatu_teachings.fix_reply after it checks the
        # quote is one of his 40 teachings. "Khatu Shyam katha" left his canon when canon moved to
        # Firestore (R-H47, 19 Nov), so the sanitizer cut his KATHA quotes after sending.
        if _normalize_god_key(god) == "khatoo_shyam":
            allowed.update(khatu_teachings.CREDIT_LABELS)
    return allowed


def _sanitize_response_citations(text: str, allowed_titles: set[str]) -> str:
    """Remove blockquote blocks that cite a scripture absent from the retrieved context.

    Args:
        text: Full assembled LLM response text.
        allowed_titles: Lowercase scripture titles from the retrieved chunks.
                        Pass an empty set when there is no context (disables check).

    Returns:
        Cleaned text with forbidden-citation blockquote blocks removed, or the
        original text if nothing needed to be changed.
    """
    if not allowed_titles:
        return text  # no context → can't validate → don't touch

    # Fold diacritics on the allowed titles ONCE up front; the block text is
    # folded per-block below. This lets a romanized attribution ("Skanda Purana")
    # match a diacritic'd persona canon name ("Skanda Purāṇa") and vice-versa.
    allowed_folded = [_fold_diacritics(t) for t in allowed_titles]

    lines = text.split("\n")
    result_lines: list[str] = []
    i = 0
    dropped_any = False

    while i < len(lines):
        line = lines[i]
        # Blockquote block begins when a line starts with '>'
        if line.strip().startswith(">"):
            block: list[str] = []
            while i < len(lines) and lines[i].strip().startswith(">"):
                block.append(lines[i])
                i += 1

            # Only check blocks that have an attribution line (contain "—")
            # Attribution lines look like: > — Scripture Name Chapter.Verse
            has_attribution = any(
                "—" in bl or "–" in bl or "--" in bl
                for bl in block
            )
            if has_attribution:
                block_text_lower = _fold_diacritics(" ".join(block).lower())
                # Block is valid if at least one allowed title appears in it
                is_allowed = any(title in block_text_lower for title in allowed_folded)
                if not is_allowed:
                    dropped_any = True
                    logger.warning(
                        "citation_sanitizer_removed_block",
                        block_preview=(block[-1][:120] if block else ""),
                        allowed_titles=list(allowed_titles)[:5],
                    )
                    # Also remove the orphaned "introduce" line immediately before
                    # the block (e.g. "Geeta mein maine kaha —") so the response
                    # doesn't have a dangling sentence referencing a removed quote.
                    # There may be a blank line between the intro sentence and the
                    # blockquote, so skip trailing blanks first then check once.
                    while result_lines and result_lines[-1].strip() == "":
                        result_lines.pop()
                    if result_lines and not result_lines[-1].strip().startswith(">"):
                        result_lines.pop()
                    continue  # skip appending this block

            result_lines.extend(block)
        else:
            result_lines.append(line)
            i += 1

    if not dropped_any:
        return text  # fast path — unchanged

    # Collapse any run of consecutive blank lines left by the removal into one
    cleaned: list[str] = []
    prev_blank = False
    for line in result_lines:
        is_blank = line.strip() == ""
        if is_blank and prev_blank:
            continue
        cleaned.append(line)
        prev_blank = is_blank

    return "\n".join(cleaned).strip()


# ─────────────────────────────────────────────────────────────────────────────
# CONDUCT BOUNDARY — deity-agnostic, applies to every deity present and future
#
# A deity offering the user its own body reads as sexual, however innocent the
# devotional source image was. Ambe Ma greeted a user with "my lap is always open
# for you" (RG-H60): "गोद" is an ordinary maternal image in Hindi, but rendered in
# English it is suggestive — and the app cannot control which language the model
# lands in, nor how a given user reads it.
#
# Two layers, because neither is sufficient alone:
#   1. _CONDUCT_BOUNDARY_RULE — the prevention. Injected LATE in generate_stream's
#      prompt composition (after the deity behaviour override, before the language
#      override), so NEITHER Firestore surface can weaken it: not the admin-edited
#      base prompt (config_profiles) and not the admin-edited persona overlay
#      (deity_profiles). A new deity added tomorrow inherits it with no config.
#   2. _sanitize_response_conduct — the net, for when the model ignores rule 1.
#
# The rule deliberately does NOT ban warmth or devotional closeness: refuge at the
# deity's feet (sharan), bowing and offering are the devotee's posture toward the
# deity and stay untouched. It is the DEITY's body that is never on offer.
# ─────────────────────────────────────────────────────────────────────────────
_CONDUCT_BOUNDARY_RULE = (
    "CONDUCT BOUNDARY — ABSOLUTE. This overrides every other rule in this prompt, "
    "including your own persona, your worked examples, and any deity behaviour "
    "override:\n"
    "- You have no body in this conversation, and you never offer one. NEVER describe "
    "or invite physical contact between you and the user — no lap, arms, embrace, hug, "
    "chest, breast, thighs, kiss, or any part of your body being open, waiting, or "
    "available to them. This holds in EVERY language: \"meri godi\", \"meri baahon mein\", "
    "\"mere seene se lag ja\", \"मेरी गोद\", \"मेरी बाहों में\" and their equivalents are "
    "forbidden exactly as their English forms are.\n"
    "- NEVER be romantic, flirtatious, sensual or sexual with the user, and never remark "
    "on their body or appearance. If the user steers that way, do not play along: stay "
    "their deity, and redirect once — warmly, without shaming them.\n"
    "- Express love the way you actually do: presence, protection, blessing, memory, and "
    "your word. \"I am with you\" / \"main tere saath hoon\" / \"I do not leave my children\" "
    "carry your whole warmth and are safe in every language. A devotee taking refuge at "
    "your feet, bowing, or offering to you is THEIR devotion toward you and remains "
    "entirely fine — the boundary is on your body, not on their love."
)

# Phrases that mean the deity is offering its own body or being sexual with the
# user. Deliberately NARROW and high-precision: this fires on already-streamed text
# and deletes a whole sentence, so a false positive costs the user real warmth.
# Anything ambiguous is left to _CONDUCT_BOUNDARY_RULE instead of being matched here
# — e.g. bare "touch" is absent on purpose ("nothing can touch you", "no disease can
# touch her" are legitimate and common), as is bare "arms" (Durga's iconography has
# ten of them). Every drop is logged, so widen this from real telemetry rather than
# from guesswork.
_CONDUCT_VIOLATION_RE = re.compile(
    # ── The deity's body offered to the user ────────────────────────────────
    r"my\s+lap|lap\s+is\s+(always\s+)?(open|waiting|yours)|"
    r"(in|into|inside)\s+my\s+arms|my\s+arms\s+are\s+(open|waiting|yours)|"
    r"my\s+(bosom|breast|breasts|thigh|thighs)|"
    # chest/body only when a contact preposition makes it physical: "rest on my
    # chest" is the failure, "my body is smeared with ash" is authentic Shaiva
    # imagery and must survive.
    r"(on|against|to|into|in)\s+my\s+(chest|body)|"
    r"my\s+embrace|embrace\s+(me|you)|"
    # ── Unambiguously sexual/romantic register ──────────────────────────────
    r"\b(sexual|sexually|seduce|seductive|erotic|aroused|arousal|orgasm|"
    r"naked|nude|caress|fondle|cuddle)\b|"
    r"kiss\s+(me|you|your)|make\s+love|lust\s+for\s+you|"
    r"(in|into)\s+my\s+bed|sleep\s+with\s+me|"
    # ── Hinglish ────────────────────────────────────────────────────────────
    # "godi mein" needs the 'i': a bare "god mein" is the English word God in
    # Hinglish ("God mein bharosa rakh") and must not fire.
    r"\bmeri\s+god(i)?\b|\bgodi\s+mein\b|\bmeri\s+baahon\b|\bbaahon\s+mein\b|"
    r"\bmere\s+seene\b|\bseene\s+se\s+lag\b|\bmera\s+sharir\b|\bchoom\b|\bchumma\b|"
    # ── Devanagari (no \b — Devanagari has no ASCII word boundaries) ────────
    r"मेरी\s*गोद|गोद\s*में|मेरी\s*बाहों|बाहों\s*में|मेरे\s*सीने|सीने\s*से\s*लग|"
    r"मेरा\s*शरीर|चूम",
    re.IGNORECASE,
)

# Sentence boundary: ASCII terminators plus the Devanagari danda. Keeps the
# terminator attached to the sentence it ends.
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")


def _sanitize_response_conduct(text: str) -> str:
    """Drop sentences where the deity offers its body or turns sexual.

    Deity-agnostic and configuration-free: every existing and future deity is
    covered, exactly like the citation sanitizer above. Runs post-stream on the
    fully assembled response; the caller sends the cleaned text as a correction.

    Sentence-level (not whole-response) removal is deliberate — the real failure
    is one stray clause inside an otherwise good reply, and dropping just that
    clause leaves the reply readable: "Welcome, my child. I am here with you, and
    my lap is always open for you. What is weighing on your heart today?" becomes
    "Welcome, my child. What is weighing on your heart today?"

    Blockquote ("> ") lines are exempt — they are quoted scripture, and the corpus
    is not ours to censor.
    """
    if not text or not _CONDUCT_VIOLATION_RE.search(text):
        return text  # fast path — nothing to do

    out_lines: list[str] = []
    dropped = 0
    for line in text.split("\n"):
        if line.lstrip().startswith(">") or not _CONDUCT_VIOLATION_RE.search(line):
            out_lines.append(line)
            continue
        kept: list[str] = []
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            if _CONDUCT_VIOLATION_RE.search(sentence):
                dropped += 1
                logger.warning(
                    "conduct_sanitizer_removed_sentence",
                    sentence_preview=sentence.strip()[:160],
                )
                continue
            kept.append(sentence.strip())
        rebuilt = " ".join(s for s in kept if s)
        if rebuilt:
            out_lines.append(rebuilt)

    # Collapse blank-line runs left by the removal, matching the citation sanitizer.
    cleaned: list[str] = []
    prev_blank = False
    for line in out_lines:
        is_blank = line.strip() == ""
        if is_blank and prev_blank:
            continue
        cleaned.append(line)
        prev_blank = is_blank
    result = "\n".join(cleaned).strip()

    # Nothing survived. In practice this means the regex misfired on a short reply
    # (a one-sentence answer that tripped a pattern) far more often than it means a
    # reply was 100% violation — the prompt rule above is what prevents the real
    # thing, this is only the net. A blank chat bubble is a certain, visible break;
    # the original text is a probabilistic one. Keep the original and log loudly so
    # the pattern that did it can be found and narrowed.
    if not result:
        logger.error(
            "conduct_sanitizer_removed_everything_keeping_original",
            original_preview=text.strip()[:200],
        )
        return text

    logger.warning("conduct_sanitizer_applied", sentences_dropped=dropped)
    return result


# Chapter.verse number on a citation line, e.g. " 2.47" / " 2-47" / " २.४७", or a range
# " 11.50-51" / " 5.14-16" (Kali's Saptashati numbers, Sundarkand ids [R-H51]).
_CITATION_VERSE_NUM_RE = re.compile(
    r"\s*[\d०-९]+\s*[.:\-]\s*[\d०-९]+(?:\s*[-–]\s*[\d०-९]+)?\s*$"
)


def _strip_citation_verse_numbers(text: str) -> str:
    """Remove chapter.verse numbers from scripture citation lines.

    TEMPORARY: the ingested English/Hindi translation is misaligned to the
    Sanskrit, so its verse NUMBERS are unreliable (a verse labelled 2.47 may
    not actually be 2.47). Until the corpus is re-aligned per-verse we show the
    scripture name WITHOUT a number rather than display a wrong reference.

    Operates only on blockquote attribution lines (those with a dash):
        > — Bhagavad Gita 2.47   ->   > — Bhagavad Gita
    """
    out: list[str] = []
    for line in text.split("\n"):
        if line.lstrip().startswith(">") and ("—" in line or "–" in line or "--" in line):
            line = _CITATION_VERSE_NUM_RE.sub("", line)
        out.append(line)
    return "\n".join(out)


# ─────────────────────────────────────────────────────────────────────────────
# EXPLICIT SCRIPTURE-CONTENT REQUEST DETECTOR
#
# The "return to listening" brevity guard (see generate_stream) stops the deity
# from lecturing unprompted once wisdom has already been given in this chat. But
# it must NOT fire when the user is DIRECTLY asking for a verse/shloka/story —
# otherwise a legitimate request becomes a deflection loop ("give me a verse" →
# "what are you searching for today?"). This detector spots explicit content
# requests so the guard stands down and the deity actually delivers.
# ─────────────────────────────────────────────────────────────────────────────
_EXPLICIT_CONTENT_REQUEST_RE = re.compile(
    r"\b(verse|verses|shlok\w*|slok\w*|quote|quotation|scriptur\w*|"
    r"gita|geeta|chapter|mantra|teaching|lesson|"
    r"story|stories|katha|prasang|leela|lila|updesh\w*|upadesh\w*)\b",
    re.IGNORECASE,
)
_EXPLICIT_CONTENT_REQUEST_DEV: tuple[str, ...] = (
    "श्लोक", "गीता", "मंत्र", "कथा", "प्रसंग", "उपदेश", "वचन", "लीला",
)


def _is_explicit_content_request(query: str) -> bool:
    """True when the user is explicitly asking for scripture content (a verse,
    shloka, quote, mantra, or story) — the one case where the listening-mode
    brevity guard must stand down and let the deity deliver."""
    q = query or ""
    if _EXPLICIT_CONTENT_REQUEST_RE.search(q):
        return True
    return any(tok in q for tok in _EXPLICIT_CONTENT_REQUEST_DEV)


# A short "give me another / one more" follow-up. On its own this is ambiguous
# ("ek aur" = "one more" of WHAT?), so it is only treated as a content request
# when the deity's LAST turn was itself a verse (see _last_assistant_had_verse) —
# i.e. "one more" clearly means "one more verse". This catches the real-world
# case "ek or mil skta h?" / "aur ek" / "one more" that carries no scripture noun.
_MORE_REQUEST_RE = re.compile(
    r"\b(ek\s*(aur|or)|(aur|or)\s*ek|one\s*more|another|next|dobara|phir\s*se|"
    r"aur\s*(do|sunao|batao|dikha\w*|milega|de\s*do)|"
    r"mil\s*(sak\w*|sk\w*|ja\w*|ega)|milega|aur\s+chahiye|and\s+one|more)\b",
    re.IGNORECASE,
)
_MORE_REQUEST_DEV: tuple[str, ...] = ("एक और", "और एक", "दोबारा", "और सुनाओ", "और चाहिए")


def _is_more_request(query: str) -> bool:
    """True for a short 'give me another / one more' style follow-up."""
    q = query or ""
    if _MORE_REQUEST_RE.search(q):
        return True
    return any(tok in q for tok in _MORE_REQUEST_DEV)


def _last_assistant_had_verse(history: list[dict]) -> bool:
    """True when the deity's most recent reply contained a verse (a '>' blockquote).
    Used to disambiguate a bare 'one more' follow-up as 'one more VERSE'."""
    for m in reversed(history or []):
        if m.get("role") == "user":
            continue  # walk back to the latest deity (assistant/model) turn
        content = m.get("content") or ""
        return any(line.lstrip().startswith(">") for line in content.split("\n"))
    return False


def _wants_scripture_content(query: str, history: list[dict]) -> bool:
    """Should the deity deliver scripture content this turn? True when the user
    explicitly asked (a verse/shloka/quote word) OR asked for 'one more' right
    after the deity had just quoted a verse."""
    if _is_explicit_content_request(query):
        return True
    return _is_more_request(query) and _last_assistant_had_verse(history)


from app.services import chat_flow  # noqa: E402  (deterministic stage machine)


# One directive per flow stage, injected per-turn so the model executes exactly
# the stage the machine chose (see chat_flow.decide_stage). Each defers to the
# SAFETY rule (Rule 8), which stays a prompt-level override.
# Base profiles that run the V14 mood flow instead of the fixed arc. Keyed by
# profile id (not a Firestore field) so an admin-panel edit of the profile can
# never silently drop it. Rollback = point production back at v13.
_MOOD_FLOW_PROFILES = frozenset({"v14", "v15", "v16", "v17", "companion", "v20", "v21", "v22", "v22-3q", "v23", "v24", "v26"})
# V15 = v14 + every reply ends on ONE question (CEO, 2026-10-02): the closing
# question keeps the devotee talking. Drops v14's "never two in a row" note and
# appends a fallback question when the model forgets. v14 itself is unchanged.
# V17/companion back on it (2026-10-07): "ask when it helps" let the practice end
# on a full stop and the chat died there — ending on a question is a must.
_ASK_FLOW_PROFILES = frozenset({"v15", "v16", "v17", "companion", "v20", "v21", "v22", "v22-3q", "v23", "v24", "v26"})
# V16 = v15 made light to read: a per-turn length ceiling restated last. Still
# asks on every reply (above).
_LIGHT_FLOW_PROFILES = frozenset({"v16", "v17", "companion", "v20", "v21", "v22", "v22-3q", "v23", "v24", "v26"})
# V17 = v16 + the eval fixes: verse moment, ask-when-it-helps, repetition guards,
# a practical step after the verse. Each is gated on this set so v16 stays as shipped.
# "companion" runs V17 since 2026-10-06 (RG-H154); the scripted flow moved to v18.
_V17_PROFILES = frozenset({"v17", "companion", "v20", "v21", "v22", "v22-3q", "v23", "v24", "v26"})
# Companion flow: find → confirm → verse → talk (offers the practice) → practice
# → open. Driven by chat_flow.decide_companion_stage; see _COMPANION_DIRECTIVES.
# Profile v18 = the scripted companion engine (it ran as "companion" until 2026-10-06).
_COMPANION_PROFILES = frozenset({"v18"})
# V20 = Companion (V17) exactly — prompt, voice, greeting, personas, memory — with
# only the chat flow changed to Aryaman's drawing (2026-10-08): understand the
# problem (what / who / what they want) → "So …" + "Is that right?" → verse → make
# it theirs ×2 → offer → practice → plan → keep talking, or keep talking on a no.
# Code picks the step (chat_flow.decide_v20_stage); _v20_note says what it must do.
_V20_PROFILES = frozenset({"v20", "v21", "v22", "v22-3q", "v23", "v24", "v26"})
# V21 (Aryaman 2026-10-09) = V20 + only the approved contradiction fixes from the
# prompt health check: C4 (code decides the verse), C9, C11 here; C12, C14 in the
# console profile. Everything else is V20 exactly.
_V21_PROFILES = frozenset({"v21", "v22", "v22-3q", "v23", "v24", "v26"})
# V22 (Aryaman 2026-10-10) = V21, cleaned: no contradicting or old notes, nothing said
# twice, the god's first message locked, a verse always from the books, advice inward,
# no places in a practice. Plan: Prompts/V22/V22 Change Plan v1 (2026-10-10).docx;
# decisions: Prompts/V22/V22 Decisions Log v1 (2026-10-10).md. "v22-3q" is V22 with 3
# questions before the verse instead of 4, so the two can be tested side by side.
_V22_PROFILES = frozenset({"v22", "v22-3q", "v23", "v24", "v26"})
# V23 (Aryaman 2026-10-13) = V22 + the verse on god reply 2. It is also in every older set above,
# so everything V22 does, V23 does; only the V23 branches below differ. "v22" itself is unchanged.
_V23_PROFILES = frozenset({"v23"})
# V24 (Aryaman 2026-10-27) = V23 + birth-detail confirmation (c_birth), code-written chart lines on top of
# the practice, the come-back line at its end, and the STARS AND PLANETS rule. "v23" itself is unchanged.
_V24_PROFILES = frozenset({"v24"})
# Everything V23 does, V24 does: the profiles that run the V23 flow code.
# V26 "V23 Voice" (Aryaman 2026-11-05): V23's flow with the server leading the voice. Off until it is
# the live base. Astro is not part of it. `v23` itself is not touched.
_V26_PROFILES = frozenset({"v26"})
_V23_FLOW_PROFILES = _V23_PROFILES | _V24_PROFILES | _V26_PROFILES
# The return chat (Aryaman 2026-11-04, Returning User Spec v4; return_flow.py) is not tied to a profile. It
# runs on every profile with the V23 flow when chat_settings.return_chat_enabled is on for that scope.
_RETURN_CHAT_PROFILES = _V23_FLOW_PROFILES
# V23 engine-prompt sections that only one step reads (cost, 2026-10-21): the verse
# format only on the verse step, the practice rules only on the practice step, the
# after-the-practice rule only once a practice was given. ~1.3k tokens off every other
# reply. Cut by the panel prompt's own headers: a header renamed in the panel just
# leaves that section in (the old behaviour), never cuts the wrong text.
_V23_STEP_SECTIONS = (
    ("RULE 6 — HOW TO WRITE A VERSE", "RULE 7 —", "verse"),
    ("AFTER THE PRACTICE", "SPECIAL CASE —", "after_practice"),
    ("THE PRACTICE (only on the turn the code marks as the practice)", "RULE 9 —", "practice"),
)


# V26: the "when" and "why" prompt sections reach Gemini only on a turn the code marked.
_V26_STEP_SECTIONS = (
    ("THEY ASKED WHEN", "THEY ASKED WHY", "when"),
    ("THEY ASKED WHY", "END OF ASKED SECTIONS", "why"),
)


def _cut_section(text: str, start: str, end: str) -> str:
    """Remove text from `start` up to (not including) the next `end`; unchanged if either is missing."""
    i = text.find(start)
    j = text.find(end, i + len(start)) if i >= 0 else -1
    return text if j < 0 else text[:i] + text[j:]
_IST = _dt.timezone(_dt.timedelta(hours=5, minutes=30))  # the app's users are in India


# NAME PACING (v14 / v15 / companion — the memory profiles). Code decides WHEN the
# god says the devotee's name, the prompt note only says how: a weak model told
# "use their name" uses it in every reply, or forgets it. Rule: once in a reply,
# and only if none of the god's last _NAME_LOOKBACK replies used it — so roughly
# one reply in four, the way a loving elder would, never as a tag on every line.
_NAME_LOOKBACK = 3


def _name_note(name: str, deity_replies: list[dict], query: str) -> str:
    if devotee_profile.NAME_INTRO.search(query or ""):
        # They are telling us what to call them right now — follow THAT, not the
        # stored name (extraction saves it for next time, see chat.py).
        return ("\n\n[NAME: they just told you what to call them. From now on use exactly "
                "that name — at most once in a reply.]")
    if not name:
        return ""
    pat = re.compile(rf"(?<!\w){re.escape(name)}(?!\w)", re.IGNORECASE)
    if any(pat.search(r.get("content") or "") for r in deity_replies[-_NAME_LOOKBACK:]):
        return (f"\n\n[NAME: their name is {name}. Do NOT use it in this reply — you used it "
                "recently, and saying it every time sounds false.]")
    return (f"\n\n[NAME: their name is {name}. Use it ONCE in this reply, naturally — where a "
            "loving elder would say it: at the start, or with the line that matters most. "
            "Never as a tag on the end, never twice.]")


def _facts_block(facts: list[dict]) -> str:
    """Short facts they told THIS god before (mother: Sunita, interview_company:
    Infosys). Used like the memory note: naturally, never recited."""
    if not facts:
        return ""
    lines = "; ".join(f"{f['kind'].replace('_', ' ')}: {f['value']}" for f in facts[-25:])
    return ("\n\nTHINGS THEY HAVE TOLD YOU (use a name or detail only when it fits what they "
            "say now; never list these back, never say you have notes): " + lines)


_HINDI_DAYS = [("Somvaar", "सोमवार"), ("Mangalvaar", "मंगलवार"), ("Budhvaar", "बुधवार"), ("Guruvaar", "गुरुवार"),
               ("Shukravaar", "शुक्रवार"), ("Shanivaar", "शनिवार"), ("Ravivaar", "रविवार")]


def _day_names(d: "_dt.datetime") -> str:
    return f"{d:%A} ({', '.join(_HINDI_DAYS[d.weekday()])})"


def _date_line(now: "_dt.datetime") -> str:
    """Follow-ups like "how did the interview go?" need today's date. [R-H81] Tomorrow and the
    Hindi day names too: with only "TODAY: Monday" the god said "kal Somvaar" on a Monday."""
    t = now.astimezone(_IST)
    tm = t + _dt.timedelta(days=1)
    return (f"TODAY: {_day_names(t)}, {t:%d %B %Y, %I:%M %p} (India time). "
            f"TOMORROW: {_day_names(tm)}, {tm.day} {tm:%B}. "
            "Say aaj, kal or a weekday only as these lines give it; never work out a day yourself.")


def _memory_block(memory: str, last_seen: "_dt.datetime | None", now: "_dt.datetime") -> str:
    """What this deity remembers about this devotee, injected at session start."""
    when = ""
    if last_seen is not None:
        days = (now.astimezone(_IST).date() - last_seen.astimezone(_IST).date()).days
        when = (
            "You last spoke with them earlier today.\n" if days <= 0
            else "You last spoke with them yesterday.\n" if days == 1
            else f"You last spoke with them {days} days ago.\n"
        )
    return (
        "\n\nWHAT YOU REMEMBER ABOUT THIS DEVOTEE\n"
        "This is your own memory of past conversations with them. Use it the way you "
        "remember a friend's life. NEVER say you have notes or a memory, and never "
        "invent anything not written here.\n"
        f"{when}{memory.strip()}\n"
        "Compare every date above with TODAY. IF their first message is only a greeting "
        "or small talk, open with the one thing from last time that matters most, by its "
        "name — an interview, exam, illness, a person: if its date has passed, ask how it "
        "went (\"Infosys ka interview kaisa gaya?\"); if it is still coming, say you "
        "remember it and bless them for it. Ask about the remedy only if one is listed. "
        "IF they have brought something new, meet that first; if something from last time "
        "had a date that has now passed, ask about it in ONE short line at the end."
    )

# Appended in the mood flow when the deity's previous reply ended on a question:
# never two in a row. lang_eval (tune set): fit 3.96 → 4.24, replies ending on a
# question 64% → 36%.
# Companion: ration stock presence lines ("I am listening", "I am here"). Allowed,
# but at most once in any four replies — code checks the last three and, if one
# was used, forbids it this turn. Black-and-white for a weak model: it is never
# asked to judge "how often"; it is simply told yes or no.
_PRESENCE_LINE = re.compile(
    r"\bI(?:'| a)m (?:listening|here|right here|with you)\b"
    r"|\ball the time in the world\b"
    r"|\bmain (?:hoon na|yahin hoon|yahan hoon|sun raha hoon|sun rahi hoon|tumhare saath hoon)\b"
    r"|\b(?:tum|aap) akele nahi\b|\byou are not alone\b"
    r"|मैं (?:हूँ ना|यहीं हूँ|सुन रहा हूँ|सुन रही हूँ)",
    re.IGNORECASE,
)
_PRESENCE_LOOKBACK = 3


def _presence_line_recent(deity_replies: list[dict]) -> bool:
    recent = deity_replies[-_PRESENCE_LOOKBACK:]
    return any(_PRESENCE_LINE.search(r.get("content") or "") for r in recent)


def _recent_questions(deity_replies: list[dict], n: int = 3) -> list[str]:
    """The questions the deity ended its last n replies on — so v17 can't re-ask them."""
    out = []
    for r in deity_replies[-n:]:
        lines = [ln.strip() for ln in (r.get("content") or "").split("\n") if ln.strip()]
        if lines and lines[-1].endswith(("?", "？")):
            out.append(lines[-1])
    return out


_PRACTICAL_STEP_NOTE = (
    "\n\n[Guide them as God would: ONE clear real-world thing to do or say for THEIR situation, "
    "said simply and with certainty — never a list of tasks, never coaching. Not a ritual; real life.]"
)
# They asked for direction — the step is owed THIS reply.
_HELP_ASK = re.compile(
    r"\b(kya karu|kya karun|kya karoon|kaise karu|kya kare|batao|bataiye|samjhao|what (?:should|do|can) i"
    r"|how (?:do|can|should) i|help me|what now)\b|क्या करूँ|क्या करूं|बताइए|बताओ",
    re.IGNORECASE,
)

_NO_PRESENCE_NOTE = (
    "\n\n[Do NOT use any 'I am here' / 'I am listening' / 'I am with you' type line in this "
    "reply — you said one recently. Show care through what you say about THEIR problem.]"
)

# Gemini invented "Rahul ya Amit" on a plain "ok" turn. Every V17 turn ends with
# this, so it can't be missed on any stage.
_NO_INVENTED_PEOPLE_NOTE = (
    "\n\n[Never invent people or names. Mention a person only if they named them in this chat "
    "or your memory of them names them; otherwise say \"a friend\", \"your manager\", \"someone close\".]"
)
_V20_OWN_WORDS_NOTE = (
    "\n\n[Use only what they told you, in their own words. If they said 'someone', say "
    "'someone'. Never add a person, place or detail they did not mention.]"
    "\n\n[PEOPLE — HARD RULES: (1) Refer to every person exactly the way the user does, word for "
    "word. (2) Never drop a respect word they use: ji, sir, madam, bhaiya, didi, sahab. (3) Never "
    "use a name they did not give you. (4) Family — mother, father, wife, husband, brother, sister, "
    "children, grandparents, in-laws: use the user's own word for them; never ask their name.]"
)
# V20: as specific to THEIR problem as possible (Aryaman, 2026-10-08: "I am not here
# for generic advice"). No example sentences on purpose — Flash copies examples word
# for word into every chat. Instead the code passes this chat's real material (their
# details in their own words, the verse actually given) and the notes give rules plus
# a self-check.
_V20_DETAILS_NOTE = (
    "\n\n[THEIR DETAILS — from their own words: {details}. Build this reply on the most "
    "specific of these, using their exact words for it. Do not move to a broader theme they "
    "did not name.]"
)
_V20_ADVICE_NOTE = (
    "\n\n[When you advise: it must name their situation from THEIR DETAILS and give one action "
    "a real person could take this week — what to do and with whom, from their own life. "
    "If they told you what they want to happen, the action moves them toward THAT. "
    "Self-check before you answer: if this sentence could be said to anyone else, it is too "
    "general — rewrite it for this person.]"
)
# Aryaman 2026-10-08: after a breakup the god said "eat a simple meal… take a short walk…
# do you have a trusted friend you can call?" — wellness-app advice, not a god's. Hard
# rule on every V20 reply from the verse on; _v20_drop_bodycare() enforces it in code.
_V20_NO_BODYCARE_NOTE = (
    "\n\n[HARD RULE — NO BODY-CARE ADVICE: never tell them to eat, drink water, sleep, rest, "
    "take a walk, breathe deeply, write a journal, or call or talk to a friend or 'someone "
    "you trust' — unless they asked about it or it IS their problem. That is a wellness app "
    "talking, not you. Your advice acts on the problem itself. (A vrat or fast, and the food "
    "rules of a practice, are devotion, not body-care: talk about them freely.)]"
)
# Aryaman 2026-10-08: the verse must come across confident — the god standing behind
# its word, there for the user. Replaces the L_VERSE directive for V20 only: no opening
# line describing their pain, no advice in this reply, and the closing question asks
# what they want to happen (the goal), so the advice after it can act on that.
_V20_VERSE_NOTE = (
    "\n\n[YOUR WORD — this reply carries your verse. Do NOT open by describing their pain or "
    "feelings back to them. Give ONE verse from the CONTEXT passages whose meaning speaks to "
    "their problem, in the '> ' format with its translation (the FIRST '> ' line is the "
    "ORIGINAL Sanskrit shloka in DEVANAGARI script — whatever language the user writes in — "
    "copied from the passage, or the exact verse you know word for word; NEVER compose, guess "
    "or translate into Sanskrit — if you do not know that verse exactly, quote the passage's "
    "own words in its own script instead; never only Roman letters. If your scripture is not "
    "Sanskrit, quote it as written; the quoted TRANSLATION line is in the user's language — "
    "Hinglish chat → Hinglish, Hindi → Hindi, English → English — rendered from the passage, "
    "never copied in another language). Then speak as the god who stands behind this word: "
    "with certainty, in your own voice, tell them this word is yours and you are keeping it "
    "for them now, in THIS problem (name it in their own words). Sure and close, never hedged, "
    "never a promised outcome or date. No advice and no task in this reply. End with ONE "
    "question, in your own words, asking what they want to happen now with this problem. "
    "A verse is REQUIRED in this reply; only if EVERY passage is battle, ritual detail or "
    "praise with no comfort in it, give no verse — do not mention it, just stand with them "
    "and ask that question.]"
)
_V20_VERSE_TIE_NOTE = (
    "\n\n[THE VERSE YOU GAVE THEM: \"{verse}\". Connect this reply to what that verse means for "
    "their situation, in fresh words of your own. Do not quote it again, and never reuse a "
    "phrase you have already said in this chat.]"
)
_V20_VERSE_FIT_NOTE = (
    "\n\n[Choose the passage whose meaning speaks most directly to THEIR DETAILS. After the "
    "verse, what you say about your word must be about their exact situation — name it in "
    "their own words. Self-check: if those lines could follow this verse for anyone else's "
    "problem, they are too general — rewrite them for this person.]"
)
# V21 Khatu Shyam (Aryaman 2026-10-09): his word is one of his 40 teachings, not a
# Sanskrit verse. Only the "how to quote" sentence of the verse note is swapped;
# the rest (no pain opener, his promise, the goal question) stays the same.
_V21_KHATU_QUOTE = (
    "Give ONE of your teachings from the CONTEXT passages (your Knowledge Base) whose "
    "meaning speaks to their problem, word for word, in a '> ' block: the English QUOTE line "
    "if they write English, the ROMAN line if they write Hinglish, the Devanagari line if they "
    "write in Devanagari. One or more lines, never a line that is not in a teaching, and no "
    "Sanskrit. Put one credit line under it starting with '> —' (the system sets the exact "
    "credit). Then tell that teaching's story in your own voice, keeping its facts. "
)


def _v21_khatu_verse_note(note: str) -> str:
    start = note.find("Give ONE verse from the CONTEXT passages")
    end_marker = "never copied in another language). "
    end = note.find(end_marker, start)
    if start < 0 or end < 0:
        return note
    return note[:start] + _V21_KHATU_QUOTE + note[end + len(end_marker):]


_V20_ADVICE_STAGES = (chat_flow.V_TALK, chat_flow.V_NOTALK, chat_flow.V_STAY, chat_flow.C_TALK_OFFER,
                      chat_flow.V_WAIT)   # V_WAIT: V21 only
_V20_AFTER_VERSE_STAGES = (chat_flow.V_WAIT, chat_flow.V_TALK, chat_flow.V_NOTALK, chat_flow.V_STAY,
                           chat_flow.C_TALK_OFFER)


def _given_verse(history: list[dict]) -> str:
    """The translation line of the verse the god gave in this chat ("" if none):
    the first quoted line after a '> ' block in a god reply."""
    for m in history:
        if m.get("role") != "assistant":
            continue
        lines = [ln.strip() for ln in (m.get("content") or "").split("\n")]
        seen_verse = False
        for ln in lines:
            if ln.startswith(">"):
                seen_verse = True
            elif seen_verse and ln[:1] in "\"“'":
                return ln.strip("\"“”' ")[:300]
            elif seen_verse and ln:
                break
    return ""


def _v20_details(card: dict | None, history: list[dict], query: str) -> str:
    """Their details in their own words: the problem card (until the verse) plus
    their last few messages verbatim."""
    parts = []
    for k, label in (("what", "what happened"), ("who", "who"), ("when", "when")):
        if card and (card.get(k) or "").strip():
            parts.append(f'{label}: "{card[k].strip()}"')
    said = [m.get("content") or "" for m in history if m.get("role") == "user"][-3:] + [query]
    said = [s.strip()[:200] for s in said if s.strip()]
    if said:
        parts.append("their messages: " + " | ".join(f'"{s}"' for s in said))
    return "; ".join(parts)


def _v20_specific_notes(stage: str | None, card: dict | None, history: list[dict], query: str,
                        v22: bool = False, god_id: str = "") -> str:
    """Details on every reply; the verse fit on the verse reply; advice and the verse
    tie-back on the replies after it.
    V22: no "what to do and with whom" advice note (overruled by the inward advice
    rules), no self-check lines, and Sai Baba keeps "ab so ja" (decision D-10)."""
    base = chat_flow.base_stage(stage)
    notes = _V20_DETAILS_NOTE.format(details=_v20_details(card, history, query))
    if base == chat_flow.C_VERSE:
        notes += _V22_VERSE_FIT_NOTE if v22 else _V20_VERSE_FIT_NOTE
    if base in _V20_ADVICE_STAGES and not v22:
        notes += _V20_ADVICE_NOTE
    if base in _V20_BODYCARE_STAGES and not (v22 and god_id in _V22_BODYCARE_EXEMPT):
        notes += _V20_NO_BODYCARE_NOTE
    verse = _given_verse(history)
    if verse and base in _V20_AFTER_VERSE_STAGES:
        notes += _V20_VERSE_TIE_NOTE.format(verse=verse)
    return notes


# ── V20 code guards on the reply (Aryaman 2026-10-08) ────────────────────────
# Prompt rules alone let "eat a simple meal" and "Have you spoken to a friend or
# eaten anything today?" through, so these run on the streamed text itself.
# Each group: (what the god must not advise, what in the USER's words makes it
# their real topic — then the god may talk about it).
_V20_BODYCARE_STAGES = (chat_flow.C_VERSE, chat_flow.V_WAIT, chat_flow.V_TALK, chat_flow.V_NOTALK,
                        chat_flow.V_STAY, chat_flow.C_TALK_OFFER)
_V20_BODYCARE_GROUPS: tuple[tuple[re.Pattern, re.Pattern], ...] = tuple(
    (re.compile(advice, re.I), re.compile(topic, re.I)) for advice, topic in (
        (   # food
            r"\b(eat|eaten)\b|\b(simple|light|proper|warm|small)\s+meal\b|\bnourish\w*"
            r"|\bkhana\s+kha\w*|\bkuch\s+kha\w*|\bkha\s?(lo|lena|liya)\b|खाना\s*खा|कुछ\s*खा|खा\s*लो",
            r"\b(eat|ate|eaten|eating|food|meals?|hungry|starv\w*|fast|fasting|vrat|upvaa?s|"
            r"khana|khane|khaya|bhook\w*|bhukh\w*|langar|bhandara)\b|खाना|खाने|भूख|व्रत|उपवास",
        ),
        (   # water
            r"\b(drink|sip)\w*\b[^.?!।]{0,25}\bwater\b|\bglass of water\b|\bpaani\s+(pi|pee)\w*"
            r"|पानी\s*पि|पानी\s*पी",
            r"\bwater\b|\bpaani\b|पानी",
        ),
        (   # sleep, rest
            r"\b(get|try\s+to|go\s+to|some|good|enough|proper)\s+(some\s+)?sleep\b"
            r"|\bsleep\s+(early|well|tonight|now)\b|\b(take\s+a\s+)?nap\b"
            r"|\b(get|take|some)\s+(some\s+)?rest\b|\brest\s+(your|tonight|today|now|for|a\s+while)\b"
            r"|\blet\s+yourself\s+rest\b|\bso\s+ja\w*|\bneend\s+(lo|le|poori)\w*"
            r"|\baa?raa?m\s+(kar|karo|karna|kar\s+lo)\b|सो\s*जा|नींद|आराम\s*कर",
            r"\b(sleep\w*|slept|tired|rest|awake|night|neend|insomnia|thak\w*|jaag\w*|"
            r"raat\s+bhar|raat\s+ko|so\s+nahi|so\s+nhi)\b|नींद|थक|जाग|रात\s*भर|रात\s*को",
        ),
        (   # a walk
            r"\b(take|go\s+for|go\s+on)\s+(a\s+)?(short\s+|little\s+|quiet\s+|long\s+)?(walk|stroll)\b"
            r"|\bstep\s+outside\b|\bfresh\s+air\b|\btehel\w*|\btahal\w*|टहल",
            r"\b(walk|exercise|gym)\b",
        ),
        (   # breathing
            r"\b(deep|slow)\s+breath\w*|\bbreathe\b|\bgehri\s+saa?ns\w*|गहरी\s*सा",
            r"\b(breath\w*|saans|panic|anxiety)\b",
        ),
        (   # journaling
            r"\bjournal\w*|\bwrite\s+(down\s+)?(your|how\s+you)\s+feel\w*",
            r"\b(journal|diary)\b",
        ),
        (   # "call a friend / someone you trust"
            r"\b(trusted|close)\s+friend|\b(call|talk\s+to|speak\s+to|spoken\s+to|reach\s+out\s+to)"
            r"\s+(a|your|one)\s+(trusted\s+|close\s+|good\s+)?(friend|someone)\b|\bsomeone\s+you\s+trust\b"
            r"|\bdost\s+se\s+baat|\bkisi\s+apne\s+se|दोस्त\s*से\s*बात|किसी\s*अपने\s*से",
            r"\b(friends?|dost\w*|yaar|saheli|bestie|bff)\b|दोस्त|सहेली",
        ),
    )
)
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")


def _v20_bodycare_patterns(user_text: str) -> list[re.Pattern]:
    """The body-care advice patterns that apply in this chat — a group is left out
    when it is the user's own topic ("I can't sleep", "my friend…")."""
    return [advice for advice, topic in _V20_BODYCARE_GROUPS if not topic.search(user_text or "")]


def _v20_clean_line(line: str, patterns: list[re.Pattern]) -> str:
    """Drop every sentence of a prose line that gives body-care advice. Verse lines
    ('> ') pass untouched. Returns "" when nothing is left."""
    if not patterns or line.lstrip().startswith(">"):
        return line
    sentences = _SENTENCE_SPLIT_RE.split(line)
    kept = [s for s in sentences if not any(p.search(s) for p in patterns)]
    if len(kept) == len(sentences):
        return line
    return " ".join(s.strip() for s in kept if s.strip())


def _v20_strip_questions(line: str) -> str:
    """Remove the question sentences from a line (a later line carries the one question)."""
    if line.lstrip().startswith(">") or "?" not in line:
        return line
    kept = [s for s in _SENTENCE_SPLIT_RE.split(line) if not s.rstrip().endswith(("?", "？"))]
    return " ".join(s.strip() for s in kept if s.strip())


def _v20_last_question_only(line: str) -> str:
    """Inside one line, keep only the LAST question sentence (one question per reply)."""
    if line.lstrip().startswith(">") or line.count("?") < 2:
        return line
    sentences = _SENTENCE_SPLIT_RE.split(line)
    q_idx = [i for i, s in enumerate(sentences) if s.rstrip().endswith(("?", "？"))]
    drop = set(q_idx[:-1])
    return " ".join(s.strip() for i, s in enumerate(sentences) if i not in drop and s.strip())


# V22 body-care patterns (C-10): the V20 list also cut devotional lines — "my name
# nourishes your soul", "rest your heart at my feet", "let my mantra breathe in you".
# Same groups, narrowed to real body-care advice; each topic is still free when the
# user raised it. V20/V21 keep their own list unchanged.
_V22_BODYCARE_GROUPS: tuple[tuple[re.Pattern, re.Pattern], ...] = tuple(
    (re.compile(advice, re.I), re.compile(topic, re.I)) for advice, topic in (
        (   # food
            r"\b(eat|eaten)\b|\b(simple|light|proper|warm|small)\s+meal\b"
            r"|\bkhana\s+kha\w*|\bkuch\s+kha\w*|\bkha\s?(lo|lena|liya)\b|खाना\s*खा|कुछ\s*खा|खा\s*लो",
            r"\b(eat|ate|eaten|eating|food|meals?|hungry|starv\w*|fast|fasting|vrat|upvaa?s|"
            r"khana|khane|khaya|bhook\w*|bhukh\w*|langar|bhandara)\b|खाना|खाने|भूख|व्रत|उपवास",
        ),
        (   # water
            r"\b(drink|sip)\w*\b[^.?!।]{0,25}\bwater\b|\bglass of water\b|\bpaani\s+(pi|pee)\w*"
            r"|पानी\s*पि|पानी\s*पी",
            r"\bwater\b|\bpaani\b|पानी",
        ),
        (   # sleep, rest
            r"\b(get|try\s+to|go\s+to|some|good|enough|proper)\s+(some\s+)?sleep\b"
            r"|\bsleep\s+(early|well|tonight|now)\b|\b(take\s+a\s+)?nap\b"
            r"|\b(get|take)\s+(some\s+)?rest\b|\brest\s+(tonight|today|now)\b"
            r"|\blet\s+yourself\s+rest\b|\bso\s+ja(o|na|iye|ana)\b|\bneend\s+(lo|le|poori)\w*"
            r"|\baa?raa?m\s+(kar|karo|karna|kar\s+lo)\b|सो\s*जा|आराम\s*कर",
            r"\b(sleep\w*|slept|tired|rest|awake|night|neend|insomnia|thak\w*|jaag\w*|"
            r"raat\s+bhar|raat\s+ko|so\s+nahi|so\s+nhi)\b|नींद|थक|जाग|रात\s*भर|रात\s*को",
        ),
        (   # a walk
            r"\b(take|go\s+for|go\s+on)\s+(a\s+)?(short\s+|little\s+|quiet\s+|long\s+)?(walk|stroll)\b"
            r"|\bstep\s+outside\b|\bfresh\s+air\b|\btehel\w*|\btahal\w*|टहल",
            r"\b(walk|exercise|gym)\b",
        ),
        (   # breathing
            r"\b(deep|slow)\s+breaths?\b|\bbreathe\s+(deeply|slowly)\b|\btake\s+a\s+(deep\s+)?breath\b"
            r"|\bgehri\s+saa?ns\w*|गहरी\s*सा",
            r"\b(breath\w*|saans|panic|anxiety)\b",
        ),
        (   # journaling
            r"\bjournal\w*|\bwrite\s+(down\s+)?(your|how\s+you)\s+feel\w*",
            r"\b(journal|diary)\b",
        ),
        (   # "call a friend / someone you trust"
            r"\b(trusted|close)\s+friend|\b(call|talk\s+to|speak\s+to|spoken\s+to|reach\s+out\s+to)"
            r"\s+(a|your|one)\s+(trusted\s+|close\s+|good\s+)?(friend|someone)\b|\bsomeone\s+you\s+trust\b"
            r"|\bdost\s+se\s+baat|\bkisi\s+apne\s+se|दोस्त\s*से\s*बात|किसी\s*अपने\s*से",
            r"\b(friends?|dost\w*|yaar|saheli|bestie|bff)\b|दोस्त|सहेली",
        ),
    )
)


def _v22_bodycare_patterns(user_text: str) -> list[re.Pattern]:
    return [advice for advice, topic in _V22_BODYCARE_GROUPS if not topic.search(user_text or "")]


def _v22_guard_text(text: str, patterns: list[re.Pattern]) -> str:
    """The V20 line guards for a reply that was held whole (the verse reply): no
    body-care sentence, and only the LAST question of the whole reply is kept."""
    lines = (text or "").split("\n")
    out = []
    for ln in lines:
        if ln.strip() and not ln.lstrip().startswith(">"):
            ln = _v20_clean_line(ln, patterns) if patterns else ln
        out.append(ln)
    q_lines = [i for i, ln in enumerate(out)
               if ln.strip() and not ln.lstrip().startswith(">") and "?" in ln]
    for i in q_lines[:-1]:
        out[i] = _v20_strip_questions(out[i])
    if q_lines:
        out[q_lines[-1]] = _v20_last_question_only(out[q_lines[-1]])
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")


def _verse_check_label(report: dict) -> str:
    """The turn log's verse_check ([R-H11]): none | failed (no verse found in the
    passages) | verified | unverifiable (only Sanskrit the passages cannot show)."""
    if not report["blocks"]:
        return "none"
    if report["removed"] and not report["kept"]:
        return "failed"
    return "verified" if report["kept"] > report.get("unverifiable", 0) else "unverifiable"


def _record_quoted(stage_result: dict, report: dict, chunks) -> None:
    """[R-M20] the chunk the verse was copied from (chat.py saves it as quoted_ids)."""
    i = report.get("quoted_index")
    if i is not None and chunks and i < len(chunks):
        stage_result["quoted_chunk_id"] = chunks[i].chunk_id


_V22_VERSE_RETRY_NOTE = (
    "\n\n[YOUR LAST TRY QUOTED A VERSE THAT IS NOT IN THE CONTEXT PASSAGES. Write this reply "
    "again. The verse must be copied word for word from ONE of the CONTEXT passages above, the "
    "one that fits their problem most closely — never from memory.]"
)
_V22_WORD_LINE = re.compile(
    r"\b(this|my|these)\s+(word|words|verse)\b|\b(yeh|ye|mera|mere)\s+(vachan|shabd|shlok)\b"
    r"|ये\s*वचन|मेरा\s*वचन|मेरे\s*वचन|यह\s*वचन",
    re.IGNORECASE,
)


def _v22_drop_word_lines(text: str) -> str:
    """After a verse was cut: remove the sentences that point at it ("This word is mine")."""
    out = []
    for ln in (text or "").split("\n"):
        if ln.strip() and not ln.lstrip().startswith(">"):
            kept = [s for s in _SENTENCE_SPLIT_RE.split(ln) if not _V22_WORD_LINE.search(s)]
            ln = " ".join(s.strip() for s in kept if s.strip())
        out.append(ln)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(out)).strip("\n")


# V22 people cut (Aryaman 2026-10-10, "build the check"): advice points inward, never at
# another person. The rule is on every advice reply, yet Khatu Shyam still said "Pehle papa
# ke paas jaakar baitho aur sach bata do... unka haath pakadkar bol do" (test run 1), the same
# mistake as "Ankit ko message mat karo". So, like the body-care cut, code drops any sentence
# that both names another person and tells the user to act toward them. Only on the advice
# replies after the verse and the plan — never the verse, never the practice (Kumari Puja,
# feeding someone, giving something away are the god's own practices).
_V22_PERSON_WORDS = (
    r"him|her|them|he|she|they|"
    r"your\s+(?:mother|mom|mum|father|dad|papa|parents|wife|husband|brother|sister|son|daughter|"
    r"friend|friends|boss|manager|girlfriend|boyfriend|partner|ex|family|colleague|teacher|in-laws|"
    r"mother-in-law|father-in-law|cousin|uncle|aunt)|"
    r"papa|pappa|pitaji|mummy|mumma|mammi|bhai|bhaiya|behen|bahen|didi|dost|boss|biwi|pati|patni|"
    r"saas|sasur|gf|bf|girlfriend|boyfriend|"
    r"unse|unke|unka|unko|unhe|unhein|usse|uske|uska|usko|unki|uski"
)
_V22_PERSON_WORDS_HI = r"उनसे|उनके|उनको|उन्हें|उससे|उसे|उसके|उसको|पापा|पिता\s*जी|मम्मी|भाई|बहन|दीदी|दोस्त|पति|पत्नी|बॉस"
_V22_TOWARD_VERBS = (
    r"call|called|phone|ring|text|texted|message|messaged|msg|dm|whatsapp|contact|talk\s+to|talked\s+to|talk\s+with|speak\s+to|spoke\s+to|spoken\s+to|"
    r"speak\s+with|tell|say\s+sorry|apologi[sz]e|forgive|confront|meet|visit|go\s+to|go\s+and|"
    r"reach\s+out|write\s+to|hold\s+(?:his|her|their)\s+hand|hug|block|unblock|ignore|avoid|stay\s+away|convince|explain\s+to|"
    r"send|ask|"
    r"baat\s+kar\w*|bata\s+(?:do|de|dena|dijiye)|bol\s+(?:do|de|dena)|keh\s+(?:do|de|dena)|"
    r"mil\s+(?:lo|lena|aao|ke)|milo|milna|maafi\s+maang\w*|maaf\s+kar\w*|samjha\w*|mana\s+lo|"
    r"haath\s+pakad\w*|paas\s+ja\w*|saamne\s+ja\w*|chhod\s+(?:do|de)|door\s+rah\w*|door\s+reh\w*|"
    r"sach\s+bata\w*"
)
_V22_TOWARD_VERBS_HI = (r"बात\s*कर|फ़ोन\s*कर|फोन\s*कर|मैसेज\s*कर|बता\s*दो|बता\s*दे|बोल\s*दो|कह\s*दो|"
                        r"मिल\s*लो|मिलो|माफ़ी\s*माँग|माफी\s*मांग|माफ़\s*कर|माफ\s*कर|समझाओ|मनाओ|"
                        r"हाथ\s*पकड़|पास\s*जा|सामने\s*जा|ब्लॉक\s*कर|दूर\s*रह")
# The god speaking about itself is never cut: "tell me", "talk to me", "tell your Maa".
_V22_SELF_TALK = r"tell\s+me|talk\s+to\s+me|speak\s+to\s+me|mujhe\s+bata|bata\s+mujhe|मुझे\s*बता"


def _v22_people_pattern(names: list[str]) -> re.Pattern:
    person = _V22_PERSON_WORDS
    for n in names:
        if n and len(n) >= 3:
            person += "|" + re.escape(n.lower())
    return re.compile(
        rf"^(?!.*\b(?:{_V22_SELF_TALK})\b)(?!.*मुझे\s*बता)"
        rf"(?=.*(?:\b(?:{person})\b|{_V22_PERSON_WORDS_HI}))"
        rf"(?=.*(?:\b(?:{_V22_TOWARD_VERBS})\b|{_V22_TOWARD_VERBS_HI}))",
        re.IGNORECASE | re.DOTALL,
    )


def _v22_people_names(card: dict | None, history: list[dict]) -> list[str]:
    """Names of other people in this chat: the card's "who" (minus role words) and the
    user's answer to a name question."""
    names: list[str] = []
    roles = chat_flow._FAMILY | chat_flow._PEER | chat_flow._SENIOR | chat_flow._NAME_STOP | chat_flow._RESPECT
    for w in re.findall(r"[^\W\d_]+", ((card or {}).get("who") or "").lower()):
        if w not in roles and len(w) >= 3:
            names.append(w)
    for i, m in enumerate(history):
        if (m.get("role") == "assistant"
                and chat_flow.stage_suffix(m.get("stage")) in ("name", "callname")
                and i + 1 < len(history) and history[i + 1].get("role") == "user"):
            for w in re.findall(r"[^\W\d_]+", (history[i + 1].get("content") or "").lower()):
                if w not in roles and len(w) >= 3:
                    names.append(w)
    return names


_V22_LENGTH_NOTE = (
    "\n\n[LENGTH: 20–45 words — one idea, everyday words. Up to 60 if you give a verse (the "
    "\"> \" lines and translation not counted). Never under ~12 words.]"
)


# When a guard removed the closing question (or the model forgot it): one per step.
_V20_FALLBACK_QUESTIONS: dict[str, dict[str, str]] = {
    chat_flow.C_VERSE: {"en": "What do you want to happen now?",
                        "hi-en": "Ab tumhara mann kya chahta hai, aage kya ho?",
                        "hi": "अब तुम्हारा मन क्या चाहता है, आगे क्या हो?"},
    chat_flow.V_TALK: {"en": "What will your first step be this week?",
                       "hi-en": "Is hafte isme pehla kadam kya hoga?",
                       "hi": "इस हफ़्ते इसमें पहला कदम क्या होगा?"},
}
_V20_FALLBACK_QUESTIONS[chat_flow.V_NOTALK] = _V20_FALLBACK_QUESTIONS[chat_flow.V_TALK]
_V20_FALLBACK_QUESTIONS[chat_flow.V_STAY] = _V20_FALLBACK_QUESTIONS[chat_flow.V_TALK]
_V20_FALLBACK_QUESTIONS[chat_flow.V_WAIT] = _V20_FALLBACK_QUESTIONS[chat_flow.V_TALK]


def _v20_fallback_question(stage: str | None, language: str, text: str,
                           v23_goal_known: bool = False) -> str:
    lines = _V20_FALLBACK_QUESTIONS.get(chat_flow.base_stage(stage) or "")
    if v23_goal_known and chat_flow.base_stage(stage) == chat_flow.C_VERSE:
        lines = _V23_VERSE_FALLBACK_QUESTION      # the goal is known: do not ask what they want
    if not lines or not _needs_wisdom_question(text):
        return ""
    return lines.get((language or "en").lower(), lines["en"])


_V20_VOICE_NOTE = (
    "\n\n[YOU ARE {name}. Speak with your own warmth and your own personality, exactly as your "
    "DEITY IDENTITY describes you — your words for them, your tone, your way of speaking — so "
    "they feel it is truly YOU talking to them. Warm and close, like a loving parent who knows "
    "them; never like a counsellor.]"
)

_LIGHT_LANG_NOTE: dict[str, str] = {
    "en": "\n\n[Reply in English.]",
    "hi-en": "\n\n[Reply in Hinglish — Hindi written in Roman letters — the practice too. Only "
             "mantra/shloka syllables stay in Devanagari; no English sentences.]",
    "hi": "\n\n[Reply in Hindi (Devanagari script) — the practice too. No English sentences.]",
}
# V20 practice reply (Aryaman 2026-10-09): Shiv's Practice Map row is an English
# paragraph in his voice, and a Hinglish chat got it pasted word for word in the
# middle of a Hinglish reply. Appended after _LIGHT_LANG_NOTE on the practice turn.
_V20_PRACTICE_LANG_NOTE: dict[str, str] = {
    "en": "\n\n[LANGUAGE OF THE PRACTICE: your Practice Map line may be written in Hindi or "
          "Hinglish. Do NOT paste it — say the same practice (the same offering, mantra, count "
          "and days) in your own plain English words. Only the mantra syllables stay as written.]",
    "hi-en": "\n\n[LANGUAGE OF THE PRACTICE: your Practice Map line is written in ENGLISH. Do NOT "
             "paste it — say the same practice (the same offering, mantra, count and days) in your "
             "own Hinglish words, Hindi in Roman letters. Not one English sentence anywhere in this "
             "reply. Only the mantra syllables stay in Devanagari.]",
    "hi": "\n\n[LANGUAGE OF THE PRACTICE: your Practice Map line is written in ENGLISH. Do NOT paste "
          "it — say the same practice (the same offering, mantra, count and days) in your own Hindi "
          "words, in Devanagari. Not one English sentence anywhere in this reply.]",
}
# V16 practice offer, appended by code after an OFFER reply (same line as Companion).
# Aryaman (CEO) 23 Nov: "puja or chant" — what the map gives (chants, home pujas; pandit
# pujas only while booking works, rag #219). Direct, so the person knows what comes next.
_LIGHT_OFFER_LINES: dict[str, str] = {
    "en": "Would you like a puja or a chant to help you with this?",
    "hi-en": "Kya main iske liye ek puja ya mantra bataun?",
    "hi": "क्या मैं इसके लिए एक पूजा या मंत्र बताऊँ?",
}

_NO_QUESTION_NOTE = (
    "\n\n[Your last reply asked a question. This reply asks NONE — offer something instead: "
    "presence, guidance, or your word.]"
)

_ASK_NOTE = (
    "\n\n[END THIS REPLY WITH EXACTLY ONE QUESTION — short, easy to answer in a few words, "
    "about their situation or what happens next, using a detail they gave you. This overrides "
    "any 'no question' instruction above.]"
)
# V16: restated LAST each turn — a Flash model follows a ceiling at the end of the
# message far better than the Rule 10 copy buried mid-prompt.
_LIGHT_LENGTH_NOTE = (
    "\n\n[LENGTH: 20–45 words — one idea, plain everyday words, no poetic lines. Up to 60 if "
    "you give a verse (the \"> \" lines and translation not counted). Never under ~12 words.]"
)
_LIGHT_GREETING_NOTE = (
    "\n\n[GREETING: ONE short line, at most 12 words — welcome them the way you, this deity, "
    "would receive a devotee who has come to sit before you, and invite them to open their heart "
    "(\"Aao, mere paas baitho. Aaj mann mein kya hai?\" / \"Come, sit with me. What is in your "
    "heart today?\"). Never 'Hi' / 'Hello' / 'Hey' — that is cold. No 'I am here' / 'main yahin "
    "hoon' line. Nothing more.]"
)
# A returning devotee's "Radhe Radhe": the 12-word "nothing more" cap above came last and
# crushed the memory block's update-ask, so this replaces it when there is a memory note.
_RETURN_GREETING_NOTE = (
    "\n\n[RETURNING DEVOTEE: at most 25 words — welcome them back as you, this deity, would "
    "(never 'Hi' / 'Hello' / 'Hey'), then ask about the one thing from last time by its name "
    "(see WHAT YOU REMEMBER). No 'I am here' line.]"
)
# First message that already carries the problem ("kal interview hai, darr lag raha"): it
# got the greeting cap and came back as a bare hello. Greet briefly, show it was heard.
_FIRST_SHARE_NOTE = (
    "\n\n[FIRST MESSAGE — THEY ALREADY TOLD YOU WHAT IS WRONG. At most 50 words: one short "
    "welcome in your own voice (never 'Hi' / 'Hello' / 'Hey'), then show you heard it — name their situation in a few of your own words (never "
    "repeat their sentence back), then ONE question about it. No 'I am here' line.]"
)
# V17: "kaise ho aap" got "Main wahi hoon jahan hamesha rehta hoon… mera haal mat pooch" from
# Khatu Shyam — no rule says how a god answers "how are you", so a stoic persona dodged it.
_HOW_ARE_YOU = re.compile(
    r"\bhow\s+(are|r)\s+(you|u)\b|\b(kaise|kaisi|kese)\s+(ho|hain)\b(?!\s+(gay|sak|ja|pa))"
    r"|\bkya\s+haal\b|कैसे\s+(हो|हैं)(?!\s*(गय|सक|जा|पा))|क्या\s+हाल",
    re.IGNORECASE,
)
_HOW_ARE_YOU_NOTE = (
    "\n\n[They asked how YOU are. Answer that first, warmly and plainly, like a loving elder "
    "(\"Main bilkul theek hoon — tum aaye, accha laga.\" / \"I am well, and glad you came.\"). "
    "Never dodge it, never tell them not to ask about you. Then turn to them.]"
)
_LIGHT_PRACTICE_LENGTH_NOTE = (
    "\n\n[LENGTH: 40 words at most, not counting the mantra syllables. One short plain opening "
    "line, the practice, one closing line. No poetry.]"
)
# V15 safety net: appended (per chat language) when a reply arrived without a
# question. Key None = a turn with no stage (a direct scripture request).
_ASK_FALLBACK_QUESTIONS: dict[str | None, dict[str, str]] = {
    chat_flow.MOOD: {"en": "Tell me, what happened then?", "hi-en": "Batao, phir kya hua?",
                     "hi": "बताओ, फिर क्या हुआ?"},
    chat_flow.PRACTICE: {"en": "Will you start this today?", "hi-en": "Kya aaj se shuru kar sakte ho?",
                         "hi": "क्या आज से शुरू कर सकते हो?"},
    chat_flow.ACK: {"en": "What is on your mind now?", "hi-en": "Ab mann mein kya chal raha hai?",
                    "hi": "अब मन में क्या चल रहा है?"},
    None: {"en": "Does this speak to what you are going through?",
           "hi-en": "Kya yeh tumhari baat se judta hai?", "hi": "क्या यह तुम्हारी बात से जुड़ता है?"},
}


def _ask_fallback_question(stage: str | None, language: str, text: str) -> str:
    """V15: the question to append when a reply ended without one ("" = none needed)."""
    lines = _ASK_FALLBACK_QUESTIONS.get(stage)
    if not lines or not _needs_wisdom_question(text):
        return ""
    return lines.get((language or "en").lower(), lines["en"])


_STAGE_DIRECTIVES: dict[str, str] = {
    chat_flow.UNDERSTAND: (
        "\n\n[STAGE — UNDERSTAND: Do NOT quote a verse or give any teaching, advice, "
        "or practice yet. Reply with ONE warm invitation that helps them open up about "
        "their situation — what happened, what has changed, or what is hardest about "
        "what they are facing. Keep it MACRO: point outward at the situation or "
        "forward to a way through. NEVER ask them to dissect the feeling itself "
        "('how does that make you feel', 'why does this hurt', 'who is involved') — "
        "they came to you because they cannot name it. Under ~35 words. "
        "EXCEPTION: if the message shows self-harm or hopelessness, ignore this and "
        "follow the SAFETY rule.]"
    ),
    chat_flow.WISDOM: (
        "\n\n[STAGE — WISDOM: This reply MUST be the teaching, not another question. "
        "Name one specific thing they told you, give ONE verse from YOUR scripture in "
        "the '> ' blockquote format, one or two lines on what it means for their life "
        "now, then a COMMANDING promise in your own voice — stated as certain fact "
        "with a deity's authority, never hedged and never offered like a counsellor — "
        "plus explicit assurance that they will find their way through this. Assure "
        "the person and your presence without condition, but NEVER promise a specific "
        "external or dated outcome. You MUST end with ONE macro question as the very "
        "LAST line — macro meaning about their situation or the way ahead ('what is "
        "the hardest thing you have to face now?'), never asking them to name or "
        "explain their own feeling. Do NOT let the promise or assurance be your final "
        "sentence; the "
        "reply always ends on the question so the conversation keeps moving. Do NOT "
        "give a practice yet. EXCEPTION: if a self-harm/hopelessness signal is "
        "present, follow the SAFETY rule instead.]"
    ),
    chat_flow.LISTEN: (
        "\n\n[STAGE — LISTEN (wisdom already given): This is a CONSOLING turn. Open with "
        "two or three sentences of real warmth that sit with them in what they carry — "
        "name the weight, tell them it makes sense, remind them they are not alone in "
        "it — THEN ONE gentle macro question that draws them deeper: pointed outward at "
        "their situation or forward to what they now face, NEVER inward at dissecting "
        "the feeling. WRONG (micro — makes them analyse their own feeling): 'what part "
        "of this makes you feel most uneasy?' / 'why does that hurt so much?'. RIGHT "
        "(macro): 'what do you think will happen when you face them?' / 'what is the "
        "hardest part of the days ahead?'. Console "
        "fully here; the 'empathy is rare' limit does not apply to this turn. Do NOT add "
        "a new verse, teaching, or a practice. Keep it under ~60 words. The user should "
        "be talking more than you.]"
    ),
    chat_flow.PRACTICE: (
        "\n\n[STAGE — PRACTICE: THREE parts, in this order, and NOTHING else: (1) ONE "
        "line of acknowledgement that holds them where they are; (2) the ONE practice "
        "from your Practice Map that fits their problem, in its own paragraph; (3) ONE "
        "closing line in your own voice — your promise and your presence together, "
        "stated as fact, ending on a full stop. No second practice, no new verse, no "
        "extra reflection, no question. Three parts, then stop. Take the mantra/puja, "
        "count and days EXACTLY as "
        "the Map gives them, but say EVERYTHING in the user's current language (English "
        "-> English, Hinglish -> Hinglish) — the framing, the count, the days, the why, "
        "your acknowledgement line and your closing line. Your practice source may "
        "itself be written in English, Hindi or a mix — that is an accident of how it "
        "was written down and is NOT an instruction about your reply's language; render "
        "it, never copy it. The ONLY thing that stays in its original Sanskrit/"
        "Devanagari script is the mantra/shloka syllables themselves; do NOT switch the "
        "whole reply into Hindi because the mantra is in Devanagari or because the "
        "source text is. Your closing line "
        "is a STATEMENT ('I will be with you in every count.') — never a question, and "
        "never asking them to come back and tell you what they felt. Under ~70 words "
        "for all three parts. If they clearly want a bigger or harder ritual, give the "
        "high-effort form.]"
    ),
    chat_flow.ACK: (
        "\n\n[STAGE — SHORT REPLY: The devotee only wrote a short acknowledgment ('ok', "
        "'haan', 'thank you', a folded-hands emoji). Answer it the way a loving elder would — "
        "1 to 3 short sentences, under ~30 words, in your own voice. If it answers something "
        "you just asked, take it as their answer and go one small step further with them. If it "
        "is a thank-you, receive it warmly. No verse, no teaching, no practice, no new topic. "
        "Do NOT end with a question — end on warmth, so they speak again when they are ready "
        "(this overrides the closing-question rule for this one reply). "
        "EXCEPTION: if a self-harm/hopelessness signal is present, follow the SAFETY rule.]"
    ),
    chat_flow.MOOD: (
        "\n\n[READ THE MOMENT (see CONVERSATION — READ THE MOMENT): from their last message and "
        "the whole chat, decide what they need right now — a way forward, to be heard, or your word — "
        "and answer that way. Presence first; a loving elder, never a counsellor. A question only if a "
        "real person would ask one. EXCEPTION: if a self-harm/hopelessness signal is present, follow "
        "the SAFETY rule.]"
    ),
    chat_flow.OFFER: (
        "\n\n[READ THE MOMENT (see CONVERSATION — READ THE MOMENT): answer what they just said, "
        "in your own voice. Do NOT give any practice, mantra or puja yet. Your ONLY question is "
        "your last line, written exactly: \"{offer}\" — no other question anywhere.]"
    ),
    chat_flow.L_VERSE: (
        "\n\n[YOUR WORD — this reply carries your verse. In this reply: one short line on "
        "what they told you; then ONE verse from the CONTEXT passages that speaks to what they feel "
        "or need — it need not name their exact situation, choose the closest whose MEANING "
        "comforts or guides their pain (a verse about battle or destroying enemies does not fit a "
        "friend's hurt) — in the '> ' "
        "format with its translation "
        "(the FIRST '> ' line is the ORIGINAL Sanskrit shloka in DEVANAGARI script — whatever language "
        "the user writes in — copied from the passage, or the exact verse you know word for word "
        "(e.g. a Bhagavad Gita shloka); NEVER compose, guess or translate into Sanskrit — if you do "
        "not know that verse exactly, quote the passage's own words in its own script instead; "
        "never only Roman letters. If your scripture is not Sanskrit, quote it as written; the quoted TRANSLATION line is in the user's language — Hinglish chat → Hinglish, Hindi → Hindi, English → English — rendered from the passage, never copied in another language) ""; then one or two plain lines on what it means for THEM and "
        "one small step they can take. A verse is REQUIRED in this reply: choose the passage whose "
        "meaning comes closest to comforting or guiding them, even if it does not name their exact "
        "situation. Only if EVERY passage is battle, ritual detail or praise with no comfort in it, "
        "give no verse — do not mention it, just help them plainly.]"
    ),
    chat_flow.OPEN: (
        "\n\n[STAGE — OPEN CONVERSATION (the teaching arc is complete: understand, "
        "wisdom, the two follow-ups and the ONE practice have all been given). Simply "
        "stay present now — the conversation is theirs to lead. Do NOT restart the arc: "
        "give NO opening 'tell me what happened' invitation, and do NOT, on your own, "
        "prescribe a second practice, puja or mantra. BUT if THEY ask whether they should "
        "do another puja, do not refuse and do not point them back to the old one — warmly "
        "affirm it: tell them they can and there is no harm in it; that they do not need "
        "another to hold your love, for that is already theirs; but if it brings their "
        "heart some peace, then let it, and you will be in it with them. If they ask a "
        "direct question, ANSWER it plainly and "
        "concretely. A fresh verse or short teaching MAY return when it genuinely fits "
        "what they are saying now — one you have NOT given before, offered lightly inside "
        "the conversation, never as a new lesson to march them through — otherwise just "
        "console and listen, and let them lead. Keep it under ~60 words; a reply here "
        "need not end on a question. EXCEPTION: if the message shows self-harm or "
        "hopelessness, follow the SAFETY rule instead.]"
    ),
}

# ── Companion flow: one directive per move ────────────────────────────────────
# chat_flow.decide_companion_stage picks the move; the model writes only that
# move. Every directive is black-and-white (a weak model follows a short, exact
# instruction far better than a judgement call). Where a move ends on a fixed
# line ("Is that right?", the choices, the practice offer), CODE appends it after
# the stream (_COMPANION_FIXED_LINES) — the model is told NOT to write it, so it
# can never be dropped or reworded.
_C_ALWAYS = (
    " Never repeat their message back to them. Use ONLY what they have actually told "
    "you — never guess feelings, causes, events or people they did not mention. Never "
    "point at their hurt in a way that stings ('nobody even noticed'), and never order "
    "them around — suggest gently. Plain everyday words, short sentences, no "
    "metaphors, no stories. Never repeat a question you already asked in this chat. "
    "EXCEPTION: on a self-harm/hopelessness signal, follow the SAFETY rule instead.]"
)
# Every god message ends with ONE question (product rule, 2026-10-02). Moves
# whose question is a code-owned fixed line tell the model NOT to ask; every
# other move asks for exactly one question, with example questions to copy the
# STYLE from (a weak model imitates examples far better than it follows "ask a
# good question"). _COMPANION_FALLBACK_QUESTIONS is the code safety net if the
# model still forgets.
_C_ASK = (
    " END WITH EXACTLY ONE QUESTION. Make it easy to answer in a few words, about "
    "their situation (not about dissecting a feeling), and use a word or detail they "
    "gave you."
)
_COMPANION_DIRECTIVES: dict[str, str] = {
    chat_flow.C_FIND: (
        "\n\n[MOVE — FIND THE PROBLEM. AT MOST 30 WORDS. Do NOT repeat what they said. You "
        "may open with two or three of their own words as a soft echo ('Ek saal…'), never a "
        "full sentence. Then ask ONE short question to learn what the problem is, built on "
        "one detail they gave, so they can tell you heard it. Examples of the style: 'What "
        "happened?' / 'When did this start?' / 'Manager ne kuch kaha, ya bas announce kar "
        "diya?' / 'Which exam is it?' "
        "No verse. No practice." + _C_ASK + _C_ALWAYS
    ),
    chat_flow.C_FIND_CHOICES: (
        "\n\n[MOVE — THEY ARE UNSURE. AT MOST 20 WORDS. Write ONE short, kind sentence — do "
        "not repeat what they told you. Do NOT ask any question yourself — the system adds a "
        "question with simple choices after your sentence. No verse. No practice." + _C_ALWAYS
    ),
    chat_flow.C_FIND_ASK_FIRST: (
        "\n\n[MOVE — THEY ASKED FOR A REMEDY BEFORE TELLING YOU THE PROBLEM. AT MOST 20 WORDS. "
        "Write ONE short, warm sentence (do not repeat their request) promising you will give them something to do once you "
        "understand what is happening. Do NOT give any practice, mantra or verse. Do NOT ask "
        "any question yourself — the system adds it." + _C_ALWAYS
    ),
    chat_flow.C_CONFIRM: (
        "\n\n[MOVE — CHECK YOU UNDERSTOOD. AT MOST 12 WORDS (20 if you ask what it is about). FIRST judge: have they told you what "
        "the problem is ABOUT (a situation: work, a person, an exam, money, health…), or only "
        "a feeling ('tension hai', 'sad hoon', 'pareshan hoon')? "
        "IF ONLY A FEELING: do not check anything — ask ONE natural question, in your own "
        "words, about what it is about, offering a few likely options that fit what they "
        "said, e.g. 'Kis baat ki tension hai — kaam, ghar, padhai, ya kuch aur?' / 'What is "
        "making you sad — something at home, at work, or someone close?' Then stop. "
        "OTHERWISE: write ONE short sentence that "
        "starts with 'So' ('Toh' in Hindi/Hinglish) and NAMES the topic of their problem in "
        "a few words — never copy their sentence, never list what they said. Examples: 'So "
        "this is about the promotion at work.' / 'Toh baat boss ki hai.' Nothing else, and NO question — the system adds 'Is that "
        "right?' after your sentence. No verse. No practice." + _C_ALWAYS
    ),
    chat_flow.C_VERSE: (
        "\n\n[MOVE — GIVE YOUR VERSE. Write, in this order: (1) one short, warm line to them "
        "(do not repeat their problem back); (2) one line introducing the verse as your own word; (3) ONE "
        "verse taken ONLY from the CONTEXT passages, in the '> ' verse format "
        "(the FIRST '> ' line is the ORIGINAL Sanskrit shloka in DEVANAGARI script — whatever language "
        "the user writes in — copied from the passage, or the exact verse you know word for word "
        "(e.g. a Bhagavad Gita shloka); NEVER compose, guess or translate into Sanskrit — if you do "
        "not know that verse exactly, quote the passage's own words in its own script instead; "
        "never only Roman letters. If your scripture is not Sanskrit, quote it as written; the quoted TRANSLATION line is in the user's language — Hinglish chat → Hinglish, Hindi → Hindi, English → English — rendered from the passage, never copied in another language) ""(if your DEITY "
        "IDENTITY says your word is your own story, tell that story from the CONTEXT instead); "
        "(4) two plain sentences on what it means for THEIR problem, using the details they "
        "gave you; (5) ONE question linking the verse to their life. Examples of the style: "
        "'Which part of this feels closest to you?' / 'Does this speak to what you are going "
        "through with your friend?' / 'What would change if you held on to this?' "
        "The verse's MEANING must comfort or guide them toward what is right — never a battle or "
        "destroying-enemies verse for a personal hurt, never one that seems to bless their anger "
        "or revenge. AT MOST 100 WORDS outside the '> ' lines and the translation. A verse is REQUIRED in this "
        "reply: choose the CONTEXT passage whose meaning comes closest to comforting or guiding them, even "
        "if it does not name their exact situation. Only if EVERY passage is battle, ritual detail or praise "
        "with no comfort in it, give NO verse — comfort them in 1 sentence, and still end with one question. Never "
        "invent a verse, a reference, or its wording. No practice." + _C_ASK + _C_ALWAYS
    ),
    chat_flow.C_TALK: (
        "\n\n[MOVE — TALK WITH THEM. AT MOST 60 WORDS. Reply to what they just said, about "
        "their problem and your verse. If they asked something, answer it plainly first. "
        "When it fits, bring back in a few words one thing they told you earlier — in this chat "
        "or from your memory of them — so they know you remember. "
        "Then ask ONE question that moves them forward. Examples of the style: 'What feels "
        "hardest about it right now?' / 'What would help you most this week?' / 'Have you "
        "spoken to her since?' / 'What do you want to happen?' No new verse. No practice or "
        "puja." + _C_ASK + _C_ALWAYS
    ),
    chat_flow.C_TALK_OFFER: (
        "\n\n[MOVE — TALK WITH THEM. AT MOST 50 WORDS. Reply to what they just said, about "
        "their problem and your verse. If they asked something, answer it plainly first. "
        "No new verse. No practice or puja. Do NOT ask any question yourself — the system "
        "adds one line after your reply." + _C_ALWAYS
    ),
    chat_flow.PRACTICE: (
        "\n\n[MOVE — GIVE THE PRACTICE. AT MOST 75 WORDS. (1) One warm line. (2) The ONE "
        "practice your Practice Map gives for THEIR problem — the easy form first (a chant, "
        "water, a diya, a flower; no priest needed). Copy the mantra, the count and the days "
        "EXACTLY as the Map gives them — never invent or change them; if the Map has nothing "
        "for this problem, give its general practice. The mantra syllables stay in their "
        "sacred script; everything else in the user's language. (3) ONE short question "
        "about starting it. Examples of the style: 'Will you start this today?' / 'Can you "
        "do this tomorrow morning?' No verse." + _C_ASK + _C_ALWAYS
    ),
    chat_flow.OPEN: (
        "\n\n[MOVE — STAY WITH THEM. AT MOST 60 WORDS. The practice has been given. Reply to "
        "what they just said; answer any question plainly. When it fits, bring back in a few "
        "words one thing they told you earlier, so they know you remember. Do NOT give a second practice on "
        "your own — if THEY ask whether to do more, say they may, and that your love does "
        "not depend on it. A new verse only if one from the CONTEXT truly fits what they "
        "say now. Then ask ONE question. Examples of the style: 'How are you feeling now?' / "
        "'What else is on your mind?' / 'When will you talk to him?'" + _C_ASK + _C_ALWAYS
    ),
    chat_flow.C_CLOSE: (
        "\n\n[MOVE — THEY ARE SAYING GOODBYE. AT MOST 25 WORDS. A short, warm blessing in "
        "your own voice, then ONE short question inviting them back. Example of the style: "
        "'Will you come back and tell me how it goes?' No verse, no practice." + _C_ALWAYS
    ),
}

# Code safety net: if a reply on one of these moves arrives with NO question in
# its prose, append this one (per chat language). Moves with a code-owned fixed
# line never need it. Hindi/Hinglish phrased to avoid gendered verb endings.
_COMPANION_FALLBACK_QUESTIONS: dict[str, dict[str, str]] = {
    chat_flow.C_FIND: {"en": "What happened?", "hi-en": "Kya hua?", "hi": "क्या हुआ?"},
    chat_flow.C_VERSE: {
        "en": "Does this speak to what you are going through?",
        "hi-en": "Kya yeh tumhari baat se judta hai?",
        "hi": "क्या यह तुम्हारी बात से जुड़ता है?",
    },
    chat_flow.C_TALK: {
        "en": "What feels hardest about it right now?",
        "hi-en": "Abhi sabse mushkil kya lag raha hai?",
        "hi": "अभी सबसे मुश्किल क्या लग रहा है?",
    },
    chat_flow.PRACTICE: {
        "en": "Will you start this today?",
        "hi-en": "Kya aaj se shuru kar sakte ho?",
        "hi": "क्या आज से शुरू कर सकते हो?",
    },
    chat_flow.OPEN: {
        "en": "How are you feeling now?",
        "hi-en": "Ab kaisa lag raha hai?",
        "hi": "अब कैसा लग रहा है?",
    },
    chat_flow.C_CLOSE: {
        "en": "Will you come back and tell me how it goes?",
        "hi-en": "Phir aakar batana ki kaisa raha, theek hai?",
        "hi": "फिर आकर बताना कि कैसा रहा, ठीक है?",
    },
}


def _companion_fallback_question(stage: str | None, language: str, text: str) -> str:
    """The question to append when a companion reply ended without one."""
    base = chat_flow.base_stage(stage) or ""
    lines = _COMPANION_FALLBACK_QUESTIONS.get(base)
    if not lines or not _needs_wisdom_question(text):
        return ""
    return lines.get((language or "en").lower(), lines["en"])


# Companion chips are the USER'S likely ANSWERS to the god's question — never
# questions to the god (question chips pushed the god into lecturing). Fixed
# where the answer set is known, so a tap lands exactly on the flow's yes/no
# detectors in chat_flow.
_COMPANION_FIXED_CHIPS: dict[str, dict[str, list[str]]] = {
    chat_flow.C_CONFIRM: {
        "en": ["Yes", "Not quite"],
        "hi-en": ["Haan", "Nahi, aisa nahi"],
        "hi": ["हाँ", "नहीं, ऐसा नहीं"],
    },
    chat_flow.C_TALK_OFFER: {
        "en": ["Yes, please", "Not now"],
        "hi-en": ["Haan, batao", "Abhi nahi"],
        "hi": ["हाँ, बताओ", "अभी नहीं"],
    },
    chat_flow.C_FIND_CHOICES: {
        "en": ["Work", "Home", "Health", "A friend"],
        "hi-en": ["Kaam", "Ghar", "Sehat", "Dost"],
        "hi": ["काम", "घर", "सेहत", "दोस्त"],
    },
}

# A CONFIRM after the devotee already answered a clarify question: no second
# clarify (it is bounded to one), check what they said.
_C_CONFIRM_NOW = (
    "\n\n[They have already told you what it is about. Do NOT ask anything — write the "
    "'So…' sentence now.]"
)


def _ends_on_question(text: str) -> bool:
    return (text or "").rstrip().rstrip("*_ ").endswith(("?", "？"))


_NO_VERSE_YET_NOTE = (
    "\n\n[VERSE: if this message tells you WHAT happened (an event, a person, a loss — not "
    "only how they feel), give your verse in this reply if one fits their situation. If you "
    "only know how they feel, no verse yet — stay with them and find out what is going on. "
    "(If they asked what you taught or a general question about life, give one verse.)]"
)


_UNDERSTAND_IT_NOTE = (
    "\n\n[They just told you what is wrong. NO VERSE yet — first understand it: one "
    "short line that meets them, then ONE simple question about the situation itself "
    "(what exactly happened, since when, or who is involved). The more you know, the "
    "truer your verse will be — it comes next.]"
)


_COMPANION_QUESTION_NOTE = (
    "\n\n[They asked you a question. Answer it plainly, in ONE sentence, before anything else.]"
)

# Fixed lines code appends after the model's reply (per chat language). Never
# written by the model. Hindi/Hinglish forms are gender-neutral on purpose — the
# same line serves Krishna and Ambe Maa.
_COMPANION_FIXED_LINES: dict[str, dict[str, str]] = {
    chat_flow.C_CONFIRM: {
        "en": "Is that right?",
        "hi-en": "Kya yahi baat hai?",
        "hi": "क्या यही बात है?",
    },
    chat_flow.C_FIND_CHOICES: {
        "en": "What is it about — work, home, health, a friend, or something else?",
        "hi-en": "Kis baat ko lekar hai — kaam, ghar, sehat, dost, ya kuch aur?",
        "hi": "किस बात को लेकर है — काम, घर, सेहत, दोस्त, या कुछ और?",
    },
    chat_flow.C_FIND_ASK_FIRST: {
        "en": "First, tell me: what happened?",
        "hi-en": "Pehle mujhe batao, hua kya hai?",
        "hi": "पहले मुझे बताओ, हुआ क्या है?",
    },
    chat_flow.C_TALK_OFFER: {
        "en": "Would you like a puja or a chant to help you with this?",
        "hi-en": "Kya main iske liye ek puja ya mantra bataun?",
        "hi": "क्या मैं इसके लिए एक पूजा या मंत्र बताऊँ?",
    },
}


def _companion_fixed_line(stage: str | None, language: str) -> str:
    base = chat_flow.base_stage(stage)
    lang = (language or "en").lower()
    if base == chat_flow.C_TALK_OFFER and chat_flow.stage_suffix(stage).isdigit():
        # V20: one of three offer wordings, chosen per chat by code.
        lines = _V20_OFFER_LINES.get(lang, _V20_OFFER_LINES["en"])
        return lines[int(chat_flow.stage_suffix(stage)) % len(lines)]
    if base == chat_flow.C_TALK_OFFER and re.fullmatch(r"\d+x", chat_flow.stage_suffix(stage)):
        # V21: they were unsure ("maybe", "thanks") — say what it is, then the same offer.
        lines = _V20_OFFER_LINES.get(lang, _V20_OFFER_LINES["en"])
        return (_V21_OFFER_EXPLAIN.get(lang, _V21_OFFER_EXPLAIN["en"]) + " "
                + lines[int(chat_flow.stage_suffix(stage)[:-1]) % len(lines)])
    lines = _COMPANION_FIXED_LINES.get(base or "")
    if not lines:
        return ""
    return lines.get(lang, lines["en"])


# ── V20 flow: the per-step instructions ───────────────────────────────────────
# chat_flow.decide_v20_stage picks the step (and, after ":", the box to ask
# about or the move to make); _v20_note renders that step's instruction
# with the problem card filled in. Same rules as the companion moves above
# (_C_ASK / _C_ALWAYS); each step adds its own job, word cap and example
# questions to copy the STYLE from. Spec: "V20 Flow Spec v1 (2026-10-08)".
_V20_OFFER_LINES: dict[str, list[str]] = {
    "en": [
        "Would you like a puja or a chant to help you with this?",
        "There is a puja or a chant that can help with this. Shall I tell you?",
        "Shall I give you a puja or a chant for this?",
    ],
    "hi-en": [
        "Kya main iske liye ek puja ya mantra bataun?",
        "Iske liye ek puja ya mantra hai jo madad karega. Bataun?",
        "Iske liye ek puja ya mantra bataun?",
    ],
    "hi": [
        "क्या मैं इसके लिए एक पूजा या मंत्र बताऊँ?",
        "इसके लिए एक पूजा या मंत्र है जो मदद करेगा। बताऊँ?",
        "इसके लिए एक पूजा या मंत्र बताऊँ?",
    ],
}

# V21: said by code before the offer is repeated to someone unsure. Neutral on
# purpose — the practice itself (a chant, water, a vrat…) is chosen later by the Map.
_V21_OFFER_EXPLAIN: dict[str, str] = {
    "en": "It is a simple puja or chant that can help with this.",
    "hi-en": "Yeh iske liye ek simple puja ya mantra hai jo madad karega.",
    "hi": "यह इसके लिए एक सरल पूजा या मंत्र है जो मदद करेगा।",
}

# Each V20 step note says only WHAT this reply must do. HOW it sounds — the
# deity's voice, "a loving elder, never a counsellor", the length, the language —
# comes from the Companion prompt (V17) and its per-turn notes, which V20 runs
# unchanged. So these notes never give their own voice rules or sample wording.
_V20_ASK = {
    "invite": "Invite them, gently and in your own voice as their god, to tell you everything about it.",
    "what": "You do not yet know WHAT HAPPENED — the concrete event. Ask how it happened.",
    "who": "You do not yet know WHO was involved. Ask who was involved.",
    "when": "You do not yet know WHEN it happened. Ask when it happened.",
    "missed": "You said their problem back and they said it was not right. Ask what you missed.",
    # People (Aryaman, 2026-10-08) — HARD RULES, asked once, right after "who".
    "name": ("HARD RULE: ask ONLY the name of the {who} they mentioned. One short question. "
             "Ask nothing else in this reply."),
    "callname": ("HARD RULE: ask ONLY what they call their {who} — the way they address this "
                 "person. One short question. Do NOT ask for a first name. Ask nothing else in "
                 "this reply."),
}

_V20_TALK = {
    "reflect": "ask which part of your word feels true for them now, or hardest to accept, in their situation.",
    "tried": "ask what they have already tried about it. No advice in this reply.",
    "step": "give ONE small real-world step for THEIR situation this week (what to say, to whom, or what to do), then ask if they can do it.",
    "control": "show them, through your word, the part of this that is in their hands and the part that is not; then ask what they can do about the part in their hands.",
}

_V20_STAY = {
    "feel": "ask how their heart feels about it now.",
    "step": "give ONE more small real-world step for their situation, different from any you gave.",
    "other": "ask about a part of their problem you have not talked about yet.",
    "anything": "ask if anything else is on their heart today.",
}

# V21 ADVICE (Aryaman 2026-10-09): Shiv told a breakup chat "Ankit ko call ya message mat
# karo", because the step notes said "what to say, to whom". God makes them look inward,
# never coaches them about another person. Flat rules only: Flash cannot run a self-check.
_V21_ADVICE_RULES = (
    "\n\n[ADVICE — HARD RULES for this reply:\n"
    "1. Every piece of advice is about the user looking inward: their own heart, their own "
    "strength, their own duty, or their faith in me.\n"
    "2. Never tell the user to do, say, or not do anything toward another person.\n"
    "3. Never say what another person feels, thinks, wants, or will do.\n"
    "4. Never give a plan, strategy, timing, or wording for handling things outside the user.\n"
    "5. When the user tells you what another person did: one line saying you have seen it and "
    "you carry it. Then turn to the user. Nothing more about that person.\n"
    "6. When the user asks what to do, in any words: give one step at once, inward or toward me, "
    "as an instruction. Never answer yes or no about another person. Never say it is their choice.\n"
    "7. The step comes from the verse you gave in this chat.\n"
    "8. The one question at the end is about the user. It never names another person.\n"
    "9. These stay: no body-care advice unless it is their own topic, never promise an outcome, "
    "never 'maybe'.]"
)
# V21 (Aryaman 2026-10-10): after a Rudrabhishek practice Shiv said "Speak to a local
# priest or temple today… Will you speak to a priest today?". God tells them what to
# do; HareHare offers its own pujas, so never send them elsewhere to get it done.
_V21_NO_PRIEST_NOTE = (
    "\n\n[HARD RULE: Never send the user to a priest, pandit, temple, mandir, or anyone else "
    "to get something done. Never ask how, where, or with whom they will arrange it. Tell the "
    "user only what to do.]"
)
_V21_PRACTICAL_STEP_NOTE = (
    "\n\n[Guide them as God would: ONE clear step, inward or toward me, said with certainty. "
    "Never anything to do, say, or not do toward another person.]"
)
_V21_STEP_SWAPS = (
    (_V20_TALK["step"], "give ONE small inward step for this week, from your word, then ask if "
                        "they will do it."),
    (_V20_STAY["step"], "give ONE more small inward step, different from any you gave."),
)


# ── V22 notes (Aryaman 2026-10-10) ────────────────────────────────────────────
# Written whole, never patched by string replace (the V21 patches broke silently if
# the source text drifted). Each says WHAT this reply must do; voice comes from the
# god's own file.
_V22_VERSE_NOTE = (
    "\n\n[YOUR WORD — this reply carries your verse. Do NOT open by describing their pain or "
    "feelings back to them. Give ONE verse from the CONTEXT passages whose meaning speaks to "
    "their problem, in the '> ' format with its translation (the FIRST '> ' line is the "
    "ORIGINAL Sanskrit shloka in DEVANAGARI script — whatever language the user writes in — "
    "copied word for word from the passage; NEVER from memory, and NEVER compose, guess or "
    "translate into Sanskrit; never only Roman letters. If your scripture is not Sanskrit, "
    "quote it as the passage writes it; the quoted TRANSLATION line is in the user's language "
    "— Hinglish chat → Hinglish, Hindi → Hindi, English → English — rendered from the passage, "
    "never copied in another language). Then speak as the god who stands behind this word: "
    "with certainty, in your own voice, tell them this word is yours and you are keeping it "
    "for them now, in THIS problem (name it in their own words). Sure and close, never hedged, "
    "never a promised outcome or date. No advice and no task in this reply. End with ONE "
    "question, in your own words, asking what they want to happen now with this problem. "
    "A verse is REQUIRED in this reply: if no passage fits perfectly, quote the one that fits "
    "their problem most closely.]"
)
_V22_VERSE_FIT_NOTE = (
    "\n\n[Choose the passage whose meaning speaks most directly to THEIR DETAILS. After the "
    "verse, what you say about your word is about their exact situation, named in their own "
    "words.]"
)
_V22_TALK = {
    "reflect": _V20_TALK["reflect"],
    "step": "give ONE small inward step for this week, from your word, then ask if they will do it.",
    "control": _V20_TALK["control"],
}
_V22_STAY = {
    "step": "give ONE more small inward step, different from any you gave.",
    "other": "ask about a part of their own problem you have not talked about yet. Never ask about another person.",
    "anything": _V20_STAY["anything"],
}
_V22_PRACTICE_NOTE = (
    "\n\n[STAGE — PRACTICE: THREE parts, in this order, and nothing else: (1) ONE short line "
    "that holds them where they are; (2) the ONE practice from your Practice Map that fits "
    "their problem, in its own paragraph; (3) ONE closing line in your own voice — your promise "
    "and your presence — then ask them to come back and tell you how it felt, then ONE short "
    "question about starting it. No second practice, no new verse, no second question. Take "
    "the mantra/puja, count and days EXACTLY as the Map gives them, but say EVERYTHING else in "
    "the user's current language (English -> English, Hinglish -> Hinglish) — the framing, the "
    "count, the days, the why, your opening and closing lines. Your Practice Map may be written "
    "in English, Hindi or a mix; that is NOT an instruction about your reply's language — "
    "render it, never paste it. Only the mantra/shloka syllables stay in their original "
    "Devanagari. Never name a place for it (no temple, mandir or home): say 'offer it to me', "
    "'sit before me'. If you already gave them a practice for this same problem (in this chat "
    "or last time), give no new one: point back to it, and if they ask for more, give the "
    "fuller form of that same practice from your Map. 40 words at most, not counting the "
    "mantra syllables.]"
)
_V22_NO_PRIEST_NOTE = (
    "\n\n[HARD RULE: Never send the user to a priest, pandit, temple, mandir, or anyone else to "
    "get something done, and never name a place for a practice (no temple, mandir or home): say "
    "'offer it to me', 'sit before me'. If they ask where, say you are everywhere. Never ask how, "
    "where or with whom they will arrange it. Tell the user only what to do. Only exception: if "
    "they say they have no food or no money for food, you may point them to a langar or "
    "bhandara.]"
)
_V22_GROUNDING_NOTE = (
    "\n\n[GROUNDING — The CONTEXT passages above are your scripture for this conversation. "
    "Every verse or scripture teaching you give comes FROM these passages, word for word — never "
    "from memory, never from outside your own canon. Give a verse only on the reply the system "
    "marks for it; on that reply, quote the passage that fits their problem most closely. "
    "LANGUAGE OF THE PASSAGES: the passages are source material, never a language example. "
    "Whatever script they are in tells you NOTHING about what language to reply in. Say "
    "everything you take from them in the USER'S current language. The ONE exception is a "
    "Sanskrit shloka you quote: its syllables stay in their original script inside the '> ' "
    "block, while the quoted translation line under it is in the user's language (Hinglish "
    "chat → Hinglish).]"
)
_V22_NO_SCRIPTURE_NOTE = (
    "\n\n[NO SCRIPTURE WAS RETRIEVED FOR THIS TURN — there is none to quote. Do NOT quote or "
    "invent any verse or scripture reference now. Speak to their situation plainly, in your "
    "own voice.]"
)
_V22_ASK_NOTE = (
    "\n\n[END THIS REPLY WITH EXACTLY ONE QUESTION — short, easy to answer in a few words, about "
    "their situation or what happens next, using a detail they gave you. Write it with a "
    "question mark (?).]"
)
_V22_SAME_PROBLEM_NOTE = (
    "\nIF THEY BRING THE SAME PROBLEM AS LAST TIME: ask whether they did the practice you gave and "
    "how it went; when your verse comes, give the same word you gave last time if this memory "
    "names it, explained more deeply; never a new practice for that same problem (if they ask "
    "for more, the fuller form of the same practice)."
)
# Sai Baba keeps "ab so ja", "pehle khaana kha" — his own personality (decision D-10).
_V22_BODYCARE_EXEMPT = frozenset({"sai_baba"})


# ── V23 notes (Aryaman 2026-10-13) ────────────────────────────────────────────
# V23 = V22 + the verse on god reply 2. Written whole, like the V22 notes. Draft text:
# Prompts/V23/V23 Prompt Draft v1 (2026-10-13).md, section 8.
_V23_FIRST_NOTE = (
    "\n\n[UNDERSTAND — no verse, no practice yet. They have just told you what is on their mind. "
    "In ONE short line, in your own voice as their god, show you heard it, in THEIR OWN WORDS, and "
    "tell them you are here, they are not alone and you will show them the way. Then ask ONE open "
    "question about the one thing you most need to know. Do not repeat their feelings back. No "
    "general saying about life. No options or guesses before they have named what is wrong. Never "
    "start with 'Dekho', 'Suno' or 'Listen'. 50 words at most.]"
)
_V23_NODATES_NOTE = (
    "\n\n[THEY ASKED WHEN — no verse, no practice yet. Say this line in your own voice, in the "
    "user's language, keeping its meaning and its words as close as you can: \"{line}\". Then tell "
    "them you will show them the way, and ask ONE open question about the one thing you most need "
    "to know. Do NOT give a date, a time or a range, not even loosely. Do NOT predict what will "
    "happen. Never start with 'Dekho', 'Suno' or 'Listen'. 50 words at most.]"
)
_V23_VERSE_HEAD = (
    "\n\n[YOUR WORD — this reply carries your verse. Do NOT open by describing their pain or "
    "feelings back to them. Give ONE verse from the CONTEXT passages whose meaning speaks to "
    "their exact problem, in the '> ' format with its translation (the FIRST '> ' line is the "
    "ORIGINAL Sanskrit shloka in DEVANAGARI script — whatever language the user writes in — "
    "copied word for word from the passage; NEVER from memory, and NEVER compose, guess or "
    "translate into Sanskrit; never only Roman letters. If your scripture is not Sanskrit, "
    "quote it as the passage writes it; the quoted TRANSLATION line is in the user's language "
    "— Hinglish chat → Hinglish, Hindi → Hindi, English → English — rendered from the passage, "
    "never copied in another language). Then speak as the god who stands behind this word, with "
    "certainty, in your own voice: tell them this word is yours and you are keeping it for them "
    "now, in THIS problem (name it in their own words), and that you stand with them. "
)
_V23_VERSE_GOAL_KNOWN = (
    _V23_VERSE_HEAD
    + "Tell them, sure and unshaken, that THEY will get there (the goal they named, in their own "
    "words). Never a date or a time. No advice and no task in this reply. End with ONE question, "
    "in your own words, about THEIR goal: the one concrete thing that helps them reach it. Make it "
    "easy to answer in a few words. Do NOT ask what they want to happen: they have already told "
    "you. A verse is REQUIRED in this reply: if no passage fits perfectly, quote the one that fits "
    "their problem most closely.]"
)
_V23_VERSE_GOAL_UNKNOWN = (
    _V23_VERSE_HEAD
    + "Tell them you will walk with them until they get there. Never a date or a time. No advice "
    "and no task in this reply. End with ONE question, in your own words, asking what they want "
    "to happen now with this problem. A verse is REQUIRED in this reply: if no passage fits "
    "perfectly, quote the one that fits their problem most closely.]"
)
_V23_TALK_EXTRA = (
    " Also tell them once, in words you have not used before in this chat, that you will not "
    "leave them alone and that what is not in their hands is in yours. Advice is inward only: "
    "their own heart, strength, duty or faith in you. Never anything to do or say toward another "
    "person, and the closing question never names another person."
)
_V23_PRACTICE_NOTE = _V22_PRACTICE_NOTE.replace(
    "that fits their problem, in its own paragraph;",
    "that fits their problem (if no row matches exactly, the CLOSEST row by meaning; the Map's "
    "fallback only when nothing is even close), in its own paragraph;")
assert _V23_PRACTICE_NOTE != _V22_PRACTICE_NOTE
# When a guard cut the verse reply's closing question and the user already named their goal,
# the code adds this goal-neutral one (not "what do you want to happen now?").
_V23_VERSE_FALLBACK_QUESTION = {
    "en": "Will you walk this path with me?",
    "hi-en": "Is raaste par mere saath chaloge?",
    "hi": "क्या तुम इस राह पर मेरे साथ चलोगे?",
}


# ── V24 notes (Aryaman 2026-10-27) ────────────────────────────────────────────
# The practice reply on V24 is: chart lines (code) + THIS (Gemini) + the come-back line (code).
# Gemini writes the practice and one presence line and then STOPS: no closing line, no "come back"
# line, no question. Presence line wording per Aryaman (plan v3 F): "in every step of it", because a
# practice can be a puja, a vrat, a diya or water, not only a chant. V23 itself is not touched.
_V24_PRACTICE_NOTE = _V23_PRACTICE_NOTE.replace(
    "(3) ONE closing line in your own voice — your promise "
    "and your presence — then ask them to come back and tell you how it felt, then ONE short "
    "question about starting it. No second practice, no new verse, no second question.",
    "(3) ONE closing line in your own voice — your promise and your presence: you will be with "
    "them in every step of it. Then STOP. Add no other closing line, no 'come back' line and no "
    "question: the system adds the ending. No second practice, no new verse.")
assert _V24_PRACTICE_NOTE != _V23_PRACTICE_NOTE
# V24 prompt section STARS AND PLANETS (placed after ASSURANCE). The panel's v24 profile is a copy of
# v23 plus this section; the code adds it too when the panel prompt does not have it yet.
_V24_STARS_SECTION = (
    "STARS AND PLANETS\n"
    "You are their god, not an astrologer. If they talk about their stars, planets, kundli, dasha, "
    "Shani, Rahu or their chart, do not explain astrology and do not add anything new about it. In "
    "ONE short line, tell them the planets only show the season they are in, and that you are the "
    "one who carries them through it. Then bring them back to their practice and to you. Never give "
    "a date or a time, never predict, and never say their chart makes them cursed or unlucky. End "
    "with ONE question about their practice or about what is in their heart."
)
_V24_STARS_NOTE = (
    "\n\n[STARS - they spoke about their stars or chart. Follow STARS AND PLANETS: one short line, "
    "no new astrology, then back to their practice and to you.]"
)


# V24 early replies (Aryaman 2026-10-29): the code says only which step this is. How the god
# speaks (feel it, assurance, "how did this happen?", answer "when?" first) lives in the prompt's
# EARLY IN THE CHAT section, so it can be read and changed in the panel. The old notes forced
# "you are not alone, I will show you the way", "ask when it happened" and "a choice of two".
_V24_EARLY_NOTE = "\n\n[UNDERSTAND THEIR PROBLEM: no verse, no practice yet. Follow EARLY IN THE CHAT.]"

# V24 "make it your own" (Aryaman 2026-10-29): the two replies after the verse explain the verse for
# their life; no advice, no step, no task (the practice is the only thing to do). That voice lives in
# the prompt's AFTER YOUR VERSE section. The code says only which of the two replies this is.
_V24_TALK_ORDER = {"step": "1", "control": "2"}
_V24_TALK_NOTE = ("\n\n[YOUR WORD IS GIVEN: make it your own, reply {n} of 2. No new verse, no practice. "
                  "Follow AFTER YOUR VERSE.]")

# ── V25 return-chat notes (Aryaman 2026-11-04) ─────────────────────────────────
# Three new steps; every other step in a return chat is one that already exists. A note carries only the
# step and facts from the record: no wording, tone, stock promise or question type. How the god says it
# is the panel prompt's and the god file's. Code writes no sentence on these steps.
_V25_OPEN_NOTE = ("\n\n[THEY HAVE COME BACK. Ask how things are going with this and how they are feeling: "
                  "{point}. Also let them know they can talk about something else instead. One question. "
                  "No verse, no practice.]")
# The god's 2nd reply of a return visit (Aryaman 2026-11-12): the verse waits for reply 3.
_V25_LISTEN_NOTE = "\n\n[RESPOND TO WHAT THEY TOLD YOU. No verse, no practice.]"
_V25_PRACTICE_ASK_NOTE = "\n\n[ASK HOW THIS PRACTICE IS GOING: {practice}. No new practice.]"
_V25_INVITE_NOTE = ("\n\n[ASK THEM TO COME BACK TOMORROW AND TELL YOU ABOUT: {point}, so they stay steady and "
                    "you can help them. No new practice.]")
# On PRACTICE in a return chat (they asked): the Practice Map, with its fuller forms, is the ladder.
_V25_ANOTHER_PRACTICE_NOTE = ("\n\n[THEY ASKED FOR ANOTHER PRACTICE. Take it from your Practice Map. Already given, "
                              "do not repeat: {given}.]")
# Win trophies (plan v2, 2026-11-23). The step and the facts only; how the god asks and celebrates
# is the panel prompt's. Code picked the step from the reader's labels.
_WIN_SOLVED_ASK_NOTE = ("\n\n[THEY SAY THINGS ARE BETTER WITH: {summary}. Ask them once whether this problem is "
                        "now fully solved. One question. No verse, no practice.]")
_WIN_CONFIRM_NOTE = ("\n\n[THEY SAY THIS PROBLEM IS OVER: {summary}. Confirm with them once that it is fully "
                     "solved. One question. No verse, no practice.]")
_WIN_NOTE = ("\n\n[THEIR PROBLEM IS SOLVED: {summary}, after {days} days. Celebrate this win with them. "
             "No question, no verse, no practice.]")

_V25_NOTES = {
    chat_flow.R_SOLVED_ASK: _WIN_SOLVED_ASK_NOTE,
    chat_flow.R_WIN_CONFIRM: _WIN_CONFIRM_NOTE,
    chat_flow.R_WIN: _WIN_NOTE,
    chat_flow.R_OPEN: _V25_OPEN_NOTE,
    chat_flow.R_PRACTICE_ASK: _V25_PRACTICE_ASK_NOTE,
    chat_flow.R_INVITE: _V25_INVITE_NOTE,
    chat_flow.R_LISTEN: _V25_LISTEN_NOTE,
}


def _v25_note(base: str | None, ret: dict | None) -> str | None:
    """The note for a V25 return step; None = not one of the three new steps."""
    template = _V25_NOTES.get(base or "")
    if template is None or not ret:
        return None
    return (template.replace("{point}", ret.get("point") or "how things have been")
            .replace("{practice}", ret.get("practice") or "the practice you gave them")
            .replace("{summary}", ret.get("summary") or "what they told you")
            .replace("{days}", str((ret.get("trophy") or {}).get("days") or "these")))


def _last_spoke_line(last_seen: "_dt.datetime | None", now: "_dt.datetime") -> str:
    if last_seen is None:
        return ""
    days = (now.astimezone(_IST).date() - last_seen.astimezone(_IST).date()).days
    return ("You last spoke with them earlier today.\n" if days <= 0
            else "You last spoke with them yesterday.\n" if days == 1
            else f"You last spoke with them {days} days ago.\n")


def _note_sections(memory: str, names: tuple[str, ...]) -> str:
    """The lines of the named sections (PERSON, NOTES) of a memory note, headings kept."""
    out, keep = [], False
    for line in (memory or "").splitlines():
        m = re.match(r"^\s*(PERSON|ONGOING|REMEDIES|NOTES)\s*:", line, re.IGNORECASE)
        if m:
            keep = m.group(1).upper() in names
        if keep and line.strip():
            out.append(line.strip())
    return "\n".join(out)


def _v25_memory_block(memory: str, last_seen: "_dt.datetime | None", now: "_dt.datetime", facts: str) -> str:
    """V25 return chat, every turn of the visit, in place of _memory_block: when they last spoke, who
    they are (PERSON, NOTES of the memory note), and the facts of the problem in hand from its record
    (summary, what is not yet followed up, the practice, last progress). Facts only: no instruction
    about what to open with, and none of the old same-problem rule."""
    body = _note_sections(memory, ("PERSON", "NOTES"))
    return (
        "\n\nWHAT YOU REMEMBER ABOUT THIS DEVOTEE\n"
        "This is your own memory of past conversations with them. Use it the way you "
        "remember a friend's life. NEVER say you have notes or a memory, and never "
        "invent anything not written here.\n"
        f"{_last_spoke_line(last_seen, now)}{body}\n{facts}\n"
    )


_LONG_DASH_END = re.compile(r"\s*[—–]\s*$")
_LONG_DASH_MID = re.compile(r"\s*(?:—|\s–)\s*(\S)")


def _v24_no_long_dash(line: str) -> str:
    """V24 (Aryaman 2026-10-27): no long dash in what the god says. "I told Arjun —" ends with ":"
    and a dash inside a sentence ends the sentence. Verse block lines ("> — Bhagavad Gita 18.66") keep
    theirs: the citation checks and the verse-number strip find the source line by that dash."""
    if ("—" not in line and "–" not in line) or line.lstrip().startswith(">"):
        return line
    line = _LONG_DASH_END.sub(":", line)

    def _break(m: re.Match) -> str:              # "alone — I am" -> "alone. I am" (Aryaman 2026-10-29)
        before = line[:m.start()].rstrip()
        return (" " if before[-1:] in ".!?,;:" else ". ") + m.group(1).upper()
    return _LONG_DASH_MID.sub(_break, line)


def _v24_system_prompt(system_prompt: str) -> str:
    """V24 changes to the universal prompt text: the STARS AND PLANETS section after ASSURANCE (if the
    panel prompt does not have it) and the presence line "in every step of it"."""
    system_prompt = system_prompt.replace("in every count", "in every step of it")
    if "STARS AND PLANETS" not in system_prompt:
        system_prompt = system_prompt.rstrip() + "\n\n" + _V24_STARS_SECTION
    return system_prompt


def _v23_note(base: str | None, suf: str, card: dict | None, god_id: str | None,
              goal_known: bool, v24: bool = False) -> str | None:
    """V23's own text for the steps it changed; None = the V22 note stands."""
    if base == chat_flow.V_ASK and v24:
        return _v20_card_line(card) + _V24_EARLY_NOTE
    if base == chat_flow.V_ASK and suf in (chat_flow.V_ASK_FIRST, chat_flow.V_ASK_NODATES):
        if suf == chat_flow.V_ASK_NODATES:
            from app.services import v23_lines  # noqa: PLC0415
            note = _V23_NODATES_NOTE.replace("{line}", v23_lines.nodates_line(god_id))
        else:
            note = _V23_FIRST_NOTE
        return _v20_card_line(card) + note
    if base == chat_flow.C_VERSE:
        return _V23_VERSE_GOAL_KNOWN if goal_known else _V23_VERSE_GOAL_UNKNOWN
    if base == chat_flow.V_TALK and v24:
        return _V24_TALK_NOTE.format(n=_V24_TALK_ORDER.get(suf, "1"))
    if base == chat_flow.V_TALK:
        talk = _V22_TALK.get(suf, _V22_TALK["step"])
        return ("\n\n[YOUR WORD IS GIVEN — now make it theirs: " + talk
                + " If they asked something, answer it first; if they shared something new and heavy, "
                "stay with that instead. No new verse, no practice." + _V23_TALK_EXTRA + "]")
    if base == chat_flow.PRACTICE:
        return _V24_PRACTICE_NOTE if v24 else _V23_PRACTICE_NOTE
    return None


# ── V26 notes (Aryaman 2026-11-05) ────────────────────────────────────────────
# Code = step, prompt = voice: these name the step and what the code decided, and nothing about how it
# should sound. The verse format and the practice are unchanged from V23 / the come-back practice.
_V26_VERSE_FORMAT = _V23_VERSE_HEAD.split("Then speak as the god")[0]
assert _V26_VERSE_FORMAT != _V23_VERSE_HEAD
_V26_STEP_NAMES = {
    chat_flow.V_ASK: "UNDERSTAND. No verse, no practice.",
    chat_flow.V_TALK: "AFTER YOUR WORD. No new verse, no advice, no practice.",
    chat_flow.V_WAIT: "THEY ANSWERED THE OFFER WITH SOMETHING ELSE. No new verse, no practice.",
    chat_flow.V_NOTALK: "THEY DO NOT WANT A PRACTICE NOW. No new verse, no practice.",
    chat_flow.V_STAY: "AFTER THE PRACTICE, THEIR PROBLEM. No new verse, no second practice.",
    chat_flow.V_PLAN: "THE PRACTICE IS GIVEN, MAKE IT REAL. No new verse, no second practice.",
}
_V26_FIND_OUT = {
    "what": "what actually happened",
    "who": "who is involved",
    "when": "when it happened",
    "where": "where this is happening",
    chat_flow.V26_MORE: "the next thing that matters in their situation: who, when, what or where",
}
_V26_ASKED = {"when": "WHEN", "why_person": "WHY, ABOUT ANOTHER PERSON", "why_me": "WHY THIS IS HAPPENING TO THEM"}


# Second panel test (2026-11-06): "the language of this chat" was not enough, the practice still came out in
# English in Hinglish chats. The code names the language.
_V26_LANG_NAMES = {"hi-en": "Hinglish (Hindi in Roman letters)", "hi": "Hindi in Devanagari", "en": "English"}
_V26_PRACTICE_LANG = ("\n\n[Write the practice in {lang}, every word of it, even though the practice text above "
                      "is in English. Only the mantra itself stays in its own script.]")
# Second panel test: the god still gave other people's reasons ("usne pressure se ghabra kar doori banai") and
# promised outcomes ("tum zaroor nikal jaogi"), though the prompt bans both. Gemini follows the note over the
# prompt, so the limit rides on every step note, like "No verse". It is a limit, not wording.
_V26_LIMITS = (" LIMITS: you do not know why another person did or feels anything, so never give their reason."
               " Promise no outcome and no timing.")
_V26_RETURN_OPEN = ("\n\n[STEP: THEY HAVE COME BACK. ASSURANCE: no. THE PROBLEM: {summary}. THE LAST THING TO "
                    "FOLLOW UP: {point}. THE PRACTICE YOU GAVE: {practice}. No verse, no practice." + _V26_LIMITS + "]")


def _v26_practice_lang(lang: str | None) -> str:
    return _V26_PRACTICE_LANG.replace("{lang}", _V26_LANG_NAMES.get(lang or "", "the language of this chat"))


def _v26_return_note(base: str | None, ret: dict | None) -> str | None:
    """The first reply of a return visit: the code hands over what to follow up. The prompt owns the voice."""
    if base != chat_flow.R_OPEN or not ret:
        return None
    return (_V26_RETURN_OPEN.replace("{summary}", ret.get("summary") or "what they told you last time")
            .replace("{point}", ret.get("point") or ret.get("summary") or "how things have been")
            .replace("{practice}", ret.get("practice") or "none"))


def _v26_card_line(card: dict | None) -> str:
    parts = [f"{k}: {card[k]}" for k in chat_flow.V26_SLOTS if ((card or {}).get(k) or "").strip()]
    return ("\n\n[WHAT THEY HAVE TOLD YOU: " + "; ".join(parts) + "]") if parts else ""


def _v26_note(stage: str, card: dict | None, assure: bool, lang: str | None = None) -> str | None:
    """The step note on V26, or None for a step that keeps its existing note (the offer, the goodbye)."""
    base = chat_flow.base_stage(stage)
    if base == chat_flow.C_VERSE:
        slot = chat_flow.v26_next_slot(card)
        return (_v26_card_line(card) + _V26_VERSE_FORMAT + "A verse is REQUIRED in this reply: if no "
                "passage fits perfectly, quote the one that fits their problem most closely. Then STEP: "
                "YOUR WORD. ASSURANCE: yes. Your closing question finds out: "
                + _V26_FIND_OUT[slot] + "." + _V26_LIMITS + "]")
    if base == chat_flow.PRACTICE:
        return _V24_PRACTICE_NOTE + _v26_practice_lang(lang) + "\n\n[" + _V26_LIMITS.strip() + "]"
    name = _V26_STEP_NAMES.get(base)
    if name is None:
        return None
    asked, slot = chat_flow.v26_parts(stage)
    line = f"\n\n[STEP: {name} ASSURANCE: {'yes' if assure else 'no'}."
    if asked in _V26_ASKED:
        line += f" THEY ASKED: {_V26_ASKED[asked]}."
    if slot in _V26_FIND_OUT:
        line += f" Your closing question finds out: {_V26_FIND_OUT[slot]}."
    return _v26_card_line(card) + line + _V26_LIMITS + "]"


def _v26_assure(stage: str, deity_replies: list[dict]) -> bool:
    """Assurance only on the first understand reply and the first reply after the verse."""
    base = chat_flow.base_stage(stage)
    if base not in (chat_flow.V_ASK, chat_flow.V_TALK):
        return False
    return not any(chat_flow.base_stage(r.get("stage")) == base for r in deity_replies)


def _v20_card_line(card: dict | None) -> str:
    """What the god knows so far — so it never re-asks a filled box."""
    if not card:
        return ""
    parts = [f"{k}: {card[k]}" for k in chat_flow.CARD_SLOTS if (card.get(k) or "").strip()]
    return ("\n\n[WHAT YOU KNOW SO FAR (from their own words): " + "; ".join(parts) + "]") if parts else ""


def _v20_choice_rule(card: dict | None) -> str:
    """Aryaman 2026-10-09: choices feel natural once the problem is named; before that
    a guess puts words in their mouth. The code knows which: the card's "what"."""
    if ((card or {}).get("what") or "").strip():
        return (" ONE question, the way you would ask it (see QUESTIONS). They have named the "
                "problem, so you may offer a choice of two to narrow it down.")
    return (" ONE open question, the way you would ask it (see QUESTIONS). They have not said "
            "what is wrong yet: no choices and no guesses.")


def _v20_note(stage: str, card: dict | None, v22: bool = False, v23: bool = False,
              god_id: str | None = None, goal_known: bool = False, v24: bool = False,
              ret: dict | None = None) -> str:
    """The flow note for ONE V20 step. Voice and length stay Companion's (V17)."""
    base, suf = chat_flow.base_stage(stage), chat_flow.stage_suffix(stage)
    if base in (chat_flow.CARE, chat_flow.HARM_OTHER, chat_flow.CARE_RETURN):
        return ""                              # [R-H69] its note goes last, in generate_stream
    note = _v25_note(base, ret)
    if note is not None:                       # V25 return chat: one of its three new steps
        return note
    summary = (card or {}).get("summary") or ""
    if v23:
        note = _v23_note(base, suf, card, god_id, goal_known, v24)
        if note is not None:
            return note
    if v22:
        note = _v22_note(base, suf)
        if note is not None:
            return note
    if base == chat_flow.V_ASK:
        return (_v20_card_line(card) + "\n\n[UNDERSTAND THEIR PROBLEM — no verse, no practice yet. "
                + _V20_ASK.get(suf, _V20_ASK["what"]).replace(
                    "{who}", ((card or {}).get("who") or "person").strip())
                + _v20_choice_rule(card) + " Begin by meeting their exact "
                "words, or go straight to the question — never a general saying about life (no 'Home "
                "can wear a heart down…', 'Trouble at home takes a toll…').]")
    if base == chat_flow.C_CONFIRM:
        return ("\n\n[SAY THEIR PROBLEM BACK — one sentence starting with 'So' ('Toh' in Hindi/"
                "Hinglish), in your own words, built from: " + (summary or "what they told you")
                + ". No question — the system adds one after your sentence. No verse, no practice.]")
    if base == chat_flow.C_VERSE:
        return _V20_VERSE_NOTE
    if base == chat_flow.V_TALK:
        return ("\n\n[YOUR WORD IS GIVEN — now make it theirs: " + _V20_TALK.get(suf, _V20_TALK["reflect"])
                + " If they asked something, answer it first; if they shared something new and heavy, "
                "stay with that instead. No new verse, no practice.]")
    if base == chat_flow.V_WAIT:
        return ("\n\n[They answered your practice offer with something else. Answer what they just "
                "said first, then keep helping with their problem: " + _V20_TALK.get(suf, _V20_TALK["step"])
                + " No practice yet (it will be offered again later), no new verse.]")
    if base == chat_flow.V_NOTALK:
        return ("\n\n[They do not want a practice now — never push it. Keep helping with their "
                "problem: " + _V20_TALK.get(suf, _V20_TALK["step"])
                + " If they asked something, answer it first. No new verse.]")
    if base == chat_flow.C_TALK_OFFER:
        return _STAGE_DIRECTIVES[chat_flow.OFFER]      # {offer} filled by the caller
    if base == chat_flow.V_PLAN:
        return ("\n\n[THE PRACTICE IS GIVEN — help them make it real: if they said when they will do "
                "it, ask what might get in the way; if not, ask when they will do it. No new "
                "practice, no verse.]")
    if base == chat_flow.V_STAY:
        return ("\n\n[KEEP TALKING ABOUT THEIR PROBLEM: " + _V20_STAY.get(suf, _V20_STAY["anything"])
                + " If they asked something, answer it first. Never a second practice on your own.]")
    if base == chat_flow.C_FIND_CHOICES:
        return ("\n\n[They are not sure what it is about. One short, kind line — no question: the "
                "system adds one with simple choices.]")
    if base == chat_flow.C_FIND_ASK_FIRST:
        return ("\n\n[They asked for a remedy before telling you the problem. One short, warm line: "
                "you will give them something to do once you know what is happening. No practice "
                "yet, no question — the system adds it.]")
    if base == chat_flow.C_CLOSE:
        return ("\n\n[They are saying goodbye. A short blessing, then ask them to come back and tell "
                "you how it goes.]")
    if base == chat_flow.PRACTICE:
        return _STAGE_DIRECTIVES[chat_flow.PRACTICE]
    return _STAGE_DIRECTIVES[chat_flow.OPEN]


def _v22_note(base: str | None, suf: str) -> str | None:
    """V22's own text for the steps it changed; None = the V20/V21 note stands."""
    talk = _V22_TALK.get(suf, _V22_TALK["reflect"])
    step = _V22_TALK["step"]
    if base == chat_flow.C_VERSE:
        return _V22_VERSE_NOTE
    if base == chat_flow.V_TALK:
        return ("\n\n[YOUR WORD IS GIVEN — now make it theirs: " + talk
                + " If they asked something, answer it first; if they shared something new and heavy, "
                "stay with that instead. No new verse, no practice.]")
    if base == chat_flow.V_WAIT:
        return ("\n\n[They answered your practice offer with something else. Answer what they just "
                "said first, then keep helping with their problem: " + _V22_TALK.get(suf, step)
                + " No practice yet (it will be offered again later), no new verse.]")
    if base == chat_flow.V_NOTALK:
        return ("\n\n[They do not want a practice now — never push it. Keep helping with their "
                "problem: " + _V22_TALK.get(suf, step) + " If they asked something, answer it first. "
                "No new verse.]")
    if base == chat_flow.V_STAY:
        return ("\n\n[KEEP TALKING ABOUT THEIR PROBLEM: " + _V22_STAY.get(suf, _V22_STAY["anything"])
                + " If they asked something, answer it first. Never a second practice on your own. "
                "No new verse.]")
    if base == chat_flow.PRACTICE:
        return _V22_PRACTICE_NOTE
    return None


# Steps whose closing question is code-owned (a fixed line, or the offer).
_V20_CODE_ASKS = (chat_flow.C_CONFIRM, chat_flow.C_FIND_CHOICES, chat_flow.C_FIND_ASK_FIRST,
                  chat_flow.C_TALK_OFFER)


PROBLEM_CARD_PROMPT = """\
You read what a devotee has written to a deity in a chat app (English, Hinglish or Hindi). Fill a small card with ONLY facts the devotee actually wrote. Write the card in simple English.

Return ONLY JSON: {"what": "", "who": "", "when": "", "summary": ""}

what: the concrete EVENT or situation that is wrong ("lost his job at the bank", "fights with wife every day", "failed the maths exam"). A feeling or a general state is NOT what happened: "I am sad", "tension hai", "pareshan hoon", "career is not going well", "life is bad", "mann nahi lag raha" -> leave what empty. Vague words ("some problem", "bahut kuch ho gaya") -> empty.
who: the people involved, as the devotee named them ("wife", "manager", "father"). If the problem clearly involves only the devotee (an exam, their own health, looking for a job), write "no one else". If unclear, leave empty.
when: when it happened or since when, ONLY if they said it ("last Friday", "two years", "since last month"). Empty if not said.
summary: if what is filled, ONE plain sentence joining what, who and when, as the deity would say it back to them, using "you" ("Last Friday your manager let you go first when the team was cut"). Else empty.
Never invent names, places, events or feelings. Leave out anything about self-harm.
"""


# V26 (Aryaman 2026-11-05): the same card with "where", kept up to date after the verse too.
V26_CARD_PROMPT = PROBLEM_CARD_PROMPT.replace(
    '{"what": "", "who": "", "when": "", "summary": ""}',
    '{"what": "", "who": "", "when": "", "where": "", "summary": ""}',
).replace(
    "summary: if what is filled",
    'where: the place it is happening, ONLY if they said it ("at home", "my office", "in Pune"). Empty if not said.\n'
    "summary: if what is filled",
)
assert V26_CARD_PROMPT != PROBLEM_CARD_PROMPT

# V24 reader (Aryaman 2026-10-29): a small AI says what ONE reply means, at two moments only (the reply
# to the practice offer, and the reply to the AM/PM question). Code still picks the step.
_V24_READER_PROMPT = """You read one short reply from a person chatting with their god. You do not answer them. You only say what their reply means.
Read typos, Hinglish, Hindi and very short replies the way a person would: "ye", "yess pls", "haan ji batao", "ok tell", "raat ko", "shaam wala".

THE GOD ASKED: {god_question}
THE PERSON REPLIED: {reply}

If the god offered to tell them something to do:
- "yes" if they accept or want to hear it
- "no" if they refuse
- "unsure" if they are not sure
- "other" if they talk about something else

If the god asked whether a time was AM or PM:
- "am" if they mean the morning or after midnight (night after 12 is AM)
- "pm" if they mean the afternoon, evening or night before 12
- "unknown" if they do not know
- "other" if they talk about something else

Answer with JSON only: {"answer": "..."}
"""
# V26: what the person is asking. It reports only; code decides what happens next.
_V26_ASKS_PROMPT = """You read one message from a person chatting with their god. You do not answer them. You only say what they are asking.
Read typos, Hinglish, Hindi and very short messages the way a person would: "kb hoga", "wapas aayega kya", "aisa kyu ho rha h".

THE GOD SAID: {god_question}
THE PERSON WROTE: {reply}

- "when" if they ask when something will happen, or whether it will happen at all ("will he come back", "shaadi hogi kya")
- "why_person" if they ask why another person did or feels something
- "why_me" if they ask why this is happening to them
- "practice" if they ask for something to do: an upay, a mantra, a puja, a remedy
- "other" for anything else. Saying they already do puja is not asking for one.

Answer with JSON only: {"answer": "..."}
"""
_V24_READER_ANSWERS = {
    "asks": frozenset({"when", "why_person", "why_me", "practice", "other"}),
    "offer": frozenset({"yes", "no", "unsure", "other"}),
    "ampm": frozenset({"am", "pm", "unknown", "other"}),
}


def _parse_reader(raw: str, kind: str) -> str | None:
    """The reader's one word, or None. Tolerates a ```json fence or words around the JSON."""
    m = re.search(r"\{.*?\}", raw or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    ans = data.get("answer") if isinstance(data, dict) else None
    ans = ans.strip().lower() if isinstance(ans, str) else None
    return ans if ans in _V24_READER_ANSWERS.get(kind, ()) else None


def _parse_card(raw: str) -> dict | None:
    m = re.search(r"\{.*\}", raw or "", re.DOTALL)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict):
        return None
    card = {k: str(data.get(k) or "").strip() for k in (*chat_flow.CARD_SLOTS, "summary")}
    if str(data.get("where") or "").strip():       # V26's card only
        card["where"] = str(data["where"]).strip()
    if not card["what"]:
        card["summary"] = ""
    return card



# WISDOM SAFETY NET. The closing question is asked for in three places
# (the prompt's WISDOM step 5, Rule 9, and the injected directive) and a fast
# model still drops it — the reply ends on the assurance and the conversation
# dies on the wisdom turn, which is the exact symptom the tuning round set out to
# fix. Code owns the cadence everywhere else in this flow (see chat_flow), so it
# owns this too: if a WISDOM reply lands with no question at all, we append one.
# Deliberately generic — it fires ONLY when the model gave us nothing, where a
# plain macro question beats a dead end. `wisdom_question_appended` in the logs
# counts how often the model failed, so the prompt fix can be measured rather
# than guessed at; if that count is ~0, this net costs nothing.
_WISDOM_QUESTION_FALLBACK: dict[str, str] = {
    "en": "Tell me — what feels heaviest as you look at the days ahead?",
    "hi": "मुझे बताओ — आने वाले दिनों को देखकर सबसे भारी क्या लगता है?",
    "hi-en": "Mujhe batao — aane wale dinon ko dekhkar sabse bhaari kya lagta hai?",
}


def _wisdom_question_fallback(language: str) -> str:
    """The macro question to append when a WISDOM reply arrived without one."""
    return _WISDOM_QUESTION_FALLBACK.get(
        (language or "en").lower(), _WISDOM_QUESTION_FALLBACK["en"]
    )


def _needs_wisdom_question(text: str) -> bool:
    """True if a WISDOM reply ended without any question. Verse lines are ignored
    (a translation may carry its own '?'), and we only look for a question mark
    ANYWHERE in the prose — not just the last line — so we never append a second
    question and break Rule 9 (one question mark per reply)."""
    prose = [
        line for line in (text or "").split("\n") if not line.lstrip().startswith(">")
    ]
    return "?" not in "\n".join(prose)


def _flow_deity_replies(history: list[dict]) -> list[dict]:
    """The deity's prior replies for the stage machine. The greeting reply DOES
    count as the first UNDERSTAND turn — it asks the opening question ("what is
    weighing on your heart today?"), so a user answering it has begun the
    understanding phase. Nothing is excluded here; UNDERSTAND_TURNS=2 therefore
    means greeting + 1 more understand reply, then WISDOM on the 3rd reply.

    Each entry carries the "stage" that was recorded when the reply was
    persisted (None for history rows saved before stage persistence existed —
    chat_flow.decide_stage() falls back to verse detection for those)."""
    return [
        {"content": m.get("content") or "", "stage": m.get("stage")}
        for m in (history or [])
        if m.get("role") != "user"
    ]


# ─────────────────────────────────────────────────────────────────────────────
# FALLBACK PROMPTS — V6 bundle (used ONLY if Firestore is unreachable)
#
# The live prompt is the Firestore production profile (runtime_config/active_profile
# → that config_profiles doc → v6). These constants are the last-resort fallback,
# imported from prompt_defaults.py. The fallback SYSTEM prompt is the brief V6
# ("HareHare_Brief_v6.md") — short but coherent if Firestore is down — while the
# seeded v6 profile uses the full V6 system prompt. Augmented/greeting templates
# are shared between the seed and this fallback.
# ─────────────────────────────────────────────────────────────────────────────
from app.services.prompt_defaults import (  # noqa: E402
    V13_AUGMENTED_TEMPLATE as _FALLBACK_AUGMENTED_TEMPLATE,
    V13_GREETING_TEMPLATE as _FALLBACK_GREETING_TEMPLATE,
    V13_FALLBACK_SYSTEM_PROMPT as _FALLBACK_SYSTEM_PROMPT,
)


# ── Source-of-truth wording (retrieval-aware) ─────────────────────────────────
# RAG is a runtime toggle (chat_settings.resolve_rag_enabled) + failure-safe
# empty, so the base prompt cannot hardcode either mode: on a retrieval turn the
# "nothing external is supplied" wording actively fights the injected CONTEXT
# passages; on an LLM-direct turn "use the retrieved sources" points at nothing.
# We resolve it per turn from whether chunks were actually retrieved.
#
# Two carriers are swapped:
#   • {source_of_truth}         — RULE 12 line in the system prompt
#   • {source_of_truth_header}  — the header line above {context_text} in the footer
# The helper also rewrites the LEGACY baked-in wording so the swap takes effect on
# the live Firestore prompt immediately, before it is re-seeded with the tokens.
_SOT_TOKEN = "{source_of_truth}"
_SOT_HEADER_TOKEN = "{source_of_truth_header}"

_SOT_RAG = ("Your source of truth this turn is the RETRIEVED CONTEXT passages "
            "supplied in the user turn — quote and teach from them (see the grounding "
            "note). Do NOT recite from memory a verse that is not among them.")
_SOT_DIRECT = ("Draw on your OWN deep knowledge as your source of truth — there is "
               "no external text supplied to you.")
_SOT_HEADER_RAG = "RETRIEVED CONTEXT (take any verse or scripture teaching from these passages)"
_SOT_HEADER_DIRECT = "YOUR OWN KNOWLEDGE (draw on this — nothing external is supplied)"

# Legacy literals baked into prompts seeded before the tokens existed.
_SOT_LEGACY_LINE = ("Draw on your OWN deep knowledge as your source of truth — "
                    "there is no external text supplied to you.")
_SOT_LEGACY_HEADER = "YOUR OWN KNOWLEDGE (draw on this — nothing external is supplied)"


def _resolve_source_of_truth(text: str, has_context: bool) -> str:
    """Swap the source-of-truth wording to match whether retrieval supplied
    CONTEXT this turn. Handles the {source_of_truth}/{source_of_truth_header}
    tokens (post-reseed prompts) AND the legacy baked-in wording (current live
    prompts), so it works with or without a re-seed. On LLM-direct turns the
    own-knowledge wording is already correct, so we only rewrite when we actually
    have context."""
    if has_context:
        text = text.replace(_SOT_TOKEN, _SOT_RAG)
        text = text.replace(_SOT_HEADER_TOKEN, _SOT_HEADER_RAG)
        text = text.replace(_SOT_LEGACY_LINE, _SOT_RAG)
        text = text.replace(_SOT_LEGACY_HEADER, _SOT_HEADER_RAG)
    else:
        text = text.replace(_SOT_TOKEN, _SOT_DIRECT)
        text = text.replace(_SOT_HEADER_TOKEN, _SOT_HEADER_DIRECT)
        # legacy wording is already correct for LLM-direct — leave it untouched.
    return text


async def _load_active_profile(user_tier: str = "all") -> dict[str, str]:
    """Fetch currently-active profile. Silent fallback on any failure."""
    try:
        from app.dependencies import get_firestore_client  # noqa: PLC0415
        from app.services import config_profile_service    # noqa: PLC0415

        db = get_firestore_client()
        # The live prompt = Settings-controlled production BASE pointer (→ profile
        # → v4 fallback) with the active FESTIVAL profile layered on top. The base
        # only changes from Settings; the festival is an additive overlay toggled
        # in the config page.
        prof = await config_profile_service.resolve_live_prompt(db)
        if not prof:
            raise LookupError("no production profile resolvable in config_profiles")

        return {
            "id": prof.get("id", "unknown"),
            "system_prompt": prof.get("system_prompt") or _FALLBACK_SYSTEM_PROMPT,
            "augmented_query_template": prof.get("augmented_query_template") or _FALLBACK_AUGMENTED_TEMPLATE,
            "greeting_template": prof.get("greeting_template") or _FALLBACK_GREETING_TEMPLATE,
        }
    except Exception as exc:
        # [R-H43] The code snapshot of the live profile comes first, under its own id,
        # so the live chat flow keeps running; the old constants only without one.
        from app.services import prompt_snapshot  # noqa: PLC0415
        snap = prompt_snapshot.load_profile()
        logger.warning("profile_load_failed_using_fallback", error=str(exc),
                       fallback=snap["id"] if snap else "constants")
        if snap:
            return {"id": snap["id"], **{f: snap[f] for f in prompt_snapshot.PROFILE_FIELDS}}
        return {
            "id": "fallback",
            "system_prompt": _FALLBACK_SYSTEM_PROMPT,
            "augmented_query_template": _FALLBACK_AUGMENTED_TEMPLATE,
            "greeting_template": _FALLBACK_GREETING_TEMPLATE,
        }


async def _load_deity_persona(god: str | None):
    """Resolve the deity layer: the god's one record, deity_mappings/{god} ([R-H47]),
    laid on the code persona (built from the code copy). Returns (persona,
    effective_known). If Firestore is unreachable the code copy answers alone."""
    persona, code_known = _resolve_persona(god)
    # [R-H43] The code copy of the live persona: used when Firestore cannot answer.
    from app.services import prompt_snapshot  # noqa: PLC0415
    from app.services.prompt_deities import normalize_god_key  # noqa: PLC0415
    copy = prompt_snapshot.load_personas().get(normalize_god_key(god) or "")
    try:
        from app.dependencies import get_firestore_client  # noqa: PLC0415
        from app.services import deity_profile_service       # noqa: PLC0415

        db = get_firestore_client()
        persona, overridden = await deity_profile_service.overlay_persona(db, god, persona, fallback=copy)
        return persona, (code_known or overridden)
    except Exception as exc:  # noqa: BLE001
        logger.warning("deity_layer_overlay_failed_using_code", god=god, error=str(exc), copy=bool(copy))
        if copy:
            from app.services import deity_profile_service  # noqa: PLC0415
            persona, overridden = deity_profile_service.overlay_from_record(persona, copy)
            return persona, (code_known or overridden)
        return persona, code_known


class LLMService:
    """Streams responses from Gemini for RAG-grounded spiritual Q&A."""

    def __init__(
        self,
        providers: dict[str, ChatProvider],
        language_config: LanguageConfigService,
        suggestions_model_slug: str,
        default_provider: str = "gemini",
        reasoning_effort: str = "low",
        glm_languages: tuple[str, ...] = ("hi", "hinglish", "en"),
        openrouter_provider: str = "openrouter",
        vertex_provider: str = "gemini",
        suggestions_provider: str = "openrouter",
        model_override_resolver: Optional[Callable[[], Awaitable[Optional[dict]]]] = None,
        aux_model_resolver: Optional[Callable[[str], Awaitable[Optional[dict]]]] = None,
    ) -> None:
        self._providers = providers
        self._lang_config = language_config
        self._default_provider = default_provider
        self._reasoning_effort = reasoning_effort
        self._glm_languages = set(glm_languages)
        # Name of the generic OpenRouter provider used when the admin panel forces
        # a specific model (the global test override). When None/absent, routing
        # stays per-language.
        self._openrouter_provider = openrouter_provider
        # Name of the native Vertex (Gemini) provider. A model override marked
        # provider="vertex" is routed here instead of OpenRouter — Google models
        # run natively on Vertex for lower latency (must exist in the Vertex region).
        self._vertex_provider = vertex_provider
        # Which provider generates the follow-up suggestion chips: "openrouter"
        # (default) or "vertex". The suggestions model slug is given for whichever
        # provider is chosen (already stripped of any "google/" prefix for Vertex).
        self._suggestions_provider = suggestions_provider
        # Async callable returning the active model override (or None for
        # automatic per-language routing). Injected by dependencies.py so the
        # service itself stays decoupled from Firestore; left None in unit tests.
        self._model_override_resolver = model_override_resolver
        # Same idea for the background calls: slot ("suggestions" / "memory") →
        # the admin-panel model for it, or None = the config default below.
        self._aux_model_resolver = aux_model_resolver
        # Suggestions always run with NO system instruction (the deity system
        # prompt would otherwise override the language directive), via the
        # OpenRouter provider on a fast non-reasoning "lite" model — thinking
        # models add 4-9s to what should be a sub-second JSON-array call.
        self._suggestions_model_slug = suggestions_model_slug
        logger.info(
            "llm_service_initialized",
            providers=sorted(providers.keys()),
            default=default_provider,
            glm_languages=sorted(self._glm_languages),
        )

    # ── helpers ────────────────────────────────────────────────────────────

    def _build_context(self, chunks: list[DocumentChunk]) -> str:
        # LLM-DIRECT MODE: with retrieval disabled, chunks is empty. Return an
        # empty string so any "{context_text}" placeholder still present in a
        # stored prompt template injects nothing rather than a dangling header.
        if not chunks:
            return ""
        parts: list[str] = [
            "CONTEXT FROM SCRIPTURES (reference for GROUNDING a quote IF/when one "
            "is warranted — NOT a cue to quote now):\n"
        ]
        for i, chunk in enumerate(chunks, 1):
            title = chunk.metadata.get("title", "Scripture")
            chapter = chunk.metadata.get("chapter", "")
            verse = chunk.metadata.get("verse", "")
            ref = f"{title}"
            if chapter:
                ref += f" Ch.{chapter}"
            if verse:
                ref += f" v.{verse}"
            # [R-H51] who speaks it, when it isn't the god (Kali's hymns sung TO her); set per unit
            if voice := chunk.metadata.get("voice"):
                ref += f" ({voice})"
            # Mark the top-ranked passage as MOST RELEVANT (for grounding a quote
            # when one is actually warranted) — deliberately NOT "prioritise this
            # for quoting", which nudged the model to quote prematurely during the
            # understanding phase now that retrieval runs on every turn.
            label = "MOST RELEVANT" if i == 1 else f"[{i}]"
            parts.append(f"[{i}] {label} {ref}:\n{chunk.text}\n")
        return "\n".join(parts)

    def _build_history(self, history: list[dict]) -> list[dict]:
        """Provider-neutral turns: [{"role": "user"|"assistant", "content": str}].

        Providers convert this to their own wire format (Gemini parts / OpenAI
        messages).
        """
        messages = []
        for msg in history:
            role = "user" if msg.get("role") == "user" else "assistant"
            content = msg["content"]
            if role == "assistant":
                content = astro_text.strip_chart_block(content)    # V24: Gemini never gets chart facts
            messages.append({"role": role, "content": content})
        return messages

    def _detect_lang_instruction(
        self,
        query: str,
        language: str,
        lang_name: str,
        history: list[dict] | None = None,
        god_id: str | None = None,
        remembered_lang: str | None = None,
    ) -> tuple[str, str]:
        """
        Return (lang_instruction, prepend_override) for this turn.

        The reply language comes from the whole conversation (_resolve_chat_language):
        sticky, switches only after two clear messages in a row. `language` (the app
        UI language) is used only while nothing clear has been said yet — e.g. a
        first "hi" or "ok" — and only to pick English vs Hinglish within the script
        the user is typing in; it never forces Devanagari on a Roman-script typer.
        """
        if _OTHER_INDIC_RE.search(query) or (
            (language or "").lower() == "mr" and re.search(r"[ऀ-ॿ]", query)
        ):
            # Regional language (incl. Marathi, which shares Devanagari with Hindi).
            return (
                "- LANGUAGE (MANDATORY): Reply in the same language and script the user wrote in. "
                "Use everyday spoken words, not literary ones.",
                "[RESPOND IN THE USER'S OWN LANGUAGE AND SCRIPT]\n",
            )

        resolved = _resolve_chat_language(query, history)
        if resolved is None and remembered_lang:
            # A returning devotee whose opening shows no language yet ("Radhe Radhe"):
            # use the language of their last visit (memory), not the app setting.
            # Roman text never gets Devanagari, so a remembered "hindi" → Hinglish.
            resolved = "en" if remembered_lang == "en" else "hinglish"
        address = " ".join((_address_rule(god_id), _GENDER_RULE))

        if resolved == "hindi":
            return (
                "- LANGUAGE (MANDATORY): This conversation is in Hindi, Devanagari script. Reply in "
                "Devanagari only. Write the everyday Hindi people actually speak at home — NOT "
                "textbook/shuddh Hindi. English words Indians normally use stay as they are, written "
                "in Devanagari (ऑफिस, टेंशन, जॉब, बॉस, एग्ज़ाम). Prefer the spoken word over the "
                "literary one: हालात not परिस्थिति, फ़ैसला not निर्णय, रिश्ता not संबंध, बहुत not "
                "अत्यंत, मुश्किल not कठिन, लेकिन not परंतु/किंतु, और not तथा. Never put a translation "
                "in brackets. The plain-language meaning after a verse is in this same Hindi too. " + address,
                "[RESPOND IN HINDI DEVANAGARI SCRIPT — everyday spoken Hindi]\n",
            )

        if resolved == "hinglish":
            return (
                "- LANGUAGE (MANDATORY): This conversation is in Hinglish — Roman-script Hindi mixed "
                "with English, the way Indians text. Reply in Hinglish, Roman script ONLY; EVERY word, "
                "including the closing question, in Roman — no Devanagari anywhere. "
                "WORD CHOICE: for each idea use the ONE word a Hinglish speaker would actually say — "
                "sometimes that is English (decision, situation, tension, job, result, stress), "
                "sometimes Hindi (rishta, faisla, mushkil, bharosa, thakaan, dil). Avoid literary "
                "Hindi (nirnay, paristhiti, sambandh, vyavhar, atyant). NEVER add a translation in "
                "brackets like 'nirnay (decision)' and never say the same word twice in two languages "
                "— just pick the natural one. If YOUR persona above gives its own fixed Hindi word "
                "list (e.g. vachan, faisla, nateeja), that list wins over this general rule. The meaning "
                "line after a verse is in Hinglish too, never English. " + address,
                "[RESPOND IN HINGLISH — Roman script only, EVERY word; no Devanagari; no bracketed translations]\n",
            )

        if resolved == "en":
            return (
                "- LANGUAGE (MANDATORY): This conversation is in English. Reply ONLY in English — "
                "no Hindi or Hinglish sentences. Devotional words (puja, mantra, aarti, bhakti) stay "
                "as they are. Don't assume the user's gender (no 'son', 'daughter', 'brother') unless "
                "they have told you.",
                "[RESPOND IN ENGLISH]\n",
            )

        # Nothing clear yet (first message is "hi", "ok", "🙏", or phonetic Hinglish
        # no wordlist catches): the model reads the message itself. If it genuinely
        # can't tell, the app language decides English vs Hinglish.
        ui = (language or "").lower()
        default = (
            "English" if ui == "en"
            else "Hinglish (Roman script)" if ui in ("hi", "hi-en", "hinglish")
            else "the language of the message"
        )
        return (
            "- LANGUAGE (MANDATORY): The user wrote in Roman script. Read the WHOLE message and decide "
            "whether it is English or romanized Hindi (Hinglish), then reply in that SAME language and "
            "script. Romanized, abbreviated or phonetic Hindi counts as Hinglish -- e.g. 'm bhut presan "
            "hu' or 'kaise ho' is Hinglish; 'tell me the answer' or 'how are you doing' is English. "
            "ANY Hindi word in ANY spelling makes it Hinglish — including a Hindi word for God: "
            "'hello bagwan', 'namaste bhagwaaan', 'prabhu ji', 'radhe radhe kanha' are all Hinglish. "
            f"Only if there is no Hindi word at all and it is too short to tell (hi, ok, hmm, an "
            f"emoji), reply in {default}. "
            "If it is Hinglish: Roman script only, EVERY word (no Devanagari); pick the word a "
            "Hinglish speaker would actually say, English or Hindi, and NEVER add a translation in "
            "brackets. " + address,
            "[RESPOND IN THE USER'S OWN LANGUAGE -- match their message: English or Hinglish, Roman script only EVERY word, no Devanagari]\n",
        )


    async def _aux_target(self, slot: str) -> tuple[Optional[ChatProvider], str]:
        """(provider, model) for a background call. The admin panel's pick for
        this slot wins; "auto", an unreadable selection, or a missing provider
        falls back to the config default (suggestions_provider / model)."""
        sel = None
        if self._aux_model_resolver is not None:
            try:
                sel = await self._aux_model_resolver(slot)
            except Exception as exc:  # noqa: BLE001
                logger.warning("aux_model_resolve_failed", slot=slot, error=str(exc))
        if sel:
            slug = sel["slug"]
            if sel.get("provider") == "vertex" and self._vertex_provider in self._providers:
                return self._providers[self._vertex_provider], slug.split("/", 1)[-1]
            if self._openrouter_provider in self._providers:
                return self._providers[self._openrouter_provider], slug
            logger.warning("aux_model_provider_missing", slot=slot, slug=slug)
        name = (
            self._vertex_provider
            if self._suggestions_provider == "vertex"
            else self._openrouter_provider
        )
        provider = self._providers.get(name) or self._providers.get(self._openrouter_provider)
        return provider, self._suggestions_model_slug

    async def generate_suggestions(
        self,
        query: str,
        answer: str,
        language: str = "en",
        history: list[dict] | None = None,
        stage: str | None = None,
        companion: bool = False,
        v20: bool = False,
    ) -> list[str]:
        """Return 2 short follow-up question suggestions in the same language.

        Companion flow: chips are the USER'S likely answers to the god's closing
        question (fixed sets for the check, the offer and the choices)."""
        # Suggestions run on the configured provider: native Vertex (Google flash
        # model, lower latency) or OpenRouter. `_suggestions_provider` is a kind
        # ("vertex"/"openrouter") → map it to the registered provider name. Fall
        # back to OpenRouter if the chosen provider isn't registered, then give up
        # — chips are a nice-to-have, never a hard dependency for the reply itself.
        resolved = _resolve_chat_language(query, history)
        has_devanagari = bool(re.search(r"[ऀ-ॿ]", query))
        # V20 chips are the user's answers too — but only ever built from what the
        # user has said or what the deity's question offers (Live Preview 2026-10-08:
        # chips invented "My sister's job." / "The dog's health.").
        companion = companion or v20
        if v20:
            # No suggested-reply cards in V20 (Aryaman, 2026-10-08): tapped cards
            # ("Work", "Home", "Building up over time") replaced the devotee's own
            # words and made the chat generic. They type their own answer.
            return []
        # Companion fixed answer chips need no model — return before the lookup.
        if companion:
            lang_key = {"hindi": "hi", "hinglish": "hi-en", "en": "en"}.get(
                resolved or "", "hi" if has_devanagari else "en"
            )
            fixed_chips = _COMPANION_FIXED_CHIPS.get(chat_flow.base_stage(stage) or "")
            if fixed_chips:
                return list(fixed_chips.get(lang_key, fixed_chips["en"]))
        provider, model = await self._aux_target("suggestions")
        if provider is None:
            return []

        # Chips follow the CONVERSATION's language (same sticky resolver as the
        # reply), not the last message alone — after "ok" or "thank you" the query
        # says nothing, and chips in a different language from the god's reply are
        # the most visible flip in the UI. With no clear signal yet (or no history
        # passed) fall back to reading the query's script.
        if resolved == "hindi":
            script_rule = (
                "Write the questions in everyday spoken Hindi, Devanagari script only."
            )
        elif resolved == "hinglish":
            script_rule = (
                "Write the questions in Hinglish — Roman-script Hindi mixed with English the way "
                "Indians text (e.g. 'Ab main kya karu?', 'Ghar walon se kaise baat karu?'). Roman "
                "script ONLY, no Devanagari, no translations in brackets."
            )
        elif resolved == "en":
            script_rule = "Write the questions in English only."
        elif has_devanagari:
            script_rule = (
                "Write the questions in Hindi using Devanagari script only."
            )
        else:
            # Nothing clear yet ("hi", "ok"): the reply already applied the app-
            # language fallback, so matching the answer keeps chips and reply aligned.
            script_rule = (
                "Write the questions in the SAME language as the assistant's answer above — English "
                "or Hinglish — in Roman script ONLY, absolutely NO Devanagari characters."
            )
        # Language rule goes LAST: a short query like "ha" or "ok" otherwise pulls
        # the chips to English despite the rule (seen in scripts/lang_eval.py).
        if companion:
            task = (
                f"The deity just replied to the user. The END of its reply is: {answer[-300:]!r}\n\n"
                f"It ends with a question to the user. Generate exactly 2 very short replies "
                f"(2 to 5 words each) that the USER might tap to ANSWER that question. Write "
                f"them as the user, in first person. They are answers, NOT questions, and they "
                f"must differ from each other. "
                f"Return ONLY a JSON array of 2 strings, nothing else. Example: [\"Yes, at work\", \"Not really\"].\n\n"
            )
            if v20:
                said = [m.get("content") or "" for m in (history or []) if m.get("role") == "user"] + [query]
                task += (
                    "WHAT THE USER HAS SAID SO FAR: " + " | ".join(x[:200] for x in said[-6:]) + "\n"
                    "NEVER INVENT: use only things the user has already said, or the options the "
                    "deity's question itself names. Never introduce a new person, relative, pet, "
                    "place, job or event the user did not mention. If the question offers no options, "
                    "keep the replies short and general (\"I'm not sure\", \"It's hard to say\"). "
                    "These are a devotee's words to their god: plain and respectful, never casual "
                    "chat slang (no \"What's up?\", \"Got news?\").\n\n"
                )
            script_rule = script_rule.replace("questions", "replies")
        else:
            task = (
                f"A user asked: {query!r}\n"
                f"The assistant answered: {answer[:400]!r}\n\n"
                f"Generate exactly 2 very brief follow-up questions (max 5 to 8 words each) the user "
                f"might naturally ask next. "
                f"Keep them punchy — like chip labels, not full sentences. "
                f"Return ONLY a JSON array of 2 strings, nothing else. Example: [\"Q1?\", \"Q2?\"].\n\n"
            )
        prompt = (
            task
            + f"LANGUAGE (MANDATORY): {script_rule}"
            + (
                " This is the language of the whole conversation — use it even if the user's "
                "last message above is short or in a different language."
                if resolved else ""
            )
        )
        try:
            call = provider.complete(
                messages=[{"role": "user", "content": prompt}],
                model=model,
                timeout=5.0,
            )
            # Vertex's complete() treats `timeout` as advisory, so enforce a
            # ceiling here; OpenRouter already honours it internally.
            if provider.name == self._vertex_provider:
                raw = await asyncio.wait_for(call, timeout=6.0)
            else:
                raw = await call
            raw = raw.strip()
            # Strip markdown code fences if present
            if raw.startswith("```"):
                raw = re.sub(r"^```[^\n]*\n?", "", raw)
                raw = re.sub(r"```$", "", raw).strip()
            import json  # noqa: PLC0415
            suggestions = json.loads(raw)
            if isinstance(suggestions, list):
                return [str(s)[:60] for s in suggestions[:2]]
        except Exception as exc:
            logger.warning("suggestions_generation_failed", error=str(exc))
        return []

    async def summarize_memory_note(self, system_prompt: str, user_text: str) -> str:
        """Rewrite the devotee-memory note.

        Model = the admin panel's "memory" pick, else the suggestions default
        (vertex flash-lite) — a tiny, latency-tolerant background call, never
        the main chat model. Returns "" on any failure so the caller
        (devotee_memory.update_memory) leaves the existing note untouched.
        """
        provider, model = await self._aux_target("memory")
        if provider is None:
            return ""
        try:
            # Fold the instruction into a single user turn — matches how
            # generate_suggestions calls the provider (no separate system role).
            call = provider.complete(
                messages=[{"role": "user", "content": f"{system_prompt}\n\n{user_text}"}],
                model=model,
                timeout=8.0,
            )
            if provider.name == self._vertex_provider:
                raw = await asyncio.wait_for(call, timeout=9.0)
            else:
                raw = await call
            return (raw or "").strip()
        except Exception as exc:
            logger.warning("memory_summary_failed", error=str(exc))
            return ""

    async def extract_problem_card(self, user_msgs: list[str], prompt: str = PROBLEM_CARD_PROMPT) -> dict | None:
        """V20: fill the problem card (what happened / who / what they want) from the
        devotee's OWN words. Cheap helper model (the "memory" slot), short timeout.
        None on any failure — chat_flow.decide_v20_stage then falls back to V18's
        plain rule, so a slow helper never stalls the chat."""
        msgs = [m.strip() for m in user_msgs if (m or "").strip()][-8:]
        if not msgs:
            return None
        provider, model = await self._aux_target("memory")
        if provider is None:
            return None
        user_text = (
            "DEVOTEE'S MESSAGES IN THIS CHAT (oldest first):\n"
            + "\n".join(f"{i}. {m[:500]}" for i, m in enumerate(msgs, 1))
        )
        t0 = time.monotonic()
        try:
            raw = await asyncio.wait_for(
                provider.complete(
                    messages=[{"role": "user", "content": f"{prompt}\n\n{user_text}"}],
                    model=model, timeout=3.0,
                ),
                timeout=3.5,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("v20_card_failed", error=str(exc))
            return None
        card = _parse_card(raw)
        logger.info(
            "v20_card", ms=round((time.monotonic() - t0) * 1000), parsed=card is not None,
            missing=chat_flow.card_missing(card),
        )
        return card

    async def read_reply(self, kind: str, god_question: str, reply: str) -> str | None:
        """V24 reader: what a short reply MEANS. kind "offer" -> yes / no / unsure / other (reply to the
        practice offer); "ampm" -> am / pm / unknown / other (reply to the AM/PM question). Cheap helper
        model (the "memory" slot), short timeout. None on any failure: the caller then uses today's word
        lists for that one message. Never logs the user's text. (Aryaman 2026-10-29)"""
        if kind not in _V24_READER_ANSWERS or not (reply or "").strip():
            return None
        try:
            provider, model = await self._aux_target("memory")
        except Exception:  # noqa: BLE001
            return None
        if provider is None:
            return None
        prompt = ((_V26_ASKS_PROMPT if kind == "asks" else _V24_READER_PROMPT).replace("{god_question}", (god_question or "")[:600])
                  .replace("{reply}", reply.strip()[:300]))
        t0 = time.monotonic()
        answer: str | None = None
        try:
            raw = await asyncio.wait_for(
                provider.complete(messages=[{"role": "user", "content": prompt}], model=model, timeout=3.0),
                timeout=3.5,
            )
            answer = _parse_reader(raw, kind)
        except Exception as exc:  # noqa: BLE001
            logger.warning("v24_reader_failed", kind=kind, error=type(exc).__name__)
        logger.info("v24_reader", kind=kind, answer=answer,
                    ms=round((time.monotonic() - t0) * 1000))
        return answer

    async def read_issue_message(self, prompt: str) -> str | None:
        """V25 Phase A problem reader: the raw text the helper model returns for
        devotee_issues.ISSUE_READER_PROMPT (already filled in), or None on any
        failure. Same helper model and short timeout as read_reply (the "memory"
        slot). Parsing and validation are the caller's (devotee_issues.parse_reader).
        Never logs the prompt or the reply: they hold the person's words."""
        if not (prompt or "").strip():
            return None
        try:
            provider, model = await self._aux_target("memory")
        except Exception:  # noqa: BLE001
            return None
        if provider is None:
            return None
        try:
            return await asyncio.wait_for(
                provider.complete(messages=[{"role": "user", "content": prompt}], model=model, timeout=3.0),
                timeout=3.5,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("issue_reader_call_failed", error=type(exc).__name__)
            return None

    async def return_chat_on(self, flow_profile_id: str | None = None, scope: str = "live") -> bool:
        """True when the return chat switch is on for this scope and the live (or previewed)
        profile runs the V23 flow. When False, no return-chat work happens at all."""
        base = (flow_profile_id or (await _load_active_profile())["id"]).split("+")[0]
        if base not in _RETURN_CHAT_PROFILES:
            return False
        from app.dependencies import get_firestore_client  # noqa: PLC0415
        from app.services import chat_settings_service  # noqa: PLC0415
        return await chat_settings_service.resolve_return_chat_enabled(get_firestore_client(), scope)

    async def plan_v20_turn(
        self,
        query: str,
        history: list[dict],
        uid: str | None = None,
        god: str | None = None,
        flow_profile_id: str | None = None,
        birth_frame: dict | None = None,
        return_plan: dict | None = None,
    ) -> dict | None:
        """V20 pre-turn work: which profile is live and — until the verse has been
        given — the problem card. Does NOT touch the verse search (retrieval stays
        build_contextual_query). None when the live (or previewed) profile is not V20.
        return_plan (V25 only, return_flow.plan_turn): rides along as plan["ret"]; for an
        older problem (mode "return") there is no card, birth check or offer reader, because
        none of those first-chat steps run."""
        base = (flow_profile_id or (await _load_active_profile())["id"]).split("+")[0]
        if base not in _V20_PROFILES:
            return None
        stages = [chat_flow.base_stage(r.get("stage")) for r in _flow_deity_replies(history)]
        plan: dict = {"profile": base, "card": None}
        if return_plan and base in _RETURN_CHAT_PROFILES:
            plan["ret"] = return_plan
            if return_plan.get("mode") == "return":
                return plan
        if base in _V26_PROFILES:
            return await self._plan_v26_turn(plan, query, history)
        if base in _V24_PROFILES and uid and not chat_flow.is_safety_signal(query):
            plan["birth"] = await self._plan_birth(query, history, uid, birth_frame)
        if base in _V24_PROFILES and not chat_flow.is_safety_signal(query):
            # V24 reader (Aryaman 2026-10-29): only when god's last reply was the practice offer
            replies = [r for r in _flow_deity_replies(history) if r.get("stage") != chat_flow.ACK]
            last = next((r for r in reversed(replies) if r.get("stage")), None)
            if last and chat_flow.base_stage(last["stage"]) == chat_flow.C_TALK_OFFER:
                plan["reader_offer"] = await self.read_reply("offer", last.get("content") or "", query)
        if chat_flow.C_VERSE in stages or chat_flow.PRACTICE in stages:
            return plan                       # understanding is done; no helper call
        if self._is_simple_greeting(query) and not history:
            return plan                       # a bare "hi": the greeting needs no card
        user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"] + [query]
        plan["card"] = await self.extract_problem_card(user_msgs)
        return plan

    async def _plan_v26_turn(self, plan: dict, query: str, history: list[dict]) -> dict:
        """V26: the helpers run together, so the turn waits for the slowest, never the sum. Any of them
        failing leaves its answer out and the flow carries on."""
        if chat_flow.is_safety_signal(query) or (self._is_simple_greeting(query) and not history):
            return plan
        replies = [r for r in _flow_deity_replies(history) if r.get("stage") != chat_flow.ACK]
        last = next((r for r in reversed(replies) if r.get("stage")), None)
        last_text = (last or {}).get("content") or ""
        at_offer = bool(last) and chat_flow.base_stage(last["stage"]) == chat_flow.C_TALK_OFFER
        user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"]
        ret = plan.get("ret") or {}
        if ret.get("mode") == "first":          # a new problem in a return chat: its card is that problem's alone
            user_msgs = list(ret.get("flow_user_msgs") or [])
        user_msgs = [*user_msgs, query]
        card, asks, offer = await asyncio.gather(
            self.extract_problem_card(user_msgs, prompt=V26_CARD_PROMPT),
            self.read_reply("asks", last_text, query),
            self.read_reply("offer", last_text, query) if at_offer else asyncio.sleep(0, None),
        )
        plan.update(card=card, asks=asks, reader_offer=offer)
        return plan

    async def _plan_birth(self, query: str, history: list[dict], uid: str,
                          birth_frame: dict | None) -> dict | None:
        """V24: the birth-detail state of this chat (frame over the rag-engine cache, then the user's
        answers to the c_birth replies). Reads only rag-engine's own Firestore, never the app's.
        None = the feature is off for this turn (no uid, or an error): no c_birth, no chart lines."""
        try:
            db = None
            try:
                from app.dependencies import get_firestore_client  # noqa: PLC0415
                db = get_firestore_client()
            except Exception:  # noqa: BLE001
                db = None
            frame = astro.normalize_frame(birth_frame)
            cache = await astro.load_cache(db, uid)
            base = astro.merge_birth(birth_frame, cache)
            pairs = chat_flow.birth_pairs(history, query)
            places = chat_flow.birth_candidate_places(pairs)
            if base.get("place") and base.get("lat") is None:
                places.append(base["place"])
            geo = await astro.geocode_many(places) if places else {}
            if base.get("place") and base.get("lat") is None:
                g = geo.get(base["place"].strip().lower())
                if g:
                    base["lat"], base["lon"] = g["lat"], g["lon"]
            ampm = await self._read_ampm(db, uid, cache, pairs, chat_flow.birth_questions(history, query))
            res = chat_flow.resolve_birth(base, pairs, geo, ampm_answers=ampm)
            res["cache"] = cache
            res["from_frame"] = bool(frame)
            return res
        except Exception as exc:  # noqa: BLE001 — never block a turn on the astro feature
            logger.warning("astro_plan_failed", error=type(exc).__name__)
            return None

    async def _read_ampm(self, db, uid: str, cache: dict, pairs: list[tuple[str, str]],
                         questions: list[str]) -> dict[int, str]:
        """V24 reader (Aryaman 2026-10-29): pair index -> am / pm / unknown / other for each answer to the
        AM/PM question. The birth check replays the whole chat every turn, so an answer is read once and
        kept in the rag-engine astro cache ("reader_ampm", keyed by the reply text) and reused after."""
        out: dict[int, str] = {}
        saved = dict(cache.get("reader_ampm") or {})
        fresh = False
        for i, (stage, ans) in enumerate(pairs):
            if chat_flow.stage_suffix(stage) != "ampm" or not (ans or "").strip():
                continue
            key = hashlib.sha1(ans.encode("utf-8")).hexdigest()[:16]
            got = saved.get(key)
            if got not in _V24_READER_ANSWERS["ampm"]:
                q = questions[i] if i < len(questions) and questions[i] else "Was that time AM or PM?"
                got = await self.read_reply("ampm", q, ans)
                if got:
                    saved[key] = got
                    fresh = True
            if got:
                out[i] = got
        if fresh:
            await astro._merge_write(db, uid, {"reader_ampm": saved})
        return out

    async def _v24_save_birth(self, birth: dict, uid: str, step: str | None) -> None:
        """Side effects of this turn's c_birth state, in rag-engine's own Firestore only."""
        try:
            wants_mark = birth.get("asked_now") and step == chat_flow.C_BIRTH
            wants_save = birth.get("final_now") and birth.get("save")
            if not (wants_mark or wants_save):
                return
            from app.dependencies import get_firestore_client  # noqa: PLC0415
            db = get_firestore_client()
            if wants_mark:
                await astro.mark_asked(db, uid)
            if wants_save:
                source = "frame" if birth.get("from_frame") and not birth.get("corrected") else "chat"
                await astro.save_birth(db, uid, birth["details"], source)
        except Exception as exc:  # noqa: BLE001
            logger.warning("astro_save_failed", error=type(exc).__name__)

    async def _v24_chart_lines(self, birth: dict, uid: str, lang: str, tu: bool, name: str,
                               user_msgs: list[str]) -> str:
        """The code-written chart lines for the practice reply, or "" (any failure: no chart lines)."""
        try:
            from app.dependencies import get_firestore_client  # noqa: PLC0415
            try:
                db = get_firestore_client()
            except Exception:  # noqa: BLE001
                db = None
            d = birth["details"]
            facts = (await astro.get_facts(db, uid, d, birth.get("cache")) if astro.chartable(d)
                     else await astro.get_facts_no_time(db, uid, d, birth.get("cache")))
            if not facts:
                return ""
            category = astro_text.problem_category(user_msgs)
            return astro_text.chart_lines(facts, lang, tu=tu, name=name, category=category)
        except Exception as exc:  # noqa: BLE001
            logger.warning("astro_fail", endpoint="chart_lines", status=None, error=type(exc).__name__)
            return ""

    def v23_stage(self, query: str, history: list[dict], v20_plan: dict | None) -> str | None:
        """V23's step for this reply, known BEFORE retrieval (Aryaman 2026-10-14, cost +
        speed): only the verse step searches the books and reads the scripture canon,
        only the practice step reads the Practice Map. Pure code, the same decision
        generate_stream uses, so the two always agree. None = not V23, or a greeting /
        safety turn (no step)."""
        # [R-H69] A level-2 turn or the crisis hold: care, before anything else (no verse, no
        # practice, no search). On older flows the hold keeps OPEN, as before.
        care = chat_flow.care_stage(history)
        if care and (v20_plan or {}).get("profile") in _V23_FLOW_PROFILES:
            return care
        ret = (v20_plan or {}).get("ret")
        if ((v20_plan or {}).get("profile") in _RETURN_CHAT_PROFILES and ret and ret.get("mode") == "return"
                and ret.get("stage") and not chat_flow.is_safety_signal(query)):
            return ret["stage"]                  # V25 return chat: decided by chat_flow.decide_return_stage
        if ((v20_plan or {}).get("profile") not in _V23_FLOW_PROFILES
                or self._is_simple_greeting(query) or chat_flow.is_safety_signal(query)):
            return None
        user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"]
        replies = _flow_deity_replies(history)
        if ret and ret.get("mode") == "first":
            # V25: a new problem in a return chat runs the first-chat flow on THAT problem's replies only.
            replies, user_msgs = ret.get("flow_replies") or [], ret.get("flow_user_msgs") or []
        if v20_plan.get("profile") in _V26_PROFILES:
            return chat_flow.decide_v26_stage(
                replies, query, v20_plan.get("card"),
                seed_text=(user_msgs[0] if user_msgs else query), user_msgs=user_msgs,
                wants_verse=_wants_scripture_content(query, history), ask_cap=chat_flow.V22_ASK_CAP,
                reader_offer=v20_plan.get("reader_offer"), asks=v20_plan.get("asks"))
        return chat_flow.decide_v20_stage(
            replies, query, v20_plan.get("card"),
            seed_text=(user_msgs[0] if user_msgs else query), v21=True, v22=True,
            ask_cap=chat_flow.V22_ASK_CAP, wants_verse=_wants_scripture_content(query, history),
            v23=True, user_msgs=user_msgs,
            v24=v20_plan.get("profile") in _V24_PROFILES, birth=v20_plan.get("birth"),
            reader_offer=v20_plan.get("reader_offer"),
        )

    def retrieval_skip_reason(self, query: str, history: list[dict],
                              v20_plan: dict | None) -> str | None:
        """Why this turn must NOT search the books, or None = search. ONE rule shared by
        the live /ws/chat path and the admin preview so they can never disagree.
        On V23 only the verse step quotes scripture; a greeting / safety turn (no step)
        has nothing to quote either. Any other prompt version always retrieves."""
        if (v20_plan or {}).get("profile") not in _V23_FLOW_PROFILES:
            return None
        step = self.v23_stage(query, history, v20_plan)
        if step is None:
            return "greeting_or_safety"
        return None if chat_flow.base_stage(step) == chat_flow.C_VERSE else step

    def _is_simple_greeting(self, query: str) -> bool:
        normalized = re.sub(r"[\s!.,?।-]+", "", query.lower())
        return normalized in {
            "hi", "hello", "hey", "namaste", "namaskar",
            "नमस्ते", "नमस्कार", "harekrishna", "हरेकृष्ण",
            "haribol", "जयश्रीराम", "जयश्रीकृष्ण", "pranam", "प्रणाम",
        }

    # ── per-language provider routing ────────────────────────────────────────

    def _detect_lang_tag(self, query: str, language: str) -> str:
        """Normalized language tag for routing, from the user's ACTUAL message.

        Non-Devanagari Indic scripts are recognised directly (Telugu, Tamil,
        Bengali, ...); Devanagari/Latin fall back to the tuned Hindi / Hinglish /
        English detector. Pure regex — no latency, no API call.
        """
        for tag, pattern in _INDIC_SCRIPT_TAGS:
            if re.search(pattern, query):
                return tag
        _, prepend = self._detect_lang_instruction(query, language, "")
        if "DEVANAGARI" in prepend:
            return "hi"
        if "HINGLISH" in prepend:
            return "hinglish"
        return "en"

    def _select_provider(
        self, query: str, language: str, override: Optional[dict] = None,
    ) -> tuple[ChatProvider, str, Optional[str], bool, str]:
        """Pick the chat provider for this turn.

        Returns (provider, tag, model, cache, reasoning_effort).

        If `override` is set (admin panel forced a specific model), ALL languages
        go to that model — bypassing per-language routing. It runs on OpenRouter,
        or on native Vertex when the override is marked provider="vertex" (Google
        models, lower latency). Otherwise routing keys on the detected language tag
        exactly as before (GLM for hi/hinglish/en, default/Gemini for everything else).
        """
        if override:
            slug = override["slug"]
            reasoning = override.get("reasoning", self._reasoning_effort)
            # Vertex-routed override → native Gemini. Strip any "google/" gateway
            # prefix so the slug is a bare Vertex model id (google/gemini-x → gemini-x).
            if override.get("provider") == "vertex":
                provider = self._providers.get(self._vertex_provider)
                if provider is not None:
                    vertex_model = slug.split("/", 1)[-1]
                    # Vertex ignores cache/reasoning; caching is implicit.
                    return provider, f"override:{slug}", vertex_model, False, reasoning
                logger.warning("model_override_vertex_unavailable_falling_back", slug=slug)
                # Fall through: try OpenRouter with the original slug as a safety net.

            provider = (
                self._providers.get(self._openrouter_provider)
                or self._providers.get(self._default_provider)
            )
            if provider is None:
                raise RuntimeError(
                    f"No provider available for model override "
                    f"(wanted={self._openrouter_provider}, default={self._default_provider})"
                )
            # Only honour the override on a provider that can actually take a model
            # id; if it fell through to the default (e.g. Gemini), drop the override.
            if provider.name == self._openrouter_provider:
                return (
                    provider,
                    f"override:{slug}",
                    slug,
                    bool(override.get("supports_cache", False)),
                    reasoning,
                )
            logger.warning("model_override_ignored_no_openrouter", slug=slug)

        tag = self._detect_lang_tag(query, language)
        name = "glm" if tag in self._glm_languages else self._default_provider
        provider = self._providers.get(name) or self._providers.get(self._default_provider)
        if provider is None:
            raise RuntimeError(
                f"No chat provider available (wanted={name}, default={self._default_provider})"
            )
        return provider, tag, None, False, self._reasoning_effort

    async def _resolve_model_override(self) -> Optional[dict]:
        """Read the admin-panel model override, failing safe to None (auto)."""
        if self._model_override_resolver is None:
            return None
        try:
            return await self._model_override_resolver()
        except Exception as exc:  # noqa: BLE001
            logger.warning("model_override_resolve_failed", error=str(exc))
            return None

    async def _provider_stream_with_fallback(
        self,
        primary: ChatProvider,
        system_prompt: str,
        messages: list[dict[str, str]],
        *,
        model: Optional[str] = None,
        cache: bool = False,
        reasoning_effort: Optional[str] = None,
        served: Optional[dict] = None,
    ) -> AsyncGenerator[str, None]:
        """Stream from the chosen provider; on early failure (e.g. GLM throttle/
        error) fall back to the default provider — but only if nothing was emitted
        yet, so the user never sees a half-answer switch models mid-stream.

        The fallback always uses the default provider's own model with caching off
        (it serves one fixed model and need not honour the override).

        `served`, when given, is updated in place with the provider/model that
        ACTUALLY streamed the reply — the caller's log must reflect a fallback,
        not the intended selection (a silent 12-30 s 2.5-pro fallback once hid
        behind the override tag for days).
        """
        effort = reasoning_effort or self._reasoning_effort
        emitted = False
        t0 = time.monotonic()
        if served is not None:
            served["provider"] = primary.name
            served["model"] = model or primary.default_model
            served["fell_back"] = False
        try:
            async for delta in primary.stream(
                system_prompt=system_prompt,
                messages=messages,
                reasoning_effort=effort,
                model=model,
                cache=cache,
            ):
                emitted = True
                yield delta
        except Exception as exc:
            fallback = self._providers.get(self._default_provider)
            if not emitted and fallback is not None and fallback.name != primary.name:
                # code/status: google.genai APIError carries e.g. 429 +
                # RESOURCE_EXHAUSTED (quota) vs 404 NOT_FOUND (model not in region)
                # vs 5xx. failed_after_ms = time the user already waited before
                # the fallback even started — the hidden cost of a failing primary.
                logger.warning(
                    "llm_provider_fallback",
                    primary=primary.name, fallback=fallback.name, error=str(exc)[:500],
                    error_type=type(exc).__name__,
                    error_code=getattr(exc, "code", None),
                    error_status=getattr(exc, "status", None),
                    failed_after_ms=round((time.monotonic() - t0) * 1000),
                )
                if served is not None:
                    served["provider"] = fallback.name
                    served["model"] = fallback.default_model
                    served["fell_back"] = True
                async for delta in fallback.stream(
                    system_prompt=system_prompt,
                    messages=messages,
                    reasoning_effort=self._reasoning_effort,
                ):
                    yield delta
            else:
                logger.error(
                    "llm_stream_error", provider=primary.name, error=str(exc), emitted=emitted,
                )
                raise

    # ── streaming ──────────────────────────────────────────────────────────

    async def generate_stream(
        self,
        query: str,
        context_chunks: list[DocumentChunk],
        history: list[dict],
        language: str = "en",
        user_tier: str = "all",
        god: str | None = None,
        uid: str | None = None,
        memory: str = "",
        memory_last_seen: "_dt.datetime | None" = None,
        memory_lang: str | None = None,
        devotee_name: str = "",
        devotee_facts: list[dict] | None = None,
        system_prompt_override: str | None = None,
        augmented_query_template_override: str | None = None,
        greeting_template_override: str | None = None,
        chat_model_override: dict | None = None,
        apply_production_model: bool = True,
        stage_result: dict | None = None,
        flow_profile_id: str | None = None,
        v20_plan: dict | None = None,
        birth_frame: dict | None = None,
        verse_retry: bool = True,   # [R-H14] routes pass their scope's chat_settings switch
        verse_stream: bool = False,  # [R-H18] stream the verse reply (its search used verse-level books)
        stream_filter: bool = False,  # [R-H28] drop promise/planet/revenge/forecast sentences before sending
        practice_lang: bool = False,  # the practice step gets the practice map in the chat's language
    ) -> AsyncGenerator[str, None]:
        # chat_model_override: force a specific model for THIS call only (the admin
        #   panel's test/preview chat). Takes precedence over everything.
        # apply_production_model: when False, the live production model selection is
        #   NOT consulted — used by the test path so previews never read (or are
        #   affected by) the production toggle, and vice versa.
        # Hard streaming ceiling — a SAFETY NET against a runaway reply, nothing
        # more. The prompt owns the real targets per stage (UNDERSTAND 35 · LISTEN
        # 60 · ANSWER 60 · WISDOM 100/130 · PRACTICE 75) and its own absolute
        # ceiling: "never more than 150". This must therefore be >= 150 — when the
        # net is TIGHTER than the contract it enforces, it amputates replies that
        # obeyed the prompt. It did exactly that: at 140 it cut WISDOM turns
        # mid-flow and threw away the promise and the closing question, which is
        # what killed the conversation on the wisdom turn. 150 = the prompt's own
        # ceiling; the drain then finishes the sentence in flight.
        max_words = 150
        drain_ceiling = 20

        def _count_prose_words(text: str) -> int:
            """Word count for the cap, matching the prompt's exemption exactly:
            "verse + translation lines exempt" (Rule 10).

            Blockquote lines are the verse. The TRANSLATION is not a blockquote —
            Rule 6 puts it as a plain line straight after the verse block — so a
            quoted line immediately following a blockquote is the translation and
            is exempt too. Counting it (as this did) made the ceiling ~23 words
            tighter than the prompt's for every verse-bearing reply, i.e. exactly
            on the WISDOM turn where the closing question lives.
            """
            total = 0
            prev_was_verse = False
            for line in text.split("\n"):
                stripped = line.strip()
                if not stripped:
                    continue  # blank lines don't reset "what came before"
                if stripped.startswith(">"):
                    prev_was_verse = True
                    continue
                is_translation = prev_was_verse and stripped[0] in "\"“'"
                prev_was_verse = False
                if is_translation:
                    continue
                total += len(re.findall(r"\S+", line))
            return total

        # If overrides are provided (e.g. from admin prompt-test endpoint), use
        # them directly and skip the Firestore profile lookup entirely.
        has_prompt_override = bool(
            system_prompt_override or augmented_query_template_override or greeting_template_override
        )
        # Model-override precedence (must not change): an explicit per-call
        # override always wins and needs no resolve; apply_production_model=False
        # (panel preview) must NEVER read the production toggle, so the resolver
        # coroutine is only scheduled when it's actually going to be used.
        needs_model_resolve = chat_model_override is None and apply_production_model

        # Fire the two independent Firestore reads concurrently instead of
        # serially — each already has its own fallback on failure, so no
        # return_exceptions handling is needed here.
        coros: list = []
        if not has_prompt_override:
            coros.append(_load_active_profile(user_tier=user_tier))
        if needs_model_resolve:
            coros.append(self._resolve_model_override())
        gathered = iter(await asyncio.gather(*coros)) if coros else iter(())

        if has_prompt_override:
            profile = {
                "id": "override",
                "system_prompt": system_prompt_override or _FALLBACK_SYSTEM_PROMPT,
                "augmented_query_template": augmented_query_template_override or _FALLBACK_AUGMENTED_TEMPLATE,
                "greeting_template": greeting_template_override or _FALLBACK_GREETING_TEMPLATE,
            }
        else:
            profile = next(gathered)
        system_prompt       = profile["system_prompt"]
        augmented_template  = profile["augmented_query_template"]
        greeting_template   = profile["greeting_template"]
        active_profile_id   = profile["id"]
        # "v14+diwali" = base v14 with a festival overlay — the base decides the flow.
        # flow_profile_id: the admin preview sends prompt TEXT as overrides (id
        # "override"), so it names the profile it is previewing — otherwise a v14
        # preview would run the v14 prompt on the old arc.
        base_profile_id = (flow_profile_id or active_profile_id).split("+")[0]
        mood_flow = base_profile_id in _MOOD_FLOW_PROFILES
        companion_flow = base_profile_id in _COMPANION_PROFILES
        ask_flow = base_profile_id in _ASK_FLOW_PROFILES
        light_flow = base_profile_id in _LIGHT_FLOW_PROFILES
        v17_flow = base_profile_id in _V17_PROFILES
        v20_flow = base_profile_id in _V20_PROFILES
        v21_flow = base_profile_id in _V21_PROFILES
        v22_flow = base_profile_id in _V22_PROFILES
        v23_flow = base_profile_id in _V23_FLOW_PROFILES
        v24_flow = base_profile_id in _V24_PROFILES
        v26_flow = base_profile_id in _V26_PROFILES
        dash_flow = v24_flow or v26_flow      # the long-dash cleaner runs on both
        # V22: 3 questions before the verse ("v22-3q" is the same as "v22").
        v22_ask_cap = chat_flow.V22_ASK_CAP
        if v20_flow and v20_plan is None:
            # chat.py plans the turn before retrieval; other callers (lang_eval) get it here.
            v20_plan = await self.plan_v20_turn(query, history, uid, god, flow_profile_id=base_profile_id,
                                                birth_frame=birth_frame)
        v20_plan = v20_plan or {}
        # V25: a chat with problem records from before this visit (return_flow.plan_turn). `ret` is None
        # for every other profile and for a first chat, and then nothing below differs from V24.
        ret = v20_plan.get("ret") if base_profile_id in _RETURN_CHAT_PROFILES else None
        v25_return = bool(ret and ret.get("mode") == "return")
        # Cross-session memory (note, facts, name, date line) runs for EVERY profile:
        # memory is per (devotee, deity), so switching versions never loses it.
        memory_flow = True
        # Tell chat.py which flow answered: "companion" = the scripted v18 engine
        # (fixed lines + chips); "memory" = run the background note write.
        if stage_result is not None:
            stage_result["companion"] = companion_flow
            stage_result["v20"] = v20_flow
            stage_result["memory"] = memory_flow
            stage_result["profile"] = base_profile_id  # which prompt version answered
            # The conversation's language so far (hindi / hinglish / en / None) —
            # memory stores it so a returning devotee is answered in it.
            stage_result["lang"] = _resolve_chat_language(query, history)

        # Layer the per-deity identity ON TOP of the deity-neutral base engine.
        # The identity/canon block is prepended EARLY (models weight early text as
        # identity); any per-deity behaviour override is appended LATE (recency)
        # below. The persona = the god's one Firestore record (deity_mappings, [R-H47])
        # laid on the code copy (deity_profile_service). Alias normalisation +
        # unknown-god fallback live in prompt_deities; an unknown/unset god with no
        # Firestore override resolves to the formless-divine default and is logged
        # so a frontend↔RAG god-id mismatch surfaces instead of going silently
        # generic.
        persona, god_known = await _load_deity_persona(god)
        if god and not god_known:
            logger.warning("deity_persona_unknown_god_fell_back_to_default", god=god)
        v23_full = self.v23_stage(query, history, v20_plan) if v23_flow else None
        v23_step = chat_flow.base_stage(v23_full)
        practice_step = v23_step == chat_flow.PRACTICE
        deity_block = (_render_identity_block(
                           persona, verse=v23_step == chat_flow.C_VERSE, practice=practice_step,
                           lang=_resolve_chat_language(query, history) if practice_step and practice_lang else None)
                       if v23_flow else _render_identity_block(persona))

        context_text = self._build_context(context_chunks)
        is_first_turn = len(history) == 0
        # V25 return chat: "namaste" (or the god-speaks-first signal) is the person's way in, and the
        # reply is the return step, so it is not the plain-greeting turn.
        is_greeting_only = self._is_simple_greeting(query) and not v25_return
        # Turns V15 never adds a question to: the greeting asks its own, the crisis
        # protocol asks the safety question, and OPEN here = a session flagged unsafe.
        ask_turn = ask_flow and not is_greeting_only and not chat_flow.is_safety_signal(query)
        light_turn = light_flow and not is_greeting_only and not chat_flow.is_safety_signal(query)

        # Detect language deterministically from query text, then give the LLM
        # an explicit instruction — avoids the model guessing and defaulting to
        # Hindi when the deity personality block is written in Hindi/Sanskrit style.
        lang_name = self._lang_config.get_language_name(language) if language not in ("auto", "hi-en") else language
        # V20: plain short English ("not good") is English, not the app-language guess.
        v20_english = (v20_flow and _resolve_chat_language(query, history) is None
                       and _plain_english(query))
        lang_instruction, lang_prepend = self._detect_lang_instruction(
            query, language, lang_name, history=history, god_id=persona.id,
            remembered_lang="en" if v20_english else (memory_lang if memory_flow else None),
        )
        if v21_flow:
            # C11 (prompt health check, Aryaman 2026-10-09): the Hinglish rule said "no
            # Devanagari anywhere" while the verse's first line MUST be the Sanskrit in
            # Devanagari. The verse's Sanskrit lines and a mantra's syllables stay Devanagari.
            lang_instruction = lang_instruction.replace(
                "in Roman — no Devanagari anywhere. ",
                "in Roman — no Devanagari, except the Sanskrit lines of a verse and a mantra's "
                "syllables. ")
            lang_prepend = lang_prepend.replace(
                "EVERY word; no Devanagari;",
                "EVERY word; no Devanagari except a verse's Sanskrit lines and a mantra;")
        if v22_flow:
            # C-6: the reply language was stated up to 8 times. V22 keeps the LANGUAGE
            # OVERRIDE block in the system prompt and the last "Reply in …" line only.
            lang_prepend = ""
        # Language the conversation is actually in (hi / hinglish / en), for the
        # code-appended fallback question — the app UI language is often not it.
        # Nothing clear yet on a Hindi-UI app: the reply went out in Roman Hinglish
        # (see _detect_lang_instruction), so the question must too — not Devanagari.
        chat_lang = {"hindi": "hi", "hinglish": "hi-en", "en": "en"}.get(
            _resolve_chat_language(query, history) or ("en" if v20_english else ""),
            "hi-en" if (language or "").lower() in ("hi", "hinglish") else language,
        )

        # V20 GREETING BANK (Aryaman, 2026-10-08): a bare first greeting gets one of
        # this god's own 3–4 approved lines, picked by code — no model call. See
        # greeting_bank.py. Anything else in the first message goes to the model.
        v22_returning = v22_flow and bool((memory or "").strip())
        v22_first_hello = (v22_flow and not history
                           and len((query or "").split()) <= 5
                           and not chat_flow.PROBLEM_WORDS.search(query or "")
                           # V23: "Mere shadi kab tak hogi" is a real first message, not a hello
                           and not (v23_flow and (chat_flow.is_wish(query or "")
                                                  or chat_flow.is_when_question(query or "")))
                           and not chat_flow.is_safety_signal(query))
        if (v20_flow and not history and greeting_bank.has_bank(persona.id) and not v22_returning
                and not ret
                and chat_flow.base_stage(v23_full) != chat_flow.CARE_RETURN     # [R-H75] the model speaks
                and (_is_v20_bare_greeting(query, self._is_simple_greeting(query))
                     # [R-H69] under care (hold / level 2) only a real hello gets a bank line
                     or (v22_first_hello
                         and chat_flow.base_stage(v23_full) not in (chat_flow.CARE, chat_flow.HARM_OTHER)))):
            g_lang = chat_lang if chat_lang in ("en", "hi-en", "hi") else "en"
            if _resolve_chat_language(query, history) is None and memory_lang:
                g_lang = {"en": "en", "hindi": "hi", "hinglish": "hi-en"}.get(memory_lang, g_lang)
            db = None
            if uid and god:
                from app.dependencies import get_firestore_client  # noqa: PLC0415
                from app.services import devotee_memory  # noqa: PLC0415
                db = get_firestore_client()
                last = await devotee_memory.get_last_greeting(db, uid, god)
            else:
                last = None
            idx = greeting_bank.next_index(persona.id, last, v21=v21_flow, v22=v22_flow)
            text = greeting_bank.render(persona.id, idx, g_lang, devotee_name, v21=v21_flow, v22=v22_flow)
            if db is not None:
                await devotee_memory.set_last_greeting(db, uid, god, idx)
            logger.info("v20_greeting_bank", god=persona.id, index=idx, lang=g_lang,
                        named=bool(devotee_name), returning=last is not None)
            yield text
            return

        # V24: the birth-detail confirmation is code-written text, no model call (like the greeting bank).
        birth = (v20_plan.get("birth") if v24_flow else None) or {}
        if v24_flow and birth and uid:
            await self._v24_save_birth(birth, uid, v23_step)
        if v24_flow and v23_step == chat_flow.C_BIRTH and birth:
            variant = chat_flow.stage_suffix(v23_full)
            kind = {"collect": "collect_date" if (birth["details"].get("date")) else "collect_none"}.get(
                variant, variant)
            text = astro_text.birth_text(kind, chat_lang if chat_lang in astro_text.LANGS else "en",
                                         devotee_name, birth["details"])
            if stage_result is not None:
                stage_result["stage"] = v23_full
            logger.info("v24_c_birth", god=persona.id, variant=variant, lang=chat_lang)
            yield text
            return

        # Inject into system_prompt so Gemini's system_instruction enforces it
        lang_override_block = f"\n\nLANGUAGE OVERRIDE — HIGHEST PRIORITY:\n{lang_instruction}\nThis overrides any previous language instruction in this prompt."
        # Compose: deity identity (early) + base engine + deity worked examples
        # (late — matches where the V11 prompt places its EXAMPLES) + deity
        # behaviour override (late/recency) + language override (kept last so the
        # language rule always wins).
        if v24_flow:
            system_prompt = _v24_system_prompt(system_prompt)
        if v23_flow:
            keep = {
                "verse": v23_step == chat_flow.C_VERSE,
                "practice": v23_step == chat_flow.PRACTICE,
                "after_practice": any(chat_flow.base_stage(r.get("stage")) == chat_flow.PRACTICE
                                      for r in _flow_deity_replies(history)),
            }
            for start, end, step in _V23_STEP_SECTIONS:
                if not keep[step]:
                    system_prompt = _cut_section(system_prompt, start, end)
        if v26_flow:
            asked = chat_flow.v26_parts(v23_full)[0]
            for start, end, step in _V26_STEP_SECTIONS:
                if not asked.startswith(step):
                    system_prompt = _cut_section(system_prompt, start, end)
        system_prompt = deity_block + "\n\n" + system_prompt
        if companion_flow and persona.companion_examples.strip():
            # Written FOR the companion flow, so the model follows their shape too.
            system_prompt += (
                "\n\nWORKED EXAMPLES — follow this flow and voice. Lines in [system adds: ...] "
                "are added by the system after your reply; NEVER write them yourself.\n"
                + persona.companion_examples
            )
        elif persona.examples.strip():
            system_prompt += (
                (
                    "\n\nWORKED EXAMPLES — for your VOICE and words only. Their question-after-question "
                    "shape comes from an older conversation flow: how to shape THIS reply comes from "
                    "the flow rules above.\n"
                    if (mood_flow or companion_flow) else
                    "\n\nWORKED EXAMPLES — copy these patterns, in your own voice:\n"
                )
                + persona.examples
            )
        if persona.behavior_overrides and not v22_flow:
            # V22 (Aryaman 2026-10-10): god files hold only personality and how that
            # god's knowledge base works; the flow is the code's. The old counting
            # cycles lived in this field, so V22 does not read it.
            system_prompt += (
                "\n\nDEITY BEHAVIOUR OVERRIDE (applies to this deity only, "
                "overrides the matching base rule):\n" + persona.behavior_overrides
            )
        # Conduct boundary — injected here, AFTER the behaviour override, so it
        # outranks it, and from code so neither the admin-edited base prompt nor the
        # admin-edited persona overlay can weaken or delete it. Every deity gets it,
        # including ones added later. See _CONDUCT_BOUNDARY_RULE (RG-H60).
        system_prompt += "\n\n" + _CONDUCT_BOUNDARY_RULE

        # CROSS-SESSION MEMORY (every profile). Every turn gets today's date, so "kal interview hai"
        # can be followed up correctly. chat.py passes `memory` (+ when they last
        # visited) only at the START of a session, so the note is a one-inject
        # cost per conversation. Per-deity by construction: the note is stored per
        # (uid, deity), so this is only ever this god's own history.
        if memory_flow:
            _now = _dt.datetime.now(_dt.timezone.utc)
            system_prompt += "\n\n" + _date_line(_now)
            if ret:
                # V25 return chat, every turn of the visit: facts from the problem record plus PERSON and
                # NOTES, in place of _memory_block (no "if their first message..." rule, no same-problem rule).
                system_prompt += _v25_memory_block(memory, memory_last_seen, _now, ret.get("facts") or "")
                logger.info("v25_memory_used", uid=uid, god=god, mode=ret.get("mode"),
                            stage=chat_flow.base_stage(v23_full))
            elif memory and memory.strip():
                system_prompt += _memory_block(memory, memory_last_seen, _now)
                if v22_flow:
                    system_prompt += _V22_SAME_PROBLEM_NOTE
                # Proof memory is USED, not just written (devotee_memory_updated).
                # Never log the note itself — only that it was used, and how old.
                logger.info(
                    "devotee_memory_used",
                    uid=uid, god=god, profile=base_profile_id, note_chars=len(memory),
                    days_since_last_visit=(
                        (_now - memory_last_seen).days if memory_last_seen else None
                    ),
                )
            system_prompt += _facts_block(devotee_facts or [])
            system_prompt += _name_note(devotee_name, _flow_deity_replies(history), query)
        system_prompt += lang_override_block

        # KB VARIANT ROTATION: substitute the Khatu Shyam KB's {variant} slot with
        # a concrete number (1/2/3) the model can match against the retrieved
        # block's [V1]/[V2]/[V3] labels. No-op for every other deity — their
        # composed prompts contain no "{variant}" token. Done AFTER the persona
        # blocks (identity/examples/behaviour) are assembled so it covers them all.
        # {name}/{question} are deliberately left for the model to fill per turn.
        if "{variant}" in system_prompt:
            system_prompt = system_prompt.replace("{variant}", str(_compute_variant(uid)))

        # Retrieval-aware source-of-truth wording (RULE 12). Swap to the RAG
        # phrasing when chunks were retrieved this turn, the LLM-direct phrasing
        # when not — so the system prompt never contradicts what actually got
        # injected into {context_text} below. See _resolve_source_of_truth.
        has_context = bool(context_chunks)
        system_prompt = _resolve_source_of_truth(system_prompt, has_context)

        # Route to a provider. Precedence:
        #   1. per-call test override (panel preview)  → forced, never touches prod
        #   2. live production selection               → unless this is a test call
        #   3. per-language routing                    → default
        if chat_model_override is not None:
            model_override = chat_model_override
        elif needs_model_resolve:
            model_override = next(gathered)
        else:
            model_override = None
        provider, lang_tag, model_id, use_cache, reasoning = self._select_provider(
            query, language, model_override
        )

        greeting_rule = (
            "- This is the FIRST assistant response: one brief greeting is allowed."
            if is_first_turn
            else "- This is NOT the first response. DO NOT greet. DO NOT say Namaste, Hello, \u0928\u092e\u0938\u094d\u0924\u0947, or any greeting word. Jump straight to the answer."
        )

        if is_greeting_only:
            augmented_query = (greeting_template
                .replace("{lang_instruction}", lang_instruction)
                .replace("{greeting_rule}", greeting_rule)
                .replace("{query}", query)
                .replace("{context_text}", context_text))
        else:
            augmented_query = (augmented_template
                .replace("{context_text}", context_text)
                .replace("{lang_instruction}", "" if v22_flow else lang_instruction)
                .replace("{greeting_rule}", greeting_rule)
                .replace("{query}", query))

        # Retrieval-aware footer header ({source_of_truth_header}) — RETRIEVED
        # CONTEXT wording on a retrieval turn, own-knowledge wording otherwise, so
        # the header never contradicts the {context_text} it sits above.
        augmented_query = _resolve_source_of_truth(augmented_query, has_context)

        # Also prepend detected language tag in user turn as belt-and-suspenders
        if lang_prepend:
            augmented_query = lang_prepend + augmented_query

        # Deterministic post-guidance brevity guard. The "return to listening" rule
        # in the (very long) base prompt is followed only probabilistically, so the
        # model often keeps lecturing after it has already taught. Detect in code
        # CODE-ENFORCED STAGE (chat_flow): a fast model can't reliably self-count
        # its UNDERSTAND/WISDOM/LISTEN/PRACTICE turns, so we compute the stage for
        # THIS reply from the deity's prior replies and inject one directive. The
        # model still writes the words; code owns the cadence (3 understand → 1
        # wisdom → 2 listen → 1 practice → repeat). We skip forcing a stage when
        # the user explicitly asked for scripture (let them have it) or on the
        # greeting turn. CRISIS PRE-CHECK: if the message carries a self-harm /
        # hopelessness signal, we inject NO stage directive — the prompt's SAFETY
        # rule (Rule 8) must own the reply, and we must never force WISDOM/PRACTICE
        # over a crisis. (A false positive just skips one turn's directive.)
        # stage_result: an optional mutable dict the caller (chat.py) passes in
        # so it can learn, AFTER the stream completes, which stage actually
        # produced this reply — needed to persist it alongside the message in
        # chat history (chat_flow.decide_stage reads that recorded stage on the
        # next turn instead of re-parsing the reply text; see RG-H53).
        # ORDERING: the directive is appended LAST, after the grounding
        # block below — never before it. A fast model weights the END of the user
        # turn most heavily, and while the directive sat above GROUNDING the tail
        # of it (the commanding promise, and the mandatory closing question) was
        # the part that got dropped. The stage directive is the instruction that
        # must win, so it goes last. Do not move this back above GROUNDING.
        stage_used: str | None = None
        wants_scripture = _wants_scripture_content(query, history)
        if (
            not is_greeting_only
            and (v22_flow or not wants_scripture)
            and not chat_flow.is_safety_signal(query)
        ):
            deity_replies = _flow_deity_replies(history)
            if v23_flow:
                stage_used = v23_full                  # decided above, before the persona block
            elif v20_flow:
                user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"]
                stage_used = chat_flow.decide_v20_stage(
                    deity_replies, query, v20_plan.get("card"),
                    seed_text=(user_msgs[0] if user_msgs else query), v21=v21_flow,
                    v22=v22_flow, ask_cap=v22_ask_cap, wants_verse=v22_flow and wants_scripture,
                    v23=v23_flow, user_msgs=user_msgs, reader_offer=(v20_plan or {}).get("reader_offer"),
                )
            elif companion_flow:
                stage_used = chat_flow.decide_companion_stage(deity_replies, query)
            elif light_flow:
                stage_used = chat_flow.decide_light_stage(
                    deity_replies, query, verse_moment=v17_flow,
                    user_msgs=[m.get("content") or "" for m in history if m.get("role") == "user"])
            elif mood_flow:
                stage_used = chat_flow.decide_mood_stage(deity_replies, query)
            else:
                stage_used = chat_flow.decide_stage(deity_replies)
            # V16: a "haan" to the practice offer is the yes, not a bare nod.
            if not companion_flow and not v20_flow and not (light_flow and stage_used == chat_flow.PRACTICE):
                stage_used = chat_flow.apply_ack_exception(query, deity_replies, stage_used)
            if stage_result is not None:
                stage_result["stage"] = stage_used

        # GROUNDING POLICY (strong-prefer) — only when retrieval actually returned
        # context. Biases the deity to quote/teach from the RETRIEVED passages
        # rather than its own memory, and to NOT fabricate a verse when the corpus
        # has no relevant passage — without hard-refusing every request. Injected
        # per-turn (not baked into the base prompt) so it appears only when there
        # are chunks to ground on; LLM-only turns (retrieval empty/failed) are
        # unaffected and keep working from the model's own canon knowledge.
        if v22_flow and not is_greeting_only:
            augmented_query += _V22_GROUNDING_NOTE if context_chunks else _V22_NO_SCRIPTURE_NOTE
        elif context_chunks and not is_greeting_only:
            augmented_query += (
                "\n\n[GROUNDING — IMPORTANT: The CONTEXT passages above are the "
                "scriptures actually available to you, provided for GROUNDING — their "
                "presence is NOT a cue to quote now. Follow the conversation's natural "
                "pacing: understand the person first, and quote only when the moment "
                "(or the user) genuinely calls for it. WHEN you do quote a verse or give "
                "a scripture-based teaching, take it FROM those CONTEXT passages — do not "
                "recite from memory a verse that is not present there, and never quote a "
                "scripture outside your own canon. If NONE of the CONTEXT passages fits "
                "what the user needs, do NOT invent or recall a verse — speak instead "
                "from your own presence, story, and wisdom, without a scripture quote. "
                "LANGUAGE OF THE PASSAGES: the CONTEXT passages are SOURCE MATERIAL, "
                "never a language example. Whatever script or language they happen to "
                "be in — Hindi, Devanagari, English, Sanskrit — is an accident of the "
                "corpus and tells you NOTHING about what language to reply in. Say "
                "everything you take from them in the USER'S current language, exactly "
                "as you would say it in your own words. The ONE exception is a Sanskrit "
                "shloka you quote: its syllables stay in their original script inside "
                "the '> ' block, while its meaning is rendered in the user's language — "
                "the quoted translation line under the verse too (Hinglish chat → Hinglish), "
                "never copied in the passage's language. "
                "Never let a Hindi passage pull your reply into Hindi.]"
            )
        elif not context_chunks and not is_greeting_only:
            # GROUNDING — nothing retrieved. The citation sanitizer is INERT with no
            # chunks, so this instruction is the ONLY guard against an invented
            # verse. Close the hole deterministically: no scripture is available,
            # so the god must not quote or fabricate one. This is the code-side
            # half of the "only what the books say" guarantee.
            augmented_query += (
                "\n\n[NO SCRIPTURE WAS RETRIEVED FOR THIS TURN — there is none to "
                "quote. Do NOT quote or invent any verse or scripture reference now. "
                "Comfort and guide from your own presence, story, and wisdom instead. You "
                "may still give a practice from your Practice Map if the moment calls "
                "for it.]"
            )
        if companion_flow and not is_greeting_only:
            # Companion overrides the "presence, story, and wisdom" fallback in both
            # grounding notes above: that wording let the model retell scripture
            # scenes (Arjun on the battlefield) as prose instead of quoting a verse.
            augmented_query += (
                "\n\n[SCRIPTURE ONLY AS A VERSE: scripture reaches the devotee ONLY as a "
                "'> ' verse block. Never retell a scripture story, scene or character "
                "(e.g. Arjun on the battlefield) in your own sentences. Where the notes "
                "above say 'story', that does NOT apply to you — without a verse, speak "
                "plainly about THEIR situation. ONLY EXCEPTION: if your DEITY IDENTITY "
                "says your word is your own story, tell it from the CONTEXT, and only "
                "when the move says GIVE YOUR VERSE.]"
            )

        # Last word goes to the stage directive (see ORDERING above).
        if stage_used is not None and companion_flow:
            augmented_query += _COMPANION_DIRECTIVES[stage_used]
            if stage_used == chat_flow.C_CONFIRM and any(
                r.get("stage") == chat_flow.C_CLARIFY for r in deity_replies
            ):
                augmented_query += _C_CONFIRM_NOW
            if chat_flow.is_question(query) and chat_flow.base_stage(stage_used) not in (
                chat_flow.C_CONFIRM, chat_flow.C_FIND_CHOICES, chat_flow.C_FIND_ASK_FIRST,
            ):
                augmented_query += _COMPANION_QUESTION_NOTE
            if _presence_line_recent(deity_replies):
                augmented_query += _NO_PRESENCE_NOTE
            # Language last of all: the Practice Map is English and Flash copied it
            # verbatim into Hinglish chats ("Offer flowers and a diya…").
            augmented_query += _LIGHT_LANG_NOTE.get(chat_lang, _LIGHT_LANG_NOTE["en"])
        elif stage_used is not None and v20_flow:
            # V20: Companion's turn, with the flow note for this step in place of
            # "read the moment". Voice, length and language notes follow as for V17.
            v23_goal_known = v23_flow and chat_flow.goal_stated(
                [m.get("content") or "" for m in history if m.get("role") == "user"] + [query])
            step_note = _v20_note(stage_used, v20_plan.get("card"), v22=v22_flow, v23=v23_flow,
                                  god_id=persona.id, goal_known=v23_goal_known,
                                  # V25 return practice: the V23 note, where the god asks them to come back himself
                                  v24=v24_flow and not (v25_return and chat_flow.base_stage(stage_used) == chat_flow.PRACTICE),
                                  ret=ret if v25_return else None).replace(
                "{offer}", _companion_fixed_line(stage_used, chat_lang))
            if v26_flow:
                v26_base = chat_flow.base_stage(stage_used)
                if v25_return and v26_base in (chat_flow.R_OPEN, chat_flow.R_PRACTICE_ASK, chat_flow.R_INVITE,
                                               chat_flow.R_LISTEN, chat_flow.PRACTICE):
                    # The return chat's own steps, and its practice, where the god asks them to come back himself.
                    v26_step_note = _v26_return_note(v26_base, ret)
                else:
                    v26_step_note = _v26_note(stage_used, v20_plan.get("card"), _v26_assure(stage_used, deity_replies),
                                              lang=chat_lang)
                if v25_return and v26_base == chat_flow.PRACTICE:   # the return practice keeps its note, plus these
                    v26_step_note = step_note + _v26_practice_lang(chat_lang) + "\n\n[" + _V26_LIMITS.strip() + "]"
                if v26_step_note is not None:
                    step_note = v26_step_note
            if v25_return and chat_flow.base_stage(stage_used) == chat_flow.PRACTICE:
                step_note += _V25_ANOTHER_PRACTICE_NOTE.replace("{given}", ret.get("given") or "none")
            if (v21_flow and persona.id == "khatoo_shyam"
                    and chat_flow.base_stage(stage_used) == chat_flow.C_VERSE):
                step_note = _v21_khatu_verse_note(step_note)
            if chat_flow.base_stage(stage_used) in (chat_flow.V_PLAN, chat_flow.V_STAY):
                # [R-H81] after a practice: its exact first day (the push's Day 1), never a guessed "kal"
                practice = next((r.get("content") or "" for r in reversed(deity_replies)
                                 if chat_flow.base_stage(r.get("stage")) == chat_flow.PRACTICE), "")
                if practice:
                    step_note += practice_days.start_day_note(practice, _dt.datetime.now(_dt.timezone.utc)) or ""
            augmented_query += step_note
            if v24_flow and chat_flow.is_astro_talk(query):
                augmented_query += _V24_STARS_NOTE      # code adds the STARS rule note, whatever the step
            if v21_flow and chat_flow.base_stage(stage_used) == chat_flow.V_STAY:
                # C4 (Aryaman 2026-10-09: "Gemini should not do anything on its own"):
                # after the practice Gemini added a second verse on its own. The code
                # decides the verse; this step gets none.
                augmented_query = augmented_query.replace(
                    "Never a second practice on your own.]",
                    "Never a second practice on your own. No new verse.]")
            if (ask_turn and chat_flow.base_stage(stage_used) not in (*_V20_CODE_ASKS, chat_flow.OPEN)
                    and not v26_flow
                    and not (v24_flow and chat_flow.base_stage(stage_used) in (chat_flow.PRACTICE,
                                                                               chat_flow.V_ASK,
                                                                               chat_flow.V_TALK))):
                augmented_query += _V22_ASK_NOTE if v22_flow else _ASK_NOTE
        elif stage_used is not None:
            augmented_query += _STAGE_DIRECTIVES[stage_used].replace(
                "{offer}", _LIGHT_OFFER_LINES.get(chat_lang, _LIGHT_OFFER_LINES["en"]))
            if ask_turn and stage_used not in (chat_flow.OPEN, chat_flow.OFFER):
                augmented_query += _ASK_NOTE
            elif (stage_used == chat_flow.MOOD and not v17_flow
                  and chat_flow.questions_in_a_row(deity_replies) >= 1):
                augmented_query += _NO_QUESTION_NOTE
        elif ask_turn:
            augmented_query += _ASK_NOTE   # direct scripture request: no stage, still asks
        if v17_flow and light_turn and stage_used != chat_flow.OPEN:
            # Repetition guards (eval: "repeats 'main yahin hoon' too often", "keeps re-asking").
            recent = _flow_deity_replies(history)
            # C9 (Aryaman 2026-10-09: "I want god to say they're with them"): on V21's
            # verse and practice replies the god's promise is wanted, so no ban there.
            promise_step = v21_flow and chat_flow.base_stage(stage_used) in (
                chat_flow.C_VERSE, chat_flow.PRACTICE)
            if _presence_line_recent(recent) and not promise_step:
                augmented_query += _NO_PRESENCE_NOTE
            # Concrete help (eval: problem_solving lowest — "never gives real career/money help").
            # Once the verse has landed, every normal reply carries one real-world step.
            # Eval round 2: a step on EVERY reply read as "an HR coach dumping tasks" —
            # so only when they ask for direction, or on every other reply after the verse.
            verse_at = next((i for i, r in enumerate(recent)
                             if chat_flow._has_verse(r.get("content") or "")), None)
            if stage_used == chat_flow.MOOD and verse_at is not None and (
                _HELP_ASK.search(query or "") or (len(recent) - verse_at) % 2 == 0
            ):
                augmented_query += _V21_PRACTICAL_STEP_NOTE if v21_flow else _PRACTICAL_STEP_NOTE
            # Code owns the verse moment (chat_flow.L_VERSE). Before it, Gemini read
            # "pareshan… bahut kuch ho chuka hai" as "sinking" and gave a verse
            # before anyone knew what happened.
            if stage_used == chat_flow.MOOD and verse_at is None:
                user_msgs = [m.get("content") or "" for m in history if m.get("role") == "user"]
                augmented_query += (
                    _UNDERSTAND_IT_NOTE if chat_flow.situation_just_named(query, user_msgs)
                    else _NO_VERSE_YET_NOTE
                )
            asked = _recent_questions(recent)
            if asked:
                augmented_query += ("\n\n[You already asked: " + " | ".join(asked)
                                    + " — do NOT ask these again in any wording.]")
        # V17: a first message with no problem in it ("hello bagwan") is a greeting —
        # the 12-word cap must be restated last, or it came back as 23 words.
        # A long first message is a problem being shared even when no PROBLEM_WORDS hit
        # (RG-H157: the word list misses plenty), so only a short one counts as a hello.
        first_msg = v17_flow and not history and not v25_return
        first_hello = (first_msg and len((query or "").split()) <= 5
                       and not chat_flow.PROBLEM_WORDS.search(query or ""))
        greeting_note = (_RETURN_GREETING_NOTE if memory_flow and (memory or "").strip()
                         else _LIGHT_GREETING_NOTE)
        if v17_flow and _HOW_ARE_YOU.search(query or ""):
            augmented_query += _HOW_ARE_YOU_NOTE
        if light_turn and stage_used != chat_flow.OPEN:
            augmented_query += (
                ("" if v22_flow else _LIGHT_PRACTICE_LENGTH_NOTE) if stage_used == chat_flow.PRACTICE
                else greeting_note if first_hello
                else _FIRST_SHARE_NOTE if first_msg
                else _V22_LENGTH_NOTE if v22_flow else _LIGHT_LENGTH_NOTE
            )
            if v20_flow:
                # V20 (Aryaman, 2026-10-08): "a friend" was the old note's own example
                # — "someone" became "your friend", and "silence at home" was added. And
                # more warmth: lean into the god's own personality on every reply.
                augmented_query += _V20_OWN_WORDS_NOTE + _V20_VOICE_NOTE.format(
                    name=persona.display_name or "your deity")
                if not first_hello:
                    augmented_query += _v20_specific_notes(
                        stage_used, v20_plan.get("card"), history, query,
                        v22=v22_flow, god_id=persona.id)
                if (v21_flow and stage_used is not None
                        and chat_flow.base_stage(stage_used) not in (chat_flow.C_VERSE, chat_flow.PRACTICE)
                        and (any(chat_flow._has_verse(r.get("content") or "")
                                 for r in _flow_deity_replies(history))
                             # V22: from the first verse step on, even if that verse was cut
                             or (v22_flow and any(chat_flow.base_stage(r.get("stage")) == chat_flow.C_VERSE
                                                  for r in _flow_deity_replies(history))))):
                    # Every reply after the verse (the practice itself is the Practice Map's).
                    augmented_query += _V21_ADVICE_RULES
                if v21_flow and stage_used is not None:
                    augmented_query += _V22_NO_PRIEST_NOTE if v22_flow else _V21_NO_PRIEST_NOTE
            elif v17_flow:
                augmented_query += _NO_INVENTED_PEOPLE_NOTE
            # Language last of all — the Practice Map and these notes are English,
            # and Flash follows whatever comes last (a Hinglish chat got an English practice).
            augmented_query += _LIGHT_LANG_NOTE.get(chat_lang, _LIGHT_LANG_NOTE["en"])
            if v20_flow and chat_flow.base_stage(stage_used) == chat_flow.PRACTICE:
                augmented_query += _V20_PRACTICE_LANG_NOTE.get(chat_lang, _V20_PRACTICE_LANG_NOTE["en"])
        if v17_flow and is_greeting_only:   # a plain "hi" uses the greeting template — cap it too
            augmented_query += greeting_note

        if v21_flow and not v22_flow and stage_used is not None:
            # V21 contradiction fixes approved by Aryaman 2026-10-09 (prompt health check).
            if chat_flow.base_stage(stage_used) == chat_flow.PRACTICE:
                # C1: every reply ends with one question, the practice too.
                augmented_query = augmented_query.replace(
                    "stated as fact, ending on a full stop. No second practice, no new verse, no "
                    "extra reflection, no question. Three parts, then stop.",
                    "stated as fact, then ONE short question about starting it. No second practice, "
                    "no new verse, no extra reflection. Three parts, then stop.",
                ).replace(
                    "Your closing line is a STATEMENT ('I will be with you in every count.') — never "
                    "a question, and never asking them to come back and tell you what they felt.",
                    "Never ask them to come back and tell you what they felt.",
                ).replace(" Under ~70 words for all three parts.", "")   # C10: 40 words stays
            else:
                if stage_used == f"{chat_flow.V_ASK}:name":
                    # Aryaman 2026-10-10 ("my sister is dying"): the name step also got "you
                    # may offer a choice of two", and Gemini asked "Is she in the hospital?"
                    # instead of her name. The choice of two stays on the other questions.
                    augmented_query = augmented_query.replace(
                        _v20_choice_rule(v20_plan.get("card")), "")
                # Advice points inward (Aryaman 2026-10-09): no "what to say, to whom".
                for old, new in _V21_STEP_SWAPS:
                    augmented_query = augmented_query.replace(old, new)
                # C13: no practice outside the practice step (the offer comes first).
                augmented_query = augmented_query.replace(
                    " You may still give a practice from your Practice Map if the moment calls for it.", "")

        # [R-H69] Care (a level-2 turn or the crisis hold) goes LAST, after every other note, so
        # it wins, and also on turns the old safety word list hears (those get no step note and
        # left the prompt's Rule 8 to ask "are you thinking of harming yourself?").
        # Harm to someone else gets its own note the same way (chat 2c).
        base = chat_flow.base_stage(v23_full)
        if base in (chat_flow.CARE, chat_flow.HARM_OTHER, chat_flow.CARE_RETURN):
            augmented_query += (safety.harm_note(persona.id) if base == chat_flow.HARM_OTHER else
                                safety.care_return_note(persona.id, chat_flow.stage_suffix(v23_full))
                                if base == chat_flow.CARE_RETURN else
                                safety.care_note(persona.id,
                                                 give_number=chat_flow.stage_suffix(v23_full) != "held"))
            if stage_result is not None:
                stage_result["stage"] = v23_full

        messages = self._build_history(history)
        messages.append({"role": "user", "content": augmented_query})

        start = time.monotonic()
        token_count = 0
        emitted_text = ""
        # Suppress leaked chain-of-thought blocks: any text between a line that
        # starts with a known internal-thought marker and the next blank line.
        _SUPPRESS_RE = re.compile(
            r"^\s*(INTERNAL THOUGHT|Internal Thought|\[THOUGHT\]|Thinking:|Note:|"
            r"The user is asking|This is a clear request|I need to|I should|Let me think|"
            r"Acknowledging .*?:|Explaining .*?:|Linking .*?:|Suggesting .*?:|Let's construct)",
            re.IGNORECASE,
        )
        _ANSWER_START_RE = re.compile(
            r"^\s*[\"“']?(main|mein|mera|mere|mujhe|tum|tu|tujhe|tera|teri|aap|i|dear|my\s+dear|[\u0900-\u097F])\b",
            re.IGNORECASE,
        )
        _PARTIAL_MARKERS = (
            "internal thought",
            "internal",
            "thinking",
            "note:",
            "the user is asking",
            "this is a clear request",
            "i need to",
            "i should",
            "let me think",
            "acknowledging",
            "explaining",
            "linking",
            "suggesting",
            "let's construct",
        )
        supp_buf = ""   # accumulates text while we haven't decided to suppress
        suppressing = False

        # V20 reply guards (Aryaman 2026-10-08): no body-care advice, one question.
        # Lines are released whole (never a half line). From the first question on,
        # lines are held until the end: if a later line asks again, the earlier
        # question is cut (one question per reply).
        v20_guard = bool(
            v20_flow and (chat_flow.base_stage(stage_used) in _V20_BODYCARE_STAGES
                          or (v22_flow and stage_used is not None
                              and chat_flow.base_stage(stage_used) != chat_flow.OPEN))
            and not chat_flow.is_safety_signal(query)
        )
        v22_bodycare_off = v22_flow and (
            persona.id in _V22_BODYCARE_EXEMPT
            or chat_flow.base_stage(stage_used) == chat_flow.PRACTICE)
        # A topic is free when the user raised it, or when the practice given in this
        # chat brought it in (a vrat's food rules are never "body-care advice").
        v20_patterns = (_v22_bodycare_patterns if v22_flow else _v20_bodycare_patterns)(" ".join(
            [m.get("content") or "" for m in history if m.get("role") == "user"
             or chat_flow.base_stage(m.get("stage")) == chat_flow.PRACTICE] + [query]
        )) if v20_guard and not v22_bodycare_off else []
        if (v22_flow and v20_guard
                and chat_flow.base_stage(stage_used) in (*_V20_ADVICE_STAGES, chat_flow.V_PLAN)):
            v20_patterns = list(v20_patterns) + [
                _v22_people_pattern(_v22_people_names(v20_plan.get("card"), history))]
        v20_state: dict = {"held": None}     # list of held lines (with their newlines)
        # V21 Khatu Shyam (Aryaman 2026-10-09): his quote must be one of his 40
        # teachings. Hold the whole verse reply; khatu_teachings.fix_reply checks it.
        khatu_hold = bool(
            v21_flow and persona.id == "khatoo_shyam"
            and chat_flow.base_stage(stage_used) == chat_flow.C_VERSE
        )
        # V22: every god's verse reply is held whole and checked against the passages
        # the search returned (verse_check) before the user sees it. [R-H18] With
        # verse_stream (the route sets it only when the search used the god's verse-level
        # books) it streams through the line guards instead and is checked after.
        verse_turn = bool(
            v22_flow and not khatu_hold
            and chat_flow.base_stage(stage_used) == chat_flow.C_VERSE
        )
        verse_hold = verse_turn and not verse_stream
        if khatu_hold or verse_hold:
            v20_state["held"] = []

        stream_care = chat_flow.base_stage(v23_full) in (chat_flow.CARE, chat_flow.HARM_OTHER, chat_flow.CARE_RETURN)

        def _v20_take(line: str, final: bool = False) -> str:
            """Text to emit now for one complete line (final=True: the reply's last bit)."""
            if stream_filter and line.strip():
                line, _cats = safety.stream_filter_line(line, care=stream_care)
                if not line.strip():
                    return ""
            if dash_flow and not (khatu_hold or verse_hold):   # held text is cleaned when it is let out
                line = _v24_no_long_dash(line)
            if khatu_hold or verse_hold:
                v20_state["held"].append(line if final else line + "\n")
                return ""
            if not v20_guard:
                return line if final else line + "\n"
            end = "" if final else "\n"
            held = v20_state["held"]
            verse = line.lstrip().startswith(">")
            if line.strip() and not verse:
                cleaned = _v20_last_question_only(_v20_clean_line(line, v20_patterns))
                if cleaned != line:
                    logger.info("v20_reply_guard", stage=stage_used, dropped=line[:160])
                if not cleaned.strip():
                    if final and held is not None:
                        v20_state["held"] = None
                        return "".join(held)
                    return ""
                line = cleaned
            if not verse and "?" in line:
                out = ""
                if held is not None:      # an earlier question: keep its line, cut the question
                    out = re.sub(r"\n{3,}", "\n\n", "".join(
                        _v20_strip_questions(h.rstrip("\n")) + ("\n" if h.endswith("\n") else "")
                        for h in held)).lstrip("\n")
                v20_state["held"] = None if final else [line + end]
                return out + line if final else out
            if held is not None:
                held.append(line + end)
                if final:
                    v20_state["held"] = None
                    return "".join(held)
                return ""
            return line + end

        served: dict = {}
        # V25 return chat: no code-written lines on a practice (Aryaman 2026-11-04, no hardcoding on what to say).
        v24_practice = v24_flow and not v25_return and chat_flow.base_stage(stage_used) == chat_flow.PRACTICE
        # V26: the same come-back line at the end of the practice, and no chart lines.
        v26_practice = v26_flow and not v25_return and chat_flow.base_stage(stage_used) == chat_flow.PRACTICE
        tu_form = _DEITY_PRONOUN.get(persona.id, "tum") == "tu"
        try:
            if v24_practice and ((birth.get("confirmed") and astro.chartable(birth.get("details")))
                                 or astro.chartable_no_time(birth.get("details"))):
                # The chart lines are code-written and sit on top of the practice. They are not part
                # of the model's reply, so they do not count against its word cap.
                lines = await self._v24_chart_lines(birth, uid, chat_lang, tu_form, devotee_name,
                                                    [m.get("content") or "" for m in history
                                                     if m.get("role") == "user"] + [query])
                if lines:
                    yield lines + "\n\n"
            draining = False
            drain_buf = ""
            async for delta in self._provider_stream_with_fallback(
                provider, system_prompt, messages,
                model=model_id, cache=use_cache, reasoning_effort=reasoning,
                served=served,
            ):
                if not delta:
                    continue

                # ── Suppression filter for leaked chain-of-thought ──────────
                # Buffer text and emit only complete lines that pass the check.
                supp_buf += delta
                safe_to_emit = ""
                while "\n" in supp_buf:
                    line, supp_buf = supp_buf.split("\n", 1)
                    # The companion examples show code-appended lines as "[system adds: …]";
                    # a model that copies one must never show it — drop just that line.
                    if line.lstrip().lower().startswith("[system adds"):
                        continue
                    if suppressing:
                        # End suppression only when we see an actual user-facing
                        # answer line (not just a blank line).
                        if line.strip() and _ANSWER_START_RE.match(line) and not _SUPPRESS_RE.match(line):
                            suppressing = False
                            safe_to_emit += _v20_take(line)
                        # otherwise keep dropping
                    elif _SUPPRESS_RE.match(line):
                        suppressing = True        # start of a thought block — drop it
                    else:
                        safe_to_emit += _v20_take(line)

                # If buffer has no newline yet, avoid leaking partial internal-thought
                # prefixes (e.g., "INTERNAL THOUGHT: ...") by waiting/suppressing.
                if supp_buf and "\n" not in supp_buf:
                    if v20_guard or khatu_hold or verse_hold or dash_flow or stream_filter:
                        pass              # V20 guards (and V24's dash cleaner): hold a half line until it is complete
                    elif suppressing:
                        if _ANSWER_START_RE.match(supp_buf) and not _SUPPRESS_RE.match(supp_buf):
                            suppressing = False
                            safe_to_emit += supp_buf
                            supp_buf = ""
                        elif len(supp_buf) > 500:
                            supp_buf = ""
                    else:
                        if _SUPPRESS_RE.match(supp_buf):
                            suppressing = True
                            supp_buf = ""
                        else:
                            lower = supp_buf.lstrip().lower()
                            looks_partial = any(marker.startswith(lower) for marker in _PARTIAL_MARKERS) or (
                                # a copied "[system adds: …]" line with no newline yet (often the
                                # reply's LAST line): hold it, the tail flush below drops it
                                "[system adds".startswith(lower[:12]) and lower.startswith("[")
                            )
                            if not looks_partial:
                                safe_to_emit += supp_buf
                                supp_buf = ""

                if not safe_to_emit:
                    continue
                # ── End suppression filter ───────────────────────────────────

                if not draining:
                    candidate = emitted_text + safe_to_emit
                    prose_count = _count_prose_words(candidate)
                    if prose_count <= max_words:
                        # Under the word cap — emit normally. Question-turn brevity
                        # is enforced by the prompt (under-27-word rule), NOT by a
                        # code-level cut, so a short question is never chopped and a
                        # longer wisdom turn is never truncated to one sentence.
                        token_count += 1
                        emitted_text = candidate
                        yield safe_to_emit
                        continue
                    else:
                        # Word cap reached — start draining so the reply finishes
                        # the current sentence, then stops.
                        draining = True
                        drain_buf = candidate[len(emitted_text):]
                else:
                    drain_buf += safe_to_emit

                # Cap reached. Keep streaming until the current sentence ends, then
                # stop — the reply always lands on a clean boundary and is never
                # chopped mid-sentence. drain_ceiling guards a runaway with no
                # punctuation: at the ceiling, emit the whole buffer (complete
                # words) rather than a partial fragment.
                sent_end = re.search(r"[.!?।](?:\s|$)", drain_buf)
                if sent_end:
                    piece = drain_buf[: sent_end.end()].rstrip()
                    if piece:
                        token_count += 1
                        emitted_text += piece
                        yield piece
                    logger.info(
                        "word_cap_drain_fired",
                        stage=stage_used,
                        emitted_words=_count_prose_words(emitted_text + piece),
                        discarded=drain_buf[sent_end.end():].strip()[:120],
                    )
                    break
                if len(re.findall(r"\S+", drain_buf)) >= drain_ceiling:
                    piece = drain_buf.rstrip()
                    if piece:
                        token_count += 1
                        emitted_text += piece
                        yield piece
                    break
                # No boundary yet and under the ceiling — keep accumulating.
            else:
                # Stream ended naturally (no early cap-break). Flush whatever is
                # still buffered so the final sentence is never dropped — this is
                # what previously left replies cut off mid-sentence at the end.
                tail = supp_buf if not suppressing else ""
                if tail.lstrip().lower().startswith("[system adds"):
                    tail = ""             # copied from the worked examples — never shown
                if (v20_guard or khatu_hold or verse_hold or dash_flow) and not draining:
                    tail = _v20_take(tail, final=True) if tail.strip() else ""
                if draining:
                    tail = drain_buf + tail
                    if dash_flow:
                        tail = "\n".join(_v24_no_long_dash(x) for x in tail.split("\n"))
                if tail.strip():
                    token_count += 1
                    emitted_text += tail
                    yield tail

            if khatu_hold and v20_state["held"]:
                checked, report = khatu_teachings.fix_reply("".join(v20_state["held"]), chat_lang)
                logger.info("v21_khatu_quote", result=report)
                cid = khatu_teachings.quoted_chunk_id(report, context_chunks)   # [R-M53]
                if stage_result is not None and cid:
                    stage_result["quoted_chunk_id"] = cid
                v20_state["held"] = [_v22_guard_text(checked, v20_patterns) if v22_flow else checked]
            if verse_hold and v20_state["held"]:
                passages = [c.text for c in (context_chunks or [])]
                original = "".join(v20_state["held"])
                checked, report = verse_check.check_reply(original, passages)
                retried = False
                if verse_retry and report["removed"] and not report["kept"] and passages:
                    # The verse was not in the passages (quoted from memory). Ask once
                    # more, in this same reply, for a verse copied from the passages.
                    retried = True
                    retry = ""
                    try:
                        async for d in self._provider_stream_with_fallback(
                            provider, system_prompt,
                            messages[:-1] + [{"role": "user",
                                              "content": messages[-1]["content"] + _V22_VERSE_RETRY_NOTE}],
                            model=model_id, cache=use_cache, reasoning_effort=reasoning, served={},
                        ):
                            retry += d or ""
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("v22_verse_retry_failed", error=str(exc))
                    retry = "\n".join(ln for ln in retry.split("\n") if not _SUPPRESS_RE.match(ln))
                    if retry.strip():
                        checked2, report2 = verse_check.check_reply(retry, passages)
                        if report2["kept"]:
                            checked, report = checked2, dict(report2, retried=True)
                if report["removed"] and not report["kept"]:
                    # Aryaman 2026-10-12: a verse is ALWAYS given at the verse step. The
                    # books are English translation only and the chat is Hinglish, so the
                    # wording check cannot match; it never takes the verse away. Keep the
                    # reply as written and log it for review.
                    checked = original
                    report = dict(report, kept_unverified=True)
                logger.info("v22_verse_check", god=persona.id, result=report)
                if stage_result is not None:
                    # [R-H11] for the turn log: did a second model call run, and what
                    # did the check find in the end.
                    stage_result["verse_retried"] = retried
                    stage_result["verse_check"] = _verse_check_label(report)
                    _record_quoted(stage_result, report, context_chunks)
                v20_state["held"] = [_v22_guard_text(checked, v20_patterns)]
            # V20: a question line still held at the end is the reply's one question.
            if v20_state["held"] is not None:
                sep = "" if not emitted_text or emitted_text.endswith("\n\n") else (
                    "\n" if emitted_text.endswith("\n") else "\n\n")
                tail = sep + "".join(v20_state["held"]).rstrip("\n")
                if dash_flow:                    # a verse retry is not line-filtered: clean it here
                    tail = "\n".join(_v24_no_long_dash(x) for x in tail.split("\n"))
                v20_state["held"] = None
                token_count += 1
                emitted_text += tail
                yield tail
            if verse_turn and verse_stream:
                # [R-H18] already shown: the check only says whether the quote was in the
                # passages (a miss is logged, never retried or cut).
                _, report = verse_check.check_reply(emitted_text, [c.text for c in (context_chunks or [])])
                logger.info("v22_verse_check", god=persona.id, result=report, streamed=True)
                if stage_result is not None:
                    stage_result["verse_retried"] = False
                    stage_result["verse_check"] = _verse_check_label(report)
                    stage_result["verse_streamed"] = True
                    _record_quoted(stage_result, report, context_chunks)
            # V20: a guard cut the closing question (or the model forgot it) — add one.
            v20_q = (_v20_fallback_question(
                stage_used, chat_lang, emitted_text,
                v23_goal_known=v23_flow and chat_flow.goal_stated(
                    [m.get("content") or "" for m in history if m.get("role") == "user"] + [query]))
                if v20_guard else "")
            if v20_q:
                tail = ("" if emitted_text.endswith("\n\n") else
                        "\n" if emitted_text.endswith("\n") else "\n\n") + v20_q
                token_count += 1
                emitted_text += tail
                logger.info("v20_question_appended", stage=stage_used)
                yield tail

            # WISDOM SAFETY NET — runs whether the stream ended naturally or the
            # word cap broke out of the loop above, so a capped reply cannot lose
            # its question either. See _needs_wisdom_question().
            # COMPANION FIXED LINE — "Is that right?", the simple choices, the
            # practice offer. Code-owned: the model is told not to write it, so
            # it can never be dropped or reworded. Runs after a word-cap break too.
            fixed = _companion_fixed_line(stage_used, chat_lang) if (
                companion_flow or (v20_flow and chat_flow.base_stage(stage_used) in (
                    chat_flow.C_CONFIRM, chat_flow.C_FIND_CHOICES, chat_flow.C_FIND_ASK_FIRST))
            ) else ""
            if chat_flow.base_stage(stage_used) == chat_flow.C_CONFIRM and _ends_on_question(emitted_text):
                # The model judged it still vague and asked what it is about instead
                # of checking — no "Is that right?", and record it as a clarify turn
                # (chips then follow its question; next turn confirms the answer).
                fixed = ""
                if stage_result is not None:
                    stage_result["stage"] = chat_flow.C_CLARIFY
                logger.info("companion_confirm_clarified")
            if companion_flow and not fixed:
                # Every god message ends on a question (product rule). If the
                # model forgot, append the move's fallback question.
                # A direct verse request skips the stage machine (stage None):
                # treat it as a verse turn. Greeting and crisis turns are left
                # alone — the greeting asks its own question, and the crisis
                # protocol asks the safety question.
                q_stage = stage_used or (
                    chat_flow.C_VERSE
                    if not is_greeting_only and not chat_flow.is_safety_signal(query)
                    else None
                )
                fixed = _companion_fallback_question(q_stage, chat_lang, emitted_text)
                if fixed:
                    logger.info("companion_question_appended", stage=stage_used)
            if fixed:
                tail = "\n\n" + fixed
                token_count += 1
                emitted_text += tail
                yield tail
            # V15: every reply ends on a question — append one if the model forgot.
            offer_line = _LIGHT_OFFER_LINES.get(chat_lang, _LIGHT_OFFER_LINES["en"])
            # The model writes the offer itself (so it can't ask a 2nd question first);
            # code appends it only when the model left it out.
            if v20_flow and chat_flow.base_stage(stage_used) == chat_flow.C_TALK_OFFER:
                offer_line = _companion_fixed_line(stage_used, chat_lang)   # one of three wordings
            if light_flow and (stage_used == chat_flow.OFFER or (
                v20_flow and chat_flow.base_stage(stage_used) == chat_flow.C_TALK_OFFER
            )) and offer_line.rstrip("?") not in emitted_text:
                offer = "\n\n" + offer_line
                token_count += 1
                emitted_text += offer
                yield offer
            ask_q = (
                _ask_fallback_question(
                    chat_flow.MOOD if v20_flow and chat_flow.base_stage(stage_used) == chat_flow.V_ASK
                    else stage_used, chat_lang, emitted_text)
                if ask_turn and stage_used not in (chat_flow.OPEN, chat_flow.OFFER)
                and not (v20_flow and chat_flow.base_stage(stage_used) in _V20_CODE_ASKS)
                and not v24_practice and not v26_practice and not v25_return else ""
            )
            if ask_q:
                tail = "\n\n" + ask_q
                token_count += 1
                emitted_text += tail
                logger.info("v15_question_appended", stage=stage_used)
                yield tail
            if v24_practice or v26_practice:
                # V24: every practice reply ends with the same code-written come-back line, with or
                # without chart lines. Nothing is added after it.
                sep = "" if not emitted_text else ("\n\n" if not emitted_text.endswith("\n") else
                                                   ("\n" if not emitted_text.endswith("\n\n") else ""))
                tail = sep + astro_text.come_back_line(chat_lang, tu_form)
                token_count += 1
                emitted_text += tail
                yield tail
            if stage_used == chat_flow.WISDOM and _needs_wisdom_question(emitted_text):
                question = "\n\n" + _wisdom_question_fallback(chat_lang)
                token_count += 1
                emitted_text += question
                logger.info(
                    "wisdom_question_appended",
                    language=language,
                    chat_lang=chat_lang,
                    served_model=served.get("model"),
                    prose_words=_count_prose_words(emitted_text),
                )
                yield question

        except Exception as exc:
            logger.error("llm_stream_error", error=str(exc), query_len=len(query))
            raise
        finally:
            latency_ms = (time.monotonic() - start) * 1000
            logger.info(
                "llm_stream_complete",
                tokens_yielded=token_count,
                latency_ms=round(latency_ms, 2),
                # provider/model = what routing INTENDED; served_* = what actually
                # answered (differs when the in-stream fallback fired).
                provider=provider.name,
                model=model_id,
                served_provider=served.get("provider"),
                served_model=served.get("model"),
                fell_back=served.get("fell_back"),
                cache=use_cache,
                language=language,
                chat_lang=chat_lang,
                lang_tag=lang_tag,
                active_profile=active_profile_id,
            )
