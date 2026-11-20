"""[R-H51] Kali's Devi Mahatmya, one verse at a time, with who speaks it.

Why: Kali's live book is 338 Hindi blocks with no Sanskrit and no speaker, so she quotes the
king, the merchant and the sage as herself (audit F7). Sanskrit Wikisource's Markandeya Purana
ch. 81-93 has every verse numbered (॥८१.१॥) and a speaker line before each change of voice.

Contract these tests fix (scripts/devi_mahatmya_spine.py):
- parse(text) -> {"<chapter>-<verse>": {"speaker", "sa"}} in book order, chapters as devotees
  number them (Markandeya 81 -> 1 ... 93 -> 13), verse numbers as printed;
- a speaker line ("ऋषिरुवाच", "श्रीदेव्युवाच", "; देवा ऊचुः") holds until the next one;
- headers, chapter titles, chapter-end lines ("इति श्रीमार्कण्डेय...") and stray marks are not
  verse text; a verse line that starts with "इति" is;
- the Sanskrit ends in "॥" with no Markandeya number left in it ("॥८६. ६॥" too).
"""
from __future__ import annotations

import pytest

PAGE = """{{header
| title = मार्कण्डेयपुराणम्
| previous = [[मार्कण्डेयपुराणम्/अध्यायः ७१-८०|अध्यायः ७१-८०]]
}}
एकाशीतितमोऽध्यायः- ८१।
<poem><span style="font-size: 14pt; line-height: 200%">81(78)
मार्कण्डेय उवाच

सावर्णिः सूर्यतनयो यो मनुः कथ्यतेऽष्टमः ।
निशामय तदुत्पत्तिं विस्तराद् गदतो मम॥८१.१॥
इति श्रीमार्कण्डेयपुराणे सावर्णिके मन्वन्तरे देवीमाहात्म्ये मधुकैटभवधो नाम एकाशीतितमोऽध्यायः
</span></poem>
त्र्यशीतितमोऽध्यायः- ८३
<poem>
ऋषिरुवाच
इति क्रोधसमाध्मातमापतान्तं महासुरम् ।
दृष्ट्वा सा चण्डिका कोपं तद्वधाय तदाकरोत्॥८३.२३॥
</poem>
पञ्चाशीतितमोऽध्यायः- ८५
<poem>
देवा ऊचुः
या साम्प्रतं चोद्धतदैत्यतापितै-
सर्वापदो भक्तिविनम्कमूर्तिभिः॥८५.३९॥
एवं स्तवादियुक्तानां देवानां तत्र पार्वती ।
स्नातुमभ्याययौ तोये जाह्नव्या नृपनन्दन॥८५.४०॥
</poem>
षडशीतितमोऽध्यायः- ८६
<poem>
स दृष्ट्वा तां ततो देवीं तुहिनाचलसंस्थिताम् ।
जगादोच्चैः प्रयाहीति मूलं शुम्भनिशुम्भयोः॥८६. ६॥
श्रीदेव्युवाच
दैत्येश्वरेण प्रहितो बलवान् बलसंवृतः ।
बलान्नयसि मामेवं ततः किं ते करोम्यहम्॥८६.८॥
</poem>
[https://sa.wikisource.org/s/1adf अग्रिमः अध्यायः]
एकनवतितमोऽध्यायः- ९१
<poem>
; देवा ऊचुः

देवि प्रपन्नार्तिहरे प्रसीद
प्रसीद मातर्जगतोऽखिलस्य ।
प्रसीद विश्वेश्वरि पाहि विश्वं
त्वमीश्वरी देवि चराचरस्य॥९१.२॥
</poem>
त्रिनवतितमोऽध्यायः- ९३
<poem>
; श्रीदेव्युवाच
मृतश्च भूयः सम्प्राप्य जन्म देवाद्विवस्वतः ।
<ref>[https://sites.google.com/site/vedastudy/x सावर्णि उपरि पौराणिक संदर्भाः] । टिप्पणी।</ref>सावर्णिको नाम मनुर्भवान् भुवि भविष्यति॥९३.१४॥
</poem>
"""


@pytest.fixture
def verses():
    from scripts import devi_mahatmya_spine
    return devi_mahatmya_spine.parse(PAGE)


def test_keys_use_the_devotees_chapter_numbers_in_book_order(verses):
    assert list(verses) == ["1-1", "3-23", "5-39", "5-40", "6-6", "6-8", "11-2", "13-14"]


def test_a_speaker_line_holds_until_the_next_one(verses):
    assert verses["1-1"]["speaker"] == "मार्कण्डेय उवाच"
    assert verses["3-23"]["speaker"] == "ऋषिरुवाच"
    assert verses["5-39"]["speaker"] == "देवा ऊचुः"
    assert verses["6-6"]["speaker"] == "ऋषिरुवाच"           # carried over the chapter break
    assert verses["6-8"]["speaker"] == "श्रीदेव्युवाच"
    assert verses["11-2"]["speaker"] == "देवा ऊचुः"           # "; " prefix, two words


def test_the_missing_sage_line_after_the_gods_hymn_is_restored(verses):
    # Wikisource has no "ऋषिरुवाच" before 85.40, so the sage's narration would read as the gods' hymn.
    assert verses["5-40"]["speaker"] == "ऋषिरुवाच"
    assert verses["6-6"]["speaker"] == "ऋषिरुवाच"


def test_an_editors_note_inside_a_verse_line_is_dropped_not_the_verse(verses):
    assert verses["13-14"]["sa"] == ("मृतश्च भूयः सम्प्राप्य जन्म देवाद्विवस्वतः ।\n"
                                     "सावर्णिको नाम मनुर्भवान् भुवि भविष्यति ॥")


def test_only_verse_lines_are_kept(verses):
    assert verses["1-1"]["sa"] == ("सावर्णिः सूर्यतनयो यो मनुः कथ्यतेऽष्टमः ।\n"
                                   "निशामय तदुत्पत्तिं विस्तराद् गदतो मम ॥")
    assert verses["3-23"]["sa"].startswith("इति क्रोधसमाध्मातमापतान्तं")   # a verse that starts with इति
    assert len(verses["11-2"]["sa"].splitlines()) == 4
    every = "\n".join(v["sa"] for v in verses.values())
    for junk in ("81(78)", "अध्याय", "मार्कण्डेयपुराणे", "header", "http", "<", "उवाच", "ऊचुः"):
        assert junk not in every


def test_no_markandeya_number_is_left_in_the_sanskrit(verses):
    for v in verses.values():
        assert v["sa"].endswith("॥")
        assert not any(c in "०१२३४५६७८९0123456789" for c in v["sa"])
