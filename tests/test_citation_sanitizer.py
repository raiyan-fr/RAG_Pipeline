"""Tests for the post-stream citation sanitizer.

Covers:
  - _sanitize_response_citations()  — pure-function unit tests (11 cases)
  - WSCorrectionMessage             — schema serialisation
  - WebSocket /ws/chat              — correction frame sent / not sent
  - Admin SSE /admin/api/profiles/test — correction event sent / not sent
  - Sanitizer is a no-op when allowed_titles is empty (LLM-only mode)
  - Sanitizer is a no-op when all citations are from the retrieved context

IMPORTANT — WS test design note
---------------------------------
After the server finishes processing a query it loops back to
`await websocket.receive_text()` waiting for the NEXT query.  Calling
ws.receive_text() at that point deadlocks the test.

Protocol after one query:
  tokens... → sources → done → (correction?) → (suggestions?)

FakeLLM.generate_suggestions returns [], so no suggestions frame is sent.
When the sanitizer fires it sends ONE extra correction frame before the
server loops.  When it doesn't fire it sends nothing extra.

Rules:
  * Test expects correction  → stop reading at "correction"
  * Test expects no correction → stop reading at "done"
Never call ws.receive_text() after the expected last frame.
"""
from __future__ import annotations

import json
from contextlib import contextmanager
from datetime import datetime, timezone
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.models.document import DocumentChunk
from app.models.schemas import WSCorrectionMessage
from app.services.llm import (
    _sanitize_response_citations,
    _strip_citation_verse_numbers,
    build_allowed_citation_titles,
)


# ─────────────────────────────────────────────────────────────────────────────
# Shared helpers
# ─────────────────────────────────────────────────────────────────────────────

def _chunk(title: str, text: str = "Sample text", god: str = "khatoo_shyam") -> DocumentChunk:
    return DocumentChunk(
        chunk_id=f"chunk-{title[:8]}",
        doc_id="doc-1",
        text=text,
        embedding=None,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=len(text),
        metadata={"title": title, "god": god},
        created_at=datetime.now(timezone.utc),
    )


def _parse_sse(body: str) -> list[dict]:
    """Parse all data: lines from a text/event-stream response body."""
    return [
        json.loads(line[6:])
        for line in body.splitlines()
        if line.startswith("data: ")
    ]


def _ws_collect(ws, stop_types: set[str]) -> list[dict]:
    """Read WS frames until a frame whose type is in stop_types is received.

    The terminal frame IS included in the returned list.  Nothing is read
    after it.  This avoids deadlocking when the server is blocked waiting
    for the next client query.
    """
    messages: list[dict] = []
    while True:
        msg = json.loads(ws.receive_text())
        messages.append(msg)
        if msg["type"] in stop_types:
            break
    return messages


# ─────────────────────────────────────────────────────────────────────────────
# Unit tests: _sanitize_response_citations
# ─────────────────────────────────────────────────────────────────────────────

class TestSanitizeResponseCitations:

    def test_removes_blockquote_citing_unallowed_scripture(self):
        """Gita citation is removed when only Skanda Purana is in context."""
        allowed = {"skanda purana"}
        text = (
            "Mere bhakt, puja ke baare mein maine kaha —\n"
            "\n"
            "> पत्रं पुष्पं फलं तोयं\n"
            "> — Bhagavad Gita 9.26\n"
            "\n"
            "Bas saccha prem chahiye."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Bhagavad Gita" not in result
        assert "Bas saccha prem chahiye." in result

    def test_removes_orphaned_intro_sentence(self):
        """The 'introduce' line before a removed blockquote is also stripped."""
        allowed = {"skanda purana"}
        text = (
            "Maine kaha —\n"
            "\n"
            "> कर्मण्येवाधिकारस्ते\n"
            "> — Bhagavad Gita 2.47\n"
            "\n"
            "Yahi sacch hai."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Maine kaha —" not in result
        assert "Yahi sacch hai." in result

    def test_removes_intro_line_with_no_blank_separator(self):
        """Intro line directly adjacent to blockquote (no blank line) is also removed."""
        allowed = {"skanda purana"}
        text = (
            "Geeta mein maine kaha —\n"
            "> कर्मण्येवाधिकारस्ते\n"
            "> — Bhagavad Gita 2.47\n"
            "Yahi sacch hai."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Geeta mein maine kaha —" not in result
        assert "Bhagavad Gita" not in result

    def test_keeps_allowed_scripture_citation(self):
        """Blockquotes citing an allowed scripture are not touched."""
        allowed = {"skanda purana"}
        text = (
            "Skanda Purana mein likha hai —\n"
            "\n"
            "> Barbarika ne apna sheesh diya\n"
            "> — Skanda Purana 1.5\n"
            "\n"
            "Yeh sachchi baat hai."
        )
        result = _sanitize_response_citations(text, allowed)
        assert result == text  # completely unchanged

    def test_no_op_when_allowed_titles_empty(self):
        """Empty allowed_titles = no context = sanitizer disabled entirely."""
        text = (
            "Maine kaha —\n"
            "> test verse\n"
            "> — Bhagavad Gita 9.26\n"
            "End."
        )
        result = _sanitize_response_citations(text, set())
        assert result == text

    def test_no_op_when_no_blockquotes(self):
        """Prose-only response with no blockquotes is returned unchanged."""
        allowed = {"skanda purana"}
        text = "Mere liye bas ek phool kaafi hai."
        assert _sanitize_response_citations(text, allowed) == text

    def test_no_op_when_blockquote_has_no_attribution(self):
        """Blockquote without an attribution line is kept as-is."""
        allowed = {"skanda purana"}
        text = (
            "Here is a thought:\n"
            "\n"
            "> This is a general reflection, no scripture cited.\n"
            "\n"
            "Interesting."
        )
        result = _sanitize_response_citations(text, allowed)
        assert result == text

    def test_multiple_blockquotes_only_forbidden_removed(self):
        """Two blockquotes: allowed one kept, forbidden one dropped."""
        allowed = {"skanda purana"}
        text = (
            "First —\n"
            "\n"
            "> A line from Barbarika's story.\n"
            "> — Skanda Purana 2.3\n"
            "\n"
            "Second —\n"
            "\n"
            "> पत्रं पुष्पं फलं तोयं\n"
            "> — Bhagavad Gita 9.26\n"
            "\n"
            "Final."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Skanda Purana" in result
        assert "Bhagavad Gita" not in result
        assert "Final." in result

    def test_case_insensitive_title_matching(self):
        """Title matching is case-insensitive on the allowed_titles side."""
        # Caller normalises allowed titles to lower before passing
        allowed = {"skanda purana"}   # already lowercased
        text = (
            "Said —\n"
            "> line\n"
            "> — Skanda Purana 1.1\n"   # mixed case in citation
        )
        result = _sanitize_response_citations(text, allowed)
        assert "Skanda Purana" in result   # must NOT be removed

    def test_collapses_extra_blank_lines_after_removal(self):
        """No run of >1 consecutive blank lines in the cleaned output."""
        allowed = {"skanda purana"}
        text = (
            "Opening.\n"
            "\n"
            "Intro —\n"
            "\n"
            "> verse\n"
            "> — Bhagavad Gita 9.26\n"
            "\n"
            "\n"
            "Closing."
        )
        result = _sanitize_response_citations(text, allowed)
        assert "\n\n\n" not in result
        assert "Closing." in result

    def test_returns_original_object_when_nothing_changed(self):
        """Fast path: returns the exact same string object when no block is removed."""
        allowed = {"skanda purana"}
        text = "Pure prose, no blockquote at all."
        result = _sanitize_response_citations(text, allowed)
        assert result is text  # identity check — fast path skips join


# ─────────────────────────────────────────────────────────────────────────────
# _strip_citation_verse_numbers — drop unreliable verse numbers from citations
# ─────────────────────────────────────────────────────────────────────────────

class TestStripCitationVerseNumbers:

    def test_strips_dotted_number(self):
        assert _strip_citation_verse_numbers("> — Bhagavad Gita 2.47") == "> — Bhagavad Gita"

    def test_strips_dashed_and_devanagari_number(self):
        assert _strip_citation_verse_numbers("> — Bhagavad Gita 2-47") == "> — Bhagavad Gita"
        assert _strip_citation_verse_numbers("> — गीता २.४७") == "> — गीता"

    def test_keeps_scripture_name(self):
        out = _strip_citation_verse_numbers("> — Skanda Purana 1.5")
        assert "Skanda Purana" in out and "1.5" not in out

    def test_no_number_unchanged(self):
        text = "> — Bhagavad Gita"
        assert _strip_citation_verse_numbers(text) == text

    def test_verse_body_and_prose_untouched(self):
        # Lines without a dash (verse body, prose) are never altered.
        assert _strip_citation_verse_numbers("> कर्मण्येवाधिकारस्ते 2.47") == "> कर्मण्येवाधिकारस्ते 2.47"
        assert _strip_citation_verse_numbers("I told Arjun 2 things") == "I told Arjun 2 things"


# ─────────────────────────────────────────────────────────────────────────────
# build_allowed_citation_titles  — title + book + alias collection
# ─────────────────────────────────────────────────────────────────────────────

def _chunk_tb(title: str, book: str, god: str = "krishna") -> DocumentChunk:
    return DocumentChunk(
        chunk_id="chunk-tb",
        doc_id="doc-1",
        text="Sample",
        embedding=None,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=6,
        metadata={"title": title, "book": book, "god": god},
        created_at=datetime.now(timezone.utc),
    )


class TestBuildAllowedCitationTitles:

    def test_includes_both_title_and_book(self):
        """Compound title AND bare book token are both collected."""
        allowed = build_allowed_citation_titles([_chunk_tb("Krishna - Gita", "gita")])
        assert "krishna - gita" in allowed
        assert "gita" in allowed

    def test_includes_spelling_and_script_aliases(self):
        """book='gita' pulls in Geeta + Devanagari aliases."""
        allowed = build_allowed_citation_titles([_chunk_tb("Krishna - Gita", "gita")])
        assert "geeta" in allowed
        assert "गीता" in allowed

    def test_empty_metadata_yields_empty_set(self):
        allowed = build_allowed_citation_titles([_chunk_tb("", "")])
        assert allowed == set()


class TestCompoundTitleRegression:
    """Regression for the disappearing-Gita-quote bug.

    Live Krishna chunks carry title='Krishna - Gita', book='gita', yet the
    model attributes verses to 'Bhagavad Gita'.  The compound title never
    matches; only the book token (+aliases) keeps the verse alive.
    """

    def test_bhagavad_gita_kept_for_compound_title_chunk(self):
        allowed = build_allowed_citation_titles([_chunk_tb("Krishna - Gita", "gita")])
        text = "Maine kaha —\n\n> कर्मण्येवाधिकारस्ते\n> — Bhagavad Gita 2.47\n\nYahi sach hai."
        result = _sanitize_response_citations(text, allowed)
        assert result == text  # unchanged — verse survives

    def test_geeta_spelling_kept(self):
        allowed = build_allowed_citation_titles([_chunk_tb("Krishna - Gita", "gita")])
        text = "Maine kaha —\n\n> verse\n> — Shrimad Bhagavad Geeta 2.47\n\nEnd."
        result = _sanitize_response_citations(text, allowed)
        assert "Geeta" in result

    def test_devanagari_name_kept(self):
        allowed = build_allowed_citation_titles([_chunk_tb("Krishna - Gita", "gita")])
        text = "Maine kaha —\n\n> verse\n> — श्रीमद्भगवद्गीता २.४७\n\nEnd."
        result = _sanitize_response_citations(text, allowed)
        assert "श्रीमद्भगवद्गीता" in result

    def test_cross_deity_citation_still_stripped(self):
        """Krishna chat must still drop a hallucinated Shiva Purana citation."""
        allowed = build_allowed_citation_titles([_chunk_tb("Krishna - Gita", "gita")])
        text = "Maine kaha —\n\n> verse\n> — Shiva Purana 3.1\n\nEnd."
        result = _sanitize_response_citations(text, allowed)
        assert "Shiva Purana" not in result


class TestPersonaNameBridgesCorpusSpelling:
    """Regression: the same disappearing-verse bug, recurring for Shiv Puran.

    Shiva chunks carry the ingested corpus spelling (title='Shiva Purana',
    book='shivpurana'), but the persona instructs the model to cite it as
    'Shiv Puran'. Neither corpus token substring-matches 'shiv puran', so the
    metadata-only allow-set drops the deity's OWN Sanskrit verse (only the
    attribution-less translation blockquote survived — exactly the reported bug).
    Folding the persona's allowed_scripture NAMES into the allow-set (when a god
    is given) bridges the spelling gap for every deity + book automatically.
    """

    def _shiv_chunk(self) -> DocumentChunk:
        # Mirrors live Shiv Puran chunks: corpus spelling differs from persona.
        return _chunk_tb("Shiva - Shiva Purana", "shivpurana", god="shiva")

    def test_persona_name_added_when_god_given(self):
        # [R-H35] since 20 Nov his canon names the Shiva Gita, not the Shiv Puran
        allowed = build_allowed_citation_titles([self._shiv_chunk()], god="shiva")
        assert "shiva gita" in allowed  # persona's exact citation name
        assert "shiv puran" not in allowed

    def test_persona_names_not_added_without_god(self):
        """Back-compat: no god → metadata-only (unchanged old behaviour)."""
        allowed = build_allowed_citation_titles([self._shiv_chunk()])
        assert "shiva gita" not in allowed

    def test_persona_names_not_added_without_chunks(self):
        """LLM-direct mode (no retrieval) stays inert — empty allow-set."""
        allowed = build_allowed_citation_titles([], god="shiva")
        assert allowed == set()

    def test_persona_name_keeps_own_verse_across_spellings(self):
        """The bridge itself: a verse attributed with the persona's canon name survives even
        when no retrieved chunk spells it that way (here a Shiv Purana chunk)."""
        allowed = build_allowed_citation_titles([self._shiv_chunk()], god="shiva")
        text = (
            "I said in the Shiva Gita —\n\n"
            "> तेषां शान्तिः शाश्वती नेतरेषाम्\n"
            "> — Shiva Gita 6.48\n\n"
            "\"They alone attain eternal peace.\""
        )
        assert _sanitize_response_citations(text, allowed) == text

    def test_shiv_puran_from_memory_now_dropped(self):
        """[R-H35] owner, 20 Nov: the Shiv Puran left Shiva's canon, so a Shiv Puran quote
        (he no longer searches it; it can only come from memory) is dropped."""
        allowed = build_allowed_citation_titles(
            [_chunk_tb("Shiva Gita", "shiva gita", god="shiva")], god="shiva")
        text = (
            "I told the sages —\n\n"
            "> अहमेव परं ब्रह्म अहमेव परं तपः\n"
            "> — Shiv Puran, Vidyeshvara Samhita\n\n"
            "\"I alone am the supreme reality.\""
        )
        assert "Shiv Puran" not in _sanitize_response_citations(text, allowed)

    def test_shiva_still_drops_cross_deity_gita_citation(self):
        """Cross-deity protection intact: Shiva must NOT keep a Bhagavad Gita quote."""
        allowed = build_allowed_citation_titles([self._shiv_chunk()], god="shiva")
        text = "Sunो —\n\n> verse\n> — Bhagavad Gita 2.47\n\nEnd."
        result = _sanitize_response_citations(text, allowed)
        assert "Bhagavad Gita" not in result


class TestKhatuShyamSkandaPuranaSurvives:
    """Regression (recurrence of RG-H22 / RG-H32): Khatu Shyam's Skanda Purāṇa
    verse was stripped from the FINAL response while the stream showed it fine.

    His KB chunks carry title='Khatu Shyam — Knowledge Base v3' / book='wisdomkb'
    (neither names the scripture), and the model attributes the verse in three
    scripts: 'Skanda Purāṇa' (diacritics), 'Skanda Purana' (romanized), and
    'स्कन्द पुराण' (Devanagari). Exact-substring matching missed all three, so the
    sanitizer dropped his OWN verse. Fixed by folding diacritics + the core
    'Skanda Purāṇa' canon name + a Devanagari alias.
    """

    def _kb_chunk(self) -> DocumentChunk:
        return _chunk_tb("Khatu Shyam — Knowledge Base v3", "wisdomkb", god="khatushaam")

    def _allowed(self):
        return build_allowed_citation_titles([self._kb_chunk()], god="khatoo_shyam")

    def test_canon_name_and_aliases_in_allowset(self):
        allowed = self._allowed()
        assert "skanda purāṇa" in allowed          # persona canon name
        assert "skanda purana" in allowed          # romanized alias
        assert "स्कन्द पुराण" in allowed            # Devanagari alias

    def test_english_diacritic_citation_survives(self):
        text = (
            "Krishna declared over me —\n"
            "> shiras te poojayishyanti devyaah poojyo bhavishyati\n"
            "> — Skanda Purāṇa, Kaumārikā Khaṇḍa 66.67\n\n"
            "\"People will worship your head.\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    def test_romanized_hinglish_citation_survives(self):
        text = (
            "Krishna ne mere vishay mein kaha —\n"
            "> shiras te poojayishyanti devyaah poojyo bhavishyati\n"
            "> — Skanda Purana, Kaumarika Khand 66.67\n\n"
            "\"Log tumhare sheesh ki pooja karenge.\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    def test_devanagari_citation_survives(self):
        text = (
            "कृष्ण ने मेरे विषय में कहा —\n"
            "> शिरस्ते पूजयिष्यन्ति देव्याः पूज्यो भविष्यति\n"
            "> — स्कन्द पुराण, कौमारिका खण्ड 66.67\n\n"
            "\"लोग तुम्हारे शीश की पूजा करेंगे।\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    def test_khatu_shyam_still_drops_the_gita(self):
        """Guard intact: Khatu Shyam must never keep a Bhagavad Gita quote."""
        text = "Maine kaha —\n\n> verse\n> — Bhagavad Gita 2.47\n\nEnd."
        assert "Bhagavad Gita" not in _sanitize_response_citations(text, self._allowed())


class TestKhatuKathaCreditSurvives:
    """[R-H78] khatu_teachings.fix_reply credits his 7 KATHA teachings (incl. #1, "the one who
    has lost has me") as "Khatu Shyam katha" / "खाटू श्याम कथा" after checking the quote is one
    of his 40. Since R-H47 (19 Nov) his canon comes only from Firestore, which never named it,
    so the post-stream sanitizer deleted the block (B4 live check, 21 Nov: 2 of 3 verse replies).
    The app sends `khatu_shyam`; his book since B4 is `khatu teachings v2`, title "Skanda Puran".
    """

    def _allowed(self, god="khatu_shyam"):
        return build_allowed_citation_titles([_chunk_tb("Skanda Puran", "khatu teachings v2", god="khatushaam")],
                                             god=god)

    def test_katha_credit_survives_in_english(self):
        text = ("I promised this long before anyone called me a god:\n\n"
                "> The winners have crowds. The one who has lost has me.\n> — Khatu Shyam katha\n\nI am with you.")
        assert _sanitize_response_citations(text, self._allowed()) == text

    def test_katha_credit_survives_in_hindi(self):
        text = ("मैंने यह वचन तब दिया था:\n\n> जीतने वालों के पास भीड़ होती है। हारने वाले के पास मैं होता हूँ।\n"
                "> — खाटू श्याम कथा\n\nमैं तेरे साथ हूँ।")
        assert _sanitize_response_citations(text, self._allowed()) == text

    def test_another_god_still_loses_a_khatu_katha_quote(self):
        text = "Maine kaha —\n\n> The one who has lost has me.\n> — Khatu Shyam katha\n\nEnd."
        allowed = build_allowed_citation_titles([_chunk_tb("Bhagavad Gita", "gita v2")], god="krishna")
        assert "Khatu Shyam katha" not in _sanitize_response_citations(text, allowed)


class TestAmbeMaDeviGitaSurvives:
    """Regression (4th recurrence of RG-H22 / RG-H32 / RG-H52): Ambe Ma's Devi
    Gita verse was stripped whenever she cited it in Devanagari.

    Her corpus chunks carry title='Devi Gita' / book='devi gita', so the ENGLISH
    attribution matched fine. But HareHare is Hindi-first and the universal
    prompt renders the attribution in the user's CURRENT language, so she writes
    '— देवी गीता 1.56' / '— श्रीमद्देवीगीता 1.56' in Hindi chats. Devanagari is
    unreachable by diacritic folding (vowel signs are combining class 0), so the
    substring match missed every Hindi form and dropped her OWN verse — i.e. the
    bug fired on the majority of her traffic, not an edge case.

    Fixed with two Devanagari probes: unspaced 'देवीगीता' (also a substring of
    'श्रीमद्देवीगीता') and spaced 'देवी गीता' (also covers 'श्री देवी गीता').
    """

    def _chunk(self) -> DocumentChunk:
        return _chunk_tb("Devi Gita", "devi gita", god="ambe")

    def _allowed(self):
        return build_allowed_citation_titles([self._chunk()], god="ambe_maa")

    def test_canon_name_and_aliases_in_allowset(self):
        allowed = self._allowed()
        assert "devi gita" in allowed        # chunk book + persona canon name
        assert "devi geeta" in allowed       # romanized alias
        assert "देवी गीता" in allowed         # Devanagari, spaced
        assert "देवीगीता" in allowed          # Devanagari, unspaced

    def test_english_citation_survives(self):
        text = (
            "I told the gods —\n"
            "> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्\n"
            "> — Devi Gita 1.56\n\n"
            "\"I lift my devotees out of the ocean of sorrow.\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    def test_hinglish_citation_survives(self):
        text = (
            "Maine devtaon se kaha —\n"
            "> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्\n"
            "> — Devi Geeta 1.56\n\n"
            "\"Main apne bhakton ko dukh ke sansar-sagar se par le jaati hoon.\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    @pytest.mark.parametrize("attribution", [
        "— देवी गीता 1.56",
        "— देवीगीता 1.56",
        "— श्रीमद्देवीगीता 1.56",
        "— श्री देवी गीता 1.56",
    ])
    def test_devanagari_citation_survives(self, attribution):
        text = (
            "मैंने देवताओं से कहा —\n"
            "> समुद्धरामि मद्भक्तान्दुःखसंसारसागरात्\n"
            f"> {attribution}\n\n"
            "\"मैं अपने भक्तों को दुख के संसार-सागर से पार ले जाती हूँ।\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    @pytest.mark.parametrize("forbidden", [
        "— Bhagavad Gita 2.47",
        "— श्रीमद्भगवद्गीता 2.47",
        "— Shiv Puran 1.1",
        "— Ramcharitmanas 1.1",
    ])
    def test_ambe_ma_still_drops_other_deities_scripture(self, forbidden):
        """Guard intact: the Devanagari aliases must not let another deity's
        scripture through. 'श्रीमद्भगवद्गीता' contains 'गीता' but NOT 'देवीगीता'."""
        text = f"Maine kaha —\n\n> verse\n> {forbidden}\n\nEnd."
        assert ">" not in _sanitize_response_citations(text, self._allowed())


class TestShivaGitaSurvives:
    """[R-H35] Shiva's verse book becomes the Shiva Gita (chunks: title 'Shiva Gita',
    book 'shiva gita'). Same trap as Ambe Ma's Devi Gita: in Hindi and Hinglish chats
    he writes '— शिव गीता 6.48' or '— Shiv Gita 6.48', which never contain 'shiva gita',
    so without aliases the sanitizer drops his OWN verse from the saved reply."""

    def _allowed(self):
        return build_allowed_citation_titles(
            [_chunk_tb("Shiva Gita", "shiva gita", god="shiva")], god="shiva")

    @pytest.mark.parametrize("attribution", [
        "— Shiva Gita 6.48",
        "— Shiv Gita 6.48",
        "— Shiva Geeta 6.48",
        "— Shiv Geeta 6.48",
        "— शिव गीता 6.48",
        "— शिवगीता 6.48",
        "— श्री शिव गीता 6.48",
    ])
    def test_own_verse_survives(self, attribution):
        text = (
            "Maine Ram se kaha tha —\n"
            "> एवं मां ये ध्यायमाना भजन्ते तेषां शान्तिः शाश्वती नेतरेषाम्\n"
            f"> {attribution}\n\n"
            "\"Jo is tarah mera dhyan karte hain, unhe shashvat shanti milti hai.\""
        )
        assert _sanitize_response_citations(text, self._allowed()) == text

    @pytest.mark.parametrize("forbidden", [
        "— Bhagavad Gita 2.47",
        "— श्रीमद्भगवद्गीता 2.47",
        "— गीता 2.47",
        "— Devi Gita 1.56",
        "— देवी गीता 1.56",
    ])
    def test_still_drops_other_gitas(self, forbidden):
        """No bare 'gita'/'गीता' alias: a Bhagavad Gita line in Shiva's voice must go."""
        text = f"Maine kaha —\n\n> verse\n> {forbidden}\n\nEnd."
        assert ">" not in _sanitize_response_citations(text, self._allowed())


class TestKaliDeviMahatmyaSurvives:
    """[R-H51] Kali's book is the Devi Mahatmya (chunks: title 'Devi Mahatmya'; the live
    book 'devi mahatmya', the new 'devi mahatmya v2' / 'devi mahatmya hymns'). Her persona
    calls it 'Devi Mahatmya (Durga Saptashati)', so in Hindi chats she writes
    '— देवी महात्म्य 12.29' or '— दुर्गा सप्तशती 11.54', which contain neither name:
    the sanitizer dropped her own verse live (log, 21 Nov). Verse numbers are Saptashati
    numbers and can be ranges ('11.50-51', '5.14-16')."""

    _CHUNK_SETS = {
        "live": [_chunk_tb("Kaali - Devi Mahatmya", "devi mahatmya", god="kali")],
        "v2": [_chunk_tb("Devi Mahatmya", "devi mahatmya v2", god="kali"),
               _chunk_tb("Devi Mahatmya", "devi mahatmya hymns", god="kali")],
    }

    @pytest.mark.parametrize("books", ["live", "v2"])
    @pytest.mark.parametrize("attribution", [
        "— Devi Mahatmya 11.54",
        "— Devi Mahatmyam 11.50-51",
        "— Durga Saptashati 5.14-16",
        "— Durga Saptshati 11.54",
        "— देवी माहात्म्य 12.29",
        "— देवी महात्म्य 12.29",
        "— देवीमाहात्म्य 12.29",
        "— दुर्गा सप्तशती 11.54-55",
        "— श्री दुर्गासप्तशती 11.54",
    ])
    def test_own_verse_survives(self, books, attribution):
        allowed = build_allowed_citation_titles(self._CHUNK_SETS[books], god="kali")
        text = (
            "Maine devtaon se kaha tha —\n"
            "> इत्थं यदा यदा बाधा दानवोत्था भविष्यति ।\n"
            f"> {attribution}\n\n"
            "\"Jab jab baadha aayegi, main aaungi.\""
        )
        assert _sanitize_response_citations(text, allowed) == text

    @pytest.mark.parametrize("forbidden", [
        "— Bhagavad Gita 2.47",
        "— गीता 2.47",
        "— Shiv Mahatmya 1.1",
        "— शिव महात्म्य 1.1",
        "— गंगा माहात्म्य 1.1",
    ])
    def test_still_drops_other_books(self, forbidden):
        """No bare 'mahatmya'/'माहात्म्य' alias: many books are a 'Mahatmya'."""
        allowed = build_allowed_citation_titles(self._CHUNK_SETS["v2"], god="kali")
        text = f"Maine kaha —\n\n> verse\n> {forbidden}\n\nEnd."
        assert ">" not in _sanitize_response_citations(text, allowed)

    @pytest.mark.parametrize("line,expected", [
        ("> — Devi Mahatmya 11.50-51", "> — Devi Mahatmya"),
        ("> — Durga Saptashati 5.14-16", "> — Durga Saptashati"),
        ("> — दुर्गा सप्तशती ११.५०-५१", "> — दुर्गा सप्तशती"),
        ("> — Devi Mahatmya 11.54 – 55", "> — Devi Mahatmya"),
    ])
    def test_range_number_stripped_whole(self, line, expected):
        """With show_verse_numbers off, a range must go whole, not leave '11.'."""
        assert _strip_citation_verse_numbers(line) == expected


# ─────────────────────────────────────────────────────────────────────────────
# Schema: WSCorrectionMessage
# ─────────────────────────────────────────────────────────────────────────────

class TestWSCorrectionMessage:

    def test_default_type_is_correction(self):
        msg = WSCorrectionMessage(text="Corrected reply.")
        assert msg.type == "correction"
        assert msg.text == "Corrected reply."

    def test_serialises_to_json(self):
        msg = WSCorrectionMessage(text="Fixed.")
        d = json.loads(msg.model_dump_json())
        assert d == {"type": "correction", "text": "Fixed."}


# ─────────────────────────────────────────────────────────────────────────────
# Integration: WebSocket /ws/chat
# ─────────────────────────────────────────────────────────────────────────────

class _FakeChunk:
    def __init__(self, chunk_id="c1", text="Sample", language="en", metadata=None):
        self.chunk_id = chunk_id
        self.text = text
        self.language = language
        self.metadata = metadata or {"title": "Scripture"}


class _FakeHistoryService:
    def __init__(self):
        self.saved: list[dict] = []

    async def get_history(self, session_id):
        return []

    async def add_message(self, session_id, role, content, stage=None):
        self.saved.append({"role": role, "content": content, "stage": stage})


@contextmanager
def _build_ws_app(retrieval_chunks, llm_tokens, auth_valid=True):
    from app.routers.chat import router  # noqa: PLC0415

    app = FastAPI()
    app.include_router(router)

    # LLM-DIRECT MODE: retrieval is disabled; the chat path no longer calls
    # get_retrieval_service. retrieval_chunks is accepted for backward-compat
    # with callers but is ignored — chunks are always empty.
    _ = retrieval_chunks

    class _FakeLLM:
        async def generate_stream(self, *args, **kwargs):
            for t in llm_tokens:
                yield t

        async def generate_suggestions(self, *args, **kwargs):
            return []

    history = _FakeHistoryService()

    with patch("app.routers.chat.get_llm_service", return_value=_FakeLLM()), \
         patch("app.routers.chat.get_chat_history_service", return_value=history), \
         patch("app.routers.chat.validate_ws_api_key", new_callable=AsyncMock, return_value=auth_valid):
        yield app, history


class TestWSCorrectionFrame:

    def test_no_sanitization_in_llm_direct_mode(self):
        """LLM-DIRECT MODE: retrieval is disabled, so allowed_titles is always
        empty and the citation sanitizer is a no-op. Any citation the model
        produces from its own knowledge is kept verbatim — no 'correction' frame
        is sent and history stores the response unchanged.
        """
        chunks = [_FakeChunk("c1", "Barbarika's story", "en", {"title": "Skanda Purana"})]
        gita_response = [
            "Mere bhakt —\n",
            "\n",
            "> पत्रं पुष्पं फलं तोयं\n",
            "> — Bhagavad Gita 9.26\n",
            "\n",
            "Bas saccha prem chahiye.",
        ]

        with _build_ws_app(chunks, gita_response) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "puja kaise karein?",
                    "session_id": "sess-san-1",
                    "uid": "uid-1",
                    "god": "khatoo_shyam",
                }))
                # No sanitization → no correction frame → 'done' is the last frame.
                messages = _ws_collect(ws, stop_types={"done", "error"})

        types = [m["type"] for m in messages]
        assert "token" in types
        assert "sources" in types
        assert "done" in types
        assert "correction" not in types, f"Did not expect 'correction'; got: {types}"

        # History stores the model's response unchanged (citation preserved).
        assistant = next(m for m in history.saved if m["role"] == "assistant")
        assert "Bhagavad Gita" in assistant["content"]
        assert "Bas saccha prem chahiye." in assistant["content"]

    def test_no_correction_when_citation_is_allowed(self):
        """Citation from retrieved scripture → no correction frame emitted."""
        chunks = [_FakeChunk("c1", "Barbarika's story", "en", {"title": "Skanda Purana"})]
        allowed_response = [
            "Skanda Purana mein kaha —\n",
            "\n",
            "> Barbarika ne apna sheesh diya\n",
            "> — Skanda Purana 1.5\n",
            "\n",
            "Yeh sachchi baat hai.",
        ]

        with _build_ws_app(chunks, allowed_response) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "tell me about Barbarika",
                    "session_id": "sess-san-2",
                    "uid": "uid-2",
                }))
                # No correction expected → stop at 'done'
                messages = _ws_collect(ws, stop_types={"done", "error"})

        types = [m["type"] for m in messages]
        assert "correction" not in types
        assert "done" in types

        assistant = next(m for m in history.saved if m["role"] == "assistant")
        assert "Skanda Purana" in assistant["content"]

    def test_no_correction_when_no_context_retrieved(self):
        """No chunks → sanitizer disabled → no correction even if response has Gita citation."""
        chunks: list = []
        response_with_gita = [
            "Maine kaha —\n",
            "> verse\n",
            "> — Bhagavad Gita 9.26\n",
            "End.",
        ]

        with _build_ws_app(chunks, response_with_gita) as (app, history):
            client = TestClient(app)
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "key"}))
                ws.send_text(json.dumps({
                    "query": "hello",
                    "session_id": "sess-san-3",
                    "uid": "uid-3",
                }))
                messages = _ws_collect(ws, stop_types={"done", "error"})

        types = [m["type"] for m in messages]
        assert "correction" not in types
        assert "done" in types


# ─────────────────────────────────────────────────────────────────────────────
# Integration: Admin SSE /admin/api/profiles/test
# ─────────────────────────────────────────────────────────────────────────────

def _make_admin_app():
    async def _noop():
        pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415
        return app


def _mock_retrieval_svc(chunks):
    svc = MagicMock()
    svc.retrieve = AsyncMock(return_value=chunks)
    return svc


def _mock_llm_svc(tokens):
    async def _gen(*args, **kwargs):
        for t in tokens:
            yield t

    svc = MagicMock()
    svc.generate_stream = MagicMock(side_effect=_gen)
    svc.generate_suggestions = AsyncMock(return_value=[])
    svc.retrieval_skip_reason = MagicMock(return_value=None)  # RG-H159: None = search the books
    return svc


class TestSSECorrectionEvent:

    def test_correction_event_when_model_cites_scripture_not_retrieved(self):
        """RAG MODE: retrieval returns only the Skanda Purana chunk, so the allowed
        titles are {skanda purana}. When the model (as Khatu Shyam) cites the
        Bhagavad Gita — which was NOT retrieved — the sanitizer removes that
        blockquote and emits a 'correction' event carrying the cleaned text.
        (The empty-context / RAG-off no-correction path is covered separately.)"""
        app = _make_admin_app()
        chunks = [_chunk("Skanda Purana", "Barbarika's story")]
        tokens = [
            "Mere bhakt —\n\n",
            "> पत्रं पुष्पं\n",
            "> — Bhagavad Gita 9.26\n\n",
            "Bas saccha prem.",
        ]

        with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval_svc(chunks)), \
             patch("app.dependencies.get_llm_service", return_value=_mock_llm_svc(tokens)):
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/profiles/test",
                    json={
                        "query": "puja ke baare mein batao",
                        "language": "hi-en",
                        "god": "khatoo_shyam",
                        "system_prompt_override": "You are Shyam.",
                    },
                )

        assert r.status_code == 200
        events = _parse_sse(r.text)
        types = [e["type"] for e in events]

        assert "correction" in types, f"Expected a correction; got: {types}"
        assert "done" in types
        # The correction carries the cleaned text with the forbidden Gita block removed.
        correction = next(e for e in events if e["type"] == "correction")
        assert "Bhagavad Gita" not in correction["text"]

    def test_verse_numbers_kept_in_llm_direct_mode(self):
        """LLM-DIRECT MODE: with no retrieved context, the verse-number stripper
        is skipped (it only ran for corpus-cited turns). The model is trusted to
        supply correct numbers from its own knowledge, so '2.1' is preserved and
        no 'correction' event fires."""
        app = _make_admin_app()
        chunks = [_chunk("Skanda Purana", "Barbarika's story")]
        tokens = [
            "Skanda Purana mein kaha —\n\n",
            "> Barbarika ne diya apna sheesh.\n",
            "> — Skanda Purana 2.1\n\n",
            "Yeh sachchi baat hai.",
        ]

        with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval_svc(chunks)), \
             patch("app.dependencies.get_llm_service", return_value=_mock_llm_svc(tokens)):
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/profiles/test",
                    json={
                        "query": "tell me about sacrifice",
                        "language": "hi-en",
                        "god": "khatoo_shyam",
                    },
                )

        events = _parse_sse(r.text)
        types = [e["type"] for e in events]
        assert "correction" not in types
        assert "done" in types
        streamed = "".join(e["content"] for e in events if e["type"] == "token")
        assert "Skanda Purana" in streamed
        assert "2.1" in streamed   # verse number preserved (not stripped)

    def test_no_correction_event_when_no_context_retrieved(self):
        """SSE: No chunks → sanitizer disabled → no correction even with Gita citation."""
        app = _make_admin_app()
        chunks: list = []
        tokens = [
            "Maine kaha —\n",
            "> verse\n",
            "> — Bhagavad Gita 9.26\n",
            "End.",
        ]

        with patch("app.dependencies.get_retrieval_service", return_value=_mock_retrieval_svc(chunks)), \
             patch("app.dependencies.get_llm_service", return_value=_mock_llm_svc(tokens)):
            with TestClient(app) as client:
                r = client.post(
                    "/admin/api/profiles/test",
                    json={"query": "test", "language": "en"},
                )

        events = _parse_sse(r.text)
        types = [e["type"] for e in events]
        assert "correction" not in types
        assert "done" in types


# [R-H51] Kali's two books share the title "Devi Mahatmya". Her hymns book ("devi mahatmya
# hymns") holds the gods' and Brahma's hymns TO her; without a voice in the passage label the
# model can't tell them from her own words and quotes a hymn as "Maine kaha" (report F7).
def _verse(cid, chapter, verse, **meta):
    return DocumentChunk(chunk_id=cid, doc_id="d", text="श्लोक", language="mul", chunk_index=0, char_start=0,
                         char_end=1, metadata={"title": "Devi Mahatmya", "chapter": chapter, "verse": verse, **meta})


def test_context_label_shows_a_hymns_voice():
    from app.services.llm import LLMService
    ctx = LLMService._build_context(None, [
        _verse("h", "11", "24", speaker="the gods", voice="a hymn the gods sang to you, not your own words"),
        _verse("o", "11", "54-55", speaker="Devi"),
    ])
    assert "Devi Mahatmya Ch.11 v.24 (a hymn the gods sang to you, not your own words):" in ctx
    assert "Devi Mahatmya Ch.11 v.54-55:" in ctx                 # her own words: label unchanged


def test_context_label_unchanged_without_a_voice():
    # every other god's verse books carry only the god as speaker and no voice: today's label
    from app.services.llm import LLMService
    ctx = LLMService._build_context(None, [_verse("k", "2", "47", speaker="Krishna", addressed_to="Arjuna")])
    assert "Devi Mahatmya Ch.2 v.47:\n" in ctx and "Krishna" not in ctx.split(":\n")[1].split("\n")[0]
