"""[R-M12] Real-user repeat report: how often each god repeats verses, practices and lines.

Why: the CEO report's numbers (Krishna's top 5 verses = 44% of his verse replies, Shiva's
Pradosh Vrat = 50% of his practices, ~13% of Krishna chats repeat a sentence) were
counted by hand. Phase 17 targets are read against them, so the same count must be
repeatable, free, and read god replies only.

Contract these tests fix, for scripts/repeat_report.py:
- verse_key(reply): the verse a verse reply quotes = the first two normalised words of
  its first blockquote line. The attribution line ("> — Bhagavad Gita 2.47") is not the
  verse. No quote → None. The model drifts later in a line it quotes from memory, so
  two words, not the whole line.
- practice_key(god, reply): which practice of that god's map a practice reply gives,
  matched in Latin or Devanagari; the first match in the table wins, so "Radhe Krishna"
  (a chant) is not the Radha-Krishna Puja. Unknown god or no match → None.
- top_share(keys, n): share of the known keys (None skipped) taken by the n most common.
- god_report(chats): per god — verse replies (stage c_verse) and their top-5 share,
  practice replies (stage practice) and the most-given practice's share, chats and the
  share that repeat a sentence (the R-H33 runner's repeat_rate, 4+ words). A chat with
  no god is a panel preview or QA test and is left out.
"""
from __future__ import annotations

import pytest


@pytest.fixture
def rr():
    # Imported per test, so a missing module fails these tests one by one
    # instead of stopping the whole suite at collection.
    from scripts import repeat_report
    return repeat_report


GITA_2_47 = "> कर्मण्येवाधिकारस्ते मा फलेषु कदाचन।\n> मा कर्मफलहेतुर्भूर्मा ते सङ्गोऽस्त्वकर्मणि॥\n> — Bhagavad Gita 2.47"
GITA_6_26 = "> यतो यतो निश्चरति मनश्चञ्चलमस्थिरम्।\n> — Bhagavad Gita"


def _verse(quote: str) -> dict:
    return {"stage": "c_verse", "content": f"Suno.\n\n{quote}\n\nIska arth hai…"}


def _practice(text: str) -> dict:
    return {"stage": "practice", "content": text}


# ── verse_key ─────────────────────────────────────────────────────────────────

def test_verse_key_is_the_first_two_words_of_the_quote(rr):
    assert rr.verse_key(_verse(GITA_2_47)["content"]) == "कर्मण्येवाधिकारस्ते मा"


def test_verse_key_survives_drift_later_in_the_line(rr):
    drifted = "> यतो यतो निश्चरति मनः चञ्चलम् अस्थिरम्\n> — Bhagavad Gita 6.26"
    assert rr.verse_key(drifted) == rr.verse_key(GITA_6_26)


def test_verse_key_ignores_punctuation_and_case(rr):
    assert rr.verse_key("> Karmanye Vadhikaraste, Ma Phaleshu") == "karmanye vadhikaraste"


def test_attribution_line_is_not_the_verse(rr):
    assert rr.verse_key("Main tumhare saath hoon.\n> — Bhagavad Gita 2.47") is None


def test_no_quote_no_verse_key(rr):
    assert rr.verse_key("Main tumhare saath hoon. Ek kaam karo.") is None
    assert rr.verse_key("") is None


# ── practice_key ──────────────────────────────────────────────────────────────

@pytest.mark.parametrize("text", [
    "Keep the Pradosh Vrat — worship me at twilight on the Trayodashi.",
    "Trayodashi ko sandhya samay Pradosh vrat rakho.",
    "त्रयोदशी को प्रदोष व्रत रखो, मैं तुम्हारे साथ हूँ।",
])
def test_shiva_pradosh_in_any_script(rr, text):
    assert rr.practice_key("shiva", text) == "pradosh_vrat"


@pytest.mark.parametrize("text", [
    "Offer flowers and a diya before an image of Radha and me — a Radha-Krishna Puja — each evening.",
    "Set your heart at ease. Offer flowers and a diya to Radha and me each evening.",
    "हर शाम मुझे और राधा को फूल और दीपक अर्पित करो।",
])
def test_krishna_radha_puja_in_any_wording(rr, text):
    assert rr.practice_key("krishna", text) == "radha_krishna_puja"


def test_radhe_krishna_chant_is_not_the_radha_puja(rr):
    chant = "Chant Radhe Krishna — राधे कृष्ण — as many as feels natural. It carries the love of Radha and me."
    assert rr.practice_key("krishna", chant) == "radhe_krishna"


def test_krishna_tulsi_and_gayatri(rr):
    assert rr.practice_key("krishna", "Each day, offer water at the Tulsi plant — a Tulsi Puja.") == "tulsi_puja"
    assert rr.practice_key("krishna", "Chant Om Damodaraya Vidmahe — 108 times each morning.") == "krishna_gayatri"


def test_no_match_or_unknown_god_is_none(rr):
    assert rr.practice_key("krishna", "Main tumhare saath hoon. Kisi apne se baat karo.") is None
    assert rr.practice_key("no_such_god", "Keep the Pradosh Vrat.") is None


# ── top_share ─────────────────────────────────────────────────────────────────

def test_top_share_counts_known_keys_only(rr):
    keys = ["a"] * 4 + ["b"] * 2 + ["c", "d", "e", "f"] + [None, None]
    assert rr.top_share(keys, 1) == pytest.approx(0.4)
    assert rr.top_share(keys, 2) == pytest.approx(0.6)


def test_top_share_of_nothing_is_zero(rr):
    assert rr.top_share([], 5) == 0.0
    assert rr.top_share([None], 5) == 0.0


# ── god_report ────────────────────────────────────────────────────────────────

def test_god_report_per_god(rr):
    chats = [
        {"god": "krishna", "replies": [_verse(GITA_2_47), _practice("Offer a diya to Radha and me.")]},
        {"god": "krishna", "replies": [_verse(GITA_2_47), _practice("Water the Tulsi plant — a Tulsi Puja.")]},
        {"god": "krishna", "replies": [_verse(GITA_6_26), _practice("Offer flowers to Radha and me.")]},
        {"god": "shiva", "replies": [_practice("Keep the Pradosh Vrat.")]},
    ]
    rep = rr.god_report(chats)
    k = rep["krishna"]
    assert k["chats"] == 3
    assert k["verse_replies"] == 3
    assert k["top5_verse_share"] == pytest.approx(1.0)
    assert k["practice_replies"] == 3
    assert k["top_practice"] == "radha_krishna_puja"
    assert k["top_practice_share"] == pytest.approx(2 / 3)
    assert rep["shiva"]["top_practice"] == "pradosh_vrat"
    assert rep["shiva"]["verse_replies"] == 0


def test_god_report_repeat_rate_uses_the_runner_rule(rr):
    line = "Main hamesha tumhare saath hoon, yeh yaad rakhna."
    chats = [
        {"god": "krishna", "replies": [{"stage": "a", "content": line}, {"stage": "b", "content": line}]},
        {"god": "krishna", "replies": [{"stage": "a", "content": line}, {"stage": "b", "content": "Aur batao."}]},
    ]
    assert rr.god_report(chats)["krishna"]["repeat_rate"] == pytest.approx(0.5)


def test_chats_without_a_god_are_left_out(rr):
    chats = [{"god": None, "replies": [_verse(GITA_2_47)]}, {"god": "", "replies": [_verse(GITA_2_47)]}]
    assert rr.god_report(chats) == {}


def test_test_accounts_and_chats_without_a_god_are_not_real(rr):
    # R-H72: the owner's test phone and listed prefixes count nowhere; no god = panel/QA test.
    acc = ({"f2lUffG8-owner-test-phone"}, ("qa-", "eval17-", "panel-preview-"))
    chats = [{"uid": "realperson1", "god": "krishna", "replies": []},
             {"uid": "f2lUffG8-owner-test-phone", "god": "krishna", "replies": []},
             {"uid": "eval17-c-krishna-p1", "god": "krishna", "replies": []},
             {"uid": None, "god": None, "replies": []}]
    assert [c["uid"] for c in rr.real_chats(chats, acc)] == ["realperson1"]
