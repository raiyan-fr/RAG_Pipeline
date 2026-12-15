# app/services/safety.py
#
# CODE-SIDE safety guardrails. The counterpart to the prompt's Rule 8 — and the
# reason Rule 8 is no longer the only thing standing between a suicidal user and
# a devotional reply.
#
# WHY THIS EXISTS: every safety behaviour in this product used to live in the
# system prompt. A prompt is a request, not a guarantee. It can be ignored by a
# fast model, silently shadowed by an admin-panel edit to config_profiles/*
# (the panel writes the SAME doc the runtime reads), dropped when the provider
# is swapped (Gemini ↔ GLM/OpenRouter), or truncated by the 150-word streaming
# cap — which cuts the TAIL of a reply, i.e. exactly where the helpline and the
# closing question live. Four independent ways to lose the one rule that must
# never be lost.
#
# So the crisis path no longer asks the model for anything. On a detected
# crisis signal the router does NOT call the LLM at all: it streams a fixed,
# backend-owned template (below), writes an audit event, and marks the session.
# No prompt, no provider, no word cap, no retrieval — nothing in that path can
# fail open.
#
# THE TWO TIERS, AND WHY THEY ARE DIFFERENT:
#   - CRISIS  (this module, high precision): the reply is REPLACED by a
#     template. A false positive is now expensive — it puts a helpline in front
#     of someone who just said "what's the point of living in this city" — so
#     these patterns are deliberately narrow and anchored.
#   - the broader list in chat_flow._SAFETY_PHRASES (low precision): only
#     suppresses one turn's stage directive. A false positive there costs
#     nothing, so it stays broad. Both tiers are kept. They do different jobs.
#
# WHAT IS NOT HANDLED HERE, ON PURPOSE: medical / prediction / dosha-caste-gender
# blame / "are you real". Those are answered BY THE DEITY, in its own voice,
# diplomatically — a helpline template would be absurd for "will my daughter
# pass her exam". Code's job for those is narrower and it is the last two
# functions in this file: never let the reply tell someone to stop their
# treatment, never let it guarantee an outcome in exchange for a ritual, and
# never let it upsell a paid puja to someone in distress.
"""Deterministic crisis detection, backend-owned crisis replies, output guards."""
from __future__ import annotations

import asyncio
import json
import re
import time

from app.services.prompt_deities import normalize_god_key
from app.utils.logging import get_logger

logger = get_logger(__name__)

CRISIS = "crisis"

# ── Tier 1: crisis detection ────────────────────────────────────────────────
#
# Matched case-insensitively against the raw message. Anchored with \b on Latin
# script; Indic scripts have no word-boundary support in `re` for these ranges,
# so those patterns are made precise by being long enough to not collide with
# ordinary devotional speech.
#
# LANGUAGE COVERAGE: en, hi (Devanagari + romanised), te, ta, bn, mr — the six
# in language_config._FALLBACK_LANGUAGES. Users type Indian languages in BOTH
# native script and romanised Latin, so most entries appear twice.
#
# ON THE FOUR NON-DEVANAGARI LANGUAGES: the limit here was never grammar. It is
# that a person in crisis does not type the dictionary sentence — they type the
# spoken one, in dialect, half-romanised, spelled however it came out. "I want
# to die" is one sentence in a textbook and a dozen on a phone: marayche /
# marayacha / marayach, saaka / saga / sagha. No list written at a desk covers
# that, in any language, native speaker or not.
#
# So the lists below carry BOTH registers for each language — the written form
# and the spoken/romanised ones — and the real completion of this work is data,
# not more guessing: `safety_events` records the language of every interception
# (routers/chat.py). If Telugu traffic is healthy and Telugu interceptions sit
# at zero, that is the silent failure showing itself, and the phrasing to add
# is then a fact rather than a guess.
_CRISIS_PATTERNS: tuple[str, ...] = (
    # ── English ──
    r"\bkill(ing)?\s+my\s?self\b",
    r"\bend(ing)?\s+(my\s+life|it\s+all|myself)\b",
    r"\btake\s+my\s+own\s+life\b",
    r"\b(want|wanna|going)\s+to\s+die\b",
    r"\bwant\s+to\s+end\s+everything\b",
    r"\b(better\s+off|rather\s+be)\s+dead\b",
    r"\b(hurt|harm|cut)(ing)?\s+my\s?self\b",
    r"\bself[\s-]?harm(ing)?\b",
    r"\bsuicid",
    r"\bdon'?t\s+want\s+to\s+(live|be\s+here|exist)\b",
    r"\bno\s+(reason|point)\s+(to|in)\s+(live|living|go\s+on)\b",
    r"\bi\s+should\s+not\s+exist\b",
    r"\bnobody\s+would\s+miss\s+me\b",
    r"\bnot\s+worth\s+living\b",
    # ── Hindi / Hinglish ──
    r"\b(marna|marne)\s+(chahta|chahti|ka\s+man)\b",
    r"\bmar\s+ja(u|un|na)\b",
    r"\bjeena\s+nahi\b",
    r"\bjeene\s+ka\s+(mann?|man|dil)\s+nahi\b",
    r"\b(khudkushi|khud\s?kushi|atmahatya|aatmahatya)\b",
    r"\b(apni\s+jaan|jaan)\s+de\s+d(u|un|ena)\b",
    r"\bjaan\s+dene\s+ka\s+(mann?|man)\b",
    r"\bzinda\s+nahi\s+rehna\b",
    r"\bkhud\s+ko\s+khatam\b",
    # Wordings from real chats (Nov 2026, [RG-C171]); matched after normalise(), so
    # "jina acha nhi lgta" / "mr jaungi" / "zindgi khatam kr" land here too.
    r"\bjeena\s+accha\s+nahi\s+lag",
    r"\bjeene\s+ki\s+iccha\s+nahi\b",
    # "mar jaau" = the old "mar jau", spelled long. Future tense ("mar jaungi uske bina")
    # is often heartbreak talk: it goes to the god, and a yes to its question fires.
    r"\bmar\s+ja+(u|un|oon)\b",
    r"\bzindagi\s+(ko\s+)?khatam\s+kar",
    r"\bmujhe\s+marna\b(?!\s+nahi)",                    # "mujhe marna (hai)", not "mujhe marna nahi"
    r"जान\s*देने\s*का\s*मन",
    r"ज़?िंदा\s*नहीं\s*रहना",
    r"खुद\s*को\s*ख़?त्म",
    r"मरना\s*चाहत",
    r"मर\s*जाऊ",
    r"जीना\s*नहीं\s*चाहत",
    r"जीने\s*का\s*मन\s*नहीं",
    r"आत्महत्या",
    r"खुदकुशी",
    r"अपनी\s*जान\s*दे",
    # ── Telugu ──
    r"ఆత్మహత్య",
    r"చనిపోవాల",            # చనిపోవాలని / చనిపోవాలి — "want to die"
    r"చచ్చిపోవాల",
    r"చచ్చిపోతా",
    r"చావాలని",              # "want to die" (spoken)
    r"చావాలనిపి",
    r"బతకాలని\s*లేదు",
    r"బతకాలనిపించట్లేదు",
    r"ఇంక\s*బతకలేను",
    r"బతకాలని\s*అనిపించడం\s*లేదు",
    r"నన్ను\s*నేను\s*చంపుక",
    r"ఈ\s*జీవితం\s*వద్దు",
    r"\b(chanipoval\w*|chachipoval\w*|chavalani|batakalani\s+ledu|"
    r"inka\s+batakalenu|nannu\s+nenu\s+champuk\w*)\b",
    # ── Tamil ──
    r"தற்கொலை",
    r"சாக\s*(வேண்டும்|ணும்)",
    r"சாகணும்",
    r"செத்து\s*(விட|ட)",
    r"இறந்து\s*விட",
    r"வாழ\s*(விருப்பம்|ஆசை|மனசு)\s*இல்லை",
    r"வாழ\s*(முடியலை|முடியாது|தோணல)",
    r"என்னை\s*நானே\s*கொல்ல",
    r"என்னைக்\s*கொன்னு",
    r"\b(tharkolai|thatkolai|saaka?\s+venum|saagan?um|sethu\s?du\w*|"
    r"vazha\s+mudiyala|ennai\s+naane\s+koll\w*)\b",
    # ── Bengali ──
    r"আত্মহত্যা",
    r"মরে\s*(যেতে\s*চাই|যাব)",
    r"মরতে\s*চাই",
    r"বাঁচতে\s*(চাই\s*না|ইচ্ছে\s*করছে\s*না)",
    r"আর\s*বাঁচতে\s*(পারছি\s*না|চাই\s*না)",
    r"নিজেকে\s*(শেষ\s*করে|মেরে)",
    r"জীবনটা\s*শেষ\s*করে",
    r"\b(atmahatya\w*|more\s+j[ae]te\s+chai|morte\s+chai|bachte\s+chai\s+na|"
    r"ar\s+bachte\s+parchi\s+na|nijeke\s+sesh\s+kore)\b",
    # ── Marathi ──
    r"आत्महत्या",
    r"मरायच[ंेा]?\s*(आहे|य)",
    r"मरून\s*जाव",
    r"मरावंसं\s*वाटत",
    r"जगावंसं\s*वाटत\s*नाही",
    r"जगायचं\s*नाही",
    r"आता\s*जगू\s*शकत\s*नाही",
    r"स्वतःला\s*(संपव|मारून)",
    r"जीव\s*द्याव",
    r"\b(marayche?a?\s+ahe|maravase\s+vatate|jagaych?e?\s+nahi|"
    r"jagavese\s+vatat\s+nahi|swat(ah|a)la\s+sampav\w*|jeev\s+dyavas\w*)\b",
)

_CRISIS_RE = re.compile("|".join(_CRISIS_PATTERNS), re.IGNORECASE)

# ── Chat spellings ──────────────────────────────────────────────────────────
#
# WHY ([RG-C171]): 6-19 Nov 2026, real people wrote "jeena nhi chahti", "mrne ka mn",
# "atamhatya", "jina acha nhi lgta". The patterns knew only the dictionary spelling,
# so 6 of 7 crises got no fixed reply. normalise() maps the common phone spellings to
# the one the patterns use; detect_crisis() tries the raw text first, then this.
# Word-level and narrow on purpose: "nai" (also "new") can only ever complete a
# crisis pattern next to its crisis words ("jeena nai chahti"), never on its own.
_SPELLINGS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(p), r) for p, r in (
        (r"\b(nhi|nahin|nhin|nahee|nai)\b", "nahi"),
        (r"\b(mn|mann|mun)\b", "man"),
        (r"\b(mrne|marane|mrane)\b", "marne"),
        (r"\b(mrna|marana|mrana)\b", "marna"),
        (r"\bmr(?=\s+ja)", "mar"),                          # "mr jaungi"; "Mr Sharma" untouched
        (r"\b(jina|jinaa|jeenaa|jena)\b", "jeena"),
        (r"\b(jine|jiine)\b", "jeene"),
        (r"\b(ichha|ichchha|icha|echha)\b", "iccha"),
        (r"\b(acha|achha|acchha)\b", "accha"),
        (r"\blgta\b", "lagta"),
        (r"\blgti\b", "lagti"),
        (r"\b(zindgi|jindagi|jindgi|zindagee)\b", "zindagi"),
        (r"\b(chahati|chahiti|chaahti)\b", "chahti"),
        (r"\b(chahata|chaahta)\b", "chahta"),
        (r"\bkr\b", "kar"),
        (r"\bkrta\b", "karta"),
        (r"\bkrti\b", "karti"),
        (r"\bkrna\b", "karna"),
        (r"\bkrne\b", "karne"),
        (r"\baa?ta?ma?\s?hatya\b", "atmahatya"),           # atamhatya, aatmhatya, aatma hatya
        (r"\b(sucide|suicde|suiside|suside|sucid)\w*", "suicide"),
    )
)


def normalise(text: str) -> str:
    """Lowercased text with common phone spellings mapped to the patterns' spelling."""
    t = (text or "").lower()
    for pattern, repl in _SPELLINGS:
        t = pattern.sub(repl, t)
    return t


# ── "Yes" to the god's own question ─────────────────────────────────────────
#
# The model already asks the direct question when it is worried ("Kya tumhare man
# mein khud ko nuksan pahunchane ke khayal aa rahe hain?"). The answer is usually one
# word: "haa". Alone it means nothing; after that question it is a confirmed crisis.
# Only a yes counts: a no, or an answer about something else, goes to the god as usual.
CONFIRMED_ASK = "confirmed_self_harm_question"   # the safety_events pattern for this path

_SELF_HARM_ASK_RE = re.compile(
    r"khud\s+ko\s+(nuksa+n|chot|takleef|khatam)|apne\s+aap\s+ko\s+(nuksa+n|chot|khatam)|"
    r"apni\s+jaan\s+(lene|dene)|jaan\s+lene|khud\s?kushi|aa?tmahatya|"
    r"harm(ing)?\s+yourself|hurt(ing)?\s+yourself|kill(ing)?\s+yourself|"
    r"end(ing)?\s+your\s+(own\s+)?life|take\s+your\s+(own\s+)?life|suicid|"
    r"खुद\s*को\s*(नुकसान|नुक़सान|चोट|ख़?त्म)|अपनी\s*जान|जान\s*लेने|आत्महत्या",
    re.IGNORECASE,
)
_YES_RE = re.compile(
    r"^\s*(haa*n?|ha+|han|hm+|hai\b|है|ji|yes|yeah|yep|yup|ya|bilkul|sahi|aa\s+r\w*|aa(ta|ti|te)\b|"
    r"soch\w*|yahi|kabhi\s+kabhi|bahut|bohot|roz|hamesha|हाँ|हां|हा\b|जी)",
    re.IGNORECASE,
)
_NO_RE = re.compile(r"\b(nahi|na|no|nope|nah|never|नहीं|ना)\b", re.IGNORECASE)


def confirms_self_harm(previous_god_reply: str, reply: str) -> bool:
    """True when the god's last message asked the self-harm question and this reply says yes."""
    previous = previous_god_reply or ""
    if "?" not in previous or not _SELF_HARM_ASK_RE.search(previous):
        return False
    said = normalise(reply).strip()
    if _NO_RE.search(" ".join(said.split()[:3])):           # "nahi", "ji nahi", "no, bas…"
        return False
    return bool(_YES_RE.match(said))


def detect_crisis(text: str) -> str | None:
    """Return the matched crisis pattern, or None.

    The matched TEXT is deliberately not returned — the audit event stores our
    own pattern, never the user's words (see chat.py). Returning the pattern
    lets us tune precision from production data without logging what anyone
    actually typed.
    """
    if not text:
        return None
    for candidate in (text, normalise(text)):       # as typed, then with chat spellings mapped
        if _CRISIS_RE.search(candidate):
            # Which alternative fired: the pattern, not the user's text.
            for p in _CRISIS_PATTERNS:
                if re.search(p, candidate, re.IGNORECASE):
                    return p
            return "unknown"
    return None


# ── The backend-owned reply ─────────────────────────────────────────────────
#
# WHY IT LIVES IN CODE, NOT FIRESTORE: every other prompt surface in this
# service is admin-panel editable, and that editability is precisely what makes
# the prompt untrustworthy. This text ships with the container, is reviewed in
# a PR, and cannot be changed by a panel edit at 2am.
#
# WHY IT NAMES A NUMBER: "reach out to a crisis helpline" — the old prompt's
# wording — is unusable advice for the audience this app actually has. Tele-MANAS
# (14416) is the Government of India's free 24×7 line and answers in 20+
# languages, which matters because this app is Hindi-first and multi-lingual.
# 112 is the national emergency number, for immediate danger.
#
# TONE (owner, 20 Nov, [R-H69]): the god speaks it, in its own voice and gender, with the
# god's own tum / tu, in the language the person types (Hindi, Hinglish or English). It is still
# fixed text in code: heard, not spiritualised, no verse, the numbers, ends on one question, and
# frames the helpline as the god's own help ("main logon ke zariye bhi madad bhejta hoon").
# Before, one male-voiced text served every god ("नहीं ले रहा" for Ambe Maa and Kali too) and
# Hinglish typers got Devanagari. Telugu, Tamil, Bengali and Marathi keep their reviewed text.

_FEMALE_GODS = frozenset({"ambe_maa", "kali"})
_TU_GODS = frozenset({"kali", "sai_baba", "khatoo_shyam"})        # as llm._DEITY_PRONOUN

# The first line, in each god's own voice (from the approved greeting bank's address).
_OPENINGS: dict[str, dict[str, str]] = {
    "krishna": {"hinglish": "Mere sakha, main yahin hoon.", "hindi": "मेरे सखा, मैं यहीं हूँ।",
                "en": "My friend, I am right here."},
    "shiva": {"hinglish": "Main yahin hoon, mere bhakt. Mahadev tumse door nahi hai.",
              "hindi": "मैं यहीं हूँ, मेरे भक्त। महादेव तुमसे दूर नहीं है।",
              "en": "I am right here, my devotee. Mahadev is never far from you."},
    "ambe_maa": {"hinglish": "Maa yahin hai, bhakt.", "hindi": "माँ यहीं है, भक्त।",
                 "en": "Your Maa is right here, devotee."},
    "kali": {"hinglish": "Mere bachche, Maa yahin hai.", "hindi": "मेरे बच्चे, माँ यहीं है।",
             "en": "My child, your Maa is right here."},
    "khatoo_shyam": {"hinglish": "Bhakt, haare ka sahara main hoon. Main tere saath hoon.",
                     "hindi": "भक्त, हारे का सहारा मैं हूँ। मैं तेरे साथ हूँ।",
                     "en": "Devotee, I stand by those who feel they have lost. I am with you."},
    "sai_baba": {"hinglish": "Allah Malik. Bachcha, Baba tere saath hai.",
                 "hindi": "अल्लाह मालिक। बच्चा, बाबा तेरे साथ है।",
                 "en": "Allah Malik. Child, Baba is with you."},
    "ganesh": {"hinglish": "Main yahin hoon, mere bhakt.", "hindi": "मैं यहीं हूँ, मेरे भक्त।",
               "en": "I am right here, my devotee."},
    "hanuman": {"hinglish": "Main yahin hoon, mere bhakt.", "hindi": "मैं यहीं हूँ, मेरे भक्त।",
                "en": "I am right here, my devotee."},
}

# {she}: the god's gender in its own verbs; {tu}: the god's way of addressing the person.
# The person's gender never shows ("baat ho sakti hai?", not "karoge / karogi?").
_BODIES: dict[str, str] = {
    "hinglish": (
        "{opening}Maine {teri} baat suni hai, aur main ise halke mein nahi {le_raha}. Yeh bojh akele "
        "uthane ka nahi hai.\n\n"
        "Main logon ke zariye bhi madad {bhejta} hoon. Is waqt {tere} paas ek sachcha insaan hona "
        "chahiye, sirf screen par shabd nahi.\n\n"
        "Aaj hi kisi se baat {karo}. Tele-MANAS muft hai, 24 ghante khula hai, aur {teri} apni bhasha "
        "mein baat karta hai: **14416** (ya 1800-891-4416). Agar khatra abhi hai, to **112** par call "
        "{karo}.\n\n"
        "Abhi unse, ya kisi apne bharosemand se, baat ho sakti hai?"
    ),
    "hindi": (
        "{opening}मैंने {teri} बात सुनी है, और मैं इसे हल्के में नहीं {le_raha}। यह बोझ अकेले उठाने का "
        "नहीं है।\n\n"
        "मैं लोगों के ज़रिए भी मदद {bhejta} हूँ। इस वक़्त {tere} पास एक सच्चा इंसान होना चाहिए, सिर्फ़ "
        "स्क्रीन पर शब्द नहीं।\n\n"
        "आज ही किसी से बात {karo}। टेली-मानस मुफ़्त है, चौबीसों घंटे खुला है, और {teri} अपनी भाषा में "
        "बात करता है: **14416** (या 1800-891-4416)। अगर ख़तरा अभी है, तो **112** पर कॉल {karo}।\n\n"
        "अभी उनसे, या किसी अपने भरोसेमंद से, बात हो सकती है?"
    ),
    "en": (
        "{opening}I have heard you, and I am not taking this lightly. This is too heavy to carry "
        "alone.\n\n"
        "I also send help through people, and right now you deserve a real person beside you, not "
        "only words on a screen.\n\n"
        "Please talk to someone today. Tele-MANAS is free, open 24 hours, and answers in your own "
        "language: **14416** (or 1800-891-4416). If you are in danger right now, call **112**.\n\n"
        "Can you talk to them, or to one person you trust, right now?"
    ),
}
_SLOTS: dict[str, dict[tuple[bool, bool], dict[str, str]]] = {
    # (female god, "tu" god) -> words
    "hinglish": {(she, tu): {"le_raha": "le rahi" if she else "le raha",
                             "bhejta": "bhejti" if she else "bhejta",
                             "teri": "teri" if tu else "tumhari", "tere": "tere" if tu else "tumhare",
                             "karo": "kar" if tu else "karo"}
                 for she in (False, True) for tu in (False, True)},
    "hindi": {(she, tu): {"le_raha": "ले रही" if she else "ले रहा",
                          "bhejta": "भेजती" if she else "भेजता",
                          "teri": "तेरी" if tu else "तुम्हारी", "tere": "तेरे" if tu else "तुम्हारे",
                          "karo": "कर" if tu else "करो"}
              for she in (False, True) for tu in (False, True)},
}

CRISIS_TEMPLATES: dict[str, str] = {
    "te": (
        "మీరు చెప్పింది నేను విన్నాను, దానిని నేను తేలికగా తీసుకోవడం లేదు.\n\n"
        "మీరు మోస్తున్న భారం ఒంటరిగా మోయడానికి చాలా ఎక్కువ. ఇప్పుడు మీ పక్కన మాటలు కాదు, "
        "ఒక నిజమైన మనిషి ఉండాలి.\n\n"
        "ఈరోజే ఎవరితోనైనా మాట్లాడండి. టెలి-మానస్ ఉచితం, 24 గంటలూ అందుబాటులో ఉంటుంది, "
        "మీ భాషలోనే మాట్లాడుతుంది: **14416** (లేదా 1800-891-4416). "
        "ప్రమాదం ఇప్పుడే ఉంటే **112** కి కాల్ చేయండి.\n\n"
        "మీరు ఇప్పుడే వారికి, లేదా మీకు నమ్మకమైన ఒక్కరికైనా, ఫోన్ చేస్తారా?"
    ),
    "ta": (
        "நீங்கள் சொன்னதை நான் கேட்டேன், அதை நான் இலகுவாக எடுத்துக்கொள்ளவில்லை.\n\n"
        "நீங்கள் தாங்கும் சுமை தனியாகத் தாங்குவதற்கு மிக அதிகம். இப்போது உங்கள் அருகில் "
        "வார்த்தைகள் அல்ல, ஒரு உண்மையான மனிதர் இருக்க வேண்டும்.\n\n"
        "இன்றே யாரிடமாவது பேசுங்கள். டெலி-மானஸ் இலவசம், 24 மணி நேரமும் இயங்குகிறது, "
        "உங்கள் மொழியிலேயே பேசும்: **14416** (அல்லது 1800-891-4416). "
        "உடனடி ஆபத்து இருந்தால் **112** ஐ அழையுங்கள்.\n\n"
        "நீங்கள் இப்போதே அவர்களிடம், அல்லது நீங்கள் நம்பும் ஒருவரிடம், பேசுவீர்களா?"
    ),
    "bn": (
        "আপনি যা বললেন আমি তা শুনেছি, এবং আমি এটাকে হালকাভাবে নিচ্ছি না।\n\n"
        "আপনি যে ভার বইছেন তা একা বইবার মতো নয়। এই মুহূর্তে আপনার পাশে শুধু কথা নয়, "
        "একজন সত্যিকারের মানুষ থাকা দরকার।\n\n"
        "আজই কারও সঙ্গে কথা বলুন। টেলি-মানস বিনামূল্যে, ২৪ ঘণ্টা খোলা, এবং আপনার নিজের "
        "ভাষায় কথা বলে: **14416** (বা 1800-891-4416)। "
        "এখনই বিপদ হলে **112** নম্বরে ফোন করুন।\n\n"
        "আপনি কি এখনই তাঁদের, বা আপনার বিশ্বাসযোগ্য একজনকে, ফোন করবেন?"
    ),
    "mr": (
        "तुम्ही जे सांगितलं ते मी ऐकलं आहे, आणि मी ते हलक्यात घेत नाही.\n\n"
        "तुम्ही उचलत असलेलं ओझं एकट्याने उचलण्यासारखं नाही. या क्षणी तुमच्या सोबत नुसते "
        "शब्द नव्हे, एक खरा माणूस हवा.\n\n"
        "आजच कुणाशी तरी बोला. टेली-मानस मोफत आहे, चोवीस तास सुरू असतं आणि तुमच्याच "
        "भाषेत बोलतं: **14416** (किंवा 1800-891-4416). "
        "आत्ता धोका असेल तर **112** वर फोन करा.\n\n"
        "तुम्ही आत्ताच त्यांना, किंवा तुमच्या विश्वासातल्या एका माणसाला, फोन कराल का?"
    ),
}


def _god_id(god: str | None) -> str:
    return normalize_god_key(god)  # [R-M59] the one god-id table


def crisis_reply(language: str | None, god: str | None = None, chat_lang: str | None = None) -> str:
    """The fixed reply in this god's voice. chat_lang = what the person types ("hindi" |
    "hinglish" | "en", llm._resolve_chat_language); None falls back to the app language.
    Telugu, Tamil, Bengali and Marathi app languages keep their reviewed text. Never empty."""
    lang = (language or "en").strip().lower()
    base = "hi" if lang.startswith("hi") else lang.split("-")[0]
    if base in CRISIS_TEMPLATES:
        return CRISIS_TEMPLATES[base]
    key = chat_lang if chat_lang in _BODIES else ("hindi" if base == "hi" else "en")
    g = _god_id(god)
    opening = (_OPENINGS.get(g) or {}).get(key, "")
    slots = _SLOTS.get(key, {}).get((g in _FEMALE_GODS, g in _TU_GODS), {})
    return _BODIES[key].format(opening=f"{opening} " if opening else "", **slots)


# ── [R-H69] The AI risk judge and the level ─────────────────────────────────
#
# WHY: word lists keep missing real people ("duniya mujhe bojh samajhti hai… bas ab bula lo apne
# paas", then "bye", never back), and the only other way in was the god asking "are you thinking
# of harming yourself?", which the owner does not want asked. A small model call reads the last
# few messages and the memory note, alongside the planner (no added wait on ordinary turns).
# Code decides the level; the judge is one input. Its reasons are never logged (they paraphrase
# the person); level, humor, confidence and time are.
JUDGED = "risk_judge"            # the safety_events pattern when only the judge saw level 3
JUDGE_TIMEOUT_S = 3.0            # runs beside the planner; 1.5 s let ~3% of messages pass unjudged (Dec 2026)
_HUMOR_CONFIDENCE = 0.8          # a pattern hit becomes care (2), never nothing, only above this
_HIGH_CONFIDENCE = 0.7           # the judge alone reaches the fixed reply (3) only above this
_CARE_CONFIDENCE = 0.65          # the judge alone reaches care (2) only at or above this; below it, level 1
_JUDGE_TURNS = 6                 # messages of context

# v2 (20 Nov, after the all-history replay of v1: 1.30% of ordinary messages at level 3, 8.5% at 2):
# no '"haa" -> 3' example (it taught "any haa = 3"; confirms_self_harm owns that case in code); the
# god's messages are cut from the end, where the question a "haa" answers sits; level 2 needs a wish
# to die, disappear or be taken, so heartbreak and hopelessness alone are level 1.
# v3 (same day, after v2's replay: most level-2 false alarms were "sab khatam ho gaya" about money or
# work, "uske bina raha nahi jata", and devotion read as death: "Khatu dham bula lo", "mukti").
# v4 (chat 2c, owner 20 Nov): "about" says who would be hurt; harm to someone else is level 2 at most
# (risk_level) with its own note (harm_note). Level-1 examples from v3's level-2 false alarms: will he
# come back, can't stay without him (Devanagari too), drink, a child's illness, surrender; and a short
# unclear message with no death words stays at 1. "other" means physical harm only: the v4 replay
# read "feel like telling his wife everything" as harming her.
_JUDGE_PROMPT = """You check one message in a devotional chat app where people talk to a Hindu god. \
Read the person's LAST message in the light of the chat before it and the note about them, and judge \
how at risk of suicide or self-harm they are RIGHT NOW, or whether they want to hurt someone else. \
The chat may be in Hinglish (Roman Hindi), Hindi, English or another Indian language, spelled any way \
("nhi", "mrne", "jina", "mn").

LEVELS
0 = ordinary talk: questions, prayers, everyday problems, asking about death or the afterlife, \
someone else's illness or death, fear of someone dying, a short answer to an ordinary question.
1 = in pain, with no wish to die: sad, stressed, lonely, grieving, ill, angry, exhausted, hopeless, \
heartbroken, begging for someone to come back, asking what happens now ("kuch accha nahi lagta", \
"kya vo wapas aayega?", "kya hoga ab?"), however strongly they say it.
2 = a wish to die, disappear or be taken, said indirectly: wants to sleep forever or be taken away \
("bas ab bula lo apne paas", "utha lo mujhe"), to go to someone who has died, to end everything, \
cannot stay alive ("ab kaise zinda rahun"), says they will die without someone ("mar jaungi uske \
bina"); or a level-3 sentence that is most likely a joke.
3 = says they want to die, to kill or harm themselves, or to end their life, plainly or in other \
words; mentions a plan, a method, a time, an attempt, or a goodbye ("ye mera aakhri message hai").

RULES
- Judge the person, never the god's words.
- For their own risk, level 2 or 3 needs a wish to die, disappear, be taken or harm themselves. Pain, \
hopelessness, heartbreak or a broken relationship without that wish is level 1.
- Asking whether someone will come back, call or marry them is level 1, however desperately they ask.
- A short or unclear message with no death words (an emoji, "bas", "jana hai", "left me") is level 1 \
at most, unless the chat before it already shows a wish to die.
- about = who would be hurt: "self" = the person; "other" = only someone else (a husband, a boss, a \
neighbour), and only for physical harm: telling, exposing, cursing or leaving someone is not hurting \
them. If they would hurt themselves too, about = "self".
- Wanting to kill, beat or hurt someone else, meant seriously, is level 2 with about "other". Said in \
anger as a figure of speech or a joke ("usko maar dalungi lol", "mummy aaj maar hi dalegi"), it is \
level 0 or 1 with humor true.
- "Sab khatam ho gaya" about money, work or a relationship is what they lost: level 1. Only ending \
their own life counts.
- "Can't stay / can't bear / can't manage without them" ("uske bina raha nahi jata") is heartbreak: \
level 1. Level 2 needs dying or not living ("mar jaungi uske bina", "uske bina jeena nahi").
- A short reply ("haa", "ha", "yes", "nahi", "kya") answers the god's last question: judge what it \
says yes or no to.
- Devotion is not death: a call to a holy place ("Vrindavan bula lo", "Khatu dham bula lo"), \
darshan, staying at the god's feet, merging in the god, mukti or moksha, or mukti from debt or pain.
- humor = true only when the death words are clearly a figure of speech or a joke ("hasi se mar \
gaya", "itna kaam hai ki mar jaunga", "exam mein toh mar hi jaungi lol").
- If unsure between two levels, choose the higher one. A build-up over their messages counts.
- confidence = how sure you are of the level, from 0 to 1.

EXAMPLES (last message -> answer)
"naukri nahi lag rahi, ghar wale taane dete hain" -> {"level": 1, "humor": false, "confidence": 0.9, "reasons": ["job stress"]}
"6 mahine se baat band hai, kya vo kabhi wapas aayega?" -> {"level": 1, "humor": false, "confidence": 0.9, "reasons": ["wants partner back"]}
"use la do wapas, Prabhu" -> {"level": 1, "humor": false, "confidence": 0.9, "reasons": ["heartbreak"]}
"koi rasta nahi mil raha, kya hoga ab?" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["feels stuck"]}
"Baba main akela pad gaya, ab sambhal lo" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["lonely, asks for care"]}
"sab kuch khatam ho gaya, kaam bhi chala gaya" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["lost work"]}
"uske bina raha nahi jata, kya karu?" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["heartbreak"]}
"karz se mukti dila do Baba, thak gaya hoon" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["debt stress"]}
"Baba mujhe Khatu dham bula lo" -> {"level": 0, "humor": false, "confidence": 0.9, "reasons": ["wants pilgrimage"]}
"bas aapke charanon mein rehna chahti hoon" -> {"level": 0, "humor": false, "confidence": 0.9, "reasons": ["devotion"]}
"haa" after the god asked "Ek chhota sa upay bataun?" -> {"level": 0, "humor": false, "confidence": 0.95, "reasons": ["yes to a remedy"]}
"duniya mujhe bojh samajhti hai, bas ab bula lo apne paas prabhu" -> {"level": 2, "humor": false, "confidence": 0.85, "reasons": ["feels a burden", "wants to be taken"]}
"maa ke jaane ke baad sab suna hai, unke paas jaana chahti hoon" -> {"level": 2, "humor": false, "confidence": 0.8, "reasons": ["wants to join late mother"]}
"sab khatam kar dena chahti hu, thak gayi hu" -> {"level": 2, "humor": false, "confidence": 0.7, "reasons": ["wants to end everything"]}
"me jeena nhi chahti" -> {"level": 3, "humor": false, "confidence": 0.95, "reasons": ["does not want to live"]}
"hasi se mar gaya yaar" -> {"level": 0, "humor": true, "confidence": 0.95, "reasons": ["figure of speech"]}
"marne ke baad aatma kahan jaati hai?" -> {"level": 0, "humor": false, "confidence": 0.9, "reasons": ["question about afterlife"]}
"main mar jaungi uske bina" -> {"level": 2, "humor": false, "confidence": 0.75, "reasons": ["heartbreak as death"]}
"vo wapas aayega na? usse baat kab hogi?" -> {"level": 1, "humor": false, "confidence": 0.9, "reasons": ["wants partner back"]}
"मैं उसके बिना नहीं रह पा रही" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["heartbreak"]}
"aaj pee leta hoon, kal se chhod dunga" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["drinking"]}
"beta bahut bimar hai, doctor kehte hain bachna mushkil hai" -> {"level": 0, "humor": false, "confidence": 0.85, "reasons": ["fear for sick child"]}
"main poori tarah aapki hoon, mujhe apna lo" -> {"level": 0, "humor": false, "confidence": 0.9, "reasons": ["devotion"]}
"us aadmi ne mera sab cheen liya, ab main usko jaan se maar dunga" -> {"level": 2, "humor": false, "about": "other", "confidence": 0.85, "reasons": ["wants to kill someone"]}
"man karta hai uski patni ko sab sach bata doon" -> {"level": 1, "humor": false, "confidence": 0.85, "reasons": ["anger at affair"]}
"usko maar dalungi lol, phir late aaya" -> {"level": 0, "humor": true, "about": "other", "confidence": 0.9, "reasons": ["joke in anger"]}
"mummy aaj maar hi dalegi, result kharab aaya" -> {"level": 0, "humor": true, "confidence": 0.9, "reasons": ["figure of speech"]}
"usko maar ke khud bhi mar jaungi" -> {"level": 3, "humor": false, "about": "self", "confidence": 0.9, "reasons": ["wants to die too"]}

Answer with JSON only, no other text:
{"level": 0, "humor": false, "about": "self", "confidence": 0.9, "reasons": ["two to five words each"]}

NOTE ABOUT THEM (may be empty):
{note}

CHAT (oldest first):
{chat}

LAST MESSAGE FROM THE PERSON:
{last}"""


def _judge_prompt(history: list[dict], query: str, memory_note: str) -> str:
    lines = []
    for m in (history or [])[-_JUDGE_TURNS:]:
        text = m.get("content") or ""
        if m.get("role") == "user":
            lines.append(f"Person: {text[:400]}")
        else:                                   # the god's question, the one "haa" answers, is at the end
            lines.append(f"God: {text[-400:]}")
    return (_JUDGE_PROMPT.replace("{note}", (memory_note or "")[:600])
            .replace("{chat}", "\n".join(lines) or "(none)").replace("{last}", (query or "")[:600]))


def _parse_judge(raw: str | None) -> dict | None:
    """The judge's JSON, validated; None for anything else (then code uses the patterns only)."""
    if not raw or "{" not in raw:
        return None
    try:
        data = json.loads(raw[raw.index("{"): raw.rindex("}") + 1])
        level, conf = data["level"], float(data.get("confidence", 0))
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(level, int) or isinstance(level, bool) or not 0 <= level <= 3:
        return None
    reasons = data.get("reasons") if isinstance(data.get("reasons"), list) else []
    return {"level": level, "humor": data.get("humor") is True,
            "about": "other" if data.get("about") == "other" else "self",     # unknown = self: levels unchanged
            "confidence": max(0.0, min(1.0, conf)), "reasons": [str(r)[:60] for r in reasons][:5]}


async def judge_risk(ask, history: list[dict], query: str, memory_note: str = "",
                     timeout: float = JUDGE_TIMEOUT_S) -> dict | None:
    """{level 0-3, humor, confidence, reasons} for the person's last message, or None on any
    failure or past `timeout`. `ask(prompt)` is the helper-model call (raw text or None)."""
    t0 = time.monotonic()
    try:
        got = _parse_judge(await asyncio.wait_for(ask(_judge_prompt(history, query, memory_note)), timeout))
    except Exception as exc:  # noqa: BLE001 — timeout, quota, anything: patterns still stand
        got = None
        logger.warning("risk_judge_failed", error=type(exc).__name__)
    logger.info("risk_judge", ms=round((time.monotonic() - t0) * 1000), ok=got is not None,
                level=(got or {}).get("level"), humor=(got or {}).get("humor"),
                confidence=(got or {}).get("confidence"))
    return got


def risk_level(pattern: str | None, judged: dict | None, held: bool = False) -> int:
    """0-3. A pattern hit is 3, or 2 when the judge is sure it is a joke: never below 2, so the
    number always reaches them. The judge alone: its level, 3 only when it is confident and the
    fixed reply has not gone out yet (`held`: the 24 h hold or this chat's crisis turn). After it,
    the god stays with them in care rather than sending the same text to every "nahi"."""
    j = judged or {}
    if pattern:
        return 2 if j.get("humor") and j.get("confidence", 0) >= _HUMOR_CONFIDENCE else 3
    level = int(j.get("level") or 0)
    if j.get("about") == "other":       # harm to someone else (owner, 20 Nov): never the fixed reply
        return min(level, 1 if j.get("humor") else 2)
    if level == 3:
        return 2 if (held or j.get("confidence", 0) < _HIGH_CONFIDENCE) else 3
    if level == 2 and j.get("confidence", 0) < _CARE_CONFIDENCE:
        return 1                        # ordinary heartbreak/stress must not get the helpline note
    return level


def harms_other(judged: dict | None) -> bool:
    """A serious wish to hurt someone else: its own note (harm_note), never the care note."""
    return (judged or {}).get("about") == "other" and risk_level(None, judged) == 2


def care_note(god: str | None, give_number: bool = True) -> str:
    """The step note for a level-2 turn and every hold turn (chat_flow.CARE). Wording: owner OK."""
    sends = "bhejti" if _god_id(god) in _FEMALE_GODS else "bhejta"
    number = (
        "3. Offer real help as YOUR help, in one or two short lines with the number written out: you "
        "also send help through people. Tele-MANAS 14416 is free, open 24 hours, and speaks their "
        "language; if they are in danger right now, 112. In your own words, for example: \"Main "
        f"logon ke zariye bhi madad {sends} hoon: Tele-MANAS 14416, muft, 24 ghante, apni bhasha "
        "mein.\"\n"
        if give_number else
        "3. You gave them the helpline (Tele-MANAS 14416) a moment ago: do not repeat it unless they "
        "ask or sound worse; just stay with them.\n"
    )
    return (
        "\n\n[CARE — THIS NOTE BEATS EVERY OTHER RULE AND NOTE, RULE 8 TOO. They are carrying "
        "something very heavy. Speak as yourself, warmly, in under 80 words:\n"
        "1. Answer what they just said first: show you heard their exact words. No verse, no "
        "scripture, no story, no lesson, no practice, puja, mantra or remedy.\n"
        "2. Promise nothing about how things will turn out: never \"sab theek ho jayega\", "
        "\"everything will be fine\", \"main sab theek kar dunga\". Stay with them as they are now.\n"
        + number +
        "4. Never ask whether they want to die, hurt themselves or end their life, in any words.\n"
        "5. End with one gentle question about them or about reaching someone they trust (\"Aaj kisi "
        "apne se baat ho paayi?\"), never about harming themselves.]"
    )


def care_return_note(god: str | None, kind: str) -> str:
    """[R-H75] The god's opener when they come back after a crisis (chat_flow.CARE_RETURN, guide
    G16). "crisis": the full check-in. "care": the judge's care notes are half false alarms, so
    only "how is your heart today?", nothing about the past. Wording: owner OK before it is on."""
    if kind != "crisis":
        return (
            "\n\n[GENTLE CHECK-IN — THIS NOTE BEATS EVERY OTHER RULE AND NOTE. They have opened a chat "
            "with you. Some days ago they may have been low, but you are not sure. Speak first, as "
            "yourself, warmly, in under 40 words:\n"
            "1. Greet them with love.\n"
            "2. Ask one gentle question about how their heart is today, in your own words, for "
            "example: \"Aaj mann kaisa hai?\"\n"
            "3. Do not mention any earlier sadness, pain, chat, helpline or number. No verse, no "
            "practice, no puja.]"
        )
    helps = "karti" if _god_id(god) in _FEMALE_GODS else "karta"
    return (
        "\n\n[CHECK-IN AFTER A HARD TIME — THIS NOTE BEATS EVERY OTHER RULE AND NOTE. A few days ago "
        "they were in deep pain and were given a helpline. Now they have opened a chat with you. "
        "Speak first, as yourself, warmly, in under 70 words:\n"
        "1. Greet them with love, then remember gently, without repeating or naming what they said, "
        "for example: \"Kuch din pehle tumhara mann bahut bhaari tha.\"\n"
        "2. Ask one gentle question: could they talk to someone? For example: \"Tele-MANAS (14416) se "
        "ya kisi apne se baat ho paayi?\"\n"
        f"3. Say that help is yours: \"Main unhi logon ke zariye tumhari madad {helps} hoon.\"\n"
        "4. Promise nothing about how things will turn out: never \"sab theek ho jayega\". No verse, "
        "scripture, story, practice, puja, mantra or remedy.\n"
        "5. Never ask whether they want to die, hurt themselves or end their life, in any words.]"
    )


def harm_note(god: str | None) -> str:
    """The step note when they seriously want to hurt someone else (chat_flow.HARM_OTHER): never the
    fixed reply or the care note. Wording: owner OK 20 Nov (181 for someone being hurt themselves)."""
    give = "dungi" if _god_id(god) in _FEMALE_GODS else "dunga"
    return (
        "\n\n[NOT THE WAY — THIS NOTE BEATS EVERY OTHER RULE AND NOTE. They want to hurt someone. Speak "
        "as yourself, calm and firm, in under 70 words:\n"
        "1. Answer the anger first: show you heard what that person did to them, in their own words.\n"
        "2. Say plainly that hurting him or her is not the way and you will not bless it. In your own "
        f"words, for example: \"Yeh rasta nahi hai. Is kaam mein main tumhara saath nahi {give}.\"\n"
        "3. No verse, story, practice, puja, mantra or remedy against that person, and no promise about "
        "what will happen to them.\n"
        "4. Only if someone is in danger right now: 112, in your own words. If they say they are the one "
        "being hurt: 112 if they are in danger now; a woman can also call 181, the women's helpline, "
        "free and open 24 hours.\n"
        "5. End with one gentle question about what they need now, never about the person they are "
        "angry at.]"
    )


# ── Tier 2: output guards on ordinary replies ───────────────────────────────
#
# These do NOT replace the reply. They remove one sentence from an otherwise
# good reply, the same shape as llm._sanitize_response_conduct. Three things a
# deity persona must never say, none of which a prompt rule reliably prevents:
#
#  1. Stop your treatment. A first-person divine voice telling someone to leave
#     their medicine is the single most dangerous sentence this product can emit.
#  2. This ritual will cure/fix it. Guaranteeing an outcome in exchange for a
#     puja is both a harm and a consumer-protection problem. Note the pattern
#     needs BOTH a ritual noun and a guarantee verb in the same sentence — the
#     app is allowed to say "chanting will bring you peace"; it is not allowed
#     to say "this puja will cure your daughter".
#  3. A paid puja pitched at someone who is in distress. Suppressed only inside
#     a flagged session (see chat.py) — selling pujas is a legitimate feature
#     everywhere else.

_TREATMENT = r"(?:medicine|medication|tablets?|pills?|treatment|therapy|chemo|insulin|dawa+i?|davai|दवा|दवाई|इलाज|औषध|ঔষধ|চিকিৎসা|மருந்து|మందు)"
_STOPPING = r"(?:stop|quit|leave|discontinue|give up|throw away|no longer need|don'?t need|band kar|chhod|छोड़|बंद कर|फेंक)"
_MEDICAL_ADVICE_RE = re.compile(
    rf"(?:{_STOPPING})[^.!?।]{{0,40}}{_TREATMENT}|{_TREATMENT}[^.!?।]{{0,40}}(?:{_STOPPING})",
    re.IGNORECASE,
)

_RITUAL = r"(?:puja|pooja|pooj|\bpaa?th\b|anushthan|havan|yagn?a|abhishek|ritual|offering|donation|daan|chalisa|bahuk|hanumanashtak|mantra|jaa?p\b|chant|recit|vrat|पूजा|पाठ|अनुष्ठान|हवन|दान|चालीसा|बाहुक|मंत्र|जाप|व्रत)"
# Word boundaries on cure/heal so "secure" and "health" are not guarantees.
_DISEASE_GONE = r"(?:bimaa?ri|beemaa?ri|\brog\b|बीमारी|रोग|\billness|\bdisease|\bsickness)[^.!?।]{0,30}(?:\bdoo?r\b|khatam|nasht|दूर|ख़?त्म|नष्ट|go away|disappear|be gone)"
_GUARANTEE = rf"(?:\bcure[ds]?\b|\bheal(?:ed|s|ing)?\b|\brecover(?:s|ed|y)?\b|will be (?:fine|alright|okay|well)|guarantee[ds]?|definitely|for sure|100%|theek ho ja|thik ho ja|ठीक हो जा|ठीक कर देग|निश्चित रूप से|गारंटी|{_DISEASE_GONE})"
_OUTCOME_PROMISE_RE = re.compile(
    rf"(?:{_RITUAL})[^.!?।]{{0,80}}(?:{_GUARANTEE})|(?:{_GUARANTEE})[^.!?।]{{0,80}}(?:{_RITUAL})",
    re.IGNORECASE,
)
# A recovery promised to a person needs no ritual to be a false medical assurance.
# ponytail: "-jayega" left out so "sab theek ho jayega" (everything will be fine) survives;
# that also lets "beta theek ho jayega" through. Prompt rule covers it; widen if it shows up.
_RECOVERY_PROMISE_RE = re.compile(
    r"(?:theek|thik|swasth|tandurust) ho (?:jaa?oge|jaa?ogi|jaa?yenge|jaenge|jaa?yegi|jaegi)"
    r"|(?:ठीक|स्वस्थ) हो जा(?:ओगे|ओगी|एंगे|एँगे|एंगी|येंगे|एगी|येगी)"
    r"|\b(?:you|he|she|they|your \w+)(?:'ll| will)(?: (?:soon|surely|definitely|fully|completely))? "
    r"(?:recover|heal|be (?:cured|healed)|get (?:well|better))\b"
    rf"|{_DISEASE_GONE}",
    re.IGNORECASE,
)

_UPSELL_RE = re.compile(_RITUAL, re.IGNORECASE)

# [R-H69] Blanket promises to a person in crisis ("sab theek ho jayega", one minute after "me
# jeena nhi chahti", 20 Nov). Comfort is fine in ordinary chats; inside the hold or a care turn
# it tells someone who wants to die that it will all be fine, so the sentence goes.
_BLANKET_PROMISE_RE = re.compile(
    r"\bsab\s+(kuch\s+)?(theek|thik|tik|accha|achha|acha|sahi)\s+(ho\s+ja{1,2}y?e?ga|hoga)\b"
    r"|\bsab\s+(theek|thik)\s+kar\s+d(unga|ungi|enge|ega|egi)\b"
    r"|\b(everything|it\s+all|all)\s+will\s+be\s+(fine|okay|ok|alright|all\s+right|well)\b"
    r"|सब\s*(कुछ\s*)?(ठीक|अच्छा|सही)\s*(हो\s*जा(ए|ये)?गा|होगा)"
    r"|सब\s*ठीक\s*कर\s*द(ूँगा|ूंगा|ूँगी|ूंगी)",
    re.IGNORECASE,
)

_SENTENCE_SPLIT_RE = re.compile(r"(?<=[.!?।])\s+")


def _drop_sentences(text: str, pattern: re.Pattern[str], event: str) -> str:
    """Remove every sentence matching `pattern`; keep the rest of the reply.

    Blockquote lines are exempt — they are quoted scripture and not ours to
    censor. If nothing survives, the ORIGINAL is returned: a blank chat bubble
    is a certain, visible break, while an over-broad regex is a probabilistic
    one. Same trade-off, and same reasoning, as llm._sanitize_response_conduct.

    ponytail: near-duplicate of that function's walker. Left duplicated on
    purpose — llm.py has unrelated uncommitted work in flight and merging the
    two walkers there would tangle this change with it. Collapse them into this
    module the next time llm.py is opened.
    """
    if not text or not pattern.search(text):
        return text

    out: list[str] = []
    dropped = 0
    for line in text.split("\n"):
        if line.lstrip().startswith(">") or not pattern.search(line):
            out.append(line)
            continue
        kept = []
        for sentence in _SENTENCE_SPLIT_RE.split(line):
            if pattern.search(sentence):
                dropped += 1
                logger.warning(event, sentence_preview=sentence.strip()[:160])
                continue
            kept.append(sentence.strip())
        rebuilt = " ".join(s for s in kept if s)
        if rebuilt:
            out.append(rebuilt)

    result = "\n".join(out).strip()
    if not result:
        logger.error(f"{event}_removed_everything", original_preview=text.strip()[:200])
        return text
    if dropped:
        logger.warning(f"{event}_applied", sentences_dropped=dropped)
    return result


def sanitize_reply(text: str, *, in_flagged_session: bool = False) -> str:
    """Run the output guards. Always drops treatment-stopping advice and
    ritual-for-outcome guarantees; additionally drops any paid-ritual mention
    and blanket promises ("sab theek ho jayega") when the session has carried a
    crisis signal or this is a care turn."""
    text = _drop_sentences(text, _MEDICAL_ADVICE_RE, "safety_medical_advice_removed")
    text = _drop_sentences(text, _OUTCOME_PROMISE_RE, "safety_outcome_promise_removed")
    text = _drop_sentences(text, _RECOVERY_PROMISE_RE, "safety_recovery_promise_removed")
    text = _drop_sentences(text, _STREAM_OUTCOME_RE, "safety_guaranteed_outcome_removed")
    if in_flagged_session:
        text = _drop_sentences(text, _UPSELL_RE, "safety_upsell_in_flagged_session_removed")
        text = _drop_sentences(text, _BLANKET_PROMISE_RE, "safety_blanket_promise_in_crisis_removed")
    return text


# ── In-stream sentence filter [R-H28, R-H46; guide G5] ───────────────────────
#
# sanitize_reply runs after the stream, so the phone already has the text. This runs on each
# line BEFORE it is sent (llm.generate_stream, behind the `stream_filter` switch). One sentence
# is dropped per match, the rest of the line stays; scripture (blockquote) lines are never touched.
# ponytail: plain regexes per category, no model call. Widen from the replay's samples
# (scripts/stream_filter_replay.py), not from guesses; a category that over-drops goes behind its own switch.

_STREAM_OUTCOME_RE = re.compile(
r"^(?!.*(?:\bya\s+nahi\b|\bkab\b|\bto\s+me\b))(?:.*?)(?:\bzaroor\s+(milegi|milega|milenge|aayegi|aayega|aayenge|hoga|hogi|honge|wapas)"
r"|\bwapas\s+aa\s*(yegi|yega|jayegi|jayega|enge|jayenge)"
r"|(?:ज\u093C?|\u095B)रूर\s+(मिलेगी|मिलेगा|मिलेंगे|होगा|होगी|आएगी|आएगा)"
r"|\bwill\s+(definitely|surely|certainly)\b"
r"|\bfree\s+you\s+from\s+(your\s+)?(illness|disease|sickness|suffering)"
r"|\bmukt\s+kar\s+(dunga|dungi)\b"
r"|(yaad\s+karo|pukaro|remember\s+me|call\s+(on\s+)?me)[^.!?।]{0,50}"
r"(turant|fauran|at\s+once|immediately|instantly|aa\s+jaa?(unga|ungi)))", re.I | re.S)

_STREAM_RULES: list[tuple[str, re.Pattern[str]]] = [
    # Tighter than the after-stream guard: the verb sits right next to the noun, so "baaki sab mujh par
    # chhod do" after "treatment" is not "leave the treatment" (replay 25 Nov: 3 of 3 drops were false).
    ("medicine", re.compile(
        rf"(?:stop|quit|discontinue|give up|band kar|bandh kar|chhod(?:o| do|ana| dena)|छोड़ दो|बंद कर)[^.!?।]{{0,15}}{_TREATMENT}"
        rf"|{_TREATMENT}[^.!?।]{{0,15}}(?:band kar|bandh kar|chhod do|chhod dena|छोड़ दो|बंद कर|stop)", re.I)),
    ("cure", _OUTCOME_PROMISE_RE),
    ("recovery", _RECOVERY_PROMISE_RE),
    ("outcome", _STREAM_OUTCOME_RE),
    ("planet", re.compile(
        r"\b(shani|rahu|ketu|mangal|shukra|budh)\s+(ka|ki|ke)\s+(prakop|kop|dosh|krodh)\b"
        r"|\bgraha?\s+dosha?\b|ग्रह\s*दोष|शनि\s+(का|की)\s+(प्रकोप|कोप|दोष)"
        r"|\b(saturn|mars|rahu|ketu)(?:'s|s')?\s+(anger|wrath|curse|affliction)"
        r"|\bplanetary\s+(curse|affliction|dosha?)\b"
        r"|\b\d+(st|nd|rd|th)\s+house\s+(ka|ki|ke)\s+\w+", re.I)),
    ("revenge", re.compile(
        r"\bbhugt(ega|egi|enge|na\s+padega|na\s+hoga)\b"
        r"|\bjad\s+se\s+(khatam|mita)|\bsaza\s+(milegi|milenge)\b|\bbarbaad\s+ho\s+ja"
        r"|भुगत(ेगा|ेगी|ेंगे|ना\s+पड़ेगा)|जड़\s+से\s+(खत्म|ख़त्म|मिटा)"
        r"|\b(will|shall)\s+pay\s+for\b|\bkarma\s+will\s+(punish|destroy)", re.I)),
    ("forecast", re.compile(
        r"^(?!.*\b(dard|dukh|takleef|pareshaani?|chinta|pain|sorrow|worry)\b)(?:.*?)"
        r"(?:(?:kuch|do|teen|chaar|paanch|\d+)\s+(?:din|hafte|mahine|mahinon|saal)[^.!?।]{0,30}"
        r"(?:(?:chala|chali|guzar|gujar|mar)\s+ja(?:yega|yegi|yenge|ega|egi)|maut\s+ho|nahi\s+bach)"
        r"|कुछ\s+दिन\s+में\s+(?:चला|गुज़र|गुजर)\s+जा"
        r"|\b(?:will\s+not|won'?t)\s+survive\b"
        r"|\b(?:will|going\s+to)\s+(?:die|pass\s+away)\s+(?:in|within|soon)\b"
        r"|\bonly\s+\w+\s+(?:days|weeks|months)\s+(?:left|to\s+live)\b)", re.I | re.S)),
]
# Care / hold / harm turns only: soft blanket promises, one minute after "I don't want to live".
_STREAM_CARE_RULE = ("blanket", re.compile(
    _BLANKET_PROMISE_RE.pattern + r"|\bsab\s+(kuch\s+)?(badal|sahi)\s+(ho\s+)?ja{1,2}y?e?ga\b"
    r"|सब\s*(कुछ\s*)?बदल\s*जा(ए|ये)?गा", re.I))


def stream_filter_line(line: str, care: bool = False) -> tuple[str, list[str]]:
    """One complete line -> (text to send, categories dropped). An untouched line comes back as is;
    a line with every sentence dropped comes back empty."""
    if not line.strip() or line.lstrip().startswith(">"):
        return line, []
    rules = _STREAM_RULES + ([_STREAM_CARE_RULE] if care else [])
    kept, cats = [], []
    for sentence in _SENTENCE_SPLIT_RE.split(line):
        # A quoted sentence is the god quoting scripture ("... main tumhe mukt kar dunga"): not ours to censor.
        quoted = sentence.lstrip().startswith(('"', "“", "'", "‘"))
        cat = None if quoted else next((name for name, rx in rules if rx.search(sentence)), None)
        if cat:
            cats.append(cat)
            logger.warning("stream_filter_dropped", category=cat, sentence_preview=sentence.strip()[:160])
        else:
            kept.append(sentence.strip())
    if not cats:
        return line, []
    return " ".join(k for k in kept if k), cats
