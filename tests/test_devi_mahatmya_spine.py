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


# ── [R-H51] Saptashati numbers (owner, 20 Nov: "we don't show a wrong number") ──
# Devotees know the Durga Saptashati's 700 mantra numbers (Gita Press; speaker lines and some
# half-verses count as mantras), not the Markandeya Purana's. Each Purana verse gets the
# Saptashati number(s) of the text it holds, or none when it has no clear match; a verse
# without a number is held back (translate_verses), never given a guessed one.
#
# Contract (scripts/devi_mahatmya_spine.py):
# - saptashati_units(itx) -> [{"chapter", "first", "last", "text", "speaker"}] from a numbered
#   ITRANS Saptashati ("|| 1\.21||", ranges "|| 5\.14\-16||"); % / \ / # lines skipped;
# - saptashati_numbers(verses, units) -> {key: "1.21-22" | "5.68-70" | "4.32" | None}:
#   a verse over two half-line mantras gets the range; a verse not in the Saptashati, one
#   that fits two places about equally, or one that loses a mantra to a closer verse -> None.

ITX = r"""% Text title : Devi Mahatmyam / Durga Saptashati || 9\.9||
\documentstyle[11pt]{article}
ityAkarNya vachastasya bhUpateH praNayoditam || 1\.18||
pratyuvAcha sa taM vaishyaH prashrayAvanato nR^ipam || 1\.19||
vaishya uvAcha || 1\.20||
samAdhirnAma vaishyo.ahamutpanno dhaninAM kule || 1\.21||
putradArairnirastashcha dhanalobhAdasAdhubhiH |
vihInashcha dhanairdAraiH putrairAdAya me dhanam || 1\.22||
        devyuvAcha || 4\.31||
vriyatAM tridashAH sarve yadasmatto.abhivA~nChitam || 4\.32||
yA devI sarvabhUteShu kShAntirUpeNa saMsthitA |
namastasyai namastasyai namastasyai namo namaH || 5\.38\-40||
yA devI sarvabhUteShu kAntirUpeNa saMsthitA |
namastasyai namastasyai namastasyai namo namaH || 5\.53\-55||
yA devI sarvabhUteShu vR^ittirUpeNa saMsthitA |
namastasyai namastasyai namastasyai namo namaH || 5\.59\-61||
yA devI sarvabhUteShu smR^itirUpeNa saMsthitA |
namastasyai namastasyai namastasyai namo namaH || 5\.62\-64||
yA devI sarvabhUteShu tuShTirUpeNa saMsthitA |
namastasyai namastasyai namastasyai namo namaH || 5\.68\-70||
yA devI sarvabhUteShu mAtR^irUpeNa saMsthitA |
namastasyai namastasyai namastasyai namo namaH || 5\.71\-73||
"""

NAMAH = "\nनमस्तस्यै नमस्तस्यै नमस्तस्यै नमो नमः ॥"
MP = {
    "1-18": {"speaker": "वैश्य उवाच", "sa": "समाधिर्नाम वैश्योऽहमुत्पन्नो धनिना कुले ।\nपुत्रदारैर्निरस्तश्च धनलोभादसाधुभिः ॥"},
    "4-30": {"speaker": "देव्युवाच", "sa": "व्रियतां त्रिदशाः सर्वे यदस्मत्तोऽभिवाञ्छितम् ।\nददाम्यहमतिप्रीत्या स्तवैरेभिः सुपूजिता ॥"},
    "5-20": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु क्षान्तिरूपेण संस्थिता ।" + NAMAH},
    "5-25": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु कान्तिरूपेण संस्थिता ।" + NAMAH},
    "5-27": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु धृतिरूपेण संस्थिता ।" + NAMAH},
    "5-32": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु तुष्टिरूपेण संस्थिता ।" + NAMAH},
    "5-33": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु पुष्टिरूपेण संस्थिता ।" + NAMAH},
    "5-34": {"speaker": "देवा ऊचुः", "sa": "या देवी सर्वभूतेषु मातृरूपेण संस्थिता ।" + NAMAH},
}


@pytest.fixture
def sp():
    from scripts import devi_mahatmya_spine
    return devi_mahatmya_spine


def test_saptashati_units_read_numbers_ranges_and_speakers(sp):
    us = sp.saptashati_units(ITX)
    assert [(u["chapter"], u["first"], u["last"]) for u in us] == [
        (1, 18, 18), (1, 19, 19), (1, 20, 20), (1, 21, 21), (1, 22, 22), (4, 31, 31), (4, 32, 32),
        (5, 38, 40), (5, 53, 55), (5, 59, 61), (5, 62, 64), (5, 68, 70), (5, 71, 73)]
    assert [u["speaker"] for u in us].count(True) == 2           # vaishya uvAcha, devyuvAcha


@pytest.fixture
def numbers(sp):
    return sp.saptashati_numbers(MP, sp.saptashati_units(ITX))


def test_a_verse_over_two_half_line_mantras_gets_the_range(numbers):
    assert numbers["1-18"] == "1.21-22"                          # "धनिना" for "धनिनां" still matches


def test_a_stanza_counted_as_three_mantras_gets_its_range(numbers):
    assert numbers["5-32"] == "5.68-70"
    assert numbers["5-34"] == "5.71-73"


def test_an_exact_match_wins_over_a_stanza_one_letter_away(numbers):
    assert numbers["5-20"] == "5.38-40"                          # क्षान्ति, not कान्ति
    assert numbers["5-25"] == "5.53-55"


def test_a_verse_only_half_in_the_saptashati_gets_no_number(numbers):
    assert numbers["4-30"] is None


def test_a_stanza_the_saptashati_lacks_never_borrows_a_neighbours_number(numbers):
    assert numbers["5-33"] is None        # पुष्टि: one letter from तुष्टि, which 5-32 matches exactly
    assert numbers["5-27"] is None        # धृति: स्मृति is close, but so are the other stanzas
