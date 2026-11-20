"""[R-H35] Shiva Gita: one verse per passage, Shiva's own words, for Shiva's search.

Why: Shiva's only live book ("shiv purana", 2,018 passages) is a modern English retelling
(D.S.R. Anjaneyulu, TTD, 1983) with machine-made Hindi and Sanskrit, cut into passages per
language, so a quote found in it is never a real verse (found 6 of 27). The Shiva Gita
(Padma Purana, 16 chapters, Shiva teaching Rama) is a verse book where Shiva speaks, so it can
go through the R-H48 route that worked for Ambe Maa and Krishna. Owner OK 19 Nov: translate
Shiva's verses (cap ₹200), book key "shiva gita", keep "shiv purana" searchable beside it.

Source: Sanskrit Wikisource "शिवगीता", typed from the 1929 Nirnaya Sagar print (177 scan pages,
176 proofread or validated). Each page's root verses sit in <poem>{{bold|...}}</poem>; the
Bālānandinī commentary follows after {{rule}} and must never be read as a verse. Speaker lines
("श्रीराम उवाच", "ईश्वर उवाच", "श्रीभगवानुवाच", "श्रीशिव उवाच") are usually inside the poem block but
sometimes outside it; chapter-end lines ("इति श्रीपद्मपुराणे ... अध्यायः ॥ N ॥") likewise, and may be
split by <br>. A verse can run over a page break.

Contract (scripts/shiva_gita_spine.py, scripts/translate_verses.py --book "shiva gita",
scripts/tag_verse_kinds.py, scripts/book_ab.py):
- parse_pages(pages) -> {"ch-v": {"speaker": line, "sa": verse}} in book order; only poem text
  and short speaker / chapter-end lines are read; no wiki markup survives; a chapter-end line
  closes the chapter and is not a verse; a verse number falling back to 1 without a chapter-end
  line also starts a new chapter; the last speaker line holds until the next one.
- shiva_gita_units(spine): one unit per verse Shiva speaks (ईश्वर / भगवान / शिव), book "shiva gita",
  title "Shiva Gita", god "shiva" (deity_mappings/shiva.corpus_god), speaker "Shiva".
- The translate prompt, the kind prompt and the hold-back name the Shiva Gita, Shiva and Rama,
  never Krishna or the Devi. book_ab compares "shiv purana" with "shiva gita" for shiva.
"""
from __future__ import annotations

import json
import socket

import pytest

# ── fixtures in the real page formats ─────────────────────────────────────────

HEADER = "<noinclude><pagequality level=\"4\" user=\"x\" />{{rh|'''२'''|'''शिवगीता''' ।|'''[ अध्यायः १'''}}</noinclude>"

PAGE_1 = HEADER + """{{c|सूत उवाच ।}}
<poem>{{bold|अथातः संप्रवक्ष्यामि शुद्धकैवल्यमुक्तिदम् ।
अनुग्रहान्महेशस्य भवदुःखस्य भेषजम् ॥ १ ॥
न कर्मणामनुष्ठानैर्न  दानैस्तपसापि वा ।
कैवल्यं लभते मर्त्यः किंतु ज्ञानेन केवलम् ॥ २ ॥
रामाय दण्डकारण्ये पार्वतीपतिना पुरा ।}}
</poem>
{{rule}}
'''भावः''' कैवल्यं ब्रह्म तदेव मुक्तिः ॥ १ ॥ कर्मणेति । "न कर्मणा न प्रजया" ॥ २ ॥<noinclude></noinclude>"""

PAGE_2 = HEADER + """<poem>{{bold|या प्रोक्त्ता शिवगीताख्या गुह्यागुह्यतमापि सा ॥ ३ ॥
इति श्रीपद्मपुराणे शिवगीतायां प्रथमोऽध्यायः ॥ १ ॥}}
</poem>
{{rule}}
सा गीता मया युष्मभ्यमुपदिश्यते ॥३॥<noinclude></noinclude>"""

PAGE_3 = HEADER + """<poem>{{bold|{{c|श्रीराम उवाच ।}}
भगवन्देवदेवेश नमस्ते जगदीश्वर ।
किं करोमि महाबाहो ब्रूहि मे परमेश्वर ॥ १ ॥
{{gap}}{{gap}}{{c|ईश्वर उवाच ।}}
शृणु राम महाबाहो वक्ष्ये तत्त्वं सनातनम् ।
मद्भक्त्या लभते मुक्तिं नान्यथा रघुनन्दन ।। २ ॥
{{c|'''श्रीभगवानुवाच''' ।}}
अहमेव परं ब्रह्म मत्तो नान्यदिहास्ति वै ।
इति जानीहि काकुत्स्थ मामेव शरणं व्रज ॥ ३ ॥}}
</poem>
{{rule}}
'''भावः''' श्रीराम उवाच इति । भगवन्निति ॥ १ ॥<noinclude></noinclude>"""

PAGE_4 = HEADER + """{{c|<small>इति श्रीपद्मपुराणे शिवगीतासूपनिषत्सु ब्रह्मविद्यायां योगशास्त्रे शिवराघवसंवादे<br>
तत्त्वोपदेशो नाम द्वितीयोऽध्यायः ॥ २ ॥</small>}}
<poem>{{bold|मोक्षं प्राप्नोति मद्भक्तो नात्र कार्या विचारणा ॥ १ ॥
भक्तिरेव परा राम सर्वसाधनसाधनम् ॥ २ ॥
तस्माद्भक्तिं कुरु त्वं मे सदा राघवनन्दन ॥ ३ ॥
﻿मद्भक्तो याति मामेव नान्यं पश्यति कर्हिचित् ॥ १ ॥}}
</poem><noinclude></noinclude>"""


@pytest.fixture
def sp():
    from scripts import shiva_gita_spine
    return shiva_gita_spine


@pytest.fixture
def spine(sp):
    return sp.parse_pages([PAGE_1, PAGE_2, PAGE_3, PAGE_4])


@pytest.fixture
def tv():
    from scripts import translate_verses
    return translate_verses


# ── the spine ─────────────────────────────────────────────────────────────────

def test_verses_in_book_order_with_chapters(spine):
    assert list(spine) == ["1-1", "1-2", "1-3", "2-1", "2-2", "2-3", "3-1", "3-2", "3-3", "4-1"]


def test_commentary_is_never_a_verse(spine):
    text = "\n".join(v["sa"] for v in spine.values())
    assert "भावः" not in text and "कर्मणेति" not in text and "उपदिश्यते" not in text


def test_a_verse_runs_over_a_page_break(spine):
    assert spine["1-3"]["sa"].startswith("रामाय दण्डकारण्ये पार्वतीपतिना पुरा ।")
    assert spine["1-3"]["sa"].endswith("गुह्यागुह्यतमापि सा ॥ ३ ॥")


def test_chapter_end_lines_are_not_verses(spine):
    text = "\n".join(v["sa"] for v in spine.values())
    assert "इति श्रीपद्मपुराणे" not in text and "अध्यायः" not in text


def test_no_wiki_markup_survives(spine):
    for v in spine.values():
        for bad in ("{{", "}}", "'''", "<", ">", "﻿", "|"):
            assert bad not in v["sa"] and bad not in v["speaker"], (bad, v)


def test_double_danda_variant_ends_a_verse(spine):
    assert spine["2-2"]["sa"].startswith("शृणु राम महाबाहो")
    assert spine["2-2"]["sa"].endswith("२ ॥")


def test_speaker_lines_are_not_verse_text_and_hold_until_the_next(spine):
    assert spine["1-1"]["speaker"] == spine["1-3"]["speaker"] == "सूत उवाच"   # line outside the poem block
    assert spine["2-1"]["speaker"] == "श्रीराम उवाच"
    assert spine["2-2"]["speaker"] == "ईश्वर उवाच"
    assert spine["2-3"]["speaker"] == "श्रीभगवानुवाच"
    assert spine["3-2"]["speaker"] == "श्रीभगवानुवाच"                      # carried over the chapter end
    assert not any("उवाच" in v["sa"] for v in spine.values())


def test_verse_number_back_to_1_without_a_chapter_end_starts_a_chapter(spine):
    assert spine["4-1"]["sa"].startswith("मद्भक्तो याति मामेव")


def test_lines_kept_and_double_spaces_collapsed(spine):
    assert spine["1-2"]["sa"] == ("न कर्मणामनुष्ठानैर्न दानैस्तपसापि वा ।\n"
                                  "कैवल्यं लभते मर्त्यः किंतु ज्ञानेन केवलम् ॥ २ ॥")


# ── units: Shiva's own verses only ────────────────────────────────────────────

def test_units_keep_only_shivas_verses(tv, spine):
    units = tv.shiva_gita_units({"source": "test", "verses": spine})
    refs = [f"{u['chapter']}.{u['verse']}" for u in units]
    assert refs == ["2.2", "2.3", "3.1", "3.2", "3.3", "4.1"]
    u = units[0]
    assert (u["book"], u["title"], u["god"], u["speaker"], u["addressed_to"]) == (
        "shiva gita", "Shiva Gita", "shiva", "Shiva", "Rama")
    assert u["original"] == spine["2-2"]["sa"] and u["source_type"] == "scripture"
    assert "1929" in u["source_edition"] and "Wikisource" in u["source_edition"]
    assert "hi" not in u and "en" not in u


def test_shiva_speaks_as_ishvara_bhagavan_or_shiva(tv):
    verses = {"1-1": {"speaker": "श्रीशिव उवाच", "sa": "क ॥ १ ॥"}, "1-2": {"speaker": "शिव उवाच", "sa": "ख ॥ २ ॥"},
              "1-3": {"speaker": "श्री भगवानुवाच", "sa": "ग ॥ ३ ॥"}, "1-4": {"speaker": "अगस्त्य उवाच", "sa": "घ ॥ ४ ॥"},
              "1-5": {"speaker": "राम उवाच", "sa": "ङ ॥ ५ ॥"}, "1-6": {"speaker": "व्यास उवाच", "sa": "च ॥ ६ ॥"}}
    refs = [u["verse"] for u in tv.shiva_gita_units({"verses": verses})]
    assert refs == ["1", "2", "3"]


# ── translate prompt and hold-back ────────────────────────────────────────────

def _unit(ch="2", v="2"):
    return {"book": "shiva gita", "chapter": ch, "verse": v, "original": "शृणु राम महाबाहो ॥ २ ॥"}


def test_prompt_names_the_shiva_gita_shiva_and_rama(tv):
    p = tv.translate_prompt([_unit()], [])
    assert "Shiva Gita" in p and "Shiva" in p and "Rama" in p
    assert "Krishna" not in p and "Devi" not in p and "Goddess" not in p
    assert "own words" in p.lower() and "published translation" in p.lower()


def test_apply_keeps_shiva_and_holds_back_rama_or_suta(tv):
    for sp in ("shiva", "Ishvara", "lord shiva"):
        assert not tv.apply(_unit(), {"hi": "सुनो।", "en": "Listen.", "speaker": sp}, "AI")["never_quote"], sp
    for sp in ("rama", "suta", "agastya"):
        assert tv.apply(_unit(), {"hi": "सुनो।", "en": "Listen.", "speaker": sp}, "AI")["never_quote"], sp


def test_shiva_dry_run_makes_no_network_call(tv, tmp_path, monkeypatch, capsys):
    verses = {f"2-{i}": {"speaker": "ईश्वर उवाच", "sa": f"शृणु राम ॥ {i} ॥"} for i in range(1, 21)}
    kb = tmp_path / "spine.json"
    kb.write_text(json.dumps({"source": "test", "verses": verses}, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert tv.main(["--book", "shiva gita", "--kb", str(kb), "--out", str(tmp_path / "u.jsonl"), "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "20 verses" in out and 0 < float(out.split("₹")[1].split()[0]) <= 10


# ── kinds and old-vs-new ──────────────────────────────────────────────────────

def test_kind_prompt_names_shiva_and_his_own_non_teachings():
    from scripts import tag_verse_kinds as tk
    p = tk.kind_prompt([{"book": "shiva gita", "chapter": "6", "verse": "2", "en": "I am the creator of all."}])
    assert "Shiva Gita" in p and "Shiva" in p
    assert "Krishna" not in p and "Devi" not in p and "Goddess" not in p
    low = p.lower()
    for words in ("glories", "ash", "ravana", "hell"):
        assert words in low, words
    for kind in tk.KINDS:
        assert kind in p


def test_book_ab_compares_shiv_purana_with_shiva_gita(monkeypatch, capsys):
    from scripts import book_ab as ab
    monkeypatch.setattr(socket.socket, "connect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("network")))
    assert ab.main(["--book", "shiva gita", "--dry-run"]) == 0
    out = capsys.readouterr().out
    assert "'shiv purana' vs 'shiva gita'" in out and "shiva" in out
    assert ab.verse_ref("shiva gita:6:12", {}) == "6.12"


# ── real-page cases found on the first full run (19 Nov) ──────────────────────
# Title block and chapter headings inside verse blocks; a speaker on the same line as the verse;
# typos in the verse-end mark; a question with no number before the speaker changes; the
# Kalabhairava Ashtakam printed after chapter 16.

TITLE_PAGE = HEADER + """<poem>{{c|
{{larger|'''॥ ॐ ॥'''}}
{{xxx-larger|'''शिवगीता ।'''}}
{{xx-larger|'''बालानन्दिनीव्याख्यासंवलिता ।'''}}}}</poem>
<poem>{{bold|अथातः संप्रवक्ष्यामि शुद्धकैवल्यमुक्तिदम् ॥
अनुग्रहान्महेशस्य भवदुःखस्य भेषजम् ॥ १ ॥}}</poem>
<poem>{{bold|वन्दे शिवं गुरुं नत्वा मालोक्य बालमतये वितनोमि टीकाम् ॥ १ ॥}}</poem>
<poem>{{bold|स्वस्वरूपं विदित्वेदं दुःखं त्यक्त्वा सुखी भव । २ ॥ मुने देहस्य नो दुःखं नैव चेत्परमात्मनः ।
सीतावियोगदुःखाग्निर्मां भस्मीकुरुते कथम् ॥ ३ ।।
इति श्रीपद्मपुराणे शिवगीतायां प्रथमोऽध्यायः ॥ १ ॥}}</poem>"""

QUESTION_PAGE = HEADER + """<poem>{{bold|{{c|श्रीराम उवाच ।}}
अष्टमोऽध्यायः ८
पाञ्चभौतिकदेहस्य चोत्पत्तिर्विलयः स्थितिः ।
स्वरूपं च कथं देहे भगवन्वक्तुमर्हसि ॥
{{c|श्रीभगवानुवाच ।}} पञ्चभूतैः समारब्धो देहोऽयं पाञ्चभौतिकः ।
तत्र प्रधानं पृथिवी शेषाणां सहकारिता ॥ २ ॥}}</poem>"""


def _chapters(n):
    return "".join(f"<poem>{{{{bold|श्लोकः {c} ॥ १ ॥\nइति श्रीपद्मपुराणे शिवगीतायां अध्यायः ॥ {c} ॥}}}}</poem>"
                   for c in range(1, n + 1))


APPENDIX_PAGE = HEADER + _chapters(16) + """<poem>{{bold|{{c|व्यास उवाच ।}}
॥ चामरं वृत्तम् ॥
श्रीगणेशाय नमः।
काशिकापुराधिनाथकालभैरवं भजे ॥ १ ॥}}</poem>"""


def test_title_lines_are_not_verse_text(sp):
    v = sp.parse_pages([TITLE_PAGE])
    assert v["1-1"]["sa"] == "अथातः संप्रवक्ष्यामि शुद्धकैवल्यमुक्तिदम् ॥\nअनुग्रहान्महेशस्य भवदुःखस्य भेषजम् ॥ १ ॥"


def test_verse_end_typos_and_a_mark_inside_a_line(sp):
    v = sp.parse_pages([TITLE_PAGE])
    assert v["1-2"]["sa"] == "स्वस्वरूपं विदित्वेदं दुःखं त्यक्त्वा सुखी भव । २ ॥"
    assert v["1-3"]["sa"].startswith("मुने देहस्य नो दुःखं") and v["1-3"]["sa"].endswith("कथम् ॥ ३ ।।")


def test_speaker_on_the_verse_line_and_a_question_with_no_number(sp):
    v = sp.parse_pages([QUESTION_PAGE])
    assert v["1-1"]["speaker"] == "श्रीराम उवाच"
    assert v["1-1"]["sa"] == "पाञ्चभौतिकदेहस्य चोत्पत्तिर्विलयः स्थितिः ।\nस्वरूपं च कथं देहे भगवन्वक्तुमर्हसि ॥"
    assert v["1-2"]["speaker"] == "श्रीभगवानुवाच"
    assert v["1-2"]["sa"].startswith("पञ्चभूतैः समारब्धो")
    assert not any("अध्याय" in x["sa"] or "उवाच" in x["sa"] for x in v.values())


def test_nothing_after_chapter_16(sp):
    v = sp.parse_pages([APPENDIX_PAGE])
    assert list(v) == [f"{c}-1" for c in range(1, 17)]


# ── second full run (19 Nov): more typing variants ────────────────────────────

VARIANTS_PAGE = HEADER + """<poem>{{bold|ऋषय ऊचुः ।
किमर्थमागतोऽगस्त्यो रामचन्द्रस्य संनिधिम् ।
कथं वा विरजां दीक्षां कारयामास राघवम् ॥ १ ॥
प्रसीद गङ्गाधर चन्द्रमौले मां त्राहि संसारभयादनाथम् २
ततो ये परिदृश्यन्ते पदार्था मद्विभूतयः ॥.३ ॥
यथा निर्वाणरूपं तु लभते मोक्षमुत्तमम् |
व्याख्यानानि तथा विद्या इष्टं हुतमथाहुतिः ॥ ४ ॥
सत्यं सूतात्मज ब्रूहि तत्रोपायोऽस्ति वा न वा ॥
{{c|सूत उवाच ।}}
कोटिजन्मार्जितैः पुण्यैः शिवे भक्तिः प्रजायते ॥ ५ ॥
द्वादशोऽध्याय; १२}}</poem>
{{c|<small>इति श्रीपद्मपुराणे शिवगीतासूपनिषत्सु <br> चतुर्दशोऽध्यायः ॥'१४ ॥</small>}}
<poem>{{bold|भक्तिस्ते कीदृशी देव जायते वा कथं च सा ॥ १ ॥}}</poem>"""


@pytest.fixture
def variants(sp):
    return sp.parse_pages([VARIANTS_PAGE])


def test_plural_speaker_line(variants):
    assert variants["1-1"]["speaker"] == "ऋषय ऊचुः"
    assert variants["1-1"]["sa"].startswith("किमर्थमागतोऽगस्त्यो")


def test_more_verse_end_variants(variants):
    assert variants["1-2"]["sa"].endswith("संसारभयादनाथम् २")             # a bare number at the line end
    assert variants["1-3"]["sa"].endswith("॥.३ ॥")
    assert variants["2-1"]["sa"].startswith("भक्तिस्ते कीदृशी")           # "॥'१४ ॥" still closed chapter 1


def test_ascii_bar_is_a_danda(variants):
    assert "मोक्षमुत्तमम् ।" in variants["1-4"]["sa"] and "|" not in variants["1-4"]["sa"]


def test_a_verse_about_commentaries_is_still_a_verse(variants):
    assert variants["1-4"]["sa"].endswith("व्याख्यानानि तथा विद्या इष्टं हुतमथाहुतिः ॥ ४ ॥")


def test_half_verse_before_a_speaker_change_stays_in_its_verse(variants):
    assert variants["1-5"]["sa"] == ("सत्यं सूतात्मज ब्रूहि तत्रोपायोऽस्ति वा न वा ॥\n"
                                     "कोटिजन्मार्जितैः पुण्यैः शिवे भक्तिः प्रजायते ॥ ५ ॥")
    assert variants["1-5"]["speaker"] == "ऋषय ऊचुः / सूत उवाच"


def test_heading_with_a_typo_is_not_text(variants):
    assert not any("द्वादश" in v["sa"] for v in variants.values())


def test_a_verse_shiva_shares_with_another_speaker_is_not_his(tv):
    verses = {"1-1": {"speaker": "श्रीभगवानुवाच / सूत उवाच", "sa": "क ॥ १ ॥"},
              "1-2": {"speaker": "श्रीराम उवाच / श्रीभगवानुवाच", "sa": "ख ॥ २ ॥"},
              "1-3": {"speaker": "ईश्वर उवाच / श्रीभगवानुवाच", "sa": "ग ॥ ३ ॥"}}
    assert [u["verse"] for u in tv.shiva_gita_units({"verses": verses})] == ["3"]
