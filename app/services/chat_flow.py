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

import re

from app.services import safety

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
# Companion flow (profile "companion", see llm._COMPANION_PROFILES): no fixed arc
# and no turn count. Each reply the god UNDERSTANDS and EXPLAINS the problem, and
# gives the verse the moment it can name it; the remedy follows once a verse
# exists in the transcript (decision B). EXPLAIN is the "still understanding /
# give the verse when ready" stage. Progression is driven by what the god has
# already produced (is there a verse yet? a remedy yet?), never by counting.
EXPLAIN = "explain"

_ACK_WORDS = frozenset(
    "ok okay okk k kk hmm hm hmmm ha haa haan han ji jee accha acha achha theek thik hai "
    "thanks thank you thx ty dhanyavad dhanyawad shukriya sahi yes yeah ya right "
    "ठीक है हाँ हां जी अच्छा धन्यवाद शुक्रिया हम्म".split()
)
_ARC_STAGES = (UNDERSTAND, WISDOM, LISTEN, PRACTICE, MOOD, EXPLAIN)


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
    if any(p in t for p in _SAFETY_PHRASES):
        return True
    return safety.detect_crisis(text) is not None


def _session_flagged(deity_replies: list[dict]) -> bool:
    """True once a crisis reply has been sent in this session."""
    return any(r.get("stage") == SAFETY for r in deity_replies)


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
# No fixed arc, no turn count, no mood tag. The god UNDERSTANDS and EXPLAINS the
# problem, gives the verse the moment it can name it, then the remedy once a verse
# has landed (decision B), then stays present. Progression is read from what the
# god has ALREADY produced in the transcript — deterministic and language-neutral.
#
# TEACHING SIGNAL = a "> " verse in a prior reply. Clean for every deity whose
# wisdom IS a verse. A verse-LESS deity (Khatu Shyam — his wisdom is a story with
# no verse, KB left unchanged by product decision 2026-09-29) never trips this
# signal, so the code never forces his remedy: for him decide_companion_stage
# only ever returns EXPLAIN, and his own persona / behaviour override owns when
# the practice comes.
def decide_companion_stage(deity_replies: list[dict], query: str) -> str:
    """Stage for the next reply under the Companion flow: EXPLAIN, PRACTICE, or OPEN."""
    if _session_flagged(deity_replies):
        return OPEN
    replies = [r for r in deity_replies if r.get("stage") != ACK]
    # One remedy per session — once given, stay present (the prompt handles
    # "should I do another puja?").
    if any(r.get("stage") == PRACTICE for r in replies):
        return OPEN
    # Has the god already taught (given a verse)? Deterministic, from the
    # transcript — NOT a turn count. Once a verse has landed and the devotee has
    # responded, the remedy is the god's next move (decision B). An explicit
    # remedy ask needs no special case: if a verse exists this already returns
    # PRACTICE, and if it does not we understand first and the verse+remedy follow.
    taught = any(
        _wisdom_landed(r) or _has_verse(r.get("content") or "") for r in replies
    )
    if taught:
        return PRACTICE
    return EXPLAIN


def questions_in_a_row(deity_replies: list[dict]) -> int:
    """How many of the deity's latest replies, back to back, ended on a question."""
    n = 0
    for r in reversed(deity_replies):
        if (r.get("content") or "").rstrip().rstrip("*_ ").endswith(("?", "？")):
            n += 1
        else:
            break
    return n
