"""[R-H22] Our own Hindi + English for each verse Krishna speaks in the Bhagavad Gita.

Why: Krishna's Gita is stored as 512-token blocks, mostly without each verse's Sanskrit, so
when he quotes there is nothing to copy and the model uses its favourites from memory: 1 of
141 Krishna quotes was found in our books (11-17 Nov logs). The R-H48 route fixed this for
Ambe Maa: one verse per passage, the Sanskrit copied, our own meaning written from it, under
a NEW book key beside the old one, so the live chat is unchanged until a switch points at it.

Source: the verse-indexed Sanskrit spine (700 verses + Arjuna's chapter-13 opener) built on
data/translation-corpus (a5aca99), copied to data/translated_corpus/krishna/gita/. Its speaker
lines ("श्रीभगवानुवाच", "अर्जुन उवाच", ...) say who speaks each verse until the next one.

Contract these tests fix (scripts/translate_verses.py, --book "gita v2"):
- gita_units(spine): one unit per verse Krishna speaks (574), in book order: book "gita v2",
  title "Bhagavad Gita", god "krishna" (deity_mappings/krishna.corpus_god), speaker "Krishna",
  the Sanskrit as "original" without the speaker line. Arjuna, Sanjaya and Dhritarashtra are
  left out. Chapter 13 is numbered as the 700-verse Gita (Gita Press): the spine's extra
  opener is Arjuna's, so Krishna's "इदं शरीरं" is 13.1.
- translate_prompt / apply work per book: the Gita prompt names the Gita and Krishna, never
  the Devi; a verse the model says Krishna does not speak is held back (never_quote).
- main(["--book", "gita v2", "--dry-run"]): no network; 574 verses; planned ₹ within the ₹210
  the owner approved (19 Nov; plan ₹207, Ambe's run cost 64% of its plan).
- The Devi Gita run (no --book) is unchanged: tests/test_translate_verses.py.
"""
from __future__ import annotations

import json
import socket
from pathlib import Path

import pytest

SPINE = Path(__file__).resolve().parents[1] / "data" / "translated_corpus" / "krishna" / "gita" / "sanskrit_verses.json"


@pytest.fixture
def tv():
    from scripts import translate_verses
    return translate_verses


@pytest.fixture
def units(tv):
    return tv.gita_units(json.loads(SPINE.read_text(encoding="utf-8")))


def _ref(u):
    return f"{u['chapter']}.{u['verse']}"


# ── units ─────────────────────────────────────────────────────────────────────

def test_one_unit_per_verse_krishna_speaks(units):
    assert len(units) == 574
    assert len({_ref(u) for u in units}) == 574
    assert all(u["book"] == "gita v2" and u["title"] == "Bhagavad Gita" and u["god"] == "krishna"
               and u["speaker"] == "Krishna" for u in units)


def test_other_speakers_are_left_out(units):
    refs = {_ref(u) for u in units}
    assert not refs & {"1.1", "1.2", "1.21", "2.4", "2.9", "2.10", "11.9", "11.15", "18.73", "18.74", "18.78"}
    assert {"2.11", "2.47", "4.7", "6.5", "11.32", "11.55", "18.66", "18.72"} <= refs


def test_units_carry_the_sanskrit_without_the_speaker_line(units):
    by = {_ref(u): u for u in units}
    assert by["2.47"]["original"].startswith("कर्मण्येवाधिकारस्ते")
    assert by["2.11"]["original"].startswith("अशोच्यानन्वशोचस्त्वं")
    assert not any(line.strip().rstrip("। ").endswith("वाच") for u in units for line in u["original"].splitlines())
    assert "hi" not in by["2.47"] and "en" not in by["2.47"]          # not translated yet


def test_chapter_13_is_numbered_as_the_700_verse_gita(units):
    ch13 = [u for u in units if u["chapter"] == "13"]
    assert len(ch13) == 34
    by = {_ref(u): u for u in ch13}
    assert by["13.1"]["original"].startswith("इदं शरीरं कौन्तेय")
    assert by["13.34"]["original"].startswith("क्षेत्रक्षेत्रज्ञयोरेवमन्तरं")


def test_units_run_in_book_order(units):
    keys = [(int(u["chapter"]), int(u["verse"])) for u in units]
    assert keys == sorted(keys)


# ── prompt and holding back ───────────────────────────────────────────────────

def test_prompt_names_the_gita_not_the_devi(tv, units):
    p = tv.translate_prompt(units[10:14], units[8:10])
    assert "Bhagavad Gita" in p and "Krishna" in p
    assert "Devi" not in p and "Goddess" not in p
    for u in units[10:14]:
        assert _ref(u) in p and u["original"].splitlines()[0] in p
    assert "()" not in p                                              # no empty transliteration


def test_apply_keeps_a_verse_krishna_speaks(tv, units):
    u = tv.apply(units[0], {"hi": "शोक मत करो।", "en": "Do not grieve.", "speaker": "krishna"}, "AI")
    assert not u["never_quote"] and u["review_status"] == "UNREVIEWED"


def test_apply_holds_back_a_verse_the_model_gives_to_someone_else(tv, units):
    u = tv.apply(units[0], {"hi": "मैं युद्ध नहीं करूँगा।", "en": "I will not fight.", "speaker": "arjuna"}, "AI")
    assert u["never_quote"] and "speaker" in u["review_status"].lower()


def test_apply_still_holds_back_devi_gita_by_its_own_speaker(tv):
    devi = {"book": "devi gita v2", "chapter": "1", "verse": "1"}
    assert not tv.apply(devi, {"hi": "मैं हूँ।", "en": "I am.", "speaker": "devi"}, "AI")["never_quote"]
    assert tv.apply(devi, {"hi": "मैं हूँ।", "en": "I am.", "speaker": "krishna"}, "AI")["never_quote"]


# ── dry run ───────────────────────────────────────────────────────────────────

def test_gita_dry_run_makes_no_network_call_and_stays_in_budget(tv, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert tv.main(["--book", "gita v2", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "574 verses" in out and "₹" in out
    cost = float(out.split("₹")[1].split()[0])
    assert 0 < cost <= 210


# ── our own words (found in the 19 Nov run) ───────────────────────────────────
# 2.47's English came back almost word for word as a published (copyrighted) translation.
# The prompt must say: our own words, never a published translation. Both books.

def test_prompt_asks_for_own_words_not_a_published_translation(tv, units):
    for batch in (units[:2], [{"book": "devi gita v2", "chapter": "1", "verse": "1", "original": "अहम्"}]):
        p = tv.translate_prompt(batch, []).lower()
        assert "own words" in p and "published translation" in p


# ── found by the R-H67 check (20 Nov) ─────────────────────────────────────────
# 11 Gita Hindi lines kept "Brahman" / "Yoga" in Latin letters (the prompt said "keep names
# (Arjuna, Brahman, Yoga) as they are"), and 3 English lines used Prabhupada's words
# (2.45 "modes of material nature", 6.46 "fruitive", 13.28 "degrade himself").
# Every book's prompt must ask for Devanagari only in the Hindi, and name the phrases the
# check flags (scripts/check_units.PUBLISHED) as ones never to use.

def test_prompt_asks_for_no_latin_letters_in_the_hindi(tv, units):
    others = [{"book": b, "chapter": "1", "verse": "1", "original": "अहम्"} for b in ("devi gita v2", "shiva gita")]
    for u in [units[0], *others]:
        p = tv.translate_prompt([u], []).lower()
        assert "no latin letters" in p and "devanagari" in p


def test_prompt_names_every_published_phrase_the_check_flags(tv, units):
    from scripts.check_units import PUBLISHED
    p = tv.translate_prompt(units[:2], []).lower()
    assert all(phrase in p for phrase in PUBLISHED)
