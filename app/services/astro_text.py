# app/services/astro_text.py
#
# V24 (Aryaman 2026-10-27): every code-written text of the astro feature, and the code that
# reads birth details out of what the user types. NO network, NO Firestore, NO model here.
#
# Code decides, Gemini never does: the birth-detail questions, the chart lines on top of the
# practice and the come-back line at its end are all fixed text from this file. Gemini never
# receives a chart fact.
#
# WORDING NEEDS ARYAMAN'S APPROVAL before the `v24` profile is switched on. The Hindi
# (Devanagari) texts, the "tu" variants and the 27 star lines are new. All of them are
# listed in `Astro v24 Texts for Approval v1 (2026-10-27).md` in the Brain Vault.
#
# Rules for every user-facing line here: no em dashes, no dates, no predictions, never
# "health" or "money" as a claim. Port source: Tools/make_samples.py (Astro folder) and
# Astro Build Plan for Sonnet v2, v3 and v4.
"""Fixed texts + birth-detail parsing for the V24 astro feature."""
from __future__ import annotations

import re
from datetime import date as _date

LANGS = ("en", "hi-en", "hi")

# ── names ────────────────────────────────────────────────────────────────────
GRAHA_HI = {"Sun": "Surya", "Moon": "Chandra", "Mars": "Mangal", "Mercury": "Budh", "Jupiter": "Guru",
            "Venus": "Shukra", "Saturn": "Shani", "Rahu": "Rahu", "Ketu": "Ketu"}
GRAHA_DEV = {"Sun": "सूर्य", "Moon": "चंद्र", "Mars": "मंगल", "Mercury": "बुध", "Jupiter": "गुरु",
             "Venus": "शुक्र", "Saturn": "शनि", "Rahu": "राहु", "Ketu": "केतु"}

SIGN_HI = {"Aries": "Mesha", "Taurus": "Vrishabha", "Gemini": "Mithuna", "Cancer": "Karka", "Leo": "Simha",
           "Virgo": "Kanya", "Libra": "Tula", "Scorpio": "Vrishchika", "Sagittarius": "Dhanu",
           "Capricorn": "Makara", "Aquarius": "Kumbha", "Pisces": "Meena"}
SIGN_DEV = {"Aries": "मेष", "Taurus": "वृषभ", "Gemini": "मिथुन", "Cancer": "कर्क", "Leo": "सिंह",
            "Virgo": "कन्या", "Libra": "तुला", "Scorpio": "वृश्चिक", "Sagittarius": "धनु",
            "Capricorn": "मकर", "Aquarius": "कुंभ", "Pisces": "मीन"}

# The 27 birth stars in order from Ashwini (index 0). Magha = 9, Mula = 18.
NAKSHATRAS = ("Ashwini", "Bharani", "Krittika", "Rohini", "Mrigashira", "Ardra", "Punarvasu", "Pushya",
              "Ashlesha", "Magha", "Purva Phalguni", "Uttara Phalguni", "Hasta", "Chitra", "Swati",
              "Vishakha", "Anuradha", "Jyeshtha", "Mula", "Purva Ashadha", "Uttara Ashadha", "Shravana",
              "Dhanishta", "Shatabhisha", "Purva Bhadrapada", "Uttara Bhadrapada", "Revati")
NAKSHATRA_DEV = ("अश्विनी", "भरणी", "कृत्तिका", "रोहिणी", "मृगशिरा", "आर्द्रा", "पुनर्वसु", "पुष्य",
                 "आश्लेषा", "मघा", "पूर्व फाल्गुनी", "उत्तर फाल्गुनी", "हस्त", "चित्रा", "स्वाति",
                 "विशाखा", "अनुराधा", "ज्येष्ठा", "मूल", "पूर्वाषाढ़ा", "उत्तराषाढ़ा", "श्रवण",
                 "धनिष्ठा", "शतभिषा", "पूर्व भाद्रपद", "उत्तर भाद्रपद", "रेवती")


def _nak_key(name: str) -> str:
    k = re.sub(r"[^a-z]", "", (name or "").lower()).replace("h", "")
    return {"mola": "mula", "dansta": "danista", "ansta": "asta"}.get(k, k)


_NAK_INDEX = {_nak_key(n): i for i, n in enumerate(NAKSHATRAS)}


def nakshatra_index(name: str) -> int | None:
    """0-based index from Ashwini for a nakshatra name as VedicSpace spells it (spelling-tolerant)."""
    return _NAK_INDEX.get(_nak_key(name))


# What each main period asks of the person. Plain words, no prediction, no date. (Tools/make_samples.py)
PERIOD_EN = {
    "Sun": "a time that asks for steadiness and clear thinking",
    "Moon": "a time to care for your mind and your home",
    "Mars": "a time of energy and courage, with a calm temper",
    "Mercury": "a time for learning, work and clear words",
    "Jupiter": "a time to grow in wisdom and faith",
    "Venus": "a time for love, harmony and gratitude",
    "Saturn": "a time of steady work and patience",
    "Rahu": "a time to stay grounded when wants run high",
    "Ketu": "a time to let go and look inward",
}
PERIOD_HI = {
    "Sun": "ye samay sthirta aur saaf soch maangta hai",
    "Moon": "ye samay apne mann aur ghar ka khayal rakhne ka hai",
    "Mars": "ye samay himmat aur josh ka hai, gussa shaant rakho",
    "Mercury": "ye samay seekhne, kaam aur saaf baat ka hai",
    "Jupiter": "ye samay gyaan aur shraddha mein badhne ka hai",
    "Venus": "ye samay prem, mel aur shukriya ka hai",
    "Saturn": "ye samay lagan aur sabr ka hai",
    "Rahu": "ye samay zameen se jude rehne ka hai, jab ichchhayein badi hon",
    "Ketu": "ye samay chhodne aur andar dekhne ka hai",
}
# "tu" form: only Mars has an imperative in the line above.
PERIOD_HI_TU = dict(PERIOD_HI, Mars="ye samay himmat aur josh ka hai, gussa shaant rakh")
PERIOD_DEV = {
    "Sun": "यह समय स्थिरता और साफ़ सोच माँगता है",
    "Moon": "यह समय अपने मन और घर का ख़याल रखने का है",
    "Mars": "यह समय हिम्मत और जोश का है, गुस्सा शांत रखो",
    "Mercury": "यह समय सीखने, काम और साफ़ बात का है",
    "Jupiter": "यह समय ज्ञान और श्रद्धा में बढ़ने का है",
    "Venus": "यह समय प्रेम, मेल और शुक्रिया का है",
    "Saturn": "यह समय लगन और सब्र का है",
    "Rahu": "यह समय ज़मीन से जुड़े रहने का है, जब इच्छाएँ बड़ी हों",
    "Ketu": "यह समय छोड़ने और भीतर देखने का है",
}
PERIOD_DEV_TU = dict(PERIOD_DEV, Mars="यह समय हिम्मत और जोश का है, गुस्सा शांत रख")

# ── the 27 star lines (v3 section B) ─────────────────────────────────────────
# One warm line per birth star, naming the presiding deity and linking back to God.
# Deity source for every star: the standard nakshatra list given in the Astro Build Plan v3
# section B (the VedicSpace nakshatra reference was not used for deities). Stars whose deity
# can sound frightening (Bharani, Ardra, Ashlesha, Mula) get a line about strength or
# protection. The Roman Hindi and Hindi lines carry no "you/your" word, so one text serves
# both the "tum" and the "tu" gods.
STAR_DEITY = (
    "Ashwini Kumaras", "Yama", "Agni", "Prajapati (Brahma)", "Soma", "Rudra", "Aditi", "Brihaspati",
    "the Nagas", "the Pitris", "Bhaga", "Aryaman", "Savitr", "Tvashtr", "Vayu", "Indra and Agni",
    "Mitra", "Indra", "Nirriti", "Apah", "the Vishvedevas", "Vishnu", "the Vasus", "Varuna",
    "Aja Ekapada", "Ahir Budhnya", "Pushan",
)
STAR_LINE_EN = (
    "the star of the divine healers, the Ashwini Kumaras. Help reaches you quickly.",
    "the star of Yama, keeper of dharma. It gives you strength to carry what is heavy.",
    "the star of Agni, the sacred fire. It burns away what holds you back.",
    "the star of Prajapati Brahma, the maker. What is planted with care grows.",
    "the star of Soma, the cool moonlight. It gives a gentle, searching heart.",
    "the star of Rudra, who stands with you in every storm. His strength becomes your strength.",
    "the star of Aditi, the boundless mother. You may always return and begin again.",
    "the star of Brihaspati, guru of the gods. It is the star that nourishes.",
    "the star of the Nagas, keepers of hidden wisdom. It gives deep insight and protection.",
    "the star of the ancestors. They walk with you.",
    "the star of Bhaga, giver of good fortune. Joy and rest are yours by right.",
    "the star of Aryaman, who honours promises and friendship. Steady bonds hold you.",
    "the star of Savitr, the rising sun. Your hands are blessed to make things.",
    "the star of Tvashtr, the divine craftsman. You were made with care, and made to create.",
    "the star of Vayu, the wind. It gives freedom and an open breath.",
    "the star of Indra and Agni together. It gives a firm aim and the fire to reach it.",
    "the star of Mitra, the divine friend. Devotion and friendship stay with you.",
    "the star of Indra, chief of the gods. It gives strength to stand tall.",
    "the star of the root. It clears old ground so that you can grow from a strong base.",
    "the star of Apah, the sacred waters. It gives a clean heart that does not give up.",
    "the star of the Vishvedevas, all the gods together. Their blessing stands behind every honest effort.",
    "the star of Vishnu, who listens. He hears every word you say to him.",
    "the star of the Vasus, the gods of plenty. It carries a steady rhythm and enough.",
    "the star of Varuna and his hundred healers. It is the star of healing and quiet protection.",
    "the star of Aja Ekapada, the fire that lifts. It gives deep strength and a burning faith.",
    "the star of Ahir Budhnya, the serpent of the deep. It gives calm, depth and patience.",
    "the star of Pushan, guide of travellers. He walks beside you all the way.",
)
STAR_LINE_HI = (
    "divya vaidyon, Ashwini Kumaron ka nakshatra. Madad jaldi pahunchti hai.",
    "Yamraj ka nakshatra, jo dharm ke rakhwale hain. Bhaari bojh uthane ki shakti deta hai.",
    "Agni dev ka nakshatra, pavitra agni. Ye rukawat ko jala deta hai.",
    "Prajapati Brahma ka nakshatra, rachayita. Pyaar se boya hua zaroor ugta hai.",
    "Soma ka nakshatra, thandi chandni. Komal aur khojta hua mann deta hai.",
    "Rudra ka nakshatra, jo har tufaan mein saath khade rehte hain. Unki shakti saath rehti hai.",
    "Aditi Ma ka nakshatra, asim maa. Laut kar phir shuru karne ka haq sada rehta hai.",
    "Devon ke guru Brihaspati ka nakshatra. Ye poshan dene wala nakshatra hai.",
    "Nag devta ka nakshatra, chhupe gyaan ke rakhwale. Gehri samajh aur suraksha deta hai.",
    "purvajon ka nakshatra. Ve saath chalte hain.",
    "Bhaga dev ka nakshatra, saubhagya dene wale. Anand aur vishram adhikar se mile hain.",
    "Aryaman ka nakshatra, jo vachan aur mitrata nibhate hain. Pakke rishte thaame rehte hain.",
    "Savitr ka nakshatra, ugte surya. Haathon mein rachne ki barkat hai.",
    "Tvashtr ka nakshatra, divya shilpkar. Jo bana hai, pyaar se gada gaya hai.",
    "Vayu dev ka nakshatra, hawa. Swatantrata aur khuli saans deta hai.",
    "Indra aur Agni ka nakshatra. Pakka lakshya aur use paane ki agni deta hai.",
    "Mitra dev ka nakshatra, divya mitra. Bhakti aur dosti sada saath rehti hai.",
    "Indra dev ka nakshatra, devon ke raja. Sir uthakar khade rehne ki shakti deta hai.",
    "jad ka nakshatra. Ye purani zameen saaf karta hai, taaki majboot neev par badha ja sake.",
    "Apah, pavitra jal ka nakshatra. Nirmal mann deta hai, jo haar nahi maanta.",
    "Vishvedevon ka nakshatra, sab devta ek saath. Har imaandar koshish ke peeche unka ashirwad hai.",
    "Vishnu ka nakshatra, jo sunte hain. Har baat ve sunte hain.",
    "Vasu devon ka nakshatra, prachurta ke devta. Isme sthir lay aur bharpoor hone ka bhaav hai.",
    "Varun dev aur unke sau vaidyon ka nakshatra. Ye upchar aur shaant suraksha ka nakshatra hai.",
    "Aja Ekapada ka nakshatra, uthane wali agni. Gehri shakti aur jalti hui shraddha deta hai.",
    "Ahir Budhnya ka nakshatra, gehraiyon ke sarp. Shaanti, gehraai aur sabr deta hai.",
    "Pushan ka nakshatra, raahi ke margdarshak. Ve har kadam par saath chalte hain.",
)
STAR_LINE_DEV = (
    "दिव्य वैद्यों, अश्विनी कुमारों का नक्षत्र। मदद जल्दी पहुँचती है।",
    "यमराज का नक्षत्र, जो धर्म के रखवाले हैं। भारी बोझ उठाने की शक्ति देता है।",
    "अग्नि देव का नक्षत्र, पवित्र अग्नि। यह रुकावट को जला देता है।",
    "प्रजापति ब्रह्मा का नक्षत्र, रचयिता। प्यार से बोया हुआ ज़रूर उगता है।",
    "सोम का नक्षत्र, ठंडी चाँदनी। कोमल और खोजता हुआ मन देता है।",
    "रुद्र का नक्षत्र, जो हर तूफ़ान में साथ खड़े रहते हैं। उनकी शक्ति साथ रहती है।",
    "अदिति माँ का नक्षत्र, असीम माँ। लौटकर फिर शुरू करने का हक़ सदा रहता है।",
    "देवों के गुरु बृहस्पति का नक्षत्र। यह पोषण देने वाला नक्षत्र है।",
    "नाग देवता का नक्षत्र, छिपे ज्ञान के रखवाले। गहरी समझ और सुरक्षा देता है।",
    "पूर्वजों का नक्षत्र। वे साथ चलते हैं।",
    "भग देव का नक्षत्र, सौभाग्य देने वाले। आनंद और विश्राम अधिकार से मिले हैं।",
    "अर्यमन का नक्षत्र, जो वचन और मित्रता निभाते हैं। पक्के रिश्ते थामे रहते हैं।",
    "सविता का नक्षत्र, उगते सूर्य। हाथों में रचने की बरकत है।",
    "त्वष्टा का नक्षत्र, दिव्य शिल्पकार। जो बना है, प्यार से गढ़ा गया है।",
    "वायु देव का नक्षत्र, हवा। स्वतंत्रता और खुली साँस देता है।",
    "इंद्र और अग्नि का नक्षत्र। पक्का लक्ष्य और उसे पाने की अग्नि देता है।",
    "मित्र देव का नक्षत्र, दिव्य मित्र। भक्ति और दोस्ती सदा साथ रहती है।",
    "इंद्र देव का नक्षत्र, देवों के राजा। सिर उठाकर खड़े रहने की शक्ति देता है।",
    "जड़ का नक्षत्र। यह पुरानी ज़मीन साफ़ करता है, ताकि मज़बूत नींव पर बढ़ा जा सके।",
    "आपः, पवित्र जल का नक्षत्र। निर्मल मन देता है, जो हार नहीं मानता।",
    "विश्वेदेवों का नक्षत्र, सब देवता एक साथ। हर ईमानदार कोशिश के पीछे उनका आशीर्वाद है।",
    "विष्णु का नक्षत्र, जो सुनते हैं। हर बात वे सुनते हैं।",
    "वसु देवों का नक्षत्र, प्रचुरता के देवता। इसमें स्थिर लय और भरपूर होने का भाव है।",
    "वरुण देव और उनके सौ वैद्यों का नक्षत्र। यह उपचार और शांत सुरक्षा का नक्षत्र है।",
    "अज एकपाद का नक्षत्र, उठाने वाली अग्नि। गहरी शक्ति और जलती हुई श्रद्धा देता है।",
    "अहिर्बुध्न्य का नक्षत्र, गहराइयों के सर्प। शांति, गहराई और सब्र देता है।",
    "पूषन का नक्षत्र, राही के मार्गदर्शक। वे हर कदम पर साथ चलते हैं।",
)
assert len(NAKSHATRAS) == len(NAKSHATRA_DEV) == len(STAR_DEITY) == len(STAR_LINE_EN) == 27
assert len(STAR_LINE_HI) == len(STAR_LINE_DEV) == 27

# ── Saturn lines (v3 section A; jargon kept). kantaka keeps the plan's "4th". ─────────────────
SATURN_EN = {
    "sade_sati": "Sade Sati is running, be patient with big decisions",
    "ashtama": "8th from your Moon (Ashtama Shani), go slow on big decisions",
    "kantaka": "4th from your Moon (Kantaka Shani), go slow on big decisions",
    "none": "not pressing on your Moon right now",
}
SATURN_HI = {   # (tum, tu)
    "sade_sati": ("Sade Sati chal rahi hai, bade faislon mein sabr rakho",
                  "Sade Sati chal rahi hai, bade faislon mein sabr rakh"),
    "ashtama": ("tumhare Chandra se aathve ghar mein (Ashtama Shani), bade faisle dheere lo",
                "tere Chandra se aathve ghar mein (Ashtama Shani), bade faisle dheere le"),
    "kantaka": ("tumhare Chandra se chauthe ghar mein (Kantaka Shani), bade faisle dheere lo",
                "tere Chandra se chauthe ghar mein (Kantaka Shani), bade faisle dheere le"),
    "none": ("abhi tumhari Chandra rashi par bhaari nahi hain",
             "abhi teri Chandra rashi par bhaari nahi hain"),
}
SATURN_DEV = {
    "sade_sati": ("साढ़े साती चल रही है, बड़े फैसलों में सब्र रखो",
                  "साढ़े साती चल रही है, बड़े फैसलों में सब्र रख"),
    "ashtama": ("तुम्हारे चंद्र से आठवें घर में (अष्टम शनि), बड़े फैसले धीरे लो",
                "तेरे चंद्र से आठवें घर में (अष्टम शनि), बड़े फैसले धीरे ले"),
    "kantaka": ("तुम्हारे चंद्र से चौथे घर में (कंटक शनि), बड़े फैसले धीरे लो",
                "तेरे चंद्र से चौथे घर में (कंटक शनि), बड़े फैसले धीरे ले"),
    "none": ("अभी तुम्हारी चंद्र राशि पर भारी नहीं हैं", "अभी तेरी चंद्र राशि पर भारी नहीं हैं"),
}

# ── the problem line (v3 section C): category -> area word + planets, in order ─────────────
# (area_en, area_hi_roman, area_dev, planets). Health, fear, god and other: no line.
CATEGORY_MAP: dict[str, tuple[str, str, str, tuple[str, ...]]] = {
    "work": ("work", "kaam", "काम", ("Sun", "Mercury", "Jupiter", "Saturn")),
    "relationship": ("relationship", "rishte", "रिश्ते", ("Venus", "Moon", "Jupiter")),
    "marriage": ("marriage", "shaadi", "शादी", ("Venus", "Jupiter")),
    "family": ("family", "parivaar", "परिवार", ("Jupiter", "Moon")),
    "money": ("money matters", "paison", "पैसों", ("Jupiter", "Venus", "Mercury")),
}
# Which words in the user's own messages put the chat in a category. Code decides, no model.
# (The chat router has no problem category of its own to reuse, so this is a starting list
# to tune on real chats. The category is picked by the most word hits; a tie goes to the
# first in this order. health / fear / god / other give no line.)
_CATEGORY_WORDS: tuple[tuple[str, str], ...] = (
    ("marriage", r"shadi|shaadi|vivah|marriage|marry|married|rishta|wedding|विवाह|शादी|शादि|रिश्ता"),
    ("relationship", r"breakup|broke up|\bex\b|girlfriend|boyfriend|\bgf\b|\bbf\b|love|pyaar|pyar|prem|"
                     r"relationship|partner|cheat\w*|dhokha|wife|husband|biwi|pati|patni|प्यार|प्रेम|धोखा|पत्नी|पति"),
    ("family", r"child|children|baby|bachcha|bacha|bachche|santan|pregnan\w*|beta|beti|son|daughter|"
               r"family|parivaar|parents?|mother|father|mummy|papa|maa|ghar|sas|saas|बच्चा|संतान|परिवार|"
               r"माँ|मां|पापा|घर"),
    ("money", r"money|paisa|paise|paisaa|business|dhandha|vyapar|karz|karza|debt|loan|rent|salary|"
              r"income|profit|loss|पैसा|पैसे|व्यापार|धंधा|कर्ज|कर्ज़"),
    ("work", r"job|naukri|career|exam|exams|result|interview|promotion|boss|office|kaam|work|study|studies|"
             r"padhai|college|school|teacher|teaching|govt|government|sarkari|selection|marks|"
             r"नौकरी|परीक्षा|पढ़ाई|काम|सरकारी"),
    ("none", r"health|sehat|bimar|beemar|sick|illness|hospital|cancer|fear|darr|dar\b|scared|anxiety|"
             r"depress\w*|god|bhagwan|bhakti|sad|udaas|udas|lonely|akela|akeli|बीमार|डर|उदास|अकेला"),
)
_CATEGORY_RES = tuple((k, re.compile(p, re.IGNORECASE)) for k, p in _CATEGORY_WORDS)


_FEM_AREAS = frozenset({"marriage"})        # "shaadi" is feminine: tumhari / teri, not tumhare / tere


def problem_category(user_msgs: list[str]) -> str:
    """The chat's problem category from the user's own words: work / relationship / marriage /
    family / money, or "none" (health, fear, god, other, or nothing clear)."""
    text = " ".join(m for m in user_msgs if m)
    best, best_n = "none", 0
    for key, rx in _CATEGORY_RES:
        n = len(rx.findall(text))
        if n > best_n:
            best, best_n = key, n
    return best


def supportive_planet(category: str, good: list[str]) -> str | None:
    """First planet in the category's list that is supportive today, else None (line dropped)."""
    entry = CATEGORY_MAP.get(category)
    if not entry:
        return None
    for p in entry[3]:
        if p in good:
            return p
    return None


# ── the chart lines (top of the practice) ────────────────────────────────────────────────────
_TARA_DEV = {"Janma": "जन्म", "Sampat": "संपत्", "Vipat": "विपत्", "Kshema": "क्षेम", "Pratyari": "प्रत्यरि",
             "Sadhana": "साधना", "Naidhana": "नैधन", "Mitra": "मित्र", "Param Mitra": "परम मित्र",
             "Parama Mitra": "परम मित्र"}


def _the(planet: str) -> str:
    return "the " + planet if planet in ("Sun", "Moon") else planet


# No birth time (Aryaman 2026-10-27): only what is the same all day is shown. Needs his approval.
NO_TIME_LINE = {
    "en": "Without your birth time, this is what is certain from your date and place.",
    "hi-en": "Janm ka samay nahi pata, isliye ye wahi hai jo tarikh aur jagah se pakka hai.",
    "hi": "जन्म का समय नहीं पता, इसलिए यह वही है जो तारीख और जगह से पक्का है।",
}


def chart_lines(facts: dict, lang: str, tu: bool = False, name: str = "", category: str = "none",
                screen: bool = False) -> str:
    """The plain chart lines that sit on top of the practice, as one block of text.

    facts: {moon_sign, nakshatra, nak_idx, maha, antar, saturn, good: [planets], tara_name,
    tara_quality}. A line with missing data is dropped. Never a date, never a prediction.
    """
    lang = lang if lang in LANGS else "en"
    name = (name or "").strip()
    f = facts or {}
    idx = f.get("nak_idx")
    saturn = f.get("saturn") or "none"
    maha, antar = f.get("maha"), f.get("antar")
    sign, nak = f.get("moon_sign"), f.get("nakshatra")
    area = CATEGORY_MAP.get(category)
    planet = supportive_planet(category, f.get("good") or [])
    tara_ok = bool(f.get("tara_name")) and f.get("tara_quality") == "shubha"
    no_time = bool(f.get("no_time"))
    out: list[str] = []

    if lang == "en":
        out.append(_lead(name, "before you begin", "see where you stand right now:", screen))
        if no_time:
            out.append("- " + NO_TIME_LINE["en"])
        if sign and nak and isinstance(idx, int):
            out.append(f"- Moon: {sign} ({SIGN_HI.get(sign, sign)}), {nak} nakshatra, {STAR_LINE_EN[idx]}")
        elif sign:
            out.append(f"- Moon: {sign} ({SIGN_HI.get(sign, sign)}).")
        if maha in PERIOD_EN:
            out.append(f"- Mahadasha: {maha}, {PERIOD_EN[maha]}.")
        if antar:
            out.append(f"- Antardasha: {antar}.")
        out.append(f"- Shani: {SATURN_EN.get(saturn, SATURN_EN['none'])}.")
        if area and planet:
            out.append(f"- For your {area[0]}, {_the(planet)} is on your side today.")
        if tara_ok:
            out.append(f"- Today's tara is {f['tara_name']}, a good day for you to begin.")
        out.append("Keep this in mind as you do this.")
    elif lang == "hi-en":
        out.append(_lead(name, "shuru karne se pehle",
                         "dekh abhi tu kahan khada hai:" if tu else "dekho abhi tum kahan khade ho:", screen))
        if no_time:
            out.append("- " + NO_TIME_LINE["hi-en"])
        if sign and nak and isinstance(idx, int):
            out.append(f"- Chandra: {SIGN_HI.get(sign, sign)} rashi, {nak} nakshatra, {STAR_LINE_HI[idx]}")
        elif sign:
            out.append(f"- Chandra: {SIGN_HI.get(sign, sign)} rashi.")
        if maha in PERIOD_HI:
            out.append(f"- Mahadasha: {GRAHA_HI[maha]}, {(PERIOD_HI_TU if tu else PERIOD_HI)[maha]}.")
        if antar in GRAHA_HI:
            out.append(f"- Antardasha: {GRAHA_HI[antar]}.")
        out.append(f"- Shani: {SATURN_HI.get(saturn, SATURN_HI['none'])[1 if tu else 0]}.")
        if area and planet:
            who = "tere" if tu else "tumhare"
            poss = ("teri" if tu else "tumhari") if category in _FEM_AREAS else who
            out.append(f"- {poss.capitalize()} {area[1]} ke liye aaj {GRAHA_HI[planet]} {who} saath hain.")
        if tara_ok:
            out.append(f"- Aaj ki tara {f['tara_name']} hai, shuru karne ke liye achha din hai.")
        out.append("Ise yaad rakhkar ye karna.")
    else:
        out.append(_lead(name, "शुरू करने से पहले",
                         "देख अभी तू कहाँ खड़ा है:" if tu else "देखो अभी तुम कहाँ खड़े हो:", screen))
        if no_time:
            out.append("- " + NO_TIME_LINE["hi"])
        if sign and nak and isinstance(idx, int):
            out.append(f"- चंद्र: {SIGN_DEV.get(sign, sign)} राशि, {NAKSHATRA_DEV[idx]} नक्षत्र, {STAR_LINE_DEV[idx]}")
        elif sign:
            out.append(f"- चंद्र: {SIGN_DEV.get(sign, sign)} राशि।")
        if maha in PERIOD_DEV:
            out.append(f"- महादशा: {GRAHA_DEV[maha]}, {(PERIOD_DEV_TU if tu else PERIOD_DEV)[maha]}।")
        if antar in GRAHA_DEV:
            out.append(f"- अंतर्दशा: {GRAHA_DEV[antar]}।")
        out.append(f"- शनि: {SATURN_DEV.get(saturn, SATURN_DEV['none'])[1 if tu else 0]}।")
        if area and planet:
            who = "तेरे" if tu else "तुम्हारे"
            poss = ("तेरी" if tu else "तुम्हारी") if category in _FEM_AREAS else who
            out.append(f"- {poss} {area[2]} के लिए आज {GRAHA_DEV[planet]} {who} साथ हैं।")
        if tara_ok:
            out.append(f"- आज की तारा {_TARA_DEV.get(f['tara_name'], f['tara_name'])} है, शुरू करने के लिए अच्छा दिन है।")
        out.append("इसे याद रखकर यह करना।")
    # The closer points at the practice below the block; the Astro screen has none (owner 3 Dec).
    return "\n".join(out[:-1] if screen else out)


def _lead(name: str, before: str, see: str, screen: bool) -> str:
    """"Raju, before you begin, see where you stand right now:" above a practice; on the Astro
    screen (`screen`, nothing to begin) just "Raju, see where you stand right now:"."""
    s = ", ".join([p for p in (name, "" if screen else before) if p] + [see])
    return s[:1].upper() + s[1:]


_CLOSERS = frozenset({"Keep this in mind as you do this.", "Ise yaad rakhkar ye karna.",
                      "इसे याद रखकर यह करना।"})


def strip_chart_block(text: str) -> str:
    """Remove the code-written chart block from the top of a stored practice reply, so that
    no chart fact ever goes back to the model in the history. Text without a block is unchanged."""
    lines = (text or "").split("\n")
    for i, ln in enumerate(lines):
        if ln.strip() in _CLOSERS:
            if i >= 1 and lines[0].rstrip().endswith(":") and all(
                    x.startswith("- ") for x in lines[1:i]):
                return "\n".join(lines[i + 1:]).lstrip("\n")
            break
    return text


# ── the come-back line (end of every v24 / v26 practice reply) ────────────────────────────────
# Aryaman 2026-11-20: the line also says why to come back, to see what has changed with their
# problem. Worded as "what changed", never "how much better", so it promises no outcome.
COME_BACK = {
    ("en", False): "When you have done this, come back to me and tell me how you feel. "
                   "Then we will see how things are moving with your problem.",
    ("en", True): "When you have done this, come back to me and tell me how you feel. "
                  "Then we will see how things are moving with your problem.",
    ("hi-en", False): "Ye karke mere paas laut aana, aur batana ki tumhe kaisa laga. "
                      "Phir hum dekhenge ki tumhari pareshani mein kya badla.",
    ("hi-en", True): "Ye karke mere paas laut aana, aur batana ki tujhe kaisa laga. "
                     "Phir hum dekhenge ki teri pareshani mein kya badla.",
    ("hi", False): "यह करके मेरे पास लौट आना, और बताना कि तुम्हें कैसा लगा। "
                   "फिर हम देखेंगे कि तुम्हारी परेशानी में क्या बदला।",
    ("hi", True): "यह करके मेरे पास लौट आना, और बताना कि तुझे कैसा लगा। "
                  "फिर हम देखेंगे कि तेरी परेशानी में क्या बदला।",
}


def come_back_line(lang: str, tu: bool = False) -> str:
    return COME_BACK[(lang if lang in LANGS else "en", bool(tu))]


# ── c_birth texts (v2 section 6 and v4 section 3) ─────────────────────────────────────────────
# Kind -> language -> body. {name} lead is added by _lead(); {date} {time} {place} are filled in.
_BIRTH_BODY = {
    "ask": {
        "en": "you were born on {date} at {time} in {place}. Is this right?",
        "hi-en": "aapka janm {date}, {time}, {place}. Kya ye sahi hai?",
        "hi": "आपका जन्म {date}, {time}, {place} में हुआ। क्या यह सही है?",
    },
    "recheck": {
        "en": "Done. {name}you were born on {date} at {time} in {place}. Is this right now?",
        "hi-en": "Theek hai. {name}aapka janm {date}, {time}, {place}. Ab sahi hai?",
        "hi": "ठीक है। {name}आपका जन्म {date}, {time}, {place} में हुआ। अब सही है?",
    },
    "fix": {
        "en": "No problem. Type the right one: date, time or place.",
        "hi-en": "Koi baat nahi. Jo galat hai, sahi likh dijiye: tarikh, samay ya jagah.",
        "hi": "कोई बात नहीं। जो गलत है, सही लिख दीजिए: तारीख, समय या जगह।",
    },
    # Panel test 2026-10-27 (per Aryaman's test, wording needs his approval): part of the answer was
    # read, so ask only for what is still missing; or nothing could be read, so show the format.
    "need": {
        "en": "Thank you. Now write {missing}.",
        "hi-en": "Shukriya. Ab {missing} likh dijiye.",
        "hi": "धन्यवाद। अब {missing} लिख दीजिए।",
    },
    "unread": {
        "en": "I could not read that. Write it like this: 14 June 1996, 6:40 AM, Delhi.",
        "hi-en": "Ye samajh nahi aaya. Aise likhiye: 14 June 1996, subah 6:40, Delhi.",
        "hi": "यह समझ नहीं आया। ऐसे लिखिए: 14 जून 1996, सुबह 6:40, दिल्ली।",
    },
    "collect_date": {
        "en": "you were born on {date}. At what time, and in which town or city? "
              "If you don't know the time, just write the place.",
        "hi-en": "aapka janm {date} ko hua. Kis samay aur kis jagah? "
                 "Agar samay nahi pata, to bas jagah likh dijiye.",
        "hi": "आपका जन्म {date} को हुआ। किस समय और किस जगह? अगर समय नहीं पता, तो बस जगह लिख दीजिए।",
    },
    # Nothing known (written by the executor, same shape as collect_date): needs approval.
    "collect_none": {
        "en": "when and where were you born? Write the date, the time and the town or city. "
              "If you don't know the time, just the date and the place.",
        "hi-en": "aapka janm kab aur kahan hua? Tarikh, samay aur jagah likh dijiye. "
                 "Agar samay nahi pata, to bas tarikh aur jagah.",
        "hi": "आपका जन्म कब और कहाँ हुआ? तारीख, समय और जगह लिख दीजिए। "
              "अगर समय नहीं पता, तो बस तारीख और जगह।",
    },
}
_MONTHS_EN = ("January", "February", "March", "April", "May", "June", "July", "August", "September",
              "October", "November", "December")
_MONTHS_DEV = ("जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर",
               "नवंबर", "दिसंबर")


def format_date(iso: str, lang: str) -> str:
    try:
        d = _date.fromisoformat(iso)
    except (TypeError, ValueError):
        return iso or ""
    month = (_MONTHS_DEV if lang == "hi" else _MONTHS_EN)[d.month - 1]
    return f"{d.day} {month} {d.year}"


def format_time(hhmm: str, lang: str) -> str:
    try:
        h, m = (int(x) for x in hhmm.split(":"))
    except (AttributeError, ValueError):
        return hhmm or ""
    if lang == "hi":
        part = ("सुबह" if 4 <= h < 12 else "दोपहर" if 12 <= h < 16 else "शाम" if 16 <= h < 20 else "रात")
        h12 = h % 12 or 12
        return f"{part} {h12}:{m:02d}"
    return f"{h % 12 or 12}:{m:02d} {'AM' if h < 12 else 'PM'}"


def _cap(s: str) -> str:
    return s[:1].upper() + s[1:]


_NEED_PART = {
    "en": {"date": "your date of birth", "year": "the year you were born", "time": "the time you were born",
           "place": "the town or city"},
    "hi-en": {"date": "janm ki tarikh", "year": "janm ka saal", "time": "janm ka samay", "place": "jagah"},
    "hi": {"date": "जन्म की तारीख", "year": "जन्म का साल", "time": "जन्म का समय", "place": "जगह"},
}
_NEED_AND = {"en": " and ", "hi-en": " aur ", "hi": " और "}
_NEED_TIME_TAIL = {
    "en": " If you don't know the time, just say so.",
    "hi-en": " Agar samay nahi pata, to bata dijiye.",
    "hi": " अगर समय नहीं पता, तो बता दीजिए।",
}


def birth_missing(d: dict) -> list[str]:
    """What the birth details still lack, in asking order: AM/PM, date, time, place."""
    out = ["ampm"] if d.get("ampm_pending") else []
    if not d.get("date"):
        out.append("year" if d.get("year_missing") else "date")
    if not d.get("time") and d.get("time_known") is not False and not d.get("ampm_pending"):
        out.append("time")
    if not d.get("place") or d.get("lat") is None:
        out.append("place")
    return out


_AMPM_ASK = {
    "en": "Was that {t} AM or PM?",
    "hi-en": "Ye {t} subah (AM) tha ya dopahar, shaam ya raat (PM)?",
    "hi": "यह {t} सुबह (AM) था या दोपहर, शाम या रात (PM)?",
}


def _need_text(lang: str, d: dict) -> str:
    if d.get("ampm_pending"):                    # one question at a time: AM or PM first
        return _AMPM_ASK[lang].format(t=d["ampm_pending"])
    miss = birth_missing(d) or ["date", "time", "place"]
    words = [_NEED_PART[lang][k] for k in miss]
    joined = ", ".join(words[:-1]) + _NEED_AND[lang] + words[-1] if len(words) > 1 else words[0]
    text = _BIRTH_BODY["need"][lang].format(missing=joined)
    return text + (_NEED_TIME_TAIL[lang] if "time" in miss else "")


def birth_text(kind: str, lang: str, name: str = "", details: dict | None = None) -> str:
    """The code-written c_birth reply. kind: ask / recheck / fix / collect_date / collect_none."""
    lang = lang if lang in LANGS else "en"
    d = details or {}
    if kind == "ampm":                           # its own kind so the replay knows the question (2026-10-29)
        return _AMPM_ASK[lang].format(t=d.get("ampm_pending") or "")
    if kind == "need":
        return _need_text(lang, d)
    body = _BIRTH_BODY[kind][lang]
    name = (name or "").strip()
    lead = f"{name}, " if name else ""
    body = body.format(
        name=lead if kind == "recheck" else "",
        date=format_date(d.get("date") or "", lang),
        time=format_time(d.get("time") or "", lang),
        place=d.get("place") or "",
    )
    if kind == "recheck":
        if not name:                     # "Done. You were born ..." / "Theek hai. Aapka janm ..."
            head, _, rest = body.partition(". ")
            return f"{head}. {_cap(rest)}"
        return body
    if kind in ("fix", "unread"):
        return body
    return f"{name}, {body}" if name else _cap(body)


# ── reading what the user types ───────────────────────────────────────────────────────────────
_DEV_DIGITS = str.maketrans("०१२३४५६७८९", "0123456789")
_MONTH_WORDS = {
    "jan": 1, "january": 1, "feb": 2, "february": 2, "mar": 3, "march": 3, "apr": 4, "april": 4, "may": 5,
    "jun": 6, "june": 6, "jul": 7, "july": 7, "aug": 8, "august": 8, "sep": 9, "sept": 9, "september": 9,
    "oct": 10, "october": 10, "nov": 11, "november": 11, "dec": 12, "december": 12,
    "जनवरी": 1, "फरवरी": 2, "फ़रवरी": 2, "मार्च": 3, "अप्रैल": 4, "मई": 5, "जून": 6, "जुलाई": 7, "अगस्त": 8,
    "सितंबर": 9, "सितम्बर": 9, "अक्टूबर": 10, "अक्तूबर": 10, "नवंबर": 11, "नवम्बर": 11, "दिसंबर": 12,
    "दिसम्बर": 12,
}
_MW = "|".join(sorted((re.escape(k) for k in _MONTH_WORDS), key=len, reverse=True))
_DATE_ISO = re.compile(r"(?<!\d)(\d{4})-(\d{1,2})-(\d{1,2})(?!\d)")
_DATE_NUM = re.compile(r"(?<!\d)(\d{1,2})\s*[/\-.]\s*(\d{1,2})\s*[/\-.]\s*(\d{4})(?!\d)")
_DATE_DMY = re.compile(rf"(?<![\d.])(\d{{1,2}})\s*(?:st|nd|rd|th|को)?\s*(?:of\s+)?({_MW})[a-z]*\.?,?\s*(\d{{4}})(?!\d)",
                       re.IGNORECASE)
_DATE_MDY = re.compile(rf"({_MW})[a-z]*\.?\s+(\d{{1,2}})\s*(?:st|nd|rd|th)?,?\s+(\d{{4}})(?!\d)", re.IGNORECASE)
# A day and month with the year somewhere else ("jaipur, 1996, 7:10 14th june") or in another message.
_DM = re.compile(rf"(?<![\d.:])(\d{{1,2}})\s*(?:st|nd|rd|th|को)?\s*(?:of\s+)?({_MW})[a-z]*\.?(?![a-zऀ-ॿ])", re.IGNORECASE)
_MD = re.compile(rf"(?<![a-zऀ-ॿ])({_MW})[a-z]*\.?\s+(\d{{1,2}})\s*(?:st|nd|rd|th)?(?![\d:.])", re.IGNORECASE)
_YEAR = re.compile(r"(?<![\d:.])(19\d{2}|20\d{2})(?![\d:])")

_DAYPART = r"subah|subha|savere|morning|dopahar|dophar|afternoon|shaam|sham|evening|raat|rat|night|सुबह|सवेरे|दोपहर|शाम|रात"
_T_CLOCK = re.compile(r"(?<![\d:.])(\d{1,2})\s*[:.]\s*(\d{2})(?!\d)\s*(am|pm|a\.m\.|p\.m\.)?", re.IGNORECASE)
_T_AMPM = re.compile(r"(?<![\d:.])(\d{1,2})\s*(am|pm|a\.m\.|p\.m\.)(?![a-z])", re.IGNORECASE)
_T_DAYPART_FIRST = re.compile(rf"\b({_DAYPART})\s*(?:ko\s*|ke\s*)?(\d{{1,2}})(?:\s*[:.]\s*(\d{{2}}))?(?!\d)|"
                              rf"({_DAYPART})\s*(?:ko\s*|ke\s*)?(\d{{1,2}})(?:\s*[:.]\s*(\d{{2}}))?(?!\d)",
                              re.IGNORECASE)
_T_BAJE = re.compile(rf"(?<![\d:.])(\d{{1,2}})(?:\s*[:.]\s*(\d{{2}}))?\s*(?:baje|bje|bajey|बजे)(?:\s*({_DAYPART}))?",
                     re.IGNORECASE)
_DAYPART_ROOT = {"subah": "am", "subha": "am", "savere": "am", "morning": "am", "सुबह": "am", "सवेरे": "am",
                 "dopahar": "noon", "dophar": "noon", "afternoon": "noon", "दोपहर": "noon",
                 "shaam": "pm", "sham": "pm", "evening": "pm", "शाम": "pm",
                 "raat": "night", "rat": "night", "night": "night", "रात": "night"}


def _to_24(h: int, part: str | None) -> int:
    """Hour on a 12-hour clock plus a part of the day -> 24-hour hour. No part: as written."""
    if part == "am":
        return 0 if h == 12 else h
    if part == "pm":
        return h if h >= 12 else h + 12
    if part == "noon":
        return h if h in (10, 11, 12) else (h + 12 if h < 10 else h)
    if part == "night":
        return 0 if h == 12 else (h + 12 if 6 <= h <= 11 else h)
    return h


def parse_date(text: str) -> tuple[str, tuple[int, int]] | None:
    """A date of birth written as 14 June 1996, 14/06/1996, 1996-06-14, June 14 1996 (also
    Hindi months and digits). Returns (YYYY-MM-DD, span in the text), or None. Needs a 4-digit year."""
    t = (text or "").translate(_DEV_DIGITS)
    cands = []
    for m in _DATE_ISO.finditer(t):
        cands.append((m, int(m.group(1)), int(m.group(2)), int(m.group(3))))
    for m in _DATE_NUM.finditer(t):
        d, mo, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
        if mo > 12 >= d:
            d, mo = mo, d                    # 10/25/1990 written the US way
        cands.append((m, y, mo, d))
    for m in _DATE_DMY.finditer(t):
        cands.append((m, int(m.group(3)), _MONTH_WORDS.get(m.group(2).lower(), 0), int(m.group(1))))
    for m in _DATE_MDY.finditer(t):
        cands.append((m, int(m.group(3)), _MONTH_WORDS.get(m.group(1).lower(), 0), int(m.group(2))))
    for m, y, mo, d in sorted(cands, key=lambda c: c[0].start()):
        try:
            iso = _date(y, mo, d)
        except ValueError:
            continue
        if 1900 <= iso.year <= _date.today().year:
            return iso.isoformat(), m.span()
    dm, y = parse_day_month(t), parse_year(t)
    if dm and y:
        try:
            return _date(y[0], dm[0], dm[1]).isoformat(), dm[2]
        except ValueError:
            return None
    return None


def parse_day_month(text: str) -> tuple[int, int, tuple[int, int]] | None:
    """A day and a month word with no year next to them ("5th sept", "june 14"): (month, day, span)."""
    t = (text or "").translate(_DEV_DIGITS)
    hits = [(m.start(), _MONTH_WORDS.get(m.group(2).lower(), 0), int(m.group(1)), m.span()) for m in _DM.finditer(t)]
    hits += [(m.start(), _MONTH_WORDS.get(m.group(1).lower(), 0), int(m.group(2)), m.span()) for m in _MD.finditer(t)]
    for _s, mo, d, span in sorted(hits):
        if 1 <= mo <= 12 and 1 <= d <= 31:
            return mo, d, span
    return None


def parse_year(text: str) -> tuple[int, tuple[int, int]] | None:
    """A birth year on its own (1900 to this year): (year, span)."""
    for m in _YEAR.finditer((text or "").translate(_DEV_DIGITS)):
        if 1900 <= int(m.group(1)) <= _date.today().year:
            return int(m.group(1)), m.span()
    return None


def parse_time(text: str) -> tuple[str, tuple[int, int]] | None:
    """A time of birth: 6:40, 6:40 pm, 20:15, 9 baje, subah 8, 8 pm, शाम 7 बजे. Returns ("HH:MM", span).
    A bare "9 baje" is read as written (9:00 AM); parse_birth asks AM or PM for those."""
    hit = _time_hit(text)
    if not hit:
        return None
    h, mi, part, span = hit
    h24 = _to_24(h, part) if h <= 12 else h
    return f"{h24:02d}:{mi:02d}", span


def time_needs_ampm(text: str) -> str | None:
    """The time as written ("8:05") when it is 1 to 12 with no AM/PM and no part of the day, else None.
    (Aryaman 2026-10-27: ask AM or PM instead of guessing.)"""
    hit = _time_hit(text)
    if not hit:
        return None
    h, mi, part, _span = hit
    return f"{h}:{mi:02d}" if part is None and 1 <= h <= 12 else None


_AMPM_WORD = re.compile(rf"(?<![a-z])(am|pm|a\.m\.?|p\.m\.?)(?![a-z])|({_DAYPART})", re.IGNORECASE)


def parse_day_part(text: str) -> str | None:
    """An AM/PM answer with no time in it: "am", "PM", "subah", "raat", "evening" -> am / pm / noon / night."""
    m = _AMPM_WORD.search(text or "")
    if not m:
        return None
    if m.group(1):
        return "am" if m.group(1).lower().startswith("a") else "pm"
    return _DAYPART_ROOT.get(m.group(2).lower())


def ampm_to_24(written: str, part: str) -> str | None:
    """ "8:05" + "pm" -> "20:05"."""
    try:
        h, mi = (int(x) for x in written.split(":"))
    except ValueError:
        return None
    return f"{_to_24(h, part):02d}:{mi:02d}"


def _time_hit(text: str) -> tuple[int, int, str | None, tuple[int, int]] | None:
    t = (text or "").translate(_DEV_DIGITS)
    dm = parse_date(t)
    if dm:                                   # "14.06.1996" must not read as 4:10
        t = t[:dm[1][0]] + " " * (dm[1][1] - dm[1][0]) + t[dm[1][1]:]
    hit = None
    m = _T_CLOCK.search(t)
    if m:
        h, mi = int(m.group(1)), int(m.group(2))
        ap = (m.group(3) or "").lower().replace(".", "")
        part = ap or None
        if not part:
            dp = re.search(rf"({_DAYPART})", t[max(0, m.start() - 12):m.end() + 12], re.IGNORECASE)
            part = _DAYPART_ROOT.get(dp.group(1).lower()) if dp else None
        hit = (h, mi, part if h <= 12 else None, m.span())
    if not hit:
        m = _T_AMPM.search(t)
        if m:
            hit = (int(m.group(1)), 0, m.group(2).lower().replace(".", ""), m.span())
    if not hit:
        m = _T_DAYPART_FIRST.search(t)
        if m:
            g = m.groups()
            dp, h, mi = (g[0], g[1], g[2]) if g[0] else (g[3], g[4], g[5])
            hit = (int(h), int(mi or 0), _DAYPART_ROOT.get(dp.lower()), m.span())
    if not hit:
        m = _T_BAJE.search(t)
        if m:
            part = _DAYPART_ROOT.get((m.group(3) or "").lower()) if m.group(3) else None
            hit = (int(m.group(1)), int(m.group(2) or 0), part, m.span())
    if not hit:
        return None
    h, mi, part, span = hit
    if mi > 59 or h > 23 or (part in ("am", "pm") and h > 12) or (part and h == 0):
        return None
    return h, mi, part, span


_UNKNOWN_RE = re.compile(
    r"(pata|pta|malum|maloom)\s+(nahi|nhi|ni|nai|nahin)|(nahi|nhi|ni|nai|nahin)\s+(pata|pta|malum|maloom)|"
    r"don'?t\s*kn\w*|do\s+not\s+kn\w*|dunno|\bidk\b|not\s+sure|no\s+idea|unknown|don'?t\s+remem\w*|do\s+not\s+remem\w*|can'?t\s+remem\w*|"
    r"(yaad|yad)\s+(nahi|nhi|ni|nahin)|याद\s+नहीं|not\s+known|नहीं\s+पता|पता\s+नहीं|पता\s+नही|"
    r"मालूम\s+नहीं", re.IGNORECASE)
_SKIP_RE = re.compile(
    r"\b(skip|rehne\s+do|rhne\s+do|chhod\s+do|chod\s+do|chodo|chhodo|nahi\s+batana|nahi\s+bata+unga|"
    r"mat\s+pu+cho|dont\s+want|don'?t\s+want|not\s+now|baad\s+mein|later|no\s+thanks)\b|छोड़ो|रहने\s+दो|"
    r"नहीं\s+बताना", re.IGNORECASE)
_WRONG_RE = re.compile(r"\b(galat|wrong|incorrect|not\s+right|sahi\s+nahi|sahi\s+nhi|ye\s+galat)\b|गलत|सही\s+नहीं",
                       re.IGNORECASE)


def says_unknown(text: str) -> bool:
    return bool(_UNKNOWN_RE.search(text or ""))


def says_skip(text: str) -> bool:
    return bool(_SKIP_RE.search(text or ""))


def says_wrong(text: str) -> bool:
    return bool(_WRONG_RE.search(text or ""))


_PLACE_STOP = frozenset((
    "mera meri mere main mai mujhe janm janam janma hua hui hue tha thi the hoon hun hu born was were i in at on "
    "ko ka ki ke mein me mei se from place jagah city shehar sheher town village gaon gaanv ye yeh is the a an and "
    "aur time samay tarikh tithi date dob birth of near no nahi nhi nahin na ni haan ha han yes sahi galat wrong "
    "theek thik correct actually sorry pata pta kya baje bje am pm subah subha shaam sham dopahar raat morning "
    "evening night my right it so but par lekin to toh bas sirf just only unknown know dont don't do not hai h ho "
    "hain district state india bharat the exact approximately around lagbhag karib "
    "ji jee ok okay bilkul zaroor sure hmm hm achha accha acha oh please plz kindly "
    "idk dunno nope idea knwo kno "
    "मेरा मेरी मेरे मैं मुझे जन्म हुआ हुई हुए था थी थे में का की के को से जगह शहर गांव गाँव समय तारीख तिथि "
    "नहीं ना हाँ हां सही गलत पता बजे सुबह शाम दोपहर रात है ये यह और बस सिर्फ भारत").split())
_PLACE_MARK = re.compile(r"\b(?:in|at|from|near)\s+([A-Za-z][A-Za-z .'\-]{1,40})", re.IGNORECASE)
_PLACE_MEIN = re.compile(r"([A-Za-zऀ-ॿ][A-Za-zऀ-ॿ .'\-]{1,40}?)\s+(?:mein|me|mei|में)\b", re.IGNORECASE)


def _place_tokens(s: str) -> list[str]:
    toks = re.findall(r"[A-Za-zऀ-ॿ][A-Za-zऀ-ॿ'\-]*", s)
    return [t for t in toks if t.lower() not in _PLACE_STOP and t.lower().rstrip(".") not in _MONTH_WORDS]


def parse_place(text: str) -> str | None:
    """A birth place named in the message (a town or city), or None. Date and time are cut out first;
    the geocoder decides whether the name is a real place."""
    t = (text or "").translate(_DEV_DIGITS)
    for fn in (parse_date, parse_time):
        r = fn(t)
        if r:
            t = t[:r[1][0]] + " " + t[r[1][1]:]
    dm = parse_day_month(t)
    if dm:
        t = t[:dm[2][0]] + " " + t[dm[2][1]:]
    t = re.sub(r"\d+(?:st|nd|rd|th)?", " ", t, flags=re.IGNORECASE)
    for rx in (_PLACE_MARK, _PLACE_MEIN):
        m = rx.search(t)
        if m:
            toks = _place_tokens(m.group(1))
            if 1 <= len(toks) <= 4:
                return " ".join(toks).title() if toks[0].isascii() else " ".join(toks)
    toks = _place_tokens(t)
    if 1 <= len(toks) <= 4:
        return " ".join(toks).title() if toks[0].isascii() else " ".join(toks)
    return None


def parse_birth(text: str) -> dict:
    """Everything this message says about the birth: {date, time, place_text, unknown_time}."""
    out: dict = {}
    d = parse_date(text)
    if d:
        out["date"] = d[0]
    else:                                    # half a date: the other half may come in another message
        dm, y = parse_day_month(text), parse_year(text)
        if dm:
            out["day_month"] = (dm[0], dm[1])
        if y:
            out["year"] = y[0]
    t = parse_time(text)
    if t and time_needs_ampm(text):
        out["time_ampm"] = time_needs_ampm(text)   # "8:05": ask AM or PM
    elif t:
        out["time"] = t[0]
    else:
        dp = parse_day_part(text)
        if dp:
            out["day_part"] = dp                   # the answer to "AM or PM?"
    p = parse_place(text)
    if p:
        out["place_text"] = p
    if says_unknown(text) and "time" not in out:
        out["unknown_time"] = True
    return out
