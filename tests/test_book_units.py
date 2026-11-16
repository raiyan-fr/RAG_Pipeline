"""Turning each book's translation output into verse units for IngestionService.ingest_units."""
from __future__ import annotations

from scripts.book_units import tulsidas_units


def line(n, speaker, awadhi):
    return {"n": n, "form": "चौपाई", "speaker": speaker, "awadhi": awadhi, "hi": f"hi{n}", "en": f"en{n}"}


DOHA_1 = {"unit": 1, "doha": 1, "lines": [
    line(1, "narrator", "जामवंत के बचन सुहाए।"),
    line(2, "Hanuman", "तब लगि मोहि परिखेहु तुम्ह भाई।"),
    line(3, "Hanuman", "जब लगि आवौं सीतहि देखी।"),
    line(4, "narrator", "यह कहि नाइ सबन्हि कहुँ माथा।"),
]}


def test_hanumans_own_lines_and_the_rest_become_separate_units_by_speaker():
    units = tulsidas_units([DOHA_1])
    assert [(u["book"], u["chapter"], u["verse"], u["speaker"]) for u in units] == [
        ("sundarkand katha", 1, "1", "narrator"),
        ("sundarkand", 1, "2-3", "Hanuman"),
        ("sundarkand katha", 1, "4", "narrator"),
    ]
    mine = units[1]
    assert mine["original"] == "तब लगि मोहि परिखेहु तुम्ह भाई।\nजब लगि आवौं सीतहि देखी।"
    assert (mine["hi"], mine["en"], mine["god"]) == ("hi2 hi3", "en2 en3", "hanuman")


def test_error_lines_are_skipped_and_a_rerun_result_replaces_the_earlier_one():
    redone = {**DOHA_1, "lines": [line(1, "narrator", "नया")]}
    units = tulsidas_units([{"unit": 1, "error": "rate limit"}, DOHA_1, redone])
    assert [u["original"] for u in units] == ["नया"]


def ttd_chapter(en, hi):
    from scripts.book_units import ttd_units
    return ttd_units([{"index": 11, "en": en, "hi": hi}])


FIRST = "Hanuman searched the palace and the gardens for a long time. " * 16   # ~1000 chars
SECOND = "Then he saw a great garden with tall trees and went there. " * 16


def test_english_is_cut_where_the_hindi_passages_fall_and_scan_junk_is_dropped():
    # hard-wrapped OCR English with a garbled Devanagari line and a page number in the middle
    wrapped = FIRST.strip().replace(" time. Hanuman", " time.\nHanuman")
    en = wrapped + "\nभ र bent जनकात्मजाये _ ग्द\n5l\n" + SECOND.strip()
    hi = "क" * 900 + "।\n\n" + "ख" * 900 + "।"
    units = ttd_chapter(en, hi)
    assert [(u["book"], u["chapter"], u["verse"]) for u in units] == [
        ("sundarakanda retelling", 11, "p1"), ("sundarakanda retelling", 11, "p2")]
    assert units[0]["en"] == FIRST.strip()
    assert units[1]["en"] == SECOND.strip()
    assert (units[0]["hi"], units[1]["hi"]) == ("क" * 900 + "।", "ख" * 900 + "।")


def test_self_harm_passage_stands_alone_and_is_never_quoted_in_either_language():
    lesson = "जैसे जल से आग बुझाई जाती है, वैसे ही क्रोध को वश में रखना चाहिए।" * 4
    harm = "अगर ऐसा है, तो बेहतर है कि मैं भी यहीं मर जाऊं।" * 4
    rest = "ग" * 900 + "।"
    en = ("As you wash away fire with water, so should you control anger. " * 4
          + "If that is so, it is better that I also die here. " * 4
          + "Then he heard voices in the sky saying Sita was safe. " * 16)
    units = ttd_chapter(en.strip(), f"{lesson}\n\n{harm}\n\n{rest}")
    assert [u["hi"] for u in units] == [lesson, harm, rest]
    assert [u.get("never_quote", False) for u in units] == [False, True, False]


def test_english_only_mention_also_marks_the_passage():
    # the Hindi of ch 26 says "आत्महत्या", the English "ready to kill ourselves"; either side is enough
    units = ttd_chapter("We were ready to kill ourselves. Then Sampathi came.", "ग" * 900 + "।")
    assert units[0]["never_quote"] is True


def test_a_very_long_hindi_paragraph_is_split_at_sentence_ends():
    # ~4.5k-char paragraphs exist (ch 59); with the English added they exceed the embedding model's input
    s1, s2, s3 = "क" * 900 + "।", "ख" * 900 + "।", "ग" * 900 + "।"
    units = ttd_chapter("One. " * 300, f"{s1} {s2} {s3}")
    assert [u["hi"] for u in units] == [f"{s1} {s2}", s3]


def test_transliterated_sanskrit_lines_are_dropped_from_the_english():
    # the Hindi translation left the verse transliteration out, so keeping it on the English side drifts the cut
    en = ("He prayed thus:\ndhanyaste purusasrestha ye buddhya kopamutthitama\n"
          "nirundhanti mahatmano diptamagnimivambhasa\nSundarakanda Sargah 55 — 3,4,5,6\n"
          "As you wash away fire with water, so should you control anger.\n"
          "partially removes its skin, likewise good person should shed")
    units = ttd_chapter(en, "ग" * 900 + "।")
    assert units[0]["en"] == ("He prayed thus: As you wash away fire with water, so should you control anger. "
                              "partially removes its skin, likewise good person should shed")


def test_tulsidas_self_harm_lines_are_never_quoted():
    # doha 12: Sita asks Trijata for a pyre ("I will give up my body")
    doha = {"unit": 12, "doha": 12, "lines": [
        {**line(1, "Sita", "तजौं देह करु बेगि उपाई।"), "en": "I will give up my body, quickly find a way."},
        line(2, "narrator", "सुनत बचन पद गहि समुझाएसि।"),
    ]}
    units = tulsidas_units([doha])
    assert [u["never_quote"] for u in units] == [True, False]


def test_a_long_run_by_one_speaker_is_split_into_units_of_at_most_8_lines():
    doha = {"unit": 3, "doha": 3, "lines": [line(n, "narrator", f"पंक्ति {n}।") for n in range(1, 20)]}
    assert [u["verse"] for u in tulsidas_units([doha])] == ["1-8", "9-16", "17-19"]



def test_a_quoted_verse_is_attached_to_the_passage_holding_its_english_meaning():
    from scripts.book_units import ttd_units
    verse = {"page": 144, "devanagari": "यथोरगस्त्वचं जीर्णां स वै पुरुष उच्यते",
             "iast": "yathoragastvacaṃ jīrṇāṃ sa vai puruṣa ucyate", "ref": "Sundarakāņda Sargah 55 – 3,4,5, & 6",
             "next_english": "As you wash away fire with water, so should you intelligently control Hanumān"}
    en = ("Hanuman dipped his tail in the sea. " * 20
          + "As you wash away fire with water, so should you intelligently control Hanuman. "
          + "He then flew back over the ocean to the mountain. " * 12)
    units = ttd_units([{"index": 46, "en": en, "hi": "क" * 900 + "।\n\n" + "ख" * 900 + "।"}], verses=[verse])
    assert units[0].get("original") is None
    assert units[1]["original"] == ("यथोरगस्त्वचं जीर्णां स वै पुरुष उच्यते\n"
                                    "yathoragastvacaṃ jīrṇāṃ sa vai puruṣa ucyate\n(Sundarakāņda Sargah 55 – 3,4,5, & 6)")


GANESH_CLEAN = [  # from the clean text: right numbers, right Sanskrit, right speaker
    {"chapter": 1, "verse": 1, "speaker": "Gajanana", "devanagari": "धर्माधर्मफले त्यक्त्वा मनीषी विजितेन्द्रियः"},
    {"chapter": 1, "verse": 2, "speaker": "Gajanana", "devanagari": "यदा ह्यज्ञानकालुष्यं जन्तोर्बुद्धिः क्रमिष्यति"},
    {"chapter": 2, "verse": 1, "speaker": "Varenya", "devanagari": "वितृष्णः सर्वसौख्येषु नोद्विग्नो दुःखसङ्गमे"},
]
GANESH_PAGES = [  # the model's page reads: garbled Sanskrit, one misread number, a meaning split over a page break
    {"unit": 1, "page": 1, "items": [
        {"verse": 1, "sanskrit": "धर्माधर्मफले त्यक्त्वा मनीषि", "hindi": "अर्थ एक", "english": "one a"}]},
    {"unit": 2, "page": 2, "items": [
        {"verse": None, "sanskrit": "", "hindi": "जारी", "english": "one b"},
        {"verse": 7, "sanskrit": "यदा ह्र्ज्ञानकालुष्यं जन्तोर्बुद्धिः कर्मज्यति", "hindi": "अर्थ दो", "english": "two"},
        {"verse": 1, "sanskrit": "वितृष्णः सर्वसौख्येषु नोद्विजेत", "hindi": "अर्थ तीन", "english": "three"}]},
]


def test_ganesh_book_reads_are_lined_up_with_the_clean_verses_by_wording_and_number():
    from scripts.book_units import ganesh_units
    units = ganesh_units(GANESH_PAGES, GANESH_CLEAN)
    assert [(u["chapter"], u["verse"], u["hi"], u["en"]) for u in units] == [
        (1, "1", "अर्थ एक जारी", "one a one b"),   # continuation after the page break joins verse 1
        (1, "2", "अर्थ दो", "two"),                 # misread "7" placed by its wording
        (2, "1", "अर्थ तीन", "three"),
    ]
    assert units[0]["original"] == "धर्माधर्मफले त्यक्त्वा मनीषी विजितेन्द्रियः"   # Sanskrit from the clean text
    assert [(u["book"], u["speaker"]) for u in units] == [
        ("ganesh gita", "Gajanana"), ("ganesh gita", "Gajanana"), ("ganesh gita katha", "Varenya")]


def test_a_stray_number_without_sanskrit_never_makes_the_line_up_jump_ahead():
    # pages 26/67/85 of the real book: a Hindi-only continuation carries a misread number ("6"), a chapter-end
    # line reads as "7"; the real next verses (2.1, 2.2, printed with misread numbers 7 and 8) must still land
    from scripts.book_units import ganesh_units
    clean = [{"chapter": 1, "verse": n, "speaker": "Gajanana", "devanagari": t} for n, t in (
        (68, "अतस्तानीह संयम्य सर्वतः कानि"), (69, "यस्येन्द्रियाणि वशगान्यस्य बुद्धिः प्रतिष्ठिता"))] + \
        [{"chapter": 2, "verse": n, "speaker": "Varenya", "devanagari": t} for n, t in (
            (1, "ज्ञाननिष्ठा कर्मनिष्ठा द्वयं प्रोक्तं त्वया विभो"), (2, "अस्मिंश्चराचरे स्थित्यौ प्रोक्ते द्वे मया"),
            *((n, f"अन्यः श्लोकः संख्या {n} इति") for n in range(3, 12)))]
    pages = [
        {"unit": 25, "items": [{"verse": 69, "sanskrit": "यस्येन्द्रियाणि वशगान्यस्य बुद्धिः", "hindi": "क", "english": "a"}]},
        {"unit": 26, "items": [
            {"verse": 6, "sanskrit": "", "hindi": "ख", "english": "b"},
            {"verse": 7, "sanskrit": "ॐ तत्सदिति श्रीमद्गणेशगीतासूपनिषत्सु योगामृतार्थशास्त्रे", "hindi": "", "english": ""},
            {"verse": 7, "sanskrit": "ज्ञाननिष्ठा कर्मनिष्ठा द्वयं प्रोक्तं त्", "hindi": "ग", "english": "c"},
            {"verse": 8, "sanskrit": "अस्मिन्श्राचर स्थित्यौ प्रोक्ते द्वे मया", "hindi": "घ", "english": "d"}]},
    ]
    units = ganesh_units(pages, clean)
    assert [(u["chapter"], u["verse"], u["hi"]) for u in units] == [(1, "69", "क ख"), (2, "1", "ग"), (2, "2", "घ")]


def test_a_verse_whose_meaning_was_not_read_is_left_out():
    # with no Hindi or English its search vector would be just the reference: junk that could win searches
    from scripts.book_units import ganesh_units
    pages = [{"unit": 1, "items": [
        {"verse": 1, "sanskrit": "धर्माधर्मफले त्यक्त्वा मनीषी", "hindi": "", "english": ""},
        {"verse": 2, "sanskrit": "यदा ह्यज्ञानकालुष्यं जन्तोर्बुद्धिः", "hindi": "अर्थ दो", "english": "two"}]}]
    assert [u["verse"] for u in ganesh_units(pages, GANESH_CLEAN)] == ["2"]


def test_a_line_marked_never_quote_by_review_holds_back_its_unit():
    # 27.6 Sita: "if the Lord doesn't come within a month, he won't find me alive": no keyword catches it
    doha = {"unit": 27, "doha": 27, "lines": [{**line(6, "Sita", "मास दिवस महुँ नाथु न आवा।"), "never_quote": True},
                                             line(10, "narrator", "चरन कमल सिरु नाइ कपि।")]}
    assert [u["never_quote"] for u in tulsidas_units([doha])] == [True, False]
