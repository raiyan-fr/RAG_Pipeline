"""[R-H48] Our own Hindi + English for each of Ambe Maa's Devi Gita verses.

Why: 298 of her 397 verses carry only the Sanskrit, and the 99 with a meaning often carry
a whole paragraph of the 1921 English for a range of verses. Long English paragraphs
then win her search for unrelated problems (R-M38). Each verse gets its own meaning,
translated from the Sanskrit (public domain), and is stored under a NEW book key beside
the old one, so the live chat is unchanged until a switch says otherwise.

Contract these tests fix (scripts/translate_verses.py):
- devi_gita_units(kb_text): one unit per verse Ambe Maa speaks (QUOTABLE-AS-MINE), in
  book order, ready for ingest_units: book "devi gita v2", title "Devi Gita", god "ambe",
  chapter/verse, speaker, the Devanagari as "original"; narration is left out.
- batches(units, size): consecutive verses of one chapter, at most `size`, every unit once.
- translate_prompt(batch, context): every verse's reference and Sanskrit; the context
  verses are marked as context only; asks for JSON with hi, en and speaker per verse.
- parse_translation(text, refs): {ref: {hi, en, speaker}} only when every ref comes back
  exactly once, hi is in Hindi script and en in Latin letters; anything else -> None.
- apply(unit, t, method): adds hi/en and the method, marks it UNREVIEWED; a verse the model
  says someone other than the Devi speaks, or that reads as self-harm, gets never_quote
  (ingest_units never stores those) and a review note.
- main(["--dry-run"]): no network; prints the verse count and a planned ₹ cost within the
  ₹200 the owner approved (Gemini 2.5 Pro).
"""
from __future__ import annotations

import socket
from pathlib import Path

import pytest

KB = Path(__file__).resolve().parents[1] / "data" / "ambe_devi_gita" / "ambe_devi_gita_kb.txt"


@pytest.fixture
def tv():
    # Imported per test, so a missing module fails these tests one by one.
    from scripts import translate_verses
    return translate_verses


@pytest.fixture
def units(tv):
    return tv.devi_gita_units(KB.read_text(encoding="utf-8"))


def _ref(u):
    return f"{u['chapter']}.{u['verse']}"


# ── units ─────────────────────────────────────────────────────────────────────

def test_one_unit_per_verse_ambe_speaks(units):
    assert len(units) == 397
    assert len({_ref(u) for u in units}) == 397
    assert all(u["book"] == "devi gita v2" and u["title"] == "Devi Gita" and u["god"] == "ambe" for u in units)


def test_units_carry_the_sanskrit_and_the_speaker(units):
    u = next(u for u in units if _ref(u) == "6.17")
    assert "अहम् एव स सो ऽहं वै" in u["original"]
    assert u["speaker"].startswith("Ambe Ma")
    assert "hi" not in u and "en" not in u          # not translated yet


def test_units_run_in_book_order(units):
    keys = [(int(u["chapter"]), int(u["verse"])) for u in units]
    assert keys == sorted(keys)


# ── batches and prompt ────────────────────────────────────────────────────────

def test_batches_stay_in_one_chapter_and_cover_every_verse(tv, units):
    bs = tv.batches(units, 8)
    assert all(1 <= len(b) <= 8 for b in bs)
    assert all(len({u["chapter"] for u in b}) == 1 for b in bs)
    assert [_ref(u) for b in bs for u in b] == [_ref(u) for u in units]


def test_prompt_has_every_verse_and_marks_context(tv, units):
    batch, context = units[3:6], units[1:3]
    p = tv.translate_prompt(batch, context)
    for u in batch:
        assert _ref(u) in p and u["original"].splitlines()[0] in p
    assert "context" in p.lower() and units[1]["original"].splitlines()[0] in p
    assert '"hi"' in p and '"en"' in p and '"speaker"' in p


# ── parsing the answer ────────────────────────────────────────────────────────

GOOD = ('{"verses": [{"ref": "1.1", "hi": "मैं ही सब कुछ हूँ।", "en": "I alone am everything.", "speaker": "devi"},'
        ' {"ref": "1.2", "hi": "डरो मत, मैं तुम्हारे साथ हूँ।", "en": "Do not fear, I am with you.", "speaker": "devi"}]}')


def test_parse_translation(tv):
    got = tv.parse_translation(GOOD, ["1.1", "1.2"])
    assert got["1.2"]["en"] == "Do not fear, I am with you."
    assert got["1.1"]["speaker"] == "devi"
    assert tv.parse_translation(f"```json\n{GOOD}\n```", ["1.1", "1.2"]) == got


@pytest.mark.parametrize("raw", [
    "not json",
    GOOD.replace('"ref": "1.2"', '"ref": "1.3"'),                       # wrong ref
    GOOD.replace("डरो मत, मैं तुम्हारे साथ हूँ।", "Do not fear"),         # hi not in Hindi script
    GOOD.replace('"en": "Do not fear, I am with you."', '"en": ""'),    # empty en
])
def test_parse_translation_rejects_bad_answers(tv, raw):
    assert tv.parse_translation(raw, ["1.1", "1.2"]) is None


def test_parse_translation_rejects_a_missing_verse(tv):
    assert tv.parse_translation(GOOD, ["1.1", "1.2", "1.3"]) is None


# ── applying it ───────────────────────────────────────────────────────────────

def test_apply_adds_the_meaning(tv, units):
    u = tv.apply(units[0], {"hi": "मैं ही सब हूँ।", "en": "I am all.", "speaker": "devi"}, "AI test")
    assert (u["hi"], u["en"], u["translation_method"]) == ("मैं ही सब हूँ।", "I am all.", "AI test")
    assert u["review_status"] == "UNREVIEWED" and not u["never_quote"]
    assert "hi" not in units[0]                      # the input unit is left as it was


def test_apply_holds_back_a_verse_someone_else_speaks(tv, units):
    u = tv.apply(units[0], {"hi": "हम दुःखी हैं।", "en": "We are suffering.", "speaker": "the gods"}, "AI")
    assert u["never_quote"] and "speaker" in u["review_status"].lower()


def test_apply_holds_back_self_harm(tv, units):
    u = tv.apply(units[0], {"hi": "वह जीवन त्याग दे।", "en": "He should commit suicide.", "speaker": "devi"}, "AI")
    assert u["never_quote"]


# ── dry run ───────────────────────────────────────────────────────────────────

def test_dry_run_makes_no_network_call_and_stays_in_budget(tv, monkeypatch, capsys):
    def _no_network(*a, **k):
        raise AssertionError("dry run must not touch the network")

    monkeypatch.setattr(socket.socket, "connect", _no_network)
    assert tv.main(["--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "397 verses" in out and "₹" in out
    cost = float(out.split("₹")[1].split()[0])
    assert 0 < cost <= 200


# ── verses whose stored Sanskrit is wrong (found in the first paid batches) ──
# 2.1, 3.1, 4.1, 6.1 and 10.1 hold the previous chapter's end line ("iti devigitayam
# ... adhyayah") instead of the verse, so the model translated the real verse from
# memory: the meaning would not match the stored Sanskrit. They are held back.

COLOPHON_REFS = {"2.1", "3.1", "4.1", "6.1", "10.1"}


def test_units_with_the_chapter_end_line_are_marked_to_hold(units):
    assert {_ref(u) for u in units if u.get("hold")} == COLOPHON_REFS
    assert len(units) == 397


def test_apply_holds_back_a_marked_unit(tv, units):
    u = next(u for u in units if _ref(u) == "2.1")
    out = tv.apply(u, {"hi": "मेरे वचन सुनो।", "en": "Listen to my words.", "speaker": "devi"}, "AI")
    assert out["never_quote"] and u["hold"] in out["review_status"]


def test_finalize_one_line_per_verse_in_book_order_with_holds(tv, units):
    t = {"hi": "अर्थ।", "en": "Meaning.", "speaker": "devi"}
    by = {_ref(u): u for u in units}
    old_21 = {**by["2.1"], "hi": "पुराना।", "en": "Old.", "translation_method": "AI",
              "review_status": "UNREVIEWED", "never_quote": False}       # written before the hold existed
    lines = [tv.apply(by["2.2"], t, "AI"), old_21, tv.apply(by["1.55"], t, "AI"),
             tv.apply(by["2.2"], {**t, "en": "Newer."}, "AI"), {"chapter": "99", "verse": "1"}]
    out = tv.finalize(lines, units)
    assert [_ref(x) for x in out] == ["1.55", "2.1", "2.2"]               # book order, unknown ref dropped
    assert out[2]["en"] == "Newer."                                         # the latest line wins
    assert out[1]["never_quote"] and by["2.1"]["hold"] in out[1]["review_status"]


# ── a request that never answers (19 Nov, Shiva Gita run) ─────────────────────
# Twice a few Gemini calls never came back and the run sat at 0% CPU for 27 and 4 minutes
# with the last verses undone. Each call must time out and go to the normal retry, so the
# run always ends (the verses left undone are retried by a rerun).

def test_a_request_that_never_answers_times_out_and_the_run_ends(tv, tmp_path, monkeypatch):
    import asyncio
    import types as pytypes

    import google.genai

    class _Models:
        async def generate_content(self, **_):
            await asyncio.Event().wait()                     # never answers

    class _Client:
        def __init__(self, **_):
            self.aio = pytypes.SimpleNamespace(models=_Models())

    real_sleep = asyncio.sleep
    monkeypatch.setattr(google.genai, "Client", _Client)
    monkeypatch.setattr(tv, "REQUEST_TIMEOUT_S", 0.05)
    monkeypatch.setattr(asyncio, "sleep", lambda _s: real_sleep(0))   # no retry back-off in the test
    args = pytypes.SimpleNamespace(out=tmp_path / "units.jsonl", max_rs=10.0)
    unit = {"book": "devi gita v2", "chapter": "1", "verse": "1", "original": "अहम् ॥ १ ॥"}

    written, spent = asyncio.run(asyncio.wait_for(tv.run(args, [([unit], "prompt")]), timeout=5))
    assert (written, spent) == (0, 0.0)
    assert not args.out.exists()


# ── [R-H51] Kali: Devi Mahatmya, her words (arm A) and the hymns sung to her (arm B) ──
# Her live book quotes the king, the merchant and the sage as her own words (audit F7).
# The Wikisource Sanskrit (scripts/devi_mahatmya_spine.py) is typed from the same source as
# GRETIL and shares its slips ("पुनीनां" for "मुनीनां"), so the translation call also returns
# the verse with typing slips fixed; every fix stays visible (original_typed) for a person.

# Keys are Markandeya Purana chapter-verse; "saptashati" is the number devotees know (None = no clear match).
DM_SPINE = {"verses": {
    "1-18": {"speaker": "वैश्य उवाच", "sa": "समाधिर्नाम वैश्योऽहम् ॥", "saptashati": "1.21-22"},
    "1-53": {"speaker": "ब्रह्मोवाच", "sa": "विश्वेश्वरीं जगद्धात्रीं ॥", "saptashati": "1.73"},
    "3-36": {"speaker": "ऋषिरुवाच", "sa": "इत्युक्त्वा सा समुत्पत्य ॥", "saptashati": "3.37"},
    "3-37": {"speaker": "देव्युवाच", "sa": "गर्ज गर्ज क्षणं मूढ ॥", "saptashati": "3.38"},
    "4-3": {"speaker": "देवा ऊचुः", "sa": "देव्या यया ततमिदं जगदात्मशक्त्या ॥", "saptashati": "4.3"},
    "4-31": {"speaker": "देव्युवाच", "sa": "कर्तव्यमपरं यच्च दुष्करं तन्न विद्महे ॥", "saptashati": None},
    "5-12": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु विष्णुमायेति शब्दिता ॥", "saptashati": "5.14-16"},
    "5-60": {"speaker": "दूत उवाच", "sa": "देवि दैत्येश्वरः शुम्भः ॥", "saptashati": "5.106"},
    "11-47": {"speaker": "श्रीदेव्युवाच", "sa": "रक्षांसि भक्षयिष्यामि पुनीनां त्राणकारणात् ॥",
              "saptashati": "11.50"},
}}


def test_arm_a_is_only_the_verses_the_devi_speaks(tv):
    units = tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya v2")
    assert [_ref(u) for u in units] == ["3.38", "11.50"]                  # book order, numeric
    u = units[-1]
    assert (u["book"], u["title"], u["god"], u["speaker"]) == ("devi mahatmya v2", "Devi Mahatmya", "kali", "Devi")
    assert u["original"] == DM_SPINE["verses"]["11-47"]["sa"] and "Wikisource" in u["source_edition"]


def test_units_are_numbered_as_the_saptashati_with_the_purana_place_kept(tv):
    # Owner, 20 Nov: "we don't show a wrong number". Devotees look verses up by Saptashati number.
    u = next(u for u in tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya v2") if u["verse"] == "50")
    assert (u["chapter"], u["verse"]) == ("11", "50")
    assert u["source_ref"] == "Markandeya Purana 91.47"
    assert "Saptashati" in u["source_edition"]


def test_a_stanza_counted_as_three_mantras_keeps_its_range_and_its_place(tv):
    units = tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya hymns")
    assert [_ref(u) for u in units] == ["1.73", "4.3", "5.14-16"]


def test_arm_b_is_the_hymns_sung_to_her(tv):
    units = tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya hymns")
    assert [(_ref(u), u["speaker"]) for u in units] == [("1.73", "Brahma"), ("4.3", "the gods"), ("5.14-16", "the gods")]
    assert all(u["book"] == "devi mahatmya hymns" and u["addressed_to"] == "Devi" for u in units)


def test_a_verse_with_no_saptashati_number_is_left_out_not_guessed(tv):
    # 4.31 (her half-line inside the sage's narration) has no clear Saptashati match.
    units = tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya v2")
    assert not any("कर्तव्यमपरं" in u["original"] for u in units)


def test_only_devi_mahatmya_prompts_ask_for_the_fixed_sanskrit(tv, units):
    dm = tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya v2")
    assert '"sa"' in tv.translate_prompt(dm[:1], []) and "typing slip" in tv.translate_prompt(dm[:1], [])
    assert '"sa"' not in tv.translate_prompt(units[:1], [])            # other books unchanged


def test_parse_translation_keeps_the_fixed_sanskrit_when_given(tv):
    raw = GOOD.replace('"speaker": "devi"}]', '"speaker": "devi", "sa": "अहं सर्वम् ॥"}]')
    got = tv.parse_translation(raw, ["1.1", "1.2"])
    assert got["1.2"]["sa"] == "अहं सर्वम् ॥" and "sa" not in got["1.1"]


def _dm_unit(tv, ref):
    return next(u for u in tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya v2") if _ref(u) == ref)


def test_apply_takes_a_typing_fix_and_keeps_the_typed_text(tv):
    u = _dm_unit(tv, "11.50")
    fixed = "रक्षांसि भक्षयिष्यामि मुनीनां त्राणकारणात् ॥"
    out = tv.apply(u, {"hi": "मैं राक्षसों को खाऊँगी।", "en": "I will devour the demons.", "speaker": "devi",
                       "sa": fixed}, "AI test")
    assert out["original"] == fixed and out["original_typed"] == u["original"]
    assert "sanskrit fixed" in out["review_status"] and not out["never_quote"]


def test_apply_ignores_a_fix_that_is_the_same_text(tv):
    u = _dm_unit(tv, "11.50")
    out = tv.apply(u, {"hi": "मैं।", "en": "I.", "speaker": "devi", "sa": u["original"].replace(" ॥", "॥")}, "AI")
    assert out["original"] == u["original"] and "original_typed" not in out and out["review_status"] == "UNREVIEWED"


def test_apply_holds_a_verse_whose_sanskrit_the_model_rewrote(tv):
    u = _dm_unit(tv, "11.50")
    out = tv.apply(u, {"hi": "मैं।", "en": "I.", "speaker": "devi",
                       "sa": "या देवी सर्वभूतेषु शक्तिरूपेण संस्थिता ॥"}, "AI test")
    assert out["original"] == u["original"] and out["never_quote"] and "sanskrit rewritten" in out["review_status"]


def test_the_hymns_book_counts_the_gods_and_brahma_as_its_speakers(tv):
    u = tv.devi_mahatmya_units(DM_SPINE, "devi mahatmya hymns")[1]
    assert not tv.apply(u, {"hi": "हम नमन करते हैं।", "en": "We bow.", "speaker": "the gods"}, "AI")["never_quote"]
    assert tv.apply(u, {"hi": "मैं।", "en": "I.", "speaker": "the sage"}, "AI")["never_quote"]


def test_a_typing_fix_keeps_the_verses_line_breaks(tv):
    # The model returns its fixed verse on one line; only the changed words may change.
    u = {**_dm_unit(tv, "11.50"), "original": "रक्षांसि भक्षयिष्यामि ।\nपुनीनां त्राणकारणात् ॥"}
    out = tv.apply(u, {"hi": "मैं।", "en": "I.", "speaker": "devi", "sa": "रक्षांसि भक्षयिष्यामि । मुनीनां त्राणकारणात् ॥"},
                   "AI test")
    assert out["original"] == "रक्षांसि भक्षयिष्यामि ।\nमुनीनां त्राणकारणात् ॥"
