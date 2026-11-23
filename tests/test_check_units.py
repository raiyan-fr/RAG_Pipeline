"""[R-H67] A free translation check for every verse book, run before it is ingested.

Why: the 19 Nov audit (F15) read 84 verses and found the translations faithful, but with
slips a rule can catch: Latin "Brahman"/"Yoga" inside 11 Gita Hindi lines, the French
"vieillesse" in Devi Gita 5.53's Hindi, a Prabhupada phrase in Gita 13.28 ("degrade
himself"), and many half-sentence units. Nobody can hand-read 1,500 verses per round.

Contract these tests fix (scripts/check_units.py):
- check_unit(u) -> list of flags (empty = clean). Flags, each a short string starting with:
  "missing" (a required field is empty), "latin in hi" (names the words), "devanagari in en",
  "other script", "french in en", "published phrase" (names it), "verse marker in en",
  "fragment en" / "fragment hi" (no sentence end, or en starts lower-case).
- check_book(units) -> {"chapter.verse": flags} for flagged units only; adds "length"
  flags for meanings far longer or shorter than the book's usual (en/hi and en/Sanskrit);
  never_quote units are skipped (ingest never stores them).
- main([paths...]) prints every flag per book and returns 1 if any unit is flagged, else 0,
  so it can gate an ingest. No network.
"""
from __future__ import annotations

import json
import socket

import pytest


@pytest.fixture
def cu():
    from scripts import check_units  # per test, so a missing module fails each test
    return check_units


def unit(**kw):
    base = {"book": "gita v2", "title": "Bhagavad Gita", "god": "krishna", "chapter": "2", "verse": "47",
            "original": "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन ।\nमा कर्मफलहेतुर्भूर्मा ते सङ्गोऽस्त्वकर्मणि ॥ २-४७॥",
            "hi": "तुम्हारा अधिकार केवल कर्म करने में है, उसके फलों में कभी नहीं।",
            "en": "Your right is to the work alone, never to its fruits.",
            "source_edition": "x", "translation_method": "AI", "review_status": "UNREVIEWED"}
    return {**base, **kw}


def has(flags, prefix):
    return any(f.startswith(prefix) for f in flags)


def test_clean_unit_has_no_flags(cu):
    assert cu.check_unit(unit()) == []


def test_missing_required_field(cu):
    flags = cu.check_unit(unit(original=""))
    assert has(flags, "missing") and "original" in " ".join(flags)


def test_latin_words_in_hindi_are_named(cu):
    # Gita 5.21 as stored on 19 Nov
    flags = cu.check_unit(unit(hi="जिसका मन बाहरी विषयों में आसक्त नहीं है, वह Brahman के साथ Yoga में युक्त होकर अक्षय सुख पाता है।"))
    f = next(f for f in flags if f.startswith("latin in hi"))
    assert "Brahman" in f and "Yoga" in f


def test_french_word_inside_hindi(cu):
    # Devi Gita 5.53 as stored on 19 Nov
    flags = cu.check_unit(unit(hi="वह vieillesse, मृत्यु और दुःख आदि से तथा संसार के बंधन से मुक्त हो जाता है।"))
    assert any("vieillesse" in f for f in flags)


def test_french_word_in_english(cu):
    assert has(cu.check_unit(unit(en="He is free from old age et death.")), "french in en")


def test_devanagari_in_english(cu):
    assert has(cu.check_unit(unit(en="He who sees Me (मम) everywhere is never lost.")), "devanagari in en")


def test_other_script(cu):
    assert has(cu.check_unit(unit(hi="तुम्हारा अधिकार केवल कर्म में है 你好।")), "other script")


def test_prabhupada_phrase(cu):
    en = ("Because he who sees the Lord situated equally everywhere does not degrade himself by himself, "
          "and thus he attains the supreme destination.")
    f = next(f for f in cu.check_unit(unit(en=en)) if f.startswith("published phrase"))
    assert "degrade himself" in f


def test_verse_marker_in_english(cu):
    assert has(cu.check_unit(unit(en="They have no purpose to fulfill. ||18||")), "verse marker in en")


def test_half_sentence_units(cu):
    flags = cu.check_unit(unit(en="the one with the subtle body is Taijasa,", hi="सूक्ष्म शरीर वाला तैजस,"))
    assert has(flags, "fragment en") and has(flags, "fragment hi")


def test_sentence_end_inside_quotes_is_not_a_fragment(cu):
    assert cu.check_unit(unit(en='Krishna said, "Arise, O Arjuna!"', hi="कृष्ण ने कहा, 'उठो, हे अर्जुन!'")) == []


def test_check_book_adds_length_outliers_and_skips_never_quote(cu):
    units = [unit(verse=str(i)) for i in range(1, 21)]
    units.append(unit(verse="21", en="Your right is to the work alone, never to its fruits. " * 6))
    units.append(unit(verse="22", hi="", never_quote=True))
    out = cu.check_book(units)
    assert list(out) == ["2.21"]
    assert has(out["2.21"], "length")


def test_main_prints_flags_and_exits_1(cu, tmp_path, capsys, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("network used"))
    f = tmp_path / "u.jsonl"
    f.write_text("\n".join(json.dumps(u, ensure_ascii=False) for u in
                           [unit(), unit(verse="48", hi="वह Brahman को पाता है।")]), encoding="utf-8")
    assert cu.main([str(f)]) == 1
    out = capsys.readouterr().out
    assert "2.48" in out and "Brahman" in out and "2.47" not in out


def test_main_exits_0_when_clean(cu, tmp_path):
    f = tmp_path / "u.jsonl"
    f.write_text(json.dumps(unit(), ensure_ascii=False) + "\n", encoding="utf-8")
    assert cu.main([str(f)]) == 0


def test_ellipsis_at_either_end_is_a_fragment(cu):
    assert has(cu.check_unit(unit(en="One who worships the Goddess...", hi="जो देवी की पूजा करता है…")), "fragment en")
    assert has(cu.check_unit(unit(en="One who worships the Goddess...", hi="जो देवी की पूजा करता है…")), "fragment hi")
    assert has(cu.check_unit(unit(en="...for him nothing is hard.")), "fragment en")
    assert has(cu.check_unit(unit(hi="...उसके लिए कुछ भी दुर्लभ नहीं।")), "fragment hi")
