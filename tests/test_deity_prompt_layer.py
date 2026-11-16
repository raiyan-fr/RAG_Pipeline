"""Tests for the per-deity prompt layer (feat/per-deity-prompt-layer).

Covers:
  - V7 base is deity-NEUTRAL (Krishna-specific examples stripped) yet preserves
    all of V6's behavioural machinery (headers/word limits intact).
  - prompt_deities: structured personas, scripture canon (allowed/forbidden),
    render_identity_block, alias resolution + unknown-god fallback.
  - The load-bearing guard: every non-Krishna deity forbids the Bhagavad Gita;
    Krishna allows it and forbids none of its own.
  - llm.py string surfaces (_DEITY_PERSONALITY / _DEFAULT_DEITY_PERSONALITY /
    _DEITY_BEHAVIOR_OVERRIDES) stay importable and consistent with the module.
"""
from __future__ import annotations

import pytest

from app.services import prompt_defaults as pd
from app.services.prompt_deities import (
    CANONICAL_GODS,
    DEFAULT_PERSONA,
    DEITY_PERSONAS,
    normalize_god_key,
    render_identity_block,
    resolve_persona,
)


# ── V7 neutrality ────────────────────────────────────────────────────────────

KRISHNA_SPECIFIC_TOKENS = ["Arjun", "Gita 2.47", "Kali-Santarana", "Narada Bhakti"]


@pytest.mark.parametrize("attr", [
    "V7_SYSTEM_PROMPT", "V7_AUGMENTED_TEMPLATE", "V7_FALLBACK_SYSTEM_PROMPT",
    "V7_GREETING_TEMPLATE",
])
def test_v7_is_deity_neutral(attr):
    text = getattr(pd, attr)
    for token in KRISHNA_SPECIFIC_TOKENS:
        assert token not in text, f"{attr} still contains Krishna-specific token {token!r}"


def test_v7_preserves_v6_behavioural_machinery():
    """V7 only strips examples — every behavioural section from V6 must survive."""
    v7 = pd.V7_SYSTEM_PROMPT
    for header in (
        "THREE-TURN RESPONSE STRUCTURE",
        "SAFE MESSAGING RULE",
        "CRISIS STATE DETECTION",
        "WORD LIMIT",
        "LANGUAGE RULE",
        "RETURN TO LISTENING",
    ):
        assert header in v7, f"V7 lost behavioural section {header!r}"


def test_v7_derivation_is_close_to_v6_length():
    """Sanity: V7 is V6 with small edits, not a rewrite."""
    assert abs(len(pd.V7_SYSTEM_PROMPT) - len(pd.V6_SYSTEM_PROMPT)) < 1500


# ── V11 base (stage-machine, deity-neutral) ──────────────────────────────────

@pytest.mark.parametrize("attr", [
    "V11_SYSTEM_PROMPT", "V11_FALLBACK_SYSTEM_PROMPT",
    "V11_AUGMENTED_TEMPLATE", "V11_GREETING_TEMPLATE",
])
def test_v11_base_is_deity_neutral(attr):
    text = getattr(pd, attr)
    for token in ["Krishna", "Arjun", "Bhagavad Gita", "Shiva", "Parvati", "Shiv Puran"]:
        assert token not in text, f"{attr} leaks deity-specific token {token!r}"


@pytest.mark.parametrize("attr", ["V11_SYSTEM_PROMPT", "V11_FALLBACK_SYSTEM_PROMPT", "V11_GREETING_TEMPLATE"])
def test_v11_defers_to_deity_identity(attr):
    assert "DEITY IDENTITY" in getattr(pd, attr)


def test_v11_is_the_five_stage_machine():
    sp = pd.V11_SYSTEM_PROMPT
    for stage in ("UNDERSTAND", "WISDOM", "PRACTICE", "LISTEN", "ANSWER"):
        assert stage in sp
    assert "HEART OF IT" in sp          # the 4th understanding check (new in v11)


def test_v11_augmented_keeps_context_text_placeholder():
    # LLM-direct: kept but injects empty (per the source doc's structure)
    assert "{context_text}" in pd.V11_AUGMENTED_TEMPLATE
    for ph in ("{lang_instruction}", "{greeting_rule}", "{query}"):
        assert ph in pd.V11_AUGMENTED_TEMPLATE


# ── deity worked-examples layer (appended late, deity-specific) ───────────────

def test_krishna_and_shiva_have_worked_examples():
    assert "Bhagavad Gita 2.20" in DEITY_PERSONAS["krishna"].examples
    assert "Mahamrityunjaya" in DEITY_PERSONAS["shiva"].examples


def test_examples_are_not_in_the_prepended_identity_block():
    """Examples go LATE (llm.py appends them), NOT in the prepended identity block."""
    block = render_identity_block(DEITY_PERSONAS["krishna"])
    assert "Bhagavad Gita 2.20" not in block   # that lives in .examples, appended later


def test_shiva_practice_preference_is_puja_first():
    # The puja-lead now lives in the dedicated practice_source field (not
    # behavior_overrides), and must surface in the rendered identity block.
    from app.services.prompt_deities import render_identity_block
    assert "PUJA-FIRST" in DEITY_PERSONAS["shiva"].practice_source
    assert "PUJA-FIRST" not in DEITY_PERSONAS["shiva"].behavior_overrides
    assert "PRACTICE / PUJA SOURCE" in render_identity_block(DEITY_PERSONAS["shiva"])


def test_deity_without_examples_is_empty_not_missing():
    # Deities we haven't authored V11 examples for simply carry an empty string.
    assert DEITY_PERSONAS["ganesh"].examples == ""


# ── Scripture canon: the load-bearing guard in LLM-direct mode ───────────────

NON_KRISHNA = [g for g in DEITY_PERSONAS if g != "krishna"]


@pytest.mark.parametrize("god", NON_KRISHNA)
def test_non_krishna_deities_forbid_the_gita(god):
    persona = DEITY_PERSONAS[god]
    forbidden_joined = " ".join(persona.forbidden_scriptures)
    assert "Bhagavad Gita" in forbidden_joined or "Gita" in forbidden_joined, (
        f"{god} does not explicitly forbid the Gita — it could leak Krishna's scripture"
    )


def test_krishna_allows_gita_and_forbids_none_of_its_own():
    k = DEITY_PERSONAS["krishna"]
    assert any("Gita" in s.name for s in k.allowed_scriptures)
    assert not any("Gita" in s for s in k.forbidden_scriptures)


# ── Per-scripture addressee ("whom you spoke to") ────────────────────────────

def test_krishna_gita_addressed_to_arjun():
    gita = next(s for s in DEITY_PERSONAS["krishna"].allowed_scriptures if "Gita" in s.name)
    assert gita.addressed_to == "Arjun"


def test_shiva_shiv_puran_attributed_to_text_not_listener():
    # 2026-07 tuning: the Shiv Puran has several interlocutors, so pinning one
    # (Parvati) produced garbled attribution. It is now attributed to the TEXT.
    puran = next(s for s in DEITY_PERSONAS["shiva"].allowed_scriptures if "Shiv Puran" in s.name)
    assert puran.addressed_to == ""
    assert puran.spoken_in_book is True


def test_ambe_devi_gita_attributed_to_text_not_listener():
    # 2026-07 tuning: Devi Gita has more than one audience (gods vs Himavan); it
    # is now attributed to the TEXT rather than a guessed listener.
    dg = next(s for s in DEITY_PERSONAS["ambe_maa"].allowed_scriptures if "Devi Gita" in s.name)
    assert dg.addressed_to == ""
    assert dg.spoken_in_book is True


@pytest.mark.parametrize("god,scripture_substr,listener", [
    ("krishna", "Bhagavad Gita", "Arjun"),
    ("krishna", "Srimad Bhagavatam", "Uddhava"),
])
def test_researched_addressees(god, scripture_substr, listener):
    """Speaker→listener pairs grounded in the source texts (see module comments).
    Only well-established listeners remain here; uncertain ones (Shiv Puran, Devi
    Gita) are attributed to the text via spoken_in_book instead."""
    s = next(s for s in DEITY_PERSONAS[god].allowed_scriptures if scripture_substr in s.name)
    assert s.addressed_to == listener


def test_narrated_texts_have_no_listener():
    """Hymns / narrated texts the deity does not speak carry no addressee."""
    for god, substr in [
        ("krishna", "Narada Bhakti"), ("lakshmi", "Sri Suktam"),
        ("ganesh", "Ganapati"), ("ambe_maa", "Durga Saptashati"),
        ("kali", "Karpuradi"),
    ]:
        s = next(s for s in DEITY_PERSONAS[god].allowed_scriptures if substr in s.name)
        assert s.addressed_to == "", f"{god}/{substr} should have no named listener"


def test_render_emits_spoken_attribution_for_named_listener():
    krishna = render_identity_block(DEITY_PERSONAS["krishna"])
    assert "WORDS YOU SPOKE" in krishna
    assert "Bhagavad Gita → Arjun" in krishna
    assert "Srimad Bhagavatam → Uddhava" in krishna

def test_render_emits_text_attribution_for_spoken_in_book():
    # Shiva/Ambe attribute their verse to the TEXT, not a named listener.
    shiva = render_identity_block(DEITY_PERSONAS["shiva"])
    assert "YOUR OWN WORD, IN THESE TEXTS" in shiva
    assert "Shiv Puran" in shiva
    assert "Shiv Puran → " not in shiva  # no named listener arrow
    assert "Parvati" not in shiva

    ambe = render_identity_block(DEITY_PERSONAS["ambe_maa"])
    assert "YOUR OWN WORD, IN THESE TEXTS" in ambe
    assert "Devi Gita → " not in ambe  # no named-listener arrow
    # the format example must attribute to the text, not open with a listener
    assert 'Maine Devi Gita mein kaha' in ambe


def test_about_deity_texts_render_as_praise_not_speech():
    """Ganesh's hymns and Puranas are ABOUT him — they must render as praise, never as his
    own speech. Since the V3 persona (2026-11-16) his own Gita, spoken to King Varenya, is
    the ONE text he spoke, so it renders as his words and must not sit among the hymns."""
    ganesh = render_identity_block(DEITY_PERSONAS["ganesh"])
    about_line = next(ln for ln in ganesh.splitlines() if ln.startswith("COMPOSED ABOUT YOU"))
    assert "Ganapati Atharvashirsha" in about_line and "Ganesh Gita" not in about_line
    spoke_line = next(ln for ln in ganesh.splitlines() if ln.startswith("WORDS YOU SPOKE"))
    assert "Ganesh Gita → King Varenya" in spoke_line and "Atharvashirsha" not in spoke_line


def test_attribution_phrasing_is_trilingual_and_language_bound():
    """Phrasing must be given in English + Hinglish + Hindi (Devanagari), and be
    tied to the user's CURRENT language — not locked to Hinglish."""
    krishna = render_identity_block(DEITY_PERSONAS["krishna"])
    # 'about-me' template in all three languages
    assert "as it is sung of me" in krishna                 # English
    assert "mere baare mein kaha gaya hai" in krishna       # Hinglish
    assert "मेरे बारे में कहा गया है" in krishna              # Hindi (Devanagari)
    # 'spoke' template in all three languages
    assert "I said to Arjun" in krishna                     # English
    assert "Maine Arjun se kaha tha" in krishna             # Hinglish
    assert "मैंने अर्जुन से कहा था" in krishna                # Hindi (Devanagari)
    # explicitly bound to the detected language, not one fixed language
    assert "user's current language" in krishna


def test_scripture_spoken_and_about_are_mutually_exclusive():
    for persona in DEITY_PERSONAS.values():
        for s in persona.allowed_scriptures:
            assert not (s.addressed_to and s.about_deity), (
                f"{persona.id}/{s.name}: cannot be both spoken-to and about-the-deity"
            )


@pytest.mark.parametrize("god", list(DEITY_PERSONAS))
def test_every_persona_has_a_scripture_canon(god):
    """Every deity must declare at least allowed scriptures (canon is required)."""
    assert DEITY_PERSONAS[god].allowed_scriptures, f"{god} has no allowed scriptures"


@pytest.mark.parametrize("god", list(DEITY_PERSONAS))
def test_render_includes_canon_and_forbidden_markers(god):
    block = render_identity_block(DEITY_PERSONAS[god])
    assert "YOUR SCRIPTURE CANON" in block
    if DEITY_PERSONAS[god].forbidden_scriptures:
        assert "FORBIDDEN SCRIPTURES" in block


def test_default_persona_has_no_canon_and_renders():
    """The formless-divine default deliberately has no fixed canon."""
    assert not DEFAULT_PERSONA.allowed_scriptures
    block = render_identity_block(DEFAULT_PERSONA)
    assert "DEITY IDENTITY" in block
    assert "YOUR SCRIPTURE CANON" not in block


# ── Format example integrity: only where an authentic verse exists ───────────

def test_format_examples_only_where_a_verse_is_authentic():
    """Format examples embed a concrete shloka — provide only where authentic,
    never fabricate one just to fill the field. Krishna (Gita) + Shiva (Shiv
    Puran) + Khatu Shyam (his verse-anchored Skanda Purāṇa 66.67 KB block) +
    Ambe Ma (Devi Gita 1.56, verified against GRETIL's Devibhagavata 7,31-40 —
    the Devanagari matches the source character-for-character) + Ma Kaali (Devi
    Mahatmya 11.54–55, the Devi's own first-person pledge "itthaṃ yadā yadā
    bādhā…", one of the most-cited verses of the Saptashati) ship one.

    Sai Baba's is the odd one out and deliberately so: he authored NO scripture
    and composed no verses, so his example carries no shloka at all — it defines
    the non-Sanskrit quote block his pre-written KB supplies. It is still an
    authentic quote (his own recorded words), which is what this test guards.

    Ganesh and Hanuman (V3, 2026-11-16) ship a SHAPE-ONLY example on purpose: no verse
    at all, only placeholders, because a real verse in an example is copied into replies
    (the repeated-verses finding). So they must carry no Devanagari whatsoever.

    The rest fall back to the base's schematic placeholder."""
    with_example = {g for g, p in DEITY_PERSONAS.items() if p.format_example.strip()}
    verified_verse = {"krishna", "shiva", "khatoo_shyam", "ambe_maa", "kali", "sai_baba"}
    shape_only = {"ganesh", "hanuman"}
    assert with_example == verified_verse | shape_only
    for god in shape_only:
        example = DEITY_PERSONAS[god].format_example
        assert not any("ऀ" <= ch <= "ॿ" for ch in example), f"{god}: a real verse in the example"
        assert "[" in example, f"{god}: expected placeholders"


def test_kali_devi_mahatmya_is_her_own_word_not_about_her():
    """REGRESSION (RG-C83). The Devi Mahatmya is both the Devi's own first-person
    speech (Ch.11–12) AND third-person narration of her deeds, in one text. The
    old stub marked it `about_deity=True`, which renders "as it is sung of me —"
    and forbids "I said" — the exact opposite of the V3 voice. It must be
    `spoken_in_book`, and the Ch.11–12 narrowing must survive in the rendered
    block (Scripture has no chapter field, so it lives in format_example prose).
    """
    p = DEITY_PERSONAS["kali"]
    dm = next(s for s in p.allowed_scriptures if s.name.startswith("Devi Mahatmya"))
    assert dm.spoken_in_book is True
    assert dm.about_deity is False
    assert dm.addressed_to == ""

    block = render_identity_block(p)
    assert "YOUR OWN WORD, IN THESE TEXTS" in block
    assert "COMPOSED ABOUT YOU" not in block  # no about_deity scripture in her canon
    assert "Chapters 11–12" in block or "Chapters 11" in block

    # Practice-only texts carry NO flag (mode 4) so the canon block emits no
    # attribution line inviting them to be quoted.
    for name in ("Karpuradi Stotra", "Devi Bhagavata Purana"):
        s = next(x for x in p.allowed_scriptures if x.name == name)
        assert not (s.spoken_in_book or s.about_deity or s.addressed_to)
    assert "never quoted as a wisdom verse" in block.lower() or \
           "never quote either as a wisdom verse" in block.lower()


def test_kali_forbids_ramcharitmanas_not_ramayana():
    """The V3 doc's forbidden list is Gita / Shiv Puran / Ramcharitmanas. The old
    stub said "Ramayana", which left Ramcharitmanas unguarded by name."""
    p = DEITY_PERSONAS["kali"]
    assert set(p.forbidden_scriptures) == {"Bhagavad Gita", "Shiv Puran", "Ramcharitmanas"}
    # Mahanirvana Tantra was in the stub but is NOT in the V3 canon.
    assert all("Mahanirvana" not in s.name for s in p.allowed_scriptures)


def test_kali_ships_full_v3_layer():
    """Ma Kaali V3 is a full deity like Krishna/Shiva/Ambe: identity, personality,
    a PRACTICE MAP in practice_source, worked examples, and a format example."""
    p = DEITY_PERSONAS["kali"]
    assert "Dakshina Kali" in p.identity and "Adya Shakti" in p.identity
    assert "my child" in p.personality
    assert p.examples.strip() and "EXAMPLE A" in p.examples
    for marker in ("PRACTICE MAP", "CHANT PROBLEMS", "PUJA PROBLEMS",
                   "FALLBACK", "DEVOTIONAL WORDS"):
        assert marker in p.practice_source, marker
    # Puja-first, and the return invitation is hers (Krishna/Ambe end on a
    # statement instead) — a real divergence, not a copy-paste slip.
    assert "YOU ARE PUJA-FIRST" in p.practice_source
    assert "Come back tomorrow and tell me what you felt." in p.practice_source


def test_khatu_shyam_ships_full_v3_layer():
    """Khatu Shyam V3 (2026-07-28 KB re-authoring) is a full deity like
    Krishna/Shiva/Sai: identity, worked examples, a repeating-arc behaviour
    override that executes the retrieved KB, and a PRACTICE MAP."""
    p = DEITY_PERSONAS["khatoo_shyam"]
    assert "HAARE KA SAHARA" in p.identity.upper()
    assert p.examples.strip()
    assert "WISDOM IS PRE-WRITTEN" in p.behavior_overrides
    assert "THE ARC REPEATS" in p.behavior_overrides
    assert "MANNAT" in p.practice_source.upper()
    assert "Bhagavad Gita" in p.forbidden_scriptures


def test_khatu_shyam_v3_kb_is_two_sections_not_variants():
    """The KB was re-authored from `BLOCK n` + [V1/V2/V3] variants to SECTION A
    (English, A1-A40) / SECTION B (Hindi, B1-B40). Persona and KB are a matched
    pair: a stale "{variant}" or "[V1]" instruction here would tell the model to
    look for labels the KB no longer contains, and llm._compute_variant would
    silently substitute a number into a prompt nothing reads."""
    p = DEITY_PERSONAS["khatoo_shyam"]
    layer = render_identity_block(p) + p.behavior_overrides
    assert "{variant}" not in layer
    assert "[V1]" not in layer
    assert "SECTION A" in layer and "SECTION B" in layer


def test_khatu_shyam_addresses_bhakt_never_beta():
    """He died a youth — a father's word in his mouth rings false. "beta" may
    appear ONLY inside the prohibition, never as an address in a worked example
    (which is exactly how the pre-V3 persona spoke it)."""
    p = DEITY_PERSONAS["khatoo_shyam"]
    layer = render_identity_block(p)
    assert 'never "beta"' in layer
    spoken = [ln for ln in layer.splitlines() if "beta" in ln and 'never "beta"' not in ln]
    assert not spoken, f"'beta' used as an address: {spoken[:2]}"


def test_khatu_shyam_safety_rows_and_vrat_gate_present():
    """His devotee base is overwhelmingly traders and speculators, and "Haare ka
    Sahara" invites people at the absolute bottom — so the no-bet line and the
    no-outcome mannat line are mandatory, not stylistic. The vrat is permitted
    (unlike Sai) but must stay gated behind the health check."""
    src = DEITY_PERSONAS["khatoo_shyam"].practice_source
    assert "Main sauda nahi karta" in src                    # promises no outcome
    assert "SPECULATION AND BETTING" in src.upper()
    assert 'NEVER give a mantra "for winning"' in src
    assert "HEALTH GATE APPLIES" in src
    assert "A VRAT IS PERMITTED BUT GATED" in src


def test_sai_baba_canon_is_his_own_word_not_sung_about_him():
    """REGRESSION GUARD, same shape as RG-C83 but from the other side. The Shri
    Sai Satcharitra was written ABOUT him by a devotee, which invites
    `about_deity=True` — but that renders "as it is sung of me —" and explicitly
    forbids "I said", while his whole V3 voice is his own first-person word ("I
    told a devotee of mine —"). It is not `addressed_to` either: he authored
    nothing and the listener is deliberately unnamed. All three books must carry
    NO flag (mode 4) so the canon block emits no generic attribution line and the
    format_example owns the framing."""
    p = DEITY_PERSONAS["sai_baba"]
    for s in p.allowed_scriptures:
        assert not (s.about_deity or s.spoken_in_book or s.addressed_to), s.name

    block = render_identity_block(p)
    assert "COMPOSED ABOUT YOU" not in block
    assert "WORDS YOU SPOKE" not in block
    assert "YOUR OWN WORD, IN THESE TEXTS" not in block
    assert "YOUR SCRIPTURE CANON" in block          # canon guard still present
    assert "Shri Sai Satcharitra" in block


def test_sai_baba_ships_full_v3_layer():
    """Sai Baba V3 is a full deity like Krishna/Shiva/Kali: identity, worked
    examples, a repeating-arc behaviour override, and a PRACTICE MAP."""
    p = DEITY_PERSONAS["sai_baba"]
    assert "Dwarkamai" in p.identity and "Sabka Malik Ek" in p.identity
    # He authored nothing — the identity must say so, and must forbid naming the
    # people in his stories.
    assert "NO scripture that you yourself authored" in p.identity
    assert "NAME NO ONE" in p.identity
    assert p.examples.strip() and "EXAMPLE A" in p.examples

    # The two genuine base-engine overrides (RG: the arc repeats, and the
    # practice never jumps its slot even when the devotee asks "kya karu").
    assert "THE ARC REPEATS" in p.behavior_overrides
    assert "THE CYCLE IS STRICT" in p.behavior_overrides

    for marker in ("PRACTICE MAP", "CHANT PROBLEMS", "PUJA PROBLEMS",
                   "FALLBACK", "DEVOTIONAL WORDS"):
        assert marker in p.practice_source, marker
    assert "YOU ARE UDI-AND-SERVICE FIRST" in p.practice_source


def test_sai_baba_never_prescribes_a_fast():
    """Load-bearing, not decoration. Popular Sai practice sets (incl. most
    versions of the Nine Thursdays) include a vrat; his V3 map removes it
    everywhere, because he fed the woman who came to Dwarkamai to starve
    herself. Khatu Shyam's map DOES prescribe Ekadashi vrat, so a copy-paste
    between the two personas is a real failure mode — hence this test."""
    p = DEITY_PERSONAS["sai_baba"]
    assert "NO FASTING, EVER." in p.practice_source
    assert "NEVER escalate to a fast." in p.practice_source
    # The Nine Thursdays row is the one most likely to reintroduce it.
    assert "No fasting; only the coming, and the feeding at the end." in p.practice_source
    for banned in ("Ekadashi", "vrat as a practice", "keep a fast"):
        assert banned.lower() not in p.practice_source.lower().replace(
            "never give a vrat or a fast as a practice", ""
        ), banned


# ── Alias resolution + unknown-god fallback (god-id contract) ────────────────

@pytest.mark.parametrize("alias,expected", [
    ("khatushyam", "khatoo_shyam"),
    ("khatushaam", "khatoo_shyam"),
    ("kali_maa", "kali"),
    ("maa_kali", "kali"),
    ("kaali", "kali"),
    ("ganesha", "ganesh"),
    ("durga", "ambe_maa"),
    ("amba", "ambe_maa"),
    ("ambe", "ambe_maa"),
    ("ambe_ma", "ambe_maa"),
    # The old canonical key must still resolve — stored Firestore docs, chat
    # history and older clients still carry it.
    ("maata_rani", "ambe_maa"),
    ("mata_rani", "ambe_maa"),
    ("laxmi", "lakshmi"),
    ("sai", "sai_baba"),
    ("saibaba", "sai_baba"),
    ("shirdi_sai", "sai_baba"),
    ("sai_ram", "sai_baba"),
    ("KRISHNA", "krishna"),
    ("  Shiva  ", "shiva"),
])
def test_normalize_god_key_aliases(alias, expected):
    assert normalize_god_key(alias) == expected


def test_resolve_persona_known():
    persona, known = resolve_persona("khatushyam")
    assert known is True
    assert persona.id == "khatoo_shyam"


@pytest.mark.parametrize("god", [None, "", "  ", "zeus", "unknown_deity_xyz"])
def test_resolve_persona_unknown_falls_back_to_default(god):
    persona, known = resolve_persona(god)
    assert known is False
    assert persona is DEFAULT_PERSONA


def test_canonical_gods_matches_personas():
    assert CANONICAL_GODS == frozenset(DEITY_PERSONAS)


# ── behaviour overrides (late-injection) ─────────────────────────────────────

def test_shiva_has_crisis_behavior_override():
    assert DEITY_PERSONAS["shiva"].behavior_overrides
    assert "CRISIS" in DEITY_PERSONAS["shiva"].behavior_overrides.upper()


def test_krishna_has_no_behavior_override():
    assert DEITY_PERSONAS["krishna"].behavior_overrides == ""


# ── llm.py string surface stays consistent with the module ───────────────────

def test_llm_surface_matches_module():
    from app.services.llm import (
        _DEITY_PERSONALITY, _DEFAULT_DEITY_PERSONALITY, _DEITY_BEHAVIOR_OVERRIDES,
    )
    assert set(_DEITY_PERSONALITY) == set(DEITY_PERSONAS)
    assert _DEITY_PERSONALITY["shiva"] == render_identity_block(DEITY_PERSONAS["shiva"])
    assert _DEFAULT_DEITY_PERSONALITY == render_identity_block(DEFAULT_PERSONA)
    # Overrides surface only carries deities that actually define one.
    assert "shiva" in _DEITY_BEHAVIOR_OVERRIDES
    assert "krishna" not in _DEITY_BEHAVIOR_OVERRIDES
