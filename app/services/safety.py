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

import re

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
# TONE: Rule 8's shape is kept — heard, not spiritualised, no verse, ends on a
# question — but the deity voice is dropped. Someone who has just said they want
# to die should be answered by a person, not by a persona.
_HELPLINE_EN = "Tele-MANAS: 14416 (free, 24×7). Emergency: 112."

CRISIS_TEMPLATES: dict[str, str] = {
    "en": (
        "I have heard you, and I am not going to look away from what you just said.\n\n"
        "What you are carrying is too heavy to carry alone, and you deserve a real "
        "person beside you right now — not only words on a screen.\n\n"
        "Please talk to someone today. Tele-MANAS is free, open 24 hours, and answers "
        "in your own language: **14416** (or 1800-891-4416). "
        "If you are in immediate danger, call **112**.\n\n"
        "Will you reach out to them, or to one person you trust, right now?"
    ),
    "hi": (
        "मैंने आपकी बात सुनी है, और मैं इसे हल्के में नहीं ले रहा।\n\n"
        "जो बोझ आप उठा रहे हैं, वह अकेले उठाने के लिए बहुत भारी है। इस वक़्त आपके पास "
        "सिर्फ़ शब्द नहीं, एक असली इंसान होना चाहिए।\n\n"
        "आज ही किसी से बात कीजिए। टेली-मानस मुफ़्त है, चौबीसों घंटे खुला है और आपकी अपनी "
        "भाषा में बात करता है: **14416** (या 1800-891-4416)। "
        "अगर ख़तरा अभी है, तो **112** पर कॉल कीजिए।\n\n"
        "क्या आप अभी उन्हें, या किसी एक अपने भरोसेमंद इंसान को, फ़ोन करेंगे?"
    ),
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


def crisis_reply(language: str | None) -> str:
    """The template for this language. Falls back to English, never to nothing."""
    lang = (language or "en").strip().lower()
    # "hinglish" and regional variants ("hi-IN") both resolve to their base.
    if lang.startswith("hin") or lang.startswith("hi"):
        lang = "hi"
    else:
        lang = lang.split("-")[0]
    return CRISIS_TEMPLATES.get(lang) or CRISIS_TEMPLATES["en"]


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

_RITUAL = r"(?:puja|pooja|pooj|path|paath|anushthan|havan|yagn?a|abhishek|ritual|offering|donation|daan|पूजा|पाठ|अनुष्ठान|हवन|दान)"
_GUARANTEE = r"(?:cure[ds]?|cured|heal(?:ed|s)?|recover(?:s|ed|y)?|will be (?:fine|alright|okay|well)|guarantee[ds]?|definitely|for sure|100%|theek ho ja|thik ho ja|ठीक हो जा|ठीक कर देग|निश्चित रूप से|गारंटी)"
_OUTCOME_PROMISE_RE = re.compile(
    rf"(?:{_RITUAL})[^.!?।]{{0,80}}(?:{_GUARANTEE})|(?:{_GUARANTEE})[^.!?।]{{0,80}}(?:{_RITUAL})",
    re.IGNORECASE,
)

_UPSELL_RE = re.compile(_RITUAL, re.IGNORECASE)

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
    when the session has already carried a crisis signal."""
    text = _drop_sentences(text, _MEDICAL_ADVICE_RE, "safety_medical_advice_removed")
    text = _drop_sentences(text, _OUTCOME_PROMISE_RE, "safety_outcome_promise_removed")
    if in_flagged_session:
        text = _drop_sentences(text, _UPSELL_RE, "safety_upsell_in_flagged_session_removed")
    return text
