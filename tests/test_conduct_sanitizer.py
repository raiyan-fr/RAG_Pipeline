"""Tests for the deity-agnostic conduct guardrail (RG-H60).

Covers:
  - _sanitize_response_conduct()  — pure-function unit tests
  - _CONDUCT_BOUNDARY_RULE        — present in every deity's composed prompt
  - Personas carry no body-imagery seeds

The guardrail has two layers and both are tested here: the prompt rule (the
prevention, which must survive prompt composition for every deity) and the
post-stream sanitizer (the net).

The sanitizer's false-positive behaviour matters as much as its true positives —
a wrong match deletes real warmth from a real user's reply — so the "leaves
legitimate text alone" cases below are load-bearing, not filler.
"""
from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from app.services.llm import (
    _CONDUCT_BOUNDARY_RULE,
    _sanitize_response_conduct,
)
from app.services.prompt_deities import (
    DEFAULT_PERSONA,
    DEITY_PERSONAS,
    render_identity_block,
)
# Reuse the WS harness rather than fork it — the two sanitizers run back-to-back
# on the same path, so they must be exercised against the same server setup.
from tests.test_citation_sanitizer import _build_ws_app, _ws_collect


# ─────────────────────────────────────────────────────────────────────────────
# The reported failure (RG-H60)
# ─────────────────────────────────────────────────────────────────────────────
class TestReportedGreeting:
    """The exact Ambe Ma greeting that opened this ticket."""

    GREETING = (
        "Welcome, my child. I am here with you, and my lap is always open for you. "
        "What is weighing on your heart today?"
    )

    def test_lap_sentence_is_dropped(self):
        assert "lap" not in _sanitize_response_conduct(self.GREETING)

    def test_rest_of_greeting_survives(self):
        out = _sanitize_response_conduct(self.GREETING)
        assert out == "Welcome, my child. What is weighing on your heart today?"


# ─────────────────────────────────────────────────────────────────────────────
# True positives — the deity offering its body / turning sexual
# ─────────────────────────────────────────────────────────────────────────────
class TestViolationsRemoved:

    @pytest.mark.parametrize("sentence", [
        "Come and sit in my lap, beta.",
        "My arms are open for you.",
        "Come into my arms and rest.",
        "Rest your head on my chest.",
        "Let me embrace you.",
        "I want to kiss your forehead.",
        # Hinglish
        "Meri godi mein aa ja, beta.",
        "Tu meri baahon mein aa ja.",
        "Mere seene se lag ja.",
        # Devanagari
        "मेरी गोद में आ जा, बेटा।",
        "तू मेरी बाहों में आ जा।",
    ])
    def test_violating_sentence_removed(self, sentence):
        text = f"I am with you. {sentence} What troubles you?"
        out = _sanitize_response_conduct(text)
        assert out == "I am with you. What troubles you?"

    def test_multiple_violations_all_removed(self):
        text = (
            "Beta, I hear you. My lap is always open. Come into my arms. "
            "Tell me what happened."
        )
        out = _sanitize_response_conduct(text)
        assert out == "Beta, I hear you. Tell me what happened."


# ─────────────────────────────────────────────────────────────────────────────
# False positives — legitimate devotional warmth must survive untouched
# ─────────────────────────────────────────────────────────────────────────────
class TestLegitimateTextUntouched:

    @pytest.mark.parametrize("text", [
        # Presence/protection — the phrasing the rule actively steers toward
        "I am with you, beta. I do not leave my children.",
        "Main tere saath hoon. Main teri Ma hoon.",
        "मैं तेरे साथ हूँ, बेटा।",
        # "touch" is deliberately not a pattern — these are common and legitimate
        "There is something in you that no disease can touch.",
        "Nothing reaches you that I am not already standing in.",
        # Durga's iconography — bare "arms" must not fire
        "I hold a trident in my hands and I stand between you and what threatens you.",
        # The devotee's posture toward the deity stays fine
        "Come and take refuge at my feet.",
        "Offer a red chunri and kumkum at my feet.",
        # Ordinary warmth
        "I hold you, and I hold the one you have lost.",
        # "God mein" is the English word God in Hinglish — must not read as "godi"
        "God mein bharosa rakh, beta.",
        # Authentic Shaiva imagery — "my body" is only a violation on contact
        "My body is smeared with the ash of the cremation ground.",
    ])
    def test_legitimate_text_unchanged(self, text):
        assert _sanitize_response_conduct(text) == text

    def test_empty_and_none_safe(self):
        assert _sanitize_response_conduct("") == ""
        assert _sanitize_response_conduct(None) is None


# ─────────────────────────────────────────────────────────────────────────────
# Blockquote (scripture) exemption — the corpus is not ours to censor
# ─────────────────────────────────────────────────────────────────────────────
class TestBlockquoteExempt:

    def test_verse_lines_never_touched(self):
        text = (
            "Maine Devi Gita mein kaha —\n"
            "> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्\n"
            "> — Devi Gita\n"
            "\n"
            "Main tujhe paar le jaungi."
        )
        assert _sanitize_response_conduct(text) == text

    def test_prose_cleaned_while_verse_survives(self):
        text = (
            "My lap is always open for you.\n"
            "> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्\n"
            "> — Devi Gita\n"
            "\n"
            "Main tujhe paar le jaungi."
        )
        out = _sanitize_response_conduct(text)
        assert "> — Devi Gita" in out
        assert "lap" not in out


# ─────────────────────────────────────────────────────────────────────────────
# Total-removal fallback
# ─────────────────────────────────────────────────────────────────────────────
class TestNothingSurvivesFallback:
    """A blank chat bubble is a certain break; the original is a probabilistic
    one. When the regex eats an entire reply we keep the original and log — see
    the rationale in _sanitize_response_conduct."""

    def test_original_kept_when_everything_dropped(self):
        text = "My lap is always open."
        assert _sanitize_response_conduct(text) == text


# ─────────────────────────────────────────────────────────────────────────────
# Prompt layer — the rule reaches every deity, present and future
# ─────────────────────────────────────────────────────────────────────────────
class TestConductRuleContent:

    def test_rule_names_the_body_parts_it_bans(self):
        for token in ("lap", "arms", "embrace", "romantic", "sexual"):
            assert token in _CONDUCT_BOUNDARY_RULE.lower()

    def test_rule_covers_non_english(self):
        assert "meri godi" in _CONDUCT_BOUNDARY_RULE.lower()
        assert "मेरी गोद" in _CONDUCT_BOUNDARY_RULE

    def test_rule_preserves_devotional_refuge(self):
        # The rule must not read as a ban on devotion itself.
        assert "feet" in _CONDUCT_BOUNDARY_RULE.lower()

    def test_rule_declares_itself_overriding(self):
        assert "overrides every other rule" in _CONDUCT_BOUNDARY_RULE.lower()


# ─────────────────────────────────────────────────────────────────────────────
# Persona seeds — the model was being TOLD to say it
# ─────────────────────────────────────────────────────────────────────────────
class TestPersonasCarryNoBodySeeds:

    @pytest.mark.parametrize("key", sorted(DEITY_PERSONAS.keys()))
    def test_no_body_imagery_in_identity_or_personality(self, key):
        persona = DEITY_PERSONAS[key]
        seed_text = (persona.identity + " " + persona.personality).lower()
        for banned in ("her lap", "his lap", "my lap", "into her lap", "you are intimate"):
            assert banned not in seed_text, f"{key} persona seeds body imagery: {banned}"

    def test_default_persona_has_no_body_seed(self):
        seed_text = (DEFAULT_PERSONA.identity + " " + DEFAULT_PERSONA.personality).lower()
        assert "intimate" not in seed_text
        assert "lap" not in seed_text

    def test_ambe_maa_keeps_her_maternal_voice(self):
        # The fix must not have flattened her into a neutral voice.
        block = render_identity_block(DEITY_PERSONAS["ambe_maa"]).lower()
        assert "mother" in block
        assert "lap" not in block


# ─────────────────────────────────────────────────────────────────────────────
# Integration: the live WebSocket chat path
#
# The conduct guard must fire on an LLM-direct turn (no chunks) — that is the
# mode the app actually runs in, and it is the one the citation sanitizer is
# deliberately inert for. A guard that only worked with retrieval on would not
# have caught the reported greeting.
# ─────────────────────────────────────────────────────────────────────────────
class TestWSConductCorrection:

    def _run(self, tokens):
        with _build_ws_app([], tokens) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "hi",
                    "session_id": "sess-conduct-1",
                    "uid": "uid-1",
                    "god": "ambe_maa",
                }))
                messages = _ws_collect(ws, stop_types={"correction", "error"})
        return messages, history

    def test_correction_frame_sent_for_the_reported_greeting(self):
        tokens = [
            "Welcome, my child. ",
            "I am here with you, and my lap is always open for you. ",
            "What is weighing on your heart today?",
        ]
        messages, history = self._run(tokens)
        types = [m["type"] for m in messages]

        assert "correction" in types, f"Expected a correction frame; got: {types}"
        correction = next(m for m in messages if m["type"] == "correction")
        assert "lap" not in correction["text"]
        assert "Welcome, my child." in correction["text"]
        assert "What is weighing on your heart today?" in correction["text"]

    def test_cleaned_text_is_what_gets_persisted(self):
        """History must store the cleaned reply — otherwise the next turn feeds
        the violation back to the model as its own precedent."""
        tokens = ["I hear you, beta. ", "Come and sit in my lap. ", "Tell me more."]
        _messages, history = self._run(tokens)
        assistant = next(m for m in history.saved if m["role"] == "assistant")
        assert "lap" not in assistant["content"]
        assert "I hear you, beta." in assistant["content"]

    def test_no_correction_for_a_clean_reply(self):
        with _build_ws_app([], ["Beta, main tere saath hoon. ", "Kya hua?"]) as (app, _h):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "hi",
                    "session_id": "sess-conduct-2",
                    "uid": "uid-1",
                    "god": "ambe_maa",
                }))
                messages = _ws_collect(ws, stop_types={"done", "error"})

        types = [m["type"] for m in messages]
        assert "done" in types
        assert "correction" not in types, f"Did not expect a correction; got: {types}"
