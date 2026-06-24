"""Tests for secondary puja-guide retrieval and citation sanitization.

Covers:
  - _sanitize_response_citations: removes hallucinated citation blockquotes
  - Puja retrieval intent detection patterns (inline re.search in routers)
  - Fallback prompt structural invariants

These are the integration-level invariants that hold after the v2 prompt
refactor (backend behavioral railings removed; prompts drive conversation).
"""
from __future__ import annotations

import re

from app.services.llm import _sanitize_response_citations


class TestCitationSanitizer:
    """Tests for _sanitize_response_citations helper."""

    def test_passes_allowed_blockquote_unchanged(self):
        text = (
            "Geeta mein maine kaha —\n"
            "> कर्मण्येवाधिकारस्ते\n"
            "> — Bhagavad Gita 2.47\n\n"
            "Do your duty."
        )
        allowed = {"bhagavad gita"}
        out = _sanitize_response_citations(text, allowed)
        assert "> कर्मण्येवाधिकारस्ते" in out

    def test_removes_hallucinated_blockquote(self):
        text = (
            "Gita mein kaha —\n"
            "> Some invented verse here\n"
            "> — Fake Scripture 1.1\n\n"
            "Do your duty."
        )
        allowed = {"bhagavad gita"}  # "Fake Scripture" not in allowed
        out = _sanitize_response_citations(text, allowed)
        assert "> Some invented verse" not in out
        assert "> — Fake Scripture" not in out
        assert "Do your duty." in out

    def test_no_allowed_titles_returns_unchanged(self):
        """Empty allowed_titles → no validation → return unchanged."""
        text = "> Some verse\n> — Random Source\n\nSome text."
        out = _sanitize_response_citations(text, set())
        assert out == text

    def test_removes_intro_line_with_hallucinated_block(self):
        """The 'Geeta mein...' intro line is removed with its block."""
        text = (
            "Geeta mein maine kaha —\n"
            "> Invented verse\n"
            "> — Wrong Scripture 5.10\n\n"
            "Closing thought."
        )
        out = _sanitize_response_citations(text, {"bhagavad gita"})
        assert "Wrong Scripture" not in out
        assert "Geeta mein maine kaha" not in out
        assert "Closing thought." in out

    def test_multiple_blocks_partial_removal(self):
        """Only the hallucinated block is removed; the valid one stays."""
        text = (
            "Shiva Purana mein —\n"
            "> Valid shiva verse\n"
            "> — Shiva Purana 3.4\n\n"
            "And also —\n"
            "> Fake verse from wrong deity\n"
            "> — Ramayana 1.1\n\n"
            "Final note."
        )
        out = _sanitize_response_citations(text, {"shiva purana"})
        assert "> Valid shiva verse" in out
        assert "> Fake verse from wrong deity" not in out
        assert "Final note." in out


class TestPujaRetrievalPatterns:
    """Verify the inline regex patterns used in routers for puja retrieval."""

    # Mirror of the pattern used in chat.py and admin_api_v2.py
    _PUJA_DIRECT = re.compile(
        r"pooja|puja|vidhi|vrat|upay|anushthan|mantra|jaap",
        re.IGNORECASE,
    )
    _PUJA_CONTEXT = re.compile(
        r"naukri|job|vyapar|business|shaadi|vivah|marriage|bimari|illness"
        r"|health|pregnant|bachcha|child|pariksha|exam|kya\s+kar[au]n?",
        re.IGNORECASE,
    )

    def test_explicit_puja_queries_match_direct(self):
        queries = [
            "kaunsi pooja karun?",
            "what puja should i do?",
            "give me a mantra for peace",
            "pooja vidhi batao",
            "kya upay hai?",
        ]
        for q in queries:
            assert self._PUJA_DIRECT.search(q), f"Direct pattern missed: {q}"

    def test_life_problem_queries_match_context(self):
        queries = [
            "meri naukri nahi lag rahi",
            "job issues hain",
            "health problem chal raha hai",
            "shaadi ke liye problem",
            "exam pass nahi ho raha",
        ]
        for q in queries:
            assert self._PUJA_CONTEXT.search(q), f"Context pattern missed: {q}"

    def test_intellectual_queries_match_neither(self):
        """Pure philosophical questions should not trigger puja retrieval."""
        queries = [
            "what is bhakti?",
            "explain karma in detail",
            "what is dharma?",
        ]
        for q in queries:
            direct = bool(self._PUJA_DIRECT.search(q))
            ctx = bool(self._PUJA_CONTEXT.search(q))
            assert not (direct or ctx), f"Unexpected match on: {q}"
