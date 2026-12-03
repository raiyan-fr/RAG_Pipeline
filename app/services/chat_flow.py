# app/services/chat_flow.py
#
# Deterministic conversation-stage machine — code-enforced flow control.
#
# The universal prompt DESCRIBES the arc (UNDERSTAND ×3 → WISDOM → LISTEN ×2 →
# PRACTICE, then OPEN conversation -- no repeat), but it enforces it only by asking the model to count
# its own prior turns. A fast model (e.g. Flash) is unreliable at that self-count
# and drifts — it asks a 4th/5th question, teaches twice, or skips the practice.
#
# This module computes the stage for the NEXT reply DETERMINISTICALLY from the
# deity's prior replies. llm.py injects one clear directive for that stage; the
# model still writes the words, but code owns the cadence.
#
# WHAT CODE OWNS (reliable): the counting / cadence — how many understand turns,
# whether wisdom was given (verse detection), how many listens since, when the
# practice fires, and the transition to OPEN conversation after it.
# WHAT STAYS IN THE PROMPT (semantic, not decided here): SAFETY (self-harm), the
# "is this a true outpouring?" judgement, question-vs-vent. Each injected
# directive explicitly defers to the SAFETY rule.
#
# SELF-CORRECTING: the wisdom transition is anchored on the CODE-RECORDED stage
# that actually produced each reply (persisted alongside it in chat history), not
# on re-parsing the reply text. Older history rows written before stage
# persistence existed have no recorded stage; for those we fall back to
# detecting an actual verse ("> " blockquote) so in-flight conversations don't
# desync mid-cycle. See _wisdom_landed().
#
# Why not keep verse-detection as the primary signal? Khatu Shyam's KB
# deliberately has "STORY-ONLY" wisdom blocks with no verse at all (see
# prompt_deities.py) — for him, verse-presence never fires, so the machine got
# permanently stuck re-issuing WISDOM every turn (RG-H53). The recorded stage is
# the reliable signal for every deity, verse or not.
"""Deterministic UNDERSTAND→WISDOM→LISTEN→PRACTICE stage machine (see llm.py)."""
from __future__ import annotations

import datetime as _dt
import re
import zlib
from contextvars import ContextVar

from app.services import astro_text, safety

# Stage names (also the keys of llm.py's _STAGE_DIRECTIVES).
UNDERSTAND = "understand"
WISDOM = "wisdom"
LISTEN = "listen"
PRACTICE = "practice"
OPEN = "open"      # terminal open-conversation phase after the one practice
# Not a stage the machine ever RETURNS — it is the stage recorded against a
# reply that the crisis path produced (routers/chat.py streams a template and
# never calls the model). decide_stage() reads it back to keep the rest of the
# session out of the teaching arc. See _session_flagged().
SAFETY = "safety"
# [RG-C171] Set by routers/chat.run_turn at the start of every turn: True when this
# person had a crisis in the last 24 h, with ANY god. The SAFETY row above lives only
# in one session's last 20 messages, so a long session un-flagged itself and the next
# god knew nothing. Per turn (a ContextVar, like request_id_var), never shared.
CRISIS_HOLD: ContextVar[bool] = ContextVar("crisis_hold", default=False)
# [R-H69] Care: the god answers the pain, gives Tele-MANAS 14416 in its own voice, never asks
# whether they want to die, no verse, no practice (safety.care_note). Used on a level-2 turn
# (the risk judge, CARE_TURN, set per turn by run_turn) and on every turn of the crisis hold,
# which used to get OPEN ("affirm another puja") and let the god promise "sab theek ho jayega".
CARE = "care"
CARE_TURN: ContextVar[bool] = ContextVar("care_turn", default=False)
# [R-H69] Harm to someone else, meant seriously (owner, 20 Nov): the god answers the anger and says
# plainly this is not the way (safety.harm_note); never the fixed reply or the care note. Per turn.
HARM_OTHER = "harm_other"
HARM_TURN: ContextVar[bool] = ContextVar("harm_turn", default=False)
# [R-H75] The god's opener when they come back within 14 days of a crisis ("crisis": the full
# check-in) or a care note ("care": only "how is your heart today?"); safety.care_return_note.
# Set per turn by run_turn (None = no check-in); the stage is "care_return:<kind>".
CARE_RETURN = "care_return"
CARE_RETURN_KIND: ContextVar[str | None] = ContextVar("care_return_kind", default=None)
# Owner 23 Nov: the god gives a pandit puja ("Have a Rudrabhishek done for you") only while
# HareHare's puja booking works. The server sends its RC switch puja_booking_in_chat with each
# message (chat router sets this per message); missing = off. prompt_deities.drop_pandit_rows.
PUJA_BOOKING: ContextVar[bool] = ContextVar("puja_booking", default=False)


def care_stage(history: list[dict]) -> str | None:
    """CARE for this reply, "care:held" when one of the god's last two replies already gave the
    number (so it is not repeated every turn), HARM_OTHER on a harm-to-others turn (it beats the
    hold for that turn), "care_return:<kind>" on the check-in opener (R-H75; it beats the hold,
    not a care turn), or None = none of them."""
    if HARM_TURN.get():
        return HARM_OTHER
    if CARE_RETURN_KIND.get() and not CARE_TURN.get():     # [R-H75] beats the hold's care note
        return f"{CARE_RETURN}:{CARE_RETURN_KIND.get()}"
    replies = [m for m in history if m.get("role") == "assistant"]
    if not (CARE_TURN.get() or _session_flagged(replies)):
        return None
    if any("14416" in (m.get("content") or "") for m in replies[-2:]):
        return f"{CARE}:held"
    return CARE
# A short reply to a bare "ok" / "haan" / "thank you". It sits OUTSIDE the arc:
# decide_stage() skips these replies, so the next real message gets exactly the
# stage that was due. Product exception (2026-09-28): the arc forced a full
# 100-word WISDOM or a new probing question onto a one-word nod — the least
# natural turns in scripts/lang_eval.py.
ACK = "ack"
# V14 flow (profile v14+, see llm._MOOD_FLOW_PROFILES): no fixed arc. Each reply
# the model reads what the devotee needs — a way forward, to be heard, or the
# deity's word — per the V14 prompt's READ THE MOMENT section. Code keeps only
# the guardrails: the practice turn, ACK, safety, and "never two questions in a row".
MOOD = "mood"
OFFER = "offer"    # V16: a normal mood reply + code appends the practice offer
L_VERSE = "l_verse"  # V17: the verse, once the devotee has said what is wrong

_ACK_WORDS = frozenset(
    "ok okay okk k kk hmm hm hmmm ha haa haan han ji jee accha acha achha theek thik hai "
    "thanks thank you thx ty dhanyavad dhanyawad shukriya sahi yes yeah ya right "
    # short-typed nods: "hn", "thik h", "tk" — read as new information before
    "h hn hnn hnji hanji haanji thk thek tik tk achaa acchaa okie oki "
    "ठीक है हाँ हां जी अच्छा धन्यवाद शुक्रिया हम्म".split()
)
_ARC_STAGES = (UNDERSTAND, WISDOM, LISTEN, PRACTICE, MOOD)


def is_acknowledgment(text: str) -> bool:
    """True for "ok", "thank you", "haan ji", "🙏", "हाँ" — a nod, not new information."""
    words = re.findall(r"[a-zA-Z]+|[\u0900-\u097F]+", (text or "").lower())
    return len(words) <= 4 and all(w in _ACK_WORDS for w in words)


def apply_ack_exception(query: str, deity_replies: list[dict], stage: str) -> str:
    """ACK instead of the due arc stage when the user only nodded. Never twice in a
    row — a second "ok" means "go on", so the arc resumes and nothing can stall."""
    if (
        stage in _ARC_STAGES
        and is_acknowledgment(query)
        and not (deity_replies and deity_replies[-1].get("stage") == ACK)
    ):
        return ACK
    return stage

# Cadence per the product spec: 2 understanding replies, then 1 wisdom, then 2
# listening, then 1 practice — then OPEN conversation (no repeat).
# NOTE: the opening GREETING reply (which asks "what is weighing on you?") counts
# as the FIRST understanding reply, so in practice this is greeting + 1 more
# understand turn → WISDOM on the 3rd reply (the user answers 2 questions). The
# caller (llm.py) passes the greeting reply in, so it is included in this count.
# Lowered 3 → 2 (2026-07-16): at 3 the verse landed on the 4th reply, which
# testing found too late. Because the greeting is counted here, 2 — not 1 — is
# what puts the verse on the 3rd reply; 1 would fire wisdom on the 2nd, before
# the user has answered a single real question.
UNDERSTAND_TURNS = 2
LISTEN_TURNS = 2


# Crisis / self-harm phrases. If any appears in the user's message we do NOT
# force a conversation stage this turn — the prompt's SAFETY rule (Rule 8) must
# own the reply. Kept deliberately broad: a false positive only means "skip the
# stage directive for one turn", which is harmless; a miss is not. Matched as
# substrings on lowercased text, so word fragments are intentional.
_SAFETY_PHRASES: tuple[str, ...] = (
    # English
    "kill myself", "killing myself", "end my life", "ending my life", "end it all",
    "take my life", "want to die", "wanna die", "better off dead", "rather be dead",
    "hurt myself", "harm myself", "hurting myself", "cut myself", "self harm",
    "self-harm", "suicid", "don't want to be here", "dont want to be here",
    "don't want to live", "dont want to live", "no reason to live", "no reason to go on",
    "what's the point of living", "whats the point of living", "point of living",
    "should not exist", "shouldn't exist", "shouldnt exist", "no point in living",
    "not want to live", "give up on life", "end myself",
    # Hindi / Hinglish (romanized + Devanagari)
    "marna chahta", "marna chahti", "mar jau", "mar jaun", "mar jana", "jeena nahi",
    "jeene ka mann nahi", "khudkushi", "atmahatya", "khatam kar", "मरना चाहता",
    "मरना चाहती", "जीना नहीं", "आत्महत्या", "खुदकुशी",
)


def is_safety_signal(text: str) -> bool:
    """True if the message carries a self-harm / suicidal / hopelessness signal.
    Used to SUPPRESS the stage machine so the prompt's SAFETY rule takes over.

    Deliberately BROADER than safety.detect_crisis(): a false positive here only
    costs one turn's stage directive, so it stays loose. detect_crisis() replaces
    the whole reply with a template, so it stays tight. This returns True for
    either — the loose list, or a confirmed crisis in any of the six supported
    languages (the loose list is English/Hindi only)."""
    t = (text or "").lower()
    n = safety.normalise(text)                     # "jeena nhi", "mrne ka mn" ([RG-C171])
    if any(p in t or p in n for p in _SAFETY_PHRASES):
        return True
    return safety.detect_crisis(text) is not None


def _session_flagged(deity_replies: list[dict]) -> bool:
    """True once a crisis reply has been sent in this session, or while this person's
    crisis hold is on (a crisis with any god in the last 24 h, CRISIS_HOLD)."""
    return CRISIS_HOLD.get() or any(r.get("stage") == SAFETY for r in deity_replies)


def _has_verse(text: str) -> bool:
    """True if a reply contains a scripture verse (a '>' blockquote line).
    Legacy-row fallback only — see _wisdom_landed()."""
    return any(line.lstrip().startswith(">") for line in (text or "").split("\n"))


def _wisdom_landed(reply: dict) -> bool:
    """True if this reply actually delivered the WISDOM stage.

    Trusts the code-recorded `stage` persisted alongside the reply when present
    (reliable for every deity, including Khatu Shyam's verse-less STORY-ONLY
    blocks). Falls back to verse detection only for older rows saved before
    stage persistence existed.
    """
    stage = reply.get("stage")
    if stage is not None:
        return stage == WISDOM
    return _has_verse(reply.get("content") or "")


def decide_stage(deity_replies: list[dict]) -> str:
    """Return the stage for the NEXT reply, given the deity's PRIOR replies in
    order (the greeting reply must already be excluded by the caller).

    Each reply is a dict with "content" and "stage" (the stage that produced
    it, or None — see chat_history.py / llm.py's _flow_deity_replies).

    The arc is UNDERSTAND ×UNDERSTAND_TURNS → WISDOM → LISTEN ×LISTEN_TURNS →
    PRACTICE, then OPEN conversation for the rest of the session
    (it does NOT repeat).
    """
    # A session that has already carried a crisis reply never returns to the
    # teaching arc. Rule 8 said this in prose ("do not return to the normal
    # conversation for the rest of the session") and nothing enforced it — the
    # machine happily marched on to PRACTICE, i.e. prescribed a ritual (and, in
    # OPEN, would affirm a paid puja) to someone who had said they wanted to
    # die. OPEN is the terminal stage that prescribes nothing.
    if _session_flagged(deity_replies):
        return OPEN

    phase = "understand"   # "understand" (pre-wisdom) | "post_wisdom" | "open"
    u = 0                  # understanding replies given in this cycle
    post = 0               # replies given since this cycle's wisdom landed

    for reply in deity_replies:
        if reply.get("stage") == ACK:
            continue                             # outside the arc — see ACK
        if phase == "understand":
            if _wisdom_landed(reply):
                phase, post = "post_wisdom", 0   # wisdom actually landed
            else:
                u += 1
        elif phase == "post_wisdom":
            post += 1
            if post >= LISTEN_TURNS + 1:         # wisdom + listens + practice done
                phase = "open"                   # arc complete -> open conversation
        # phase == "open": the teaching arc is finished for this session. We STAY
        # open for every remaining turn. We do NOT reset to a new understand cycle
        # (that reset caused the post-puja restart loop) and we NEVER fire a second
        # practice. Any further replies here are ignored by the counter.

    if phase == "understand":
        return WISDOM if u >= UNDERSTAND_TURNS else UNDERSTAND
    if phase == "post_wisdom":
        return PRACTICE if post >= LISTEN_TURNS else LISTEN
    return OPEN


# ── V14 mood flow ────────────────────────────────────────────────────────────
# The practice comes at the same point as in the arc (the 6th deity reply:
# greeting/understand ×2, wisdom, listen ×2, then practice), or earlier when the
# devotee asks for one — once they have had at least one reply.
MOOD_PRACTICE_AFTER = UNDERSTAND_TURNS + 1 + LISTEN_TURNS
_PRACTICE_ASK = re.compile(
    r"\b(upay|upaay|upaya|upaye|mantra|mantr|puja|pooja|jaap|jap|vrat|remedy|ritual|chant)\b"
    r"|उपाय|मंत्र|पूजा|जाप|व्रत",
    re.IGNORECASE,
)


def decide_mood_stage(deity_replies: list[dict], query: str) -> str:
    """Stage for the next reply under the V14 mood flow: MOOD, or PRACTICE when due."""
    if _session_flagged(deity_replies):
        return OPEN
    replies = [r for r in deity_replies if r.get("stage") != ACK]
    if any(r.get("stage") == PRACTICE for r in replies):
        return MOOD                      # one practice per session; the prompt handles "another puja?"
    if replies and _PRACTICE_ASK.search(query or ""):
        return PRACTICE
    if len(replies) >= MOOD_PRACTICE_AFTER:
        return PRACTICE
    return MOOD


# ── Companion flow ─────────────────────────────────────────────────────────────
# Code decides EVERY move; the model only writes the reply for that one move.
# Nothing here asks the model to judge mood or intent — each rule is a plain
# check on the user's words (word lists, en / hinglish / hindi) and on the stage
# recorded on the god's previous replies.
#
#   FIND (<=2 questions) -> CONFIRM ("Is that right?") -> VERSE -> TALK
#   (offers the practice) -> PRACTICE (only on "yes" or an explicit ask) -> OPEN
#
# Design + decision table: docs/companion/13 - Trust-First Chat System.

def _words(text: str) -> list[str]:
    return re.findall(r"[a-zA-Z']+|[ऀ-ॿ]+|\d+", (text or "").lower())


def _norm(text: str) -> str:
    return " " + " ".join(_words(text)) + " "


_YES_WORDS = frozenset(
    "yes yeah yep yup ya yea ok okay okk sure right correct please haan han haa ha "
    "ji jee haanji hanji sahi bilkul theek thik zaroor zarur "
    "हाँ हां जी ठीक सही बिल्कुल ज़रूर जरूर".split()
)
_NO_WORDS = frozenset(
    "no nope nah not nahi nahin nhi na galat wrong नहीं नही ना गलत".split()
)
_NO_PHRASES = (
    " not really ", " not exactly ", " thats not ", " that's not ", " that is not ",
    " you don't understand ", " you dont understand ", " aisa nahi ", " samjhe nahi ",
    " galat samjhe ", " ऐसा नहीं ",
)
_DONT_KNOW_PHRASES = (
    " don't know ", " dont know ", " do not know ", " not sure ", " idk ", " no idea ",
    " i think ", " maybe ", " pata nahi ", " nahi pata ", " pta nhi ", " nhi pata ",
    " maloom nahi ", " shayad ", " पता नहीं ", " मालूम नहीं ", " शायद ",
)
_REMEDY_PHRASES = (
    " what should i do ", " what do i do ", " what can i do ", " how do i fix ",
    " how to fix ", " kya karu ", " kya karun ", " kya karoon ", " kya kru ",
    " koi upay ", " kuch batao ", " क्या करूँ ", " क्या करूं ",
)
_GOODBYE_PHRASES = (
    " bye ", " goodbye ", " good night ", " gn ", " alvida ", " shubh ratri ",
    " chalta hoon ", " chalti hoon ", " बाय ", " शुभ रात्रि ",
)
_QUESTION_START = frozenset(
    "what why how when where who which kya kyu kyun kaise kab kahan kaun "
    "क्या क्यों कैसे कब कहाँ कौन".split()
)

# Companion stages. Recorded on each god reply (chat history "stage" field), so
# the next turn reads them back — never re-parsed from text, never counted by
# the model. Distinct from the v13 stage names so the two flows never mix.
C_FIND = "c_find"                 # one plain question built on what they said
C_FIND_CHOICES = "c_find_choices" # one kind line + code appends the simple choices
C_FIND_ASK_FIRST = "c_find_ask_first"  # remedy asked before we know the problem
C_CONFIRM = "c_confirm"           # "So <problem>." + code appends "Is that right?"
C_CLARIFY = "c_clarify"           # a CONFIRM turn where the model judged it still vague and asked what it is about
C_VERSE = "c_verse"               # the verse + what it means for THEIR problem
C_TALK = "c_talk"                 # talk with them
C_TALK_OFFER = "c_talk_offer"     # talk + code appends the practice offer
C_CLOSE = "c_close"               # short blessing on goodbye
# PRACTICE and OPEN are shared with the v13 flow (safety + history already
# understand them).
_FIND_FAMILY = (C_FIND, C_FIND_CHOICES, C_FIND_ASK_FIRST, C_CLARIFY)
FIND_QUESTION_CAP = 2   # questions before we must CONFIRM (over-probing breaks trust)
TALK_OFFER_EVERY = 3    # re-offer the practice after this many talk replies
DETAIL_WORDS = 6        # a message this long describes something -> CONFIRM
CONFIRM_CAP = 2         # after this many checks the verse comes anyway (it is compulsory)


def is_yes(text: str) -> bool:
    w = _words(text)
    return bool(w) and (w[0] in _YES_WORDS or (len(w) <= 3 and any(x in _YES_WORDS for x in w)))


def is_no(text: str) -> bool:
    """A NO only when it LEADS the message or the message is short — so
    "no one talks to me" is a problem statement, not a correction."""
    w = _words(text)
    if not w:
        return False
    if w[:2] in (["no", "one"], ["no", "body"]):   # "no one talks to me" is the problem
        return False
    if w[0] in _NO_WORDS:
        return True
    n = _norm(text)
    if len(w) <= 6 and any(p in n for p in _NO_PHRASES):
        return True
    return len(w) <= 4 and any(x in _NO_WORDS for x in w)


def is_dont_know(text: str) -> bool:
    return len(_words(text)) < DETAIL_WORDS and any(p in _norm(text) for p in _DONT_KNOW_PHRASES)


def is_remedy_ask(text: str) -> bool:
    return bool(_PRACTICE_ASK.search(text or "")) or any(p in _norm(text) for p in _REMEDY_PHRASES)


def is_goodbye(text: str) -> bool:
    return len(_words(text)) <= 6 and any(p in _norm(text) for p in _GOODBYE_PHRASES)


def is_question(text: str) -> bool:
    t = (text or "").strip()
    w = _words(t)
    return t.endswith(("?", "？")) or (bool(w) and w[0] in _QUESTION_START)


def _trailing(replies: list[dict], stages: tuple) -> int:
    n = 0
    for r in reversed(replies):
        if r.get("stage") in stages:
            n += 1
        else:
            break
    return n


# "main bata dunga to aap kya karoge" — a question with no "?" and no leading
# question word: a question word near the END still means they are asking back.
_ASKS_BACK = re.compile(r"\b(kya|kaise|kyun|kyu|kaun|what|why|how)\b.{0,15}$", re.IGNORECASE)


# Words that NAME a problem (EN / Hinglish / Hindi). Word count was the wrong
# signal: the CEO typed "feeling sad" → "failing" → "business" and never got a
# verse, while "it was a regular day nothing special" (9 words) got one.
PROBLEM_WORDS = re.compile(
    r"\b(sad|upset|depress\w*|lonely|alone|fail\w*|loss|lost my|job|jobless|business|exams?|"
    r"studies|marks|breakup|broke up|divorce|fight\w*|angry|anger|stress\w*|anxious|anxiety|"
    r"worr\w*|scared|afraid|fear|sick|illness|hospital|money|debt|loan|rent|betray\w*|"
    r"cheat\w*|hurt|pain|cry\w*|tension|p[ae]?r[ae]?sh?aa?n\w*|dukhi|dukh|udaas|udas|akela|"
    r"akeli|gussa|ladai|jhagda|jhagde|naraz|bimar|beemar|paisa|paise|karz|karza|naukri|"
    r"padhai|chinta|darr|rona|takleef|mushkil|problem|dhokha|toot\w*)\b"
    r"|परेशान|दुख|दुखी|अकेला|अकेली|गुस्सा|लड़ाई|झगड़ा|नाराज़|नाराज|बीमार|पैसा|कर्ज़|कर्ज|"
    r"नौकरी|पढ़ाई|परीक्षा|चिंता|डर|तनाव|धोखा|तकलीफ",
    re.IGNORECASE,
)


# A SITUATION, not just a feeling: "pareshan hoon" / "tension hai" / "bahut kuch ho
# gaya" say how they feel, not what happened — the verse waits for what happened.
HARD_PROBLEM_WORDS = re.compile(
    r"\b(fail\w*|lost my|loss|jobless|breakup|broke up|divorce|fight\w*|sick|illness|"
    r"hospital|debt|loan|betray\w*|cheat\w*|ladai|jhagda|jhagde|bimar|beemar|karz|karza|"
    r"dhokha|toot\w*)\b|लड़ाई|झगड़ा|बीमार|कर्ज़|कर्ज|धोखा",
    re.IGNORECASE,
)
DOMAIN_WORDS = re.compile(
    r"\b(job|naukri|business|exams?|studies|marks|result|padhai|money|paisa|paise|rent|"
    r"boss|office|kaam|promotion|interview|wife|husband|shaadi|marriage|ghar|family|"
    r"parents?|papa|mummy|maa|beta|beti|dost|friends?|girlfriend|boyfriend|sas|saas|"
    r"health|sehat)\b|नौकरी|पढ़ाई|परीक्षा|पैसा|घर|परिवार|दोस्त|शादी|काम",
    re.IGNORECASE,
)
FEELING_VERSE_AFTER = 4   # feelings only, no situation yet: the verse still comes by then
# No verse by this many replies → the next real message gets it, whatever words they
# used. The verse is compulsory, and the word lists above miss real phrasing ("jis
# ladki se pyar karta hu vo kisi aur se shadi kar rhi" matched nothing: 7 turns, no verse).
VERSE_AFTER = 5
RICH_WORDS = 15           # a message this long that names the situation is enough context


def _felt(text: str) -> bool:
    """A feeling/problem word that is not just a domain word ("job", "exam", "office")."""
    return bool(PROBLEM_WORDS.search(DOMAIN_WORDS.sub(" ", text or "")))


def _said_the_problem(query: str, user_msgs: list[str]) -> bool:
    """They have said WHAT is wrong: a hard problem word anywhere, a domain word (job,
    exam, wife…) alongside a feeling, or a feeling inside a fuller message — not a
    feeling alone, a nod, a question back, or small talk."""
    q = (query or "").strip()
    if is_acknowledgment(q) or _ASKS_BACK.search(q):
        return False
    msgs = [*user_msgs, q]
    if any(HARD_PROBLEM_WORDS.search(m or "") for m in msgs):
        return True
    if any(_felt(m) for m in msgs) and any(DOMAIN_WORDS.search(m or "") for m in msgs):
        return True
    return _felt(q) and len(_words(q)) >= DETAIL_WORDS


def situation_known_before(query: str, user_msgs: list[str]) -> bool:
    """The situation was named in an EARLIER message (they have since been asked about
    it), and this message is not a bare nod or a question back."""
    q = (query or "").strip()
    if not user_msgs or is_acknowledgment(q) or _ASKS_BACK.search(q):
        return False
    return _said_the_problem(user_msgs[-1], user_msgs[:-1])


def situation_just_named(query: str, user_msgs: list[str]) -> bool:
    """This message is the first to name the situation — ask about it before the verse."""
    return _said_the_problem(query, user_msgs) and not (
        user_msgs and _said_the_problem(user_msgs[-1], user_msgs[:-1])
    )


def _says_something(query: str) -> bool:
    """Not a bare nod and not a question back — enough to carry the fallback verse."""
    q = (query or "").strip()
    return not (is_acknowledgment(q) or _ASKS_BACK.search(q))


def _only_feelings(query: str, user_msgs: list[str]) -> bool:
    """A feeling was shared but no situation yet (the verse fallback)."""
    return _says_something(query) and any(_felt(m) for m in [*user_msgs, query])


def decide_light_stage(deity_replies: list[dict], query: str, verse_moment: bool = False,
                       user_msgs: list[str] | None = None) -> str:
    """V16: the mood flow, but the practice is OFFERED instead of forced.

    Where v14/v15 force the practice (6th reply), v16 replies normally and code
    appends the offer ("Kya main iske liye ek upay bataun?"). The practice comes
    on a yes to that offer, or at once when they ask for an upay/mantra/puja.
    A declined offer is repeated only after TALK_OFFER_EVERY more replies.

    verse_moment (v17): the verse comes on the first reply after they have SAID
    what is wrong (companion's timing, no fixed turn). Small talk never gets one."""
    stage = decide_mood_stage(deity_replies, query)
    replies = [r for r in deity_replies if r.get("stage") != ACK]
    asked_practice = bool(_PRACTICE_ASK.search(query or ""))
    # A verse counts only if one actually APPEARED: a verse turn whose passages
    # didn't fit gets ONE retry two replies later (the bug that left whole chats
    # verse-less — one weak retrieval and the flow thought the verse was done).
    verse_landed = any(_has_verse(r.get("content") or "") for r in replies)
    tries = [i for i, r in enumerate(replies) if r.get("stage") == L_VERSE]
    # More context = a verse for THIS problem: once the situation is named, the god
    # asks one question to understand it, and the verse comes on the next turn
    # (search then sees the situation AND its detail). A message that already
    # explains it at length gets the verse at once.
    first_try = not tries and (
        situation_known_before(query, user_msgs or [])
        or (_said_the_problem(query, user_msgs or []) and len(_words(query)) >= RICH_WORDS)
        or (len(replies) >= FEELING_VERSE_AFTER and _only_feelings(query, user_msgs or []))
        or (len(replies) >= VERSE_AFTER and _says_something(query))
    )
    retry = len(tries) == 1 and len(replies) - tries[0] >= 2 and not is_acknowledgment(query)
    if (
        verse_moment
        and stage in (MOOD, PRACTICE)
        and not asked_practice
        and len(replies) >= 2                     # past the greeting
        and not verse_landed
        and (first_try or retry)
    ):
        return L_VERSE
    if stage != PRACTICE or asked_practice:
        return stage
    last = next((r.get("stage") for r in reversed(replies) if r.get("stage")), None)
    if last == OFFER:
        return PRACTICE if is_yes(query) else MOOD
    if any(r.get("stage") == OFFER for r in replies) and _trailing(replies, (MOOD,)) < TALK_OFFER_EVERY:
        return MOOD
    return OFFER


def decide_companion_stage(deity_replies: list[dict], query: str) -> str:
    """The ONE move for the next reply under the Companion flow. First match wins."""
    if _session_flagged(deity_replies):
        return OPEN
    if is_goodbye(query):
        return C_CLOSE
    replies = [r for r in deity_replies if r.get("stage") != ACK]
    if any(r.get("stage") == PRACTICE for r in replies):
        return OPEN                                   # one practice per chat
    verse_given = any(
        r.get("stage") == C_VERSE or _has_verse(r.get("content") or "") for r in replies
    )
    words = len(_words(query))
    if is_remedy_ask(query):
        if verse_given:
            return PRACTICE
        if words < 8:
            return C_FIND_ASK_FIRST                   # problem first, then the practice
    last = next((r.get("stage") for r in reversed(replies) if r.get("stage")), None)
    # The verse step ran but no verse APPEARED (the passages didn't fit). Before,
    # verse_given was set by the step name, so one weak retrieval left the whole
    # chat verse-less. Now: talk one round, then retry the verse once.
    verse_landed = any(_has_verse(r.get("content") or "") for r in replies)
    verse_tries = sum(r.get("stage") == C_VERSE for r in replies)

    if last == C_VERSE:
        if is_no(query):
            return C_FIND
        return C_TALK if not verse_landed and verse_tries == 1 else C_TALK_OFFER
    if last == C_TALK and not verse_landed and verse_tries == 1 and not is_acknowledgment(query):
        return C_VERSE
    if last == C_TALK_OFFER:
        return PRACTICE if is_yes(query) else C_TALK
    if last == C_TALK:
        since_offer = _trailing(replies, (C_TALK,))
        if since_offer >= TALK_OFFER_EVERY or (is_acknowledgment(query) and since_offer >= 2):
            return C_TALK_OFFER
        return C_TALK
    if last == C_CONFIRM:
        # The verse is compulsory: a "no" after CONFIRM_CAP checks no longer loops
        # back into finding/confirming — the verse comes and the talk continues.
        if not is_no(query) or sum(r.get("stage") == C_CONFIRM for r in replies) >= CONFIRM_CAP:
            return C_VERSE
        # "no" + a real correction ("no, it's that I feel it's my fault") →
        # confirm the corrected problem now; a bare "no" → ask again.
        return C_CONFIRM if words >= DETAIL_WORDS else C_FIND
    if last == OPEN:
        return OPEN
    if last == C_CLARIFY and not is_dont_know(query):
        return C_CONFIRM                              # they said what it is about → check it

    # Finding the problem (start of chat, after the greeting, or after a "no").
    asked = _trailing(replies, _FIND_FAMILY)
    if is_dont_know(query) and asked < FIND_QUESTION_CAP:
        return C_FIND_CHOICES
    if words >= DETAIL_WORDS or asked >= FIND_QUESTION_CAP:
        return C_CONFIRM
    return C_FIND


def questions_in_a_row(deity_replies: list[dict]) -> int:
    """How many of the deity's latest replies, back to back, ended on a question."""
    n = 0
    for r in reversed(deity_replies):
        if (r.get("content") or "").rstrip().rstrip("*_ ").endswith(("?", "？")):
            n += 1
        else:
            break
    return n


# ── V20 flow (Aryaman's drawing, 2026-10-08) ─────────────────────────────────
# greet → UNDERSTAND (fill the problem card: what happened / who / what they want)
# → CHECK ("So …" + "Is that right?") → VERSE → MAKE IT THEIRS ×2 (rotating
# moves) → OFFER → practice (yes) → PLAN → STAY, or keep talking (no) with one
# re-offer. Everything else — prompt, voice, greeting, memory — is Companion's (V17).
#
# The PROBLEM CARD is filled by a cheap helper model that only extracts what the
# devotee SAID (llm.extract_problem_card) — never a mood tag. Code decides the
# step from the card and the stages recorded on the god's earlier replies.
#
# Stage strings may carry a suffix after ":" (the box asked about, the move used,
# the offer wording, "deepen"). base_stage() strips it, so fixed lines, chips and
# fallback questions key on the plain stage. Spec: "V20 Flow Spec v1".
V_ASK = "v_ask"          # one question about an empty card box (suffix = the box)
V_TALK = "v_talk"        # "make it theirs" after the verse (suffix = the move)
V_PLAN = "v_plan"        # after the practice: when / where / what might stop them
V_STAY = "v_stay"        # after the plan: keep talking about the problem
V_NOTALK = "v_notalk"    # they declined the practice: keep helping

CARD_SLOTS = ("what", "who", "when")   # Aryaman, 2026-10-08: what, who, when before the verse
V20_ASK_CAP = 3           # questions before we check what we have
V20_QUESTION_CAP = 4      # understand questions + the check: then the verse, always
V20_TALK_MOVES = ("reflect", "tried", "step", "control")
V20_STAY_MOVES = ("feel", "step", "other", "anything")
V20_TALK_TURNS = 2        # "make it theirs" replies before the offer
V20_REOFFER_AFTER = 3     # declined: offer once more after this many replies
V20_OFFER_CAP = 2         # never a third offer
# V22 (Aryaman 2026-10-12): 3 understand questions, then the verse. ("v22-3q" is now the
# same as "v22".) Earlier on 2026-10-10 it was 4.
V22_ASK_CAP = 3
# V22: "what have you tried" pulled the chat toward tactics (no plans or tactics, PR #120)
# and "how does your heart feel" is a counsellor question (not a therapist, 2026-10-08).
V22_TALK_MOVES = ("reflect", "step", "control")
V22_STAY_MOVES = ("step", "other", "anything")
_V20_FIND_FAMILY = (V_ASK, C_FIND_CHOICES, C_FIND_ASK_FIRST, C_CLARIFY)

# ── V23 (Aryaman 2026-10-13) ─────────────────────────────────────────────────
# People state their problem in their first two messages (50% by message 1, 76% by
# message 2), so the verse comes on god reply 2. Code decides everything here:
#   - the first understand reply is `v_ask:first`, or `v_ask:nodates` when they asked WHEN
#   - once the problem is stated, one understand question, then the verse
#   - a greeting-only / very short start gets up to 2 questions, then the verse
#   - "make it your own" is two replies, in a fixed order (step, then control)
V23_ASK_CAP_STATED = 1
V23_ASK_CAP_OPEN = 2
V23_PROBLEM_MIN_WORDS = 8     # user words so far, greetings ignored, that count as "stated"
V23_TALK_MOVES = ("step", "control")
V_ASK_FIRST = "first"
V_ASK_NODATES = "nodates"

# "When will it happen?" in English, Hinglish and Hindi (typos squeezed by _v20_tokens).
_WHEN_TOKENS = frozenset({"kab", "kb", "कब"})
_WHEN_PHRASES = (
    "kab tak", "kitne din", "kitne time", "kitna time", "kitne saal", "kitne mahine",
    "when will", "when would", "when can", "when do i", "when am i", "when shall", "will it happen",
)
_WHEN_OR_NOT = re.compile(
    r"\b(hoga|hogi|hoge|milega|milegi|aayega|aayegi|banega|banegi|hogaa)\s+(ya|ki)\s+(nahi|nhi|ni|nai)\b",
    re.IGNORECASE,
)

# Wishes people come with (job, marriage, a child, a person back, a result). Used only to
# tell "hello" from "a real first message" and to pick the verse question; a starting
# list to tune on real chats.
_WISH_WORDS = re.compile(
    r"\b(govt|government|sarkari|naukri|job|selection|select|interview|exams?|result|promotion|"
    r"business|shadi|shaadi|marriage|vivah|rishta|pregnan\w*|baby|bachcha|bacha|santan|"
    r"wapas|vapas|divorce|breakup|ex)\b|नौकरी|सरकारी|शादी|विवाह|रिश्ता|बच्चा|संतान|वापस|तलाक",
    re.IGNORECASE,
)


# ── V24 (Aryaman 2026-10-27): birth details, then chart lines on top of the practice ─────────
# Reply 1 is v_ask:first, reply 2 is c_birth (code-written; Gemini is not called), reply 3 is the
# verse. Code decides everything here. The variants (the suffix of the stage):
#   ask      full details known (chat frame or cache): show them, "Is this right?"
#   collect  date known, or nothing known: ask for time and place (or date, time and place) once ever
#   fix      "no" without a correction, or a failed attempt: ask for the right date, time or place
#   recheck  a correction was read: show the full details again, "Is this right now?"
#   need     part of an answer was read: ask only for what is still missing (date, time, place)
#   unread   nothing in the answer could be read: show the format
# At most 2 follow-up replies after the first (2 correction rounds); then the verse, with no chart
# lines in this chat. Place without a time is saved, no chart lines, never asked again.
C_BIRTH = "c_birth"
BIRTH_FOLLOWUP_CAP = 2
BIRTH_LONG_ANSWER_WORDS = 11    # a message this long is the user talking about their problem


def _birth_triples(history: list[dict], query: str) -> list[tuple[str, str, str]]:
    pairs: list[tuple[str, str, str]] = []
    pending: tuple[str, str] | None = None
    for m in history or []:
        if m.get("role") == "user":
            if pending is not None:
                pairs.append((pending[0], m.get("content") or "", pending[1]))
                pending = None
        elif base_stage(m.get("stage")) == C_BIRTH:
            if pending is not None:
                pairs.append((pending[0], "", pending[1]))
            pending = (m.get("stage"), m.get("content") or "")
    if pending is not None:
        pairs.append((pending[0], query or "", pending[1]))
    return pairs


def birth_pairs(history: list[dict], query: str) -> list[tuple[str, str]]:
    """Each c_birth reply in the chat with the user's answer to it (the last one is `query`)."""
    return [(st, ans) for st, ans, _q in _birth_triples(history, query)]


def birth_questions(history: list[dict], query: str) -> list[str]:
    """The god's text of each c_birth reply, in the same order as birth_pairs (Aryaman 2026-10-29)."""
    return [q for _st, _ans, q in _birth_triples(history, query)]


def birth_candidate_places(pairs: list[tuple[str, str]]) -> list[str]:
    """Place names the user typed in their answers (for the geocoder, which runs before the stage)."""
    out = []
    for _stage, ans in pairs:
        p = astro_text.parse_place(ans)
        if p:
            out.append(p)
    return out


def _birth_complete(d: dict) -> bool:
    return bool(d.get("date") and d.get("time") and d.get("time_known") is not False
                and d.get("place") and d.get("lat") is not None and d.get("lon") is not None)


def _birth_first(base: dict, d: dict) -> str | None:
    if _birth_complete(d):
        return "ask"
    if d.get("time_known") is False and d.get("date") and d.get("place"):
        return None                      # they chose "I don't know my time" at signup: nothing to chart
    if base.get("asked_before"):
        return None                      # ask once ever
    return "collect"


def _birth_date_from_parts(d: dict, cand: dict, part: dict) -> str | None:
    """A full date from half dates ("5th sept" and "1996"), in this message, an earlier answer, or
    the date already known. `part` carries the halves across this chat's answers."""
    if cand.get("day_month"):
        part["dm"] = cand["day_month"]
    if cand.get("year"):
        part["y"] = cand["year"]
    known = d.get("date") or ""
    dm = part.get("dm") or ((int(known[5:7]), int(known[8:10])) if known else None)
    y = part.get("y") or (int(known[:4]) if known else None)
    if not (dm and y) or not (cand.get("day_month") or cand.get("year")):
        return None
    try:
        return f"{y:04d}-{dm[0]:02d}-{dm[1]:02d}" if _real_date(y, dm[0], dm[1]) else None
    except ValueError:
        return None


def _real_date(y: int, mo: int, day: int) -> bool:
    _dt.date(y, mo, day)
    return 1900 <= y <= _dt.date.today().year


def _birth_apply(d: dict, cand: dict, geo: dict, part: dict | None = None) -> tuple[bool, bool]:
    """Fold what the user typed into the details. Returns (changed, place_failed)."""
    changed = failed = False
    if not cand.get("date") and part is not None:
        joined = _birth_date_from_parts(d, cand, part)
        if joined:
            cand = {**cand, "date": joined}
    if part is not None:                         # "8:05" with no AM/PM: hold it until they say which
        if cand.get("time_ampm"):
            part["ampm"] = cand["time_ampm"]
        if cand.get("day_part") and part.get("ampm"):
            t = astro_text.ampm_to_24(part["ampm"], cand["day_part"])
            if t:
                cand = {**cand, "time": t}
        if cand.get("time") or cand.get("unknown_time"):
            part.pop("ampm", None)
        if part.get("ampm"):
            d["ampm_pending"] = part["ampm"]
        else:
            d.pop("ampm_pending", None)
    if cand.get("date") and cand["date"] != d.get("date"):
        d["date"] = cand["date"]
        changed = True
    if cand.get("time") and cand["time"] != d.get("time"):
        d["time"], d["time_known"] = cand["time"], True
        changed = True
    elif cand.get("unknown_time") and d.get("time_known") is not False:
        d["time"], d["time_known"] = None, False
        changed = True
    if cand.get("place_text"):
        g = geo.get(cand["place_text"].lower())
        if not g:
            failed = True
        elif (g.get("name"), g.get("lat"), g.get("lon")) != (d.get("place"), d.get("lat"), d.get("lon")):
            d["place"], d["lat"], d["lon"] = g["name"], g["lat"], g["lon"]
            changed = True
    return changed, failed


def resolve_birth(base: dict, pairs: list[tuple[str, str]], geo: dict | None = None,
                  ampm_answers: dict[int, str] | None = None) -> dict:
    """The birth-detail state of this chat, replayed from the recorded c_birth replies and the
    user's answers (so no hidden state is kept between turns). Pure code, no network.

    base: details known before the chat (chat frame over the cache): date, time, time_known, place,
          lat, lon, asked_before. geo: place name (lower case) -> {name, lat, lon} or None.
    Returns {details, next, confirmed, final_now, save, asked_now, corrected}:
      next       None, or the c_birth variant for THIS reply (ask / collect / fix / recheck)
      confirmed  the user said the details are right (chart lines allowed if a time is known)
      final_now  the details were settled by the answer in THIS message (code saves them now)
      save       "confirmed" or "place_only" when final_now, else None
      asked_now  the first reply is `collect`: the cache must remember that we asked
    ampm_answers: pair index -> "am" / "pm" / "unknown" / "other", what the V24 reader made of the
    answer to the AM/PM question (Aryaman 2026-10-29). Missing or "other": today's word parsing.
    """
    geo = geo or {}
    d = {k: base.get(k) for k in ("date", "time", "time_known", "place", "lat", "lon")}
    res = {"details": d, "next": None, "confirmed": False, "final_now": False, "save": None,
           "asked_now": False, "corrected": False}
    if not pairs:
        res["next"] = _birth_first(base, d)
        res["asked_now"] = res["next"] == "collect"
        return res
    nxt: str | None = None
    part: dict = {}                                  # half dates carried across the answers
    for i, (stage, ans) in enumerate(pairs):
        last = i == len(pairs) - 1
        kind = stage_suffix(stage)
        cand = astro_text.parse_birth(ans)
        read = (ampm_answers or {}).get(i) if kind == "ampm" else None
        if read in ("am", "pm"):                     # the reader's answer replaces the word list
            cand = {"day_part": read}
        elif read == "unknown":
            cand = {"unknown_time": True}
        else:
            read = None
        has_cand = bool(cand)
        nxt = None
        meaningful = False
        if kind in ("ask", "recheck"):
            # a word that is no real place ("ji", "ok") is not a correction when the user says yes
            real = {k: v for k, v in cand.items() if k != "place_text" or geo.get(str(v).lower())}
            has_cand = bool(real)
            if has_cand:
                changed, _failed = _birth_apply(d, real, geo, part)
            elif v20_is_yes(ans) and not astro_text.says_wrong(ans):
                res["confirmed"] = _birth_complete(d)
                res["final_now"] = last and res["confirmed"]
                res["save"] = "confirmed" if res["final_now"] else None
                return res
            elif v20_is_no(ans) or astro_text.says_wrong(ans):
                changed = False
            else:
                return res                           # they moved on: the details stay unconfirmed
        else:                                        # collect / fix / need / unread
            meaningful = bool(cand.get("date") or cand.get("day_month") or cand.get("year")
                              or cand.get("time") or cand.get("place_text"))
            known_before = bool(d.get("place"))     # place known: "pata nahi" now means the time
            if not read and (astro_text.says_skip(ans)
                             or (not meaningful and astro_text.says_unknown(ans) and not known_before)):
                return res                           # skipped: asked once, never again
            if not read and not has_cand and len(_words(ans)) >= BIRTH_LONG_ANSWER_WORDS:
                return res                           # a long message is their problem, not an answer
            if read:
                pass                                 # the reader said am / pm / unknown: cand is set
            elif (kind == "need" and astro_text.birth_missing(d) == ["time"] and not cand.get("time")
                    and not cand.get("time_ampm") and (astro_text.says_unknown(ans) or len(_words(ans)) <= 4)):
                cand = {"unknown_time": True}        # asked only for the time: "dont knwo", "no", "nahi"
            elif d.get("ampm_pending") and not cand.get("day_part") and astro_text.says_unknown(ans):
                cand = {"unknown_time": True}        # asked AM or PM: "pata nahi"
            changed, _failed = _birth_apply(d, cand, geo, part)
            if not d.get("date") and part.get("dm") and not part.get("y"):
                d["year_missing"] = True                 # "5th sept" with no year: ask for the year
            else:
                d.pop("year_missing", None)
        res["corrected"] = res["corrected"] or changed
        if d.get("date") and d.get("lat") is not None and d.get("time_known") is False and changed:
            res["final_now"] = last                  # place (and date) without a time: save, no chart
            res["save"] = "place_only" if last else None
            return res
        if changed and _birth_complete(d):
            # the first time full details are shown, plain "Is this right?"; after that "right now?"
            nxt = "recheck" if any(stage_suffix(st) in ("ask", "recheck") for st, _a in pairs[:i + 1]) else "ask"
        elif d.get("ampm_pending"):
            nxt = "ampm"                             # ask AM or PM before anything else (own kind, 2026-10-29)
        elif kind in ("ask", "recheck") or _birth_complete(d):
            nxt = "fix"                              # they are correcting full details: "type the right one"
        else:                                        # collect / fix / need / unread: ask for what is left
            got_any = changed or part or d.get("date") or d.get("time") or d.get("place")
            nxt = "need" if got_any else "unread"

        if i + 1 > BIRTH_FOLLOWUP_CAP and nxt in ("fix", "recheck", "need", "ampm", "unread"):
            return res                               # two correction rounds used: on to the verse
    res["next"] = nxt
    return res


# Words that show the user is talking about astrology (a fixed list, tuned on real chats). When one
# is in the message, code adds the STARS step note: one short line, then back to the practice and God.
_ASTRO_WORDS = (
    r"kundli|kundali|kundlee|janam\s*kundli|horoscope|rashi|rashifal|raashi|graha|grah|grahon|dasha|mahadasha|"
    r"antardasha|shani|sade\s*sati|sadesati|saadhe\s*saati|sadhesati|rahu|ketu|mangal\s*dosh|manglik|mangalik|"
    r"nakshatra|nakshatras|jyotish|jyotishi|jyotishya|astrology|astrologer|astrological|planets?|stars?|zodiac|"
    r"gochar|kaal\s*sarp|pitru\s*dosh|"
    r"कुंडली|कुण्डली|जन्मकुंडली|राशि|राशिफल|ग्रह|दशा|महादशा|शनि|साढ़े\s*साती|साढ़ेसाती|राहु|केतु|मांगलिक|"
    r"मंगल\s*दोष|नक्षत्र|ज्योतिष|ज्योतिषी|गोचर|काल\s*सर्प|पितृ\s*दोष|सितारे|तारे"
)
_ASTRO_RE = re.compile(r"(?<![\wऀ-ॿ])(?:" + _ASTRO_WORDS + r")(?![\wऀ-ॿ])", re.IGNORECASE)


def is_astro_talk(text: str) -> bool:
    """True when the message talks about stars, planets, the kundli, dasha, Shani, Rahu and the like."""
    return bool(_ASTRO_RE.search(text or ""))



def is_when_question(text: str) -> bool:
    """True when the user asks WHEN something will happen ("kab tak hogi", "hoga ya nahi")."""
    t = _v20_norm(text or "")
    if not t:
        return False
    if any(_v20_norm(p) in t for p in _WHEN_PHRASES):      # squeezed like the text ("will" -> "wil")
        return True
    if _WHEN_OR_NOT.search(text or ""):
        return True
    return any(w in _WHEN_TOKENS for w in _v20_tokens(text))


def is_wish(text: str) -> bool:
    return bool(_WISH_WORDS.search(text or ""))


def v23_is_hello(text: str) -> bool:
    """A greeting or a very short message with no problem and no wish in it."""
    return (len(_words(text)) <= 5 and not PROBLEM_WORDS.search(text or "")
            and not is_wish(text) and not is_when_question(text))


def problem_stated(user_msgs: list[str]) -> bool:
    """The user has told us their problem: their messages so far, greetings ignored, total
    at least V23_PROBLEM_MIN_WORDS words. A starting rule to tune. Never Gemini's judgement."""
    n = sum(len(_words(m)) for m in user_msgs if m and not v23_is_hello(m))
    return n >= V23_PROBLEM_MIN_WORDS


def goal_stated(user_msgs: list[str]) -> bool:
    """The user has said what they want (a job, a marriage, a child, a person back, a
    result), or asked WHEN it will happen. A starting rule to tune on real chats."""
    return any(is_wish(m) or is_when_question(m) for m in user_msgs if m)


_BATAO =re.compile(r"\b(batao|bataiye|bataye|bataao|btao|tell me|go ahead)\b|बताओ|बताइए", re.I)


def base_stage(stage: str | None) -> str | None:
    """'v_talk:step' → 'v_talk'; None stays None."""
    return stage.split(":", 1)[0] if stage else stage


def stage_suffix(stage: str | None) -> str:
    return stage.split(":", 1)[1] if stage and ":" in stage else ""


def _v20_seed(seed_text: str) -> int:
    return zlib.crc32((seed_text or "").encode("utf-8"))


def v20_rotation(moves: tuple[str, ...], seed_text: str) -> list[str]:
    """The moves in a per-chat order (same chat → same order; new chat → new order)."""
    s = _v20_seed(seed_text)
    order = list(moves)
    for i in range(len(order) - 1, 0, -1):     # Fisher–Yates on a tiny LCG
        s = (s * 1103515245 + 12345) & 0x7FFFFFFF
        j = s % (i + 1)
        order[i], order[j] = order[j], order[i]
    return order


def v20_offer_variant(seed_text: str, nth_offer: int) -> int:
    """Which of the 3 offer wordings to use (the 2nd offer never reuses the 1st)."""
    return (_v20_seed(seed_text) + nth_offer) % 3


# ── V20 reads English, Hinglish and Hindi alike, typos included ──────────────
# Aryaman, 2026-10-08: testers chatting in Hinglish got a different flow. The shared
# word lists above missed "bata do", "hn", "pata ni", "rehne do", "चलता हूँ", "yess"…
# (65/92 in a three-language check), and "kya karu / what should I do" jumped
# straight to the practice. These lists are V20's own, so no other version changes.
def _squeeze(word: str) -> str:
    """'yesss' → 'yes', 'noo' → 'no', 'byee' → 'bye' (typos with doubled letters)."""
    return re.sub(r"(.)\1+", r"\1", word)


def _v20_tokens(text: str) -> list[str]:
    t = (text or "").lower().replace("'", "").replace("’", "")
    return [_squeeze(w) for w in re.findall(r"[a-z]+|[ऀ-ॿ]+|\d+", t)]


def _v20_norm(text: str) -> str:
    return " " + " ".join(_v20_tokens(text)) + " "


def _v20_set(words: str) -> frozenset:
    return frozenset(_squeeze(w) for w in words.split())


_V20_YES = _v20_set(
    "yes yea yeah yep yup ya ok okay k sure please tell go ahead "
    "haan han ha hn hnji hanji haanji ji jee theek thik thk tik sahi bilkul zaroor zarur jarur "
    "batao btao bata bataiye bataye batado chalo chalega hoga karunga karungi kar lunga lungi "
    "हाँ हां हा जी ठीक सही बिल्कुल ज़रूर जरूर बताओ बताइए बताइये करूँगा करूंगा करूँगी चलेगा"
)
_V20_NO = _v20_set(
    "no nope nah not nahi nahin nhi ni nai na mat rehne rhne "
    "नहीं नही ना मत रहने"
)
_V20_HARD_NO = _v20_set("no not nahi nahin nhi mat rehne rhne नहीं नही मत रहने")
_V20_DONT_KNOW = tuple(_v20_norm(p) for p in (
    "dont know", "do not know", "dunno", "idk", "not sure", "no idea",
    "pata nahi", "pata nhi", "pata ni", "pata nai", "pta nahi", "pta nhi", "pta ni",
    "nahi pata", "nhi pata", "ni pata", "kya pata", "malum nahi", "maloom nahi", "malum nhi",
    "पता नहीं", "पता नही", "मालूम नहीं", "क्या पता", "नहीं पता",
))
_V20_GOODBYE = tuple(_v20_norm(p) for p in (
    "bye", "goodbye", "gn", "good night", "alvida", "shubh ratri", "tata",
    "chalta", "chalti", "chalte", "phir milenge", "fir milenge",
    "अलविदा", "शुभ रात्रि", "चलता", "चलती", "चलते", "फिर मिलेंगे",
))
# Only an explicit ask for a practice skips ahead to it. "What should I do / kya
# karu / क्या करूँ" asks for ADVICE — the god advises at the current step.
_V20_PRACTICE_ASK = re.compile(
    r"\b(upay|upaay|upaya|upai|mantra|mantr|mantar|puja|pooja|jaap|jap|vrat|remedy|remedies|"
    r"ritual|chant)\b|उपाय|मंत्र|मन्त्र|पूजा|जाप|व्रत",
    re.IGNORECASE,
)


def v20_is_no(text: str) -> bool:
    w = _v20_tokens(text)
    if not w or w[:2] in (["no", "one"], ["no", "body"]):   # "no one talks to me" is the problem
        return False
    # "batao na", "haan ni": a Hinglish "na"/"ni" after a yes is "please", not a no —
    # only a real negative ("theek nahi", "haan par mat batao") turns a yes into a no.
    if w[0] in _V20_YES and not any(x in _V20_HARD_NO for x in w):
        return False
    return w[0] in _V20_NO or (len(w) <= 4 and any(x in _V20_NO for x in w) and not v20_is_yes_only(w))


def v20_is_yes_only(w: list[str]) -> bool:
    return bool(w) and all(x in _V20_YES for x in w)


def v20_is_yes(text: str) -> bool:
    w = _v20_tokens(text)
    if not w or w[0] in _V20_NO:
        return False
    return w[0] in _V20_YES or (len(w) <= 4 and any(x in _V20_YES for x in w))


def v20_is_dont_know(text: str) -> bool:
    n = _v20_norm(text)
    return len(_v20_tokens(text)) < DETAIL_WORDS and any(p in n for p in _V20_DONT_KNOW)


def v20_is_goodbye(text: str) -> bool:
    n = _v20_norm(text)
    return len(_v20_tokens(text)) <= 6 and any(p in n for p in _V20_GOODBYE)


def v20_asks_practice(text: str) -> bool:
    return bool(_V20_PRACTICE_ASK.search(text or ""))


def _v20_yes(text: str) -> bool:
    return v20_is_yes(text)


def card_missing(card: dict | None) -> list[str]:
    if not card:
        return list(CARD_SLOTS)
    return [s for s in CARD_SLOTS if not (card.get(s) or "").strip()]


def _count_trailing(bases: list, stage: str) -> int:
    n = 0
    for b in reversed(bases):
        if b == stage:
            n += 1
        else:
            break
    return n


# ── V21: every possible reply to the practice offer (Aryaman 2026-10-09) ──────
# V20 had two paths: a yes → the practice, anything else → "they declined". A
# curious "what?" was read as a no (Live Preview: "Shall I tell you?" → "what ?"
# → "first let us focus on your friend"). V21 sorts the reply, in code:
#   yes / a practice ask / curious / asks about effort → the practice
#   unsure / thanks → one code line saying what it is, then the same offer once more
#   clear no → keep helping, one more offer later (as V20)
#   anything else (keeps talking) → answer it, NOT a decline; offer again in 2 replies
V_WAIT = "v_wait"            # V21: answered the offer with something else
V21_REOFFER_AFTER_WAIT = 2
_V21_CURIOUS = _v20_set(
    "what whats wat which how kya kia kaunsa konsa kaunsi konsi kaun kon kaisa kesa kaise kese kaisi "
    "matlab mtlb kitna kitne kitni mushkil hard difficult long "
    "क्या कौन कौनसा कौनसी कैसा कैसे कैसी मतलब कितना कितने कितनी मुश्किल"
)
_V21_UNSURE = tuple(_v20_norm(p) for p in (
    "maybe", "may be", "mayb", "hmm", "hm", "not sure", "shayad", "sayad", "dekhte", "dekhenge",
    "dekhta", "dekhti", "soch", "sochunga", "sochungi", "sochenge", "शायद", "देखते", "सोचूँगा", "सोचूंगा",
    "thank", "thanks", "thx", "thnx", "ty", "dhanyavad", "dhanyawad", "shukriya", "sukriya",
    "धन्यवाद", "शुक्रिया",
)) + _V20_DONT_KNOW


def v21_offer_reply(text: str) -> str:
    """The user's reply to the practice offer: "yes", "unsure", "no" or "other"."""
    w = _v20_tokens(text)
    if v20_asks_practice(text):
        return "yes"
    if len(w) <= 6 and any(p in _v20_norm(text) for p in _V21_UNSURE):
        return "unsure"
    if v20_is_no(text):
        return "no"
    if v20_is_yes(text) or (len(w) <= 7 and any(x in _V21_CURIOUS for x in w)):
        return "yes"
    return "other"


def _v20_talk(kind: str, bases: list, seed_text: str, v22: bool = False, v23: bool = False) -> str:
    """Next "make it theirs" move. V_NOTALK continues the same rotation after V_TALK.
    V23: a fixed order (step, then control), no shuffle."""
    n = sum(b in (V_TALK, V_NOTALK, V_WAIT) for b in bases)
    if v23:
        moves = list(V23_TALK_MOVES)
    else:
        moves = v20_rotation(V22_TALK_MOVES if v22 else V20_TALK_MOVES, seed_text)
    return f"{kind}:{moves[n % len(moves)]}"


def decide_v20_stage(
    deity_replies: list[dict],
    query: str,
    card: dict | None,
    seed_text: str,
    v21: bool = False,
    v22: bool = False,
    ask_cap: int | None = None,
    wants_verse: bool = False,
    v23: bool = False,
    user_msgs: list[str] | None = None,
    v24: bool = False,
    birth: dict | None = None,
    reader_offer: str | None = None,
) -> str:
    """The ONE step for the next reply. V21 (Aryaman 2026-10-09: two testers felt the
    "So <problem>. Is that right?" check was parroting): no check step — once the
    problem is understood, the verse comes. Everything else is V20's decision.
    V23 (2026-10-13) = V22 + the verse on god reply 2 (see the V23 block above)."""
    v23 = v23 or v24                    # V24 = V23 + the astro changes (below)
    v22 = v22 or v23                    # V23 = V22 + the V23 changes
    v21 = v21 or v22                    # V22 = V21 + the V22 changes
    stage = _decide_v20_core(deity_replies, query, card, seed_text, v21=v21, v22=v22,
                             ask_cap=ask_cap, wants_verse=wants_verse,
                             v23=v23, user_msgs=user_msgs, v24=v24, birth=birth,
                             reader_offer=reader_offer)
    if v21 and base_stage(stage) == C_CONFIRM:
        return C_VERSE
    return stage


def _decide_v20_core(
    deity_replies: list[dict],
    query: str,
    card: dict | None,
    seed_text: str,
    v21: bool = False,
    v22: bool = False,
    ask_cap: int | None = None,
    wants_verse: bool = False,
    v23: bool = False,
    user_msgs: list[str] | None = None,
    v24: bool = False,
    birth: dict | None = None,
    reader_offer: str | None = None,
) -> str:
    """The ONE step for the next reply under V20. First match wins.
    v21: the V21 profile's fixes (offer replies, name typos); V20 is unchanged.

    card: the problem card so far ({what, who, when, summary}), or None when the
    helper failed or was not run (it is not run once the verse is given).
    seed_text: stable per chat (its first message) — picks the move order.
    """
    if _session_flagged(deity_replies):
        return OPEN
    if v20_is_goodbye(query):
        return C_CLOSE
    replies = [r for r in deity_replies if r.get("stage") != ACK]
    stages = [r.get("stage") or "" for r in replies]
    bases = [base_stage(s) for s in stages]
    last_base = base_stage(next((s for s in reversed(stages) if s), ""))

    # ── after the practice: plan it, then keep asking about the problem ─────
    if PRACTICE in bases:
        if last_base == PRACTICE:
            return V_PLAN
        n = sum(b == V_STAY for b in bases)
        moves = v20_rotation(V22_STAY_MOVES if v22 else V20_STAY_MOVES, seed_text)
        return f"{V_STAY}:{moves[n % len(moves)]}"

    # ── after the verse: make it theirs → offer → practice / keep talking ────
    # One verse per chat, enforced here: a verse the god slipped into ANY earlier
    # reply counts as the verse (Live Preview 2026-10-08: Gita 3.8 inside the check,
    # then Gita 2.47 on the verse step — two verses back to back).
    verse_tries = sum(b == C_VERSE for b in bases)
    verse_shown = any(_has_verse(r.get("content") or "") for r in replies)
    if verse_tries or verse_shown:
        if v20_asks_practice(query):                   # an explicit upay/mantra/puja ask only
            return PRACTICE
        verse_landed = any(_has_verse(r.get("content") or "") for r in replies)
        if (not verse_landed and verse_tries == 1 and last_base == V_TALK
                and sum(b == V_TALK for b in bases) == 1 and not is_acknowledgment(query)):
            return C_VERSE                             # the passages didn't fit: retry once
        offers = sum(b == C_TALK_OFFER for b in bases)
        if v21:
            # an "unsure" re-offer ("…x") repeats the same offer; it is not a new one
            offers = sum(base_stage(s) == C_TALK_OFFER and not stage_suffix(s).endswith("x")
                         for s in stages)
            if last_base == C_TALK_OFFER:
                # V24 reader (Aryaman 2026-10-29): its read of the reply, else the word lists
                kind = reader_offer if reader_offer in ("yes", "no", "unsure", "other") else v21_offer_reply(query)
                last_stage = next((s for s in reversed(stages) if s), "")
                if kind == "yes":
                    return PRACTICE
                if kind == "unsure" and not stage_suffix(last_stage).endswith("x"):
                    return f"{C_TALK_OFFER}:{stage_suffix(last_stage).rstrip('x') or '0'}x"
                if kind in ("no", "unsure"):
                    return _v20_talk(V_NOTALK, bases, seed_text, v22, v23)
                return _v20_talk(V_WAIT, bases, seed_text, v22, v23)
            if offers and V_NOTALK not in bases:           # never declined, only kept talking
                if offers < V20_OFFER_CAP and _count_trailing(bases, V_WAIT) >= V21_REOFFER_AFTER_WAIT:
                    return f"{C_TALK_OFFER}:{v20_offer_variant(seed_text, offers)}"
                return _v20_talk(V_WAIT, bases, seed_text, v22, v23)
        if last_base == C_TALK_OFFER:
            if v20_is_yes(query) and not v20_is_no(query):
                return PRACTICE
            return _v20_talk(V_NOTALK, bases, seed_text, v22, v23)
        if offers:                                     # they declined earlier
            if offers < V20_OFFER_CAP and _count_trailing(bases, V_NOTALK) >= V20_REOFFER_AFTER:
                return f"{C_TALK_OFFER}:{v20_offer_variant(seed_text, offers)}"
            return _v20_talk(V_NOTALK, bases, seed_text, v22, v23)
        if sum(b == V_TALK for b in bases) >= V20_TALK_TURNS:
            return f"{C_TALK_OFFER}:{v20_offer_variant(seed_text, 0)}"
        return _v20_talk(V_TALK, bases, seed_text, v22, v23)

    # ── at most 4 questions, then the verse (Aryaman: "no fishing for 10 messages") ─
    # Every understand question and the check count; the greeting does not.
    questions = sum(b in _V20_FIND_FAMILY or b == C_CONFIRM for b in bases)
    if questions >= V20_QUESTION_CAP:
        return C_VERSE
    # The check came back with the god's own question on it (recorded as a clarify):
    # whatever they answer, the problem is known — the verse comes now, never a
    # second check (Live Preview 2026-10-08: "failing in my business" → two checks).
    if last_base == C_CLARIFY:
        return C_VERSE

    # ── the check ────────────────────────────────────────────────────────────
    if last_base == C_CONFIRM:
        if not v20_is_no(query):
            return C_VERSE
        if len(_words(query)) >= DETAIL_WORDS:
            return C_CONFIRM                           # "no, it's that …" → check again
        return f"{V_ASK}:missed"

    if v20_asks_practice(query) and len(_words(query)) < 8:
        return C_FIND_ASK_FIRST                        # problem first, then the practice
    if v22 and wants_verse and bases:
        # V22 (back door closed): "give me a verse" before the verse moves the chat
        # to the verse step once — through the flow, never around it.
        return C_VERSE

    # ── understand: WHAT happened, WHO is involved, WHEN — before the verse ─
    # First a gentle invitation to tell everything; then one question for each box
    # still empty, once each. No options or guesses, no work/home/health choices,
    # and a "don't know" never restarts the questions — it just moves on.
    asked = sum(b in _V20_FIND_FAMILY for b in bases)
    asked_slots = {stage_suffix(s) for s in stages if base_stage(s) == V_ASK}
    if v23:
        # V23: the verse comes on god reply 2 once the problem is stated (1 question), or
        # after 2 questions when they started with a greeting. The FIRST understand reply
        # is always `first` (or `nodates` when they asked WHEN): it shows it heard them and
        # asks one question. Code decides all of it; Gemini decides nothing here.
        asked_slots.add("invite")                      # `first` / `nodates` is the invitation
        said = list(user_msgs or []) + [query]
        cap = V23_ASK_CAP_STATED if problem_stated(said) else V23_ASK_CAP_OPEN
        if asked >= cap:
            if v24 and birth and birth.get("next"):
                # V24: before the verse, code confirms (or collects) the birth details.
                return f"{C_BIRTH}:{birth['next']}"
            return C_CONFIRM                           # decide_v20_stage turns this into the verse
        if asked == 0:
            when = any(is_when_question(m) for m in said)
            return f"{V_ASK}:{V_ASK_NODATES if when else V_ASK_FIRST}"
    if card is None:
        # Helper failed: V18's plain rule, so the chat never stalls.
        if len(_words(query)) >= DETAIL_WORDS or asked >= 2:
            return C_CONFIRM
        return f"{V_ASK}:invite" if "invite" not in asked_slots else C_CONFIRM
    missing = card_missing(card)
    if asked >= (ask_cap if v22 and ask_cap else V20_ASK_CAP):
        return C_CONFIRM
    # People (Aryaman, 2026-10-08, hard rule): a friend/equal → ask the name; a
    # senior → ask what they CALL them (brings back "Sharma sir", "Raju bhaiya");
    # family → never ask, use the user's own word. Asked once, right after "who".
    name_ask = v20_name_question(card, v21=v21, v22=v22)
    need_name = bool(name_ask) and not ({"name", "callname"} & asked_slots)
    if not missing and not need_name:
        return C_CONFIRM
    if "invite" not in asked_slots and missing:
        return f"{V_ASK}:invite"
    # What, who and when come first (Aryaman's rule); the name question fits in
    # only while there is still room inside the 4-question limit.
    for slot in CARD_SLOTS:
        if slot in missing and slot not in asked_slots:
            return f"{V_ASK}:{slot}"
    if need_name:
        return f"{V_ASK}:{name_ask}"
    return C_CONFIRM


# ── V26, "V23 Voice" (Aryaman 2026-11-05): V23's flow, with the server leading the voice ──
# The order of the chat is V23's, untouched. On a talking step the code also picks the next thing to
# find out (from what the card has not got) and marks a "when" or "why" question. Both ride in the step's
# suffix ("v_talk:when.who"), so every count in the V23 flow keeps working on the base step.
V26_SLOTS = ("what", "who", "when", "where")      # what the card holds
V26_ASK_SLOTS = ("what", "who", "when")           # what the code asks for: "where" came out irrelevant in the panel test
V26_MORE = "more"                 # nothing left to ask for: the next thing that matters in their situation
V26_TALK_STEPS = (V_ASK, V_TALK, V_WAIT, V_NOTALK, V_STAY, V_PLAN)
V26_ASKS = ("when", "why_person", "why_me")


def v26_next_slot(card: dict | None, stages: list[str] | None = None) -> str:
    """What to find out next: the first empty box not already asked about, else what happened next."""
    asked: set[str] = set()
    for st in stages or []:
        asked.update(stage_suffix(st).split("."))
    for slot in V26_ASK_SLOTS:
        if not ((card or {}).get(slot) or "").strip() and slot not in asked:
            return slot
    return V26_MORE


def v26_parts(stage: str | None) -> tuple[str, str]:
    """('when', 'who') from 'v_talk:when.who'; ('', 'who') from 'v_talk:who'."""
    parts = stage_suffix(stage).split(".")
    return (parts[0], parts[-1]) if len(parts) > 1 else ("", parts[0])


def decide_v26_stage(deity_replies: list[dict], query: str, card: dict | None, seed_text: str,
                     user_msgs: list[str] | None = None, wants_verse: bool = False,
                     ask_cap: int | None = None, reader_offer: str | None = None,
                     asks: str | None = None) -> str:
    """V23's step, plus the question to ask and any "when" / "why" mark. A verse, an offer and a
    practice are never replaced: the flow always moves on. asks = the reader's answer, or None when it
    failed (then only the existing "when" word check is used, so "why" is simply not marked)."""
    stage = decide_v20_stage(deity_replies, query, card, seed_text, v21=True, v22=True, ask_cap=ask_cap,
                             wants_verse=wants_verse, v23=True, user_msgs=user_msgs,
                             reader_offer=reader_offer)
    base = base_stage(stage)
    # The word list hears "puja" in "I do puja daily, why is this happening?" as asking for a practice.
    # When the reader answered and says it is not one, the chat stays where it is. An answer to the offer
    # is not touched: that is read separately.
    last = next((base_stage(r.get("stage")) for r in reversed(deity_replies) if r.get("stage") not in (None, "", ACK)), None)
    if asks not in (None, "practice") and last != C_TALK_OFFER:
        talked = [base_stage(r.get("stage")) for r in deity_replies]
        if base == PRACTICE:
            base = V_WAIT if C_TALK_OFFER in talked else V_TALK
        elif base == C_FIND_ASK_FIRST:
            base = V_ASK
    if base not in V26_TALK_STEPS:
        return stage
    stages = [r.get("stage") or "" for r in deity_replies if r.get("stage") != ACK]
    bases = [base_stage(s) for s in stages]
    if asks is None and is_when_question(query):
        asks = "when"
    if asks == "practice" and base in (V_TALK, V_WAIT):
        return PRACTICE                    # the reader caught an ask the word list did not
    return _v26_mark(base, asks, card, stages, seed_text, bases)


def _v26_mark(base: str, asks: str | None, card: dict | None, stages: list[str], seed_text: str,
              bases: list) -> str:
    """The talking step with its question and any when / why mark."""
    if asks == "when" and base == V_TALK and C_TALK_OFFER not in bases \
            and any(v26_parts(s)[0] == "when" for s in stages):
        # The second "when" after the verse: no second "no date" answer, the practice offer comes.
        return f"{C_TALK_OFFER}:{v20_offer_variant(seed_text, 0)}"
    slot = v26_next_slot(card, stages)
    return f"{base}:{asks}.{slot}" if asks in V26_ASKS else f"{base}:{slot}"


# ── People: who the person is, and whether to ask their name ──────────────────
# HARD RULES (Aryaman, 2026-10-08). The helper writes "who" in simple English;
# Hinglish and Hindi words are listed too in case it keeps the user's word.
_FAMILY = _v20_set(
    "mother mom mum mummy mummi mamma maa ma mata father dad daddy papa pita pitaji wife "
    "husband pati patni spouse brother bhai bhaiya sister behen bahen didi son beta daughter beti "
    "grandmother grandma dadi nani grandfather grandpa dada nana parents family children kids child "
    "baby cousin saas sasur bhabhi jija devar nanad in-laws inlaws mother-in-law father-in-law "
    "माँ मां मम्मी पापा पिता पत्नी पति भाई बहन दीदी बेटा बेटी दादी नानी दादा नाना सास ससुर भाभी परिवार"
)
_PEER = _v20_set(
    "friend friends dost yaar girlfriend gf boyfriend bf partner lover colleague coworker co-worker "
    "classmate roommate neighbour neighbor crush ex fiance fiancee bestie saheli दोस्त सहेली"
)
_SENIOR = _v20_set(
    "boss manager supervisor teacher professor principal senior uncle aunty aunt landlord mentor "
    "guru sir madam मालिक मैनेजर टीचर गुरु"
)
# V21 (Aryaman 2026-10-10, "my sister is dying"): a sibling's name is asked, like a
# friend's. Elders and the rest of the family still never. "didi"/"bhaiya" are how
# they already address them (_RESPECT), so no question there.
_V21_SIBLINGS = _v20_set("brother bhai sister behen bahen siblings sibling भाई बहन")
_RESPECT = _v20_set("ji jee sir madam mam sahab saheb bhaiya bhaiyya didi जी सर मैडम भैया दीदी साहब")
_NAME_STOP = _v20_set(
    "my his her their the a an and or of with to from at in no one else someone somebody person people "
    "mera meri mere uska uski unka unki apna apni koi "
    "मेरा मेरी मेरे उसका उसकी उनका उनकी अपना अपनी कोई"
)


# V21 (Aryaman 2026-10-09): "fight with frien" — the typo made "frien" look like a
# name the user had already given, so the god never asked the friend's name.
_V21_ROLE_TYPOS = {
    "frien": "friend", "fren": "friend", "frnd": "friend", "frnds": "friends", "frend": "friend",
    "frends": "friends", "freind": "friend", "freinds": "friends", "firend": "friend",
    "bestfriend": "friend", "bestfrnd": "friend", "bf": "bf", "bff": "bestie", "dosth": "dost",
    "dst": "dost", "colleage": "colleague", "collegue": "colleague", "colegue": "colleague",
    "coleague": "colleague", "colleag": "colleague", "girlfrnd": "girlfriend", "boyfrnd": "boyfriend",
}
# Same squeezing as the tokens ("collegue" → "colegue"), so lookups always match.
_V21_ROLE_TYPOS = {_squeeze(k): _squeeze(v) for k, v in _V21_ROLE_TYPOS.items()}
# Describing words around a role ("best frnd", "close friend", "school friend") are
# not names.
_V21_ROLE_DESCRIBERS = _v20_set(
    "best close old good childhood school college office work new former purana purani "
    "pakka pakki younger elder older big little chhoti choti badi chhota chota bada"
)


def _within_one_edit(a: str, b: str) -> bool:
    """True if a and b differ by one insert, delete, substitution or swap."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                   and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _v21_role_word(w: str) -> str:
    """A misspelt role word ("frien", "collegue") read as the role, never as a name."""
    roles = _FAMILY | _PEER | _SENIOR
    if w in roles or w in _NAME_STOP:
        return w
    if w in _V21_ROLE_TYPOS:
        return _V21_ROLE_TYPOS[w]
    if len(w) >= 5 and w.isascii():
        for r in roles:
            if len(r) >= 5 and r.isascii() and _within_one_edit(w, r):
                return r
    return w


# V22 (Aryaman 2026-10-10): ask the name of family the user's age or younger — wife,
# husband, younger siblings, children, cousins. Never elders (parents, grandparents,
# in-laws, uncles and aunts, didi / bhaiya): a bare name for an elder can offend, so
# the god uses the relation word the user uses. A brother or sister with no elder /
# younger word is taken as the user's age or younger, so the name is asked.
_V22_FAMILY_ASK = _v20_set(
    "wife husband pati patni spouse son daughter beta beti children kids child baby cousin "
    "brother bhai sister behen bahen sibling siblings पत्नी पति बेटा बेटी भाई बहन"
)
_V22_ELDER = _v20_set("elder older big badi bada bade badey बड़ी बड़ा बड़े")
_V22_UNCLE_AUNT = _v20_set("uncle aunty aunt chacha chachi mama mami bua phupha mausi mausa tauji taiji")


def v20_name_question(card: dict | None, v21: bool = False, v22: bool = False) -> str | None:
    """"name" (a friend or equal), "callname" (someone senior) or None (family,
    nobody else, unknown role, or a name / respect form already given)."""
    who = ((card or {}).get("who") or "").lower()
    if not who or "no one else" in who:
        return None
    words = _v20_tokens(who.replace("-", " ")) + [_squeeze(w) for w in re.findall(r"[a-z]+-[a-z-]+", who)]
    if v22:
        if any(w in _RESPECT for w in words):
            return None                               # "didi", "Sharma ji" — already said
        if any(w in _V22_ELDER for w in words) or any(w in _V22_UNCLE_AUNT for w in words):
            return None                               # an elder: the relation word only
        v21 = True
    if v21:
        words = [_v21_role_word(w) for w in words if w not in _V21_ROLE_DESCRIBERS]
    if any(w in _RESPECT for w in words):
        return None                                   # "Sharma sir" — they already said it
    roles = _FAMILY | _PEER | _SENIOR
    if any(w not in roles and w not in _NAME_STOP and not w.isdigit() for w in words):
        return None                                   # a name is already there ("Rahul")
    if any(w in _PEER for w in words) or (v21 and any(w in _V21_SIBLINGS for w in words)):
        return "name"
    if v22 and any(w in _V22_FAMILY_ASK for w in words):
        return "name"
    if any(w in _SENIOR for w in words):
        return "callname"
    return None                                       # family only: never ask


# ── V25 return chat (profile v25, off; Returning User Spec v4) ───────────────
# A person comes back to a problem the god already knows. Code picks ONE step per
# reply from what has happened in this visit; the note for the step (llm.py) carries
# only the step and facts from the record, never wording, tone or a promise. Three
# new steps; every other row reuses a step that already exists (the verse, the
# practice, the keep-helping moves). Two people who say different things get
# different paths; nothing here is a script.
R_OPEN = "r_open"                    # ask how things are and how they feel, about one remembered point
R_PRACTICE_ASK = "r_practice_ask"    # ask how the practice they were given is going
R_INVITE = "r_invite"                # ask them to come back tomorrow and tell the god about one point
R_LISTEN = "r_listen"                # respond to what they told you; no verse yet (Aryaman 2026-11-12)
# Win trophies (Aryaman 2026-11-22, plan v2): a solved problem earns a trophy. Behind the
# trophies_enabled switch. Code picks the step from the reader's labels; the god only says it.
R_SOLVED_ASK = "r_solved_ask"        # they say things are better: ask once if it is now fully solved
R_WIN_CONFIRM = "r_win_confirm"      # they say the problem is over: confirm once
R_WIN = "r_win"                      # they confirmed: celebrate (the trophy rides on this reply)
_WIN_ASKS = (R_SOLVED_ASK, R_WIN_CONFIRM)
_R_VERSE_FROM_REPLY = 3              # the verse comes on the god's 3rd reply of the visit, not before
_R_VERSE_RETRY_AFTER = 2             # replies after a verse step that showed no verse, then one retry


def decide_return_stage(
    visit_replies: list[dict],
    query: str,
    reading: dict | None,
    *,
    session_flagged: bool = False,
    has_practice: bool = False,
    practice_mentioned: bool = False,
    seed: str = "",
) -> str:
    """The ONE step for the next reply in a return chat. First match wins. Pure.

    visit_replies: the god's replies on this problem in this visit (stage + text), oldest
    first. reading: the validated reader output for this message (devotee_issues.parse_reader),
    or None when it failed or did not run, in which case nothing it could have said counts.
    has_practice: the problem has an active practice. practice_mentioned: they spoke of it
    already this visit. The god never offers a practice here: PRACTICE comes only when the
    reader says they asked, and the offer steps (C_TALK_OFFER) are never returned."""
    if session_flagged:
        return OPEN
    if v20_is_goodbye(query):
        return C_CLOSE
    reading = reading or {}
    if reading.get("asks_for_practice"):
        return PRACTICE
    replies = [r for r in visit_replies if r.get("stage") != ACK]
    bases = [base_stage(r.get("stage")) for r in replies]
    heard = (reading.get("things", "unknown") != "unknown" or bool(reading.get("feeling_now"))
             or reading.get("did_practice", "unknown") != "unknown")
    if not replies and not heard:
        return R_OPEN                      # first reply of the visit: ask how things are
    # The verse waits for the god's 3rd reply of the visit (Aryaman 2026-11-12): before it, he
    # responds to what they told him.
    if len(replies) < _R_VERSE_FROM_REPLY - 1:
        return R_LISTEN
    # A new verse every visit, early. It counts only if a verse actually appeared; one retry later.
    tries = [i for i, b in enumerate(bases) if b == C_VERSE]
    landed = any(_has_verse(r.get("content") or "") for r in replies)
    if not landed and (not tries or (
            len(tries) == 1 and len(replies) - 1 - tries[0] >= _R_VERSE_RETRY_AFTER
            and not is_acknowledgment(query))):
        return C_VERSE
    if has_practice and not practice_mentioned and R_PRACTICE_ASK not in bases and PRACTICE not in bases:
        return R_PRACTICE_ASK
    if R_INVITE not in bases:
        return R_INVITE
    moves = v20_rotation(V22_STAY_MOVES, seed)
    return f"{V_STAY}:{moves[sum(b == V_STAY for b in bases) % len(moves)]}"


def decide_win_stage(
    visit_replies: list[dict],
    reading: dict | None,
    issue_id: str,
    *,
    solved: bool = False,
) -> str | None:
    """The win step for the next reply in a return chat, or None for the normal return flow. Pure.

    Gemini (the reader) says what the person meant; code decides the step:
    - the god's last reply on this problem asked to confirm, and they said yes: R_WIN
    - the god's last reply asked, and they did not say yes: None (not asked again this visit)
    - they say this problem is over: R_WIN_CONFIRM
    - they say things are better: R_SOLVED_ASK
    At most one ask per problem per visit; nothing after a win; nothing for a solved problem."""
    if solved:
        return None
    reading = reading or {}
    bases = [base_stage(r.get("stage")) for r in visit_replies if r.get("stage") != ACK]
    if R_WIN in bases:
        return None
    if bases and bases[-1] in _WIN_ASKS:
        return R_WIN if reading.get("confirms_solved") == "yes" else None
    if any(b in _WIN_ASKS for b in bases):
        return None
    if any(it.get("kind") == "resolved_claim" and it.get("ref") == issue_id
           for it in reading.get("items") or []):
        return R_WIN_CONFIRM
    if reading.get("things") == "better":
        return R_SOLVED_ASK
    return None
