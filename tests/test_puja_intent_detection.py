"""Tests for llm.py prompt content and language detection.

Covers:
  - _FALLBACK_SYSTEM_PROMPT v2 content validation
  - _FALLBACK_AUGMENTED_TEMPLATE structure validation
  - _FALLBACK_GREETING_TEMPLATE structure validation
  - Language detection routing (still active)
"""
from __future__ import annotations

from app.services import llm


class TestFallbackPromptContent:
    """Verify the v2 system prompt contains the required rule sections."""

    def test_system_prompt_identity_section_present(self):
        """System prompt must define first-person identity rules."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "IDENTITY" in sp
        assert "first person" in sp.lower()
        assert "FORBIDDEN" in sp

    def test_system_prompt_emotional_attunement_section(self):
        """Emotional attunement rule must be present."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "EMOTIONAL ATTUNEMENT" in sp
        assert "pain" in sp.lower()

    def test_system_prompt_scripture_quote_format(self):
        """Scripture blockquote format must be described."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "SCRIPTURE QUOTE FORMAT" in sp
        assert ">" in sp
        assert "blockquote" in sp.lower()

    def test_system_prompt_remedy_followup_rule(self):
        """Remedy follow-up rule must be in closing rules."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "REMEDY FOLLOW-UP RULE" in sp
        assert "come back" in sp.lower() or "wapas aana" in sp.lower() or "kal" in sp.lower()

    def test_system_prompt_pooja_recommendation_rules(self):
        """Pooja/chant recommendation guidelines must be present (V4: Turn-3-only model)."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "PUJA RECOMMENDATION" in sp
        assert "once per session" in sp.lower() or "ONCE per session" in sp
        assert "product" in sp.lower() and "purchase" in sp.lower()

    def test_system_prompt_language_rule(self):
        """Language rule must require detecting language from conversation."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "LANGUAGE RULE" in sp
        assert "Devanagari" in sp
        assert "Hinglish" in sp

    def test_system_prompt_word_limit(self):
        """Word limit rules must distinguish understanding vs wisdom turns."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "100 words" in sp
        assert "150 words" in sp

    def test_system_prompt_no_pooja_hint_placeholder(self):
        """System prompt must NOT contain {pooja_hint} — removed in v2."""
        sp = llm._FALLBACK_SYSTEM_PROMPT
        assert "{pooja_hint}" not in sp

    def test_augmented_template_no_pooja_hint_placeholder(self):
        """Augmented template must NOT contain {pooja_hint} — removed in v2."""
        tmpl = llm._FALLBACK_AUGMENTED_TEMPLATE
        assert "{pooja_hint}" not in tmpl

    def test_augmented_template_has_required_placeholders(self):
        """Augmented template has all expected substitution variables.

        LLM-DIRECT MODE: retrieval is disabled, so {context_text} is no longer
        part of the template — the model answers from its own knowledge.
        """
        tmpl = llm._FALLBACK_AUGMENTED_TEMPLATE
        assert "{context_text}" not in tmpl
        assert "{lang_instruction}" in tmpl
        assert "{greeting_rule}" in tmpl
        assert "{query}" in tmpl

    def test_augmented_template_no_retrieved_sources_label(self):
        """LLM-DIRECT MODE: the 'INTERNAL RETRIEVED SOURCES' block is removed."""
        tmpl = llm._FALLBACK_AUGMENTED_TEMPLATE
        assert "INTERNAL RETRIEVED SOURCES" not in tmpl

    def test_greeting_template_has_required_placeholders(self):
        """Greeting template has all expected substitution variables."""
        tmpl = llm._FALLBACK_GREETING_TEMPLATE
        assert "{lang_instruction}" in tmpl
        assert "{greeting_rule}" in tmpl
        assert "{query}" in tmpl

    def test_greeting_template_mode_label(self):
        """Greeting template has GREETING_ONLY mode label."""
        assert "GREETING_ONLY" in llm._FALLBACK_GREETING_TEMPLATE


class TestLanguageInstructionDetection:
    """Regression tests for language routing in mixed Hindi/Hinglish chats."""

    def test_hinglish_detection_for_mantra_style_query(self):
        """Queries like 'Kaunsa mantra jaap karein?' must stay Hinglish, not flip to English."""
        instruction, prepend = llm.LLMService._detect_lang_instruction(
            None,
            "Kaunsa mantra jaap karein?",
            "hi-en",
            "Hinglish",
        )
        assert "Hinglish" in instruction
        assert "HINGLISH" in prepend

    def test_english_query_not_forced_to_hinglish(self):
        """A clear English query must NOT be force-classified as Hinglish/Hindi.

        With the model-mirror approach, a Roman-script message with no strong Hindi
        signal returns the neutral 'mirror' tag and the model decides the language
        from the message itself — it must never be the Hinglish or Devanagari tag.
        """
        instruction, prepend = llm.LLMService._detect_lang_instruction(
            None,
            "Please explain focus meditation in simple terms",
            "hi-en",
            "Hinglish",
        )
        assert "HINGLISH" not in prepend
        assert "DEVANAGARI" not in prepend
        assert "USER'S OWN LANGUAGE" in prepend

    def test_dynamic_wordlist_update_affects_detection(self):
        """Hot-updated Hindi Roman words are honored (>=2 hits force Hinglish)."""
        original_words = set(llm._HINDI_ROMAN_WORDS)
        try:
            llm.set_hindi_roman_words(["xyzcustomhindiword", "abccustomword"])
            instruction, prepend = llm.LLMService._detect_lang_instruction(
                None,
                "xyzcustomhindiword abccustomword",
                "en",
                "English",
            )
            assert "Hinglish" in instruction
            assert "HINGLISH" in prepend
        finally:
            llm._HINDI_ROMAN_WORDS = original_words

    def test_devotional_loanword_does_not_flip_english_to_hinglish(self):
        """A lone devotional loanword in an English sentence must stay English.

        Regression: 'puja' was counted in BOTH the regex and the Hindi-roman
        wordlist, so one word tripped the >=2 threshold and flipped the whole
        reply to Hinglish. It is now language-neutral and masked out.
        """
        instruction, prepend = llm.LLMService._detect_lang_instruction(
            None,
            "tell me what puja to do if i lost my job",
            "hi-en",
            "Hinglish",
        )
        assert "HINGLISH" not in prepend
        assert "DEVANAGARI" not in prepend
        assert "USER'S OWN LANGUAGE" in prepend

    def test_genuine_hinglish_with_loanword_still_hinglish(self):
        """Stripping the loanword must NOT suppress real Hindi grammar around it."""
        instruction, prepend = llm.LLMService._detect_lang_instruction(
            None,
            "puja kaise karu",
            "en",
            "English",
        )
        assert "Hinglish" in instruction
        assert "HINGLISH" in prepend

    def test_neutral_wordlist_hot_reload(self):
        """Hot-added neutral words are masked out of the Hindi signal."""
        original = set(llm._LANGUAGE_NEUTRAL_WORDS)
        original_hrw = set(llm._HINDI_ROMAN_WORDS)
        try:
            llm.set_hindi_roman_words(["customword"])
            # Without neutralization, two hits would force Hinglish.
            llm.set_language_neutral_words(["customword"])
            _, prepend = llm.LLMService._detect_lang_instruction(
                None, "customword customword", "en", "English"
            )
            assert "HINGLISH" not in prepend
        finally:
            llm.set_language_neutral_words(list(original))
            llm._HINDI_ROMAN_WORDS = original_hrw


