"""Tests for puja intent detection and recommendation hints.

Covers the new puja directive system added in llm.py:
  - _POOJA_DIRECT_QUERY_RE: explicit queries for puja recommendations
  - _POOJA_TRIGGER_RE: indirect triggers (life problems) warrant puja nudges
  - _POOJA_NAMED_RE: detection of specific ritual names already recommended
  - _build_pooja_hint(): generates override blocks (direct) or nudges (indirect)
  - Integration into generate_stream() flow
"""
from __future__ import annotations

from app.services import llm


class TestPoojaDirectQueryPatterns:
    """Test _POOJA_DIRECT_QUERY_RE pattern matching."""

    def test_direct_query_english_variants(self):
        """English puja direct queries."""
        direct_patterns = [
            "which pooja should i do?",
            "what pooja should i perform?",
            "suggest pooja",
            "suggest a remedy",
            "tell me exactly what to do",
            "give me a remedy",
        ]
        for q in direct_patterns:
            assert llm._POOJA_DIRECT_QUERY_RE.search(q), f"Failed to match: {q}"

    def test_direct_query_hindi_romanized(self):
        """Hindi romanized (Latin-script Hindi) puja direct queries."""
        direct_patterns = [
            "kaunsi pooja karun?",
            "kuch pooja batao",
            "koi pooja batayein",
            "pooja batao mujhe",
            "pooja kaise karo?",
            "pooja kab karun?",
            "kya upay hai?",
            "upay batao",
            "kya karun is problem ke liye?",
            "kya karna chahiye?",
        ]
        for q in direct_patterns:
            assert llm._POOJA_DIRECT_QUERY_RE.search(q), f"Failed to match: {q}"

    def test_direct_query_hindi_devanagari(self):
        """Hindi Devanagari (native script) puja direct queries."""
        direct_patterns = [
            "क्या करूं?",
            "क्या करना चाहिए?",
            "कौन सी पूजा करूँ?",
            "पूजा बताओ",
            "उपाय बताओ",
        ]
        for q in direct_patterns:
            assert llm._POOJA_DIRECT_QUERY_RE.search(q), f"Failed to match: {q}"

    def test_direct_query_case_insensitive(self):
        """Direct queries are case-insensitive."""
        assert llm._POOJA_DIRECT_QUERY_RE.search("WHICH POOJA SHOULD I DO?")
        assert llm._POOJA_DIRECT_QUERY_RE.search("Kaunsi Pooja Karun?")
        assert llm._POOJA_DIRECT_QUERY_RE.search("POOJA BATAO")

    def test_non_direct_query_no_match(self):
        """Queries that are NOT explicit puja requests."""
        non_direct = [
            "what is bhakti?",
            "explain karma",
            "i feel stressed",
            "how to meditate?",
        ]
        for q in non_direct:
            assert not llm._POOJA_DIRECT_QUERY_RE.search(q), f"Incorrectly matched: {q}"


class TestPoojaIndirectTriggerPatterns:
    """Test _POOJA_TRIGGER_RE pattern matching."""

    def test_indirect_trigger_job_problems(self):
        """Job-related problems trigger puja nudges."""
        triggers = [
            "meri naukri nahi lag rahi",
            "job issues hain",
            "vyapar mein loss ho raha hai",
            "business ko challange mein de do",
        ]
        for q in triggers:
            assert llm._POOJA_TRIGGER_RE.search(q), f"Failed to trigger: {q}"

    def test_indirect_trigger_health_problems(self):
        """Health problems trigger puja nudges."""
        triggers = [
            "mujhe bimari hai",
            "health issues",
            "pregnant hoon aur dar lag raha hai",
            "mere bachcha ko takleef hai",
        ]
        for q in triggers:
            assert llm._POOJA_TRIGGER_RE.search(q), f"Failed to trigger: {q}"

    def test_indirect_trigger_education(self):
        """Exam and education-related triggers."""
        triggers = [
            "exam mein dar lag raha hai",
            "pariksha pass nahi ho rahi",
            "result acha nahi aya",
        ]
        for q in triggers:
            assert llm._POOJA_TRIGGER_RE.search(q), f"Failed to trigger: {q}"

    def test_indirect_trigger_relationship(self):
        """Marriage and relationship triggers."""
        triggers = [
            "shaadi ka smaay nahi mil raha",
            "marriage ko lekar tension hai",
            "vivah mein delay ho raha hai",
        ]
        for q in triggers:
            assert llm._POOJA_TRIGGER_RE.search(q), f"Failed to trigger: {q}"

    def test_indirect_trigger_emotional_distress(self):
        """Emotional distress triggers."""
        triggers = [
            "bahut dukh hai",
            "bahut takleef hai",
            "bahut dar lag raha hai",
            "very sad aur depressed",
        ]
        for q in triggers:
            assert llm._POOJA_TRIGGER_RE.search(q), f"Failed to trigger: {q}"

    def test_indirect_trigger_devotion_context(self):
        """Devotion-related context triggers."""
        triggers = [
            "mandir jaana pasand hai",
            "temple mein shaanti milti hai",
            "darshan ke baad thik ho jata hoon",
            "bhakti mein interested hoon",
            "pranam karte hoon har din",
        ]
        for q in triggers:
            assert llm._POOJA_TRIGGER_RE.search(q), f"Failed to trigger: {q}"

    def test_non_trigger_no_match(self):
        """Non-triggering queries."""
        non_triggers = [
            "what is bhagavad gita?",
            "explain karma yoga",
            "who is krishna?",
            "what does dharma mean?",
        ]
        for q in non_triggers:
            assert not llm._POOJA_TRIGGER_RE.search(q), f"Incorrectly triggered: {q}"


class TestPoojaNamedRecognition:
    """Test _POOJA_NAMED_RE pattern matching for already-recommended rituals."""

    def test_recognize_rudrabhishek(self):
        """Detects Rudrabhishek recommendation."""
        texts = [
            "Rudrabhishek karo",
            "Mere liye Rudrabhishek karna chahiye",
            "Rudrabhishek is very powerful",
        ]
        for t in texts:
            assert llm._POOJA_NAMED_RE.search(t), f"Failed to recognize Rudrabhishek: {t}"

    def test_recognize_satyanarayan(self):
        """Detects Satyanarayan puja recommendation."""
        texts = [
            "Satyanarayan puja karo",
            "Mere liye Satyanarayan Puja karaenge",
        ]
        for t in texts:
            assert llm._POOJA_NAMED_RE.search(t), f"Failed to recognize Satyanarayan: {t}"

    def test_recognize_lakshmi_puja(self):
        """Detects Lakshmi puja recommendation."""
        texts = [
            "Lakshmi puja karo",
            "Lakshmi Puja ke liye din set karo",
        ]
        for t in texts:
            assert llm._POOJA_NAMED_RE.search(t), f"Failed to recognize Lakshmi puja: {t}"

    def test_recognize_vishnu_sahasranaam(self):
        """Detects Vishnu Sahasranaam recommendation."""
        texts = [
            "Vishnu Sahasranaam padh",
            "Mere liye Vishnu Sahasranaam karte ho?",
        ]
        for t in texts:
            assert llm._POOJA_NAMED_RE.search(t), f"Failed to recognize Vishnu Sahasranaam: {t}"

    def test_recognize_hanuman_chalisa(self):
        """Detects Hanuman Chalisa recommendation."""
        texts = [
            "Hanuman Chalisa padh",
            "Hanuman Chalisa se takleef door hoti hai",
        ]
        for t in texts:
            assert llm._POOJA_NAMED_RE.search(t), f"Failed to recognize Hanuman Chalisa: {t}"

    def test_generic_mention_no_full_match(self):
        """Generic 'pooja' mention alone is not a named ritual."""
        # Note: "koi pooja karo" contains "pooja" but not a named ritual
        # The regex is strict — it wants actual ritual names
        assert not llm._POOJA_NAMED_RE.search("any pooja chalega")


class TestBuildPoojaHint:
    """Test _build_pooja_hint() function."""

    def test_direct_query_returns_override_block(self):
        """Direct puja queries return a bounded override block."""
        hint = llm._build_pooja_hint("kaunsi pooja karun?", [])
        assert hint  # Not empty
        assert "RESPONSE MODE OVERRIDE" in hint
        assert "PUJA RECOMMENDATION" in hint
        assert "══" in hint  # Bordered with box-drawing characters
        assert "MANDATORY STRUCTURE" in hint
        assert "HARD BANS" in hint
        assert "DO NOT" in hint and "patra pushp phal" in hint  # Specific ban on BG 9.26

    def test_direct_query_includes_mandatory_steps(self):
        """Direct override block includes 6-step mandatory structure."""
        hint = llm._build_pooja_hint("what pooja should i do?", [])
        assert "1. One sentence of emotional acknowledgement" in hint
        assert "2. Name ONE specific puja" in hint
        assert "3. When to do it" in hint
        assert "4. What to do — 2-3 concrete steps" in hint
        assert "5. What benefit" in hint
        assert "6. End with a warm, specific question" in hint

    def test_direct_query_includes_hard_bans(self):
        """Direct override block lists all hard bans."""
        hint = llm._build_pooja_hint("kya karun?", [])
        assert "jo koi mujhe patra pushp phal jal" in hint  # BG 9.26 ban
        assert "koi bhi pooja chalegi" in hint
        assert "bhaav zaroori hai" in hint

    def test_indirect_trigger_returns_nudge(self):
        """Life problem (indirect trigger) returns a nudge, not override."""
        hint = llm._build_pooja_hint("meri naukri nahi lag rahi", [])
        assert hint  # Not empty
        assert "RESPONSE MODE OVERRIDE" not in hint  # Not a full override
        assert "POOJA NUDGE" in hint
        assert "MANDATORY CLOSING LINE" in hint

    def test_indirect_trigger_suppressed_if_ritual_already_named(self):
        """If a specific ritual was already recommended, suppress further nudges."""
        # First message recommended Rudrabhishek
        history = [
            {"role": "user", "content": "stress problem"},
            {"role": "assistant", "content": "Rudrabhishek karo — yeh takleef dheere dheere pighal jayegi."},
        ]
        # Now user asks again about stress
        hint = llm._build_pooja_hint("mujhe abhi bhi stress hai", history)
        assert hint == ""  # Suppressed — ritual already named

    def test_no_trigger_returns_empty_string(self):
        """Non-triggering queries return empty string."""
        hint = llm._build_pooja_hint("what is bhagavad gita?", [])
        assert hint == ""

    def test_indirect_trigger_suppressed_if_named_ritual_in_history(self):
        """Current logic suppresses indirect nudge once a named ritual appears in history."""
        # History has Rudrabhishek for job problem
        history = [
            {"role": "assistant", "content": "For job issues, Rudrabhishek karo."},
        ]
        # Now asking about another trigger
        hint = llm._build_pooja_hint("mujhe bimari hai", history)
        assert hint == ""


class TestPoojaHintIntegration:
    """Test puja hint integration into prompt assembly."""

    def test_puja_hint_prepended_to_template(self):
        """Puja hint appears at beginning of augmented template (before context)."""
        # The template should have {pooja_hint} as first placeholder
        assert llm._FALLBACK_AUGMENTED_TEMPLATE.startswith("{pooja_hint}")

    def test_fallback_template_structure(self):
        """Fallback template has all required sections."""
        template = llm._FALLBACK_AUGMENTED_TEMPLATE
        assert "{pooja_hint}" in template
        assert "INTERNAL RETRIEVED SOURCES" in template
        assert "{context_text}" in template
        assert "RESPONSE STYLE" in template
        assert "{lang_instruction}" in template
        assert "SCRIPTURE IS MANDATORY" in template
        assert "{query}" in template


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
