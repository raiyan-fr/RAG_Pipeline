"""[R-M65] Khatu Shyam and Sai Baba: one passage per teaching, not one per language.

Their V3 knowledge bases hold each teaching twice: `A{n}.` in English and `B{n}.` in
Hindi (with a ROMAN line). Stored apart, search could hand the model only the Hindi
half to an English typer, and a teaching took two passage ids, so "already quoted"
could never be tracked per teaching.
"""
import pytest

from scripts.ingest_wisdom_kb import join_ab, parse_blocks

KB = """HOW TO USE
1. a numbered how-to line, not an entry
═══════
SECTION A
A1. QUOTE: The one who has lost has me.
    STORY: Barbarik gave his head.
    FOR WHEN: feeling defeated
SOURCE: KATHA
A2. QUOTE: Anger is an arrow.
    FOR WHEN: anger
SECTION B
B1. उद्धरण: हारने वाले के पास मैं होता हूँ।
    ROMAN: haarne wale ke paas main hota hoon.
    कब: हार
B2. उद्धरण: गुस्सा एक बाण है।
    ROMAN: gussa ek baan hai.
    कब: गुस्सा
"""


def test_one_passage_per_teaching_with_all_three_languages():
    joined = join_ab(parse_blocks(KB))
    assert [b.block_id for b in joined] == ["1", "2"]
    t1 = joined[0].text
    assert "The one who has lost has me." in t1
    assert "हारने वाले के पास मैं होता हूँ।" in t1
    assert "haarne wale ke paas main hota hoon." in t1
    assert t1.index("A1.") < t1.index("B1.")          # English first, then Hindi + Roman


def test_embedding_input_covers_both_languages():
    e = join_ab(parse_blocks(KB))[0].embed_input()
    assert "feeling defeated" in e and "हार" in e
    assert "The one who has lost has me." in e and "हारने वाले" in e


def test_a_teaching_missing_its_other_half_stops_the_run():
    with pytest.raises(ValueError, match="b2"):
        join_ab(parse_blocks(KB.split("B2.")[0]))
