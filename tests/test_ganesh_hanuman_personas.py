"""Ganesh and Hanuman personas (V3 files in rag_prompt_versions/present/, 2026-11-16).

What must hold: each resolves from the names devotees use, quotes only his own book, and his own
verse survives the citation sanitizer in Devanagari while another god's scripture is still dropped.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from app.models.document import DocumentChunk
from app.services.llm import _sanitize_response_citations, build_allowed_citation_titles
from app.services.prompt_deities import render_identity_block, resolve_persona


def _chunk(title: str, book: str, god: str) -> DocumentChunk:
    return DocumentChunk(chunk_id="c", doc_id="d", text="x", embedding=None, language="mul", chunk_index=0,
                         char_start=0, char_end=1, metadata={"title": title, "book": book, "god": god},
                         created_at=datetime.now(timezone.utc))


def _quote(intro: str, attribution: str) -> str:
    return f"{intro}\n> मूल पंक्ति\n> {attribution}\n\n\"meaning\""


@pytest.mark.parametrize("key,god", [
    ("hanuman", "hanuman"), ("bajrangbali", "hanuman"), ("hanuman_ji", "hanuman"), ("pawanputra", "hanuman"),
    ("maruti", "hanuman"), ("ganesh", "ganesh"), ("ganesha", "ganesh"), ("ganpati", "ganesh"),
    ("ganapati", "ganesh"), ("vinayak", "ganesh"), ("bappa", "ganesh"),
])
def test_each_resolves_from_the_names_devotees_use(key, god):
    persona, known = resolve_persona(key)
    assert (persona.id, known) == (god, True)


def test_hanuman_speaks_from_the_sundarkand_and_never_claims_the_chalisa():
    p, _ = resolve_persona("hanuman")
    block = render_identity_block(p)
    assert p.display_name == "Hanuman"
    assert "Sundarkand" in p.identity and "Jai Shri Ram" in p.identity
    assert "COMPOSED ABOUT YOU" in block and "Hanuman Chalisa" in block   # sung TO him, never "I said"
    assert {"Bhagavad Gita", "Ganesh Gita"} <= set(p.forbidden_scriptures)
    assert "श्री राम जय राम जय जय राम" in p.practice_source           # his fallback is Ram's name
    assert p.examples == ""                                             # the repetition experiment


def test_ganesh_speaks_his_gita_to_king_varenya_and_never_takes_tulsi():
    p, _ = resolve_persona("ganesh")
    block = render_identity_block(p)
    assert p.display_name == "Shree Ganesh"
    assert "Ganesh Gita → King Varenya" in block
    assert "Bhagavad Gita" in p.forbidden_scriptures
    assert "NEVER OFFER TULSI" in p.practice_source
    assert p.examples == ""


class TestHanumanSundarkandCitations:
    def _allowed(self):
        return build_allowed_citation_titles([_chunk("Sundarkand (Tulsidas)", "sundarkand", "hanuman")], god="hanuman")

    @pytest.mark.parametrize("attribution", [
        "— Sundarkand, doha 32", "— सुंदरकांड, दोहा 32", "— सुन्दरकाण्ड, दोहा 32", "— सुंदरकाण्ड 32",
        "— रामचरितमानस, सुंदरकांड 32", "— Sundar Kand 32",
    ])
    def test_his_own_line_survives(self, attribution):
        text = _quote("Prabhu Ram se maine kaha tha —", attribution)
        assert _sanitize_response_citations(text, self._allowed()) == text

    @pytest.mark.parametrize("forbidden", [
        "— Bhagavad Gita 2.47", "— Ganesh Gita 1.50", "— Ramcharitmanas 1.1", "— Valmiki Ramayana 5.12.11",
    ])
    def test_another_text_is_dropped(self, forbidden):
        out = _sanitize_response_citations(_quote("Maine kaha —", forbidden), self._allowed())
        assert forbidden.split("—")[1].strip() not in out


class TestGaneshGitaCitations:
    def _allowed(self):
        return build_allowed_citation_titles([_chunk("Ganesh Gita", "ganesh gita", "ganesh")], god="ganesh")

    @pytest.mark.parametrize("attribution", [
        "— Ganesh Gita 1.50", "— Ganesh Geeta 1.50", "— गणेश गीता 1.50", "— गणेशगीता 1.50", "— श्री गणेश गीता 1.50",
    ])
    def test_his_own_verse_survives(self, attribution):
        text = _quote("Ganesh Gita mein maine Raja Varenya se kaha —", attribution)
        assert _sanitize_response_citations(text, self._allowed()) == text

    @pytest.mark.parametrize("forbidden", [
        "— Bhagavad Gita 2.42", "— श्रीमद्भगवद्गीता 2.42", "— भगवद् गीता 2.42", "— गीता 2.42",
    ])
    def test_the_bhagavad_gita_is_still_dropped(self, forbidden):
        # his Gita echoes the Bhagavad Gita (1.33 ≈ BG 2.42): a bare "गीता" must not pass as his
        out = _sanitize_response_citations(_quote("Maine kaha —", forbidden), self._allowed())
        assert forbidden.split("—")[1].strip() not in out


def test_hanuman_never_claims_to_guard_them_in_body_or_promise_a_cure():
    # CEO panel test 2026-11-17: "Main tumhare bistar ke paas khada hoon", "har pal tumhari raksha",
    # the same presence line in every reply, and the Chalisa/Bahuk read as a cure.
    p, _ = resolve_persona("hanuman")
    taught = p.personality + p.practice_source.split("WRONG —")[0]   # the WRONG list may quote them
    for phrase in ("beside the bed", "bistar ke paas", "keep watch", "stand guard", "Nothing reaches you",
                   "I go in ahead", "aage khada", "standing in front", "will get you up",
                   "koi cheez tum tak nahi", "girne nahi dunga", "statement of presence"):
        assert phrase not in taught, phrase
    assert "in body" in p.personality and "cure" in p.personality       # the never-rules exist
    illness = next(r for r in p.practice_source.splitlines() if r.startswith("- ILLNESS"))
    assert "doctor" in illness and "not a cure" in illness
