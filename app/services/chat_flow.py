# app/services/chat_flow.py
#
# Deterministic conversation-stage machine — code-enforced flow control.
#
# The universal prompt DESCRIBES the arc (UNDERSTAND ×3 → WISDOM → LISTEN ×2 →
# PRACTICE, then repeat), but it enforces it only by asking the model to count
# its own prior turns. A fast model (e.g. Flash) is unreliable at that self-count
# and drifts — it asks a 4th/5th question, teaches twice, or skips the practice.
#
# This module computes the stage for the NEXT reply DETERMINISTICALLY from the
# deity's prior replies. llm.py injects one clear directive for that stage; the
# model still writes the words, but code owns the cadence.
#
# WHAT CODE OWNS (reliable): the counting / cadence — how many understand turns,
# whether wisdom was given (verse detection), how many listens since, when the
# practice fires, and the reset to a new cycle.
# WHAT STAYS IN THE PROMPT (semantic, not decided here): SAFETY (self-harm), the
# "is this a true outpouring?" judgement, question-vs-vent. Each injected
# directive explicitly defers to the SAFETY rule.
#
# SELF-CORRECTING: the wisdom transition is anchored on an actual verse ("> "
# blockquote) in a prior reply, not on our own directive. So if the model ignored
# a WISDOM directive and asked another question, no verse appears and we stay in
# the understanding phase and re-issue WISDOM next turn, instead of desyncing.
"""Deterministic UNDERSTAND→WISDOM→LISTEN→PRACTICE stage machine (see llm.py)."""
from __future__ import annotations

# Stage names (also the keys of llm.py's _STAGE_DIRECTIVES).
UNDERSTAND = "understand"
WISDOM = "wisdom"
LISTEN = "listen"
PRACTICE = "practice"

# Cadence per the product spec: 3 understanding replies, then 1 wisdom, then 2
# listening, then 1 practice — then repeat from understanding.
# NOTE: the opening GREETING reply (which asks "what is weighing on you?") counts
# as the FIRST understanding reply, so in practice this is greeting + 2 more
# understand turns → WISDOM on the 4th reply (the user answers 3 questions). The
# caller (llm.py) passes the greeting reply in, so it is included in this count.
UNDERSTAND_TURNS = 3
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
    Used to SUPPRESS the stage machine so the prompt's SAFETY rule takes over."""
    t = (text or "").lower()
    return any(p in t for p in _SAFETY_PHRASES)


def _has_verse(text: str) -> bool:
    """True if a reply contains a scripture verse (a '>' blockquote line) — the
    reliable marker that a WISDOM turn actually happened."""
    return any(line.lstrip().startswith(">") for line in (text or "").split("\n"))


def decide_stage(deity_replies: list[str]) -> str:
    """Return the stage for the NEXT reply, given the deity's PRIOR replies in
    order (the greeting reply must already be excluded by the caller).

    The arc is UNDERSTAND ×UNDERSTAND_TURNS → WISDOM → LISTEN ×LISTEN_TURNS →
    PRACTICE, then it repeats. Verse-anchored, so it self-corrects if the model
    disobeyed a WISDOM directive.
    """
    phase = "understand"   # "understand" (pre-wisdom) or "post_wisdom"
    u = 0                  # understanding replies given in the current cycle
    post = 0               # replies given since this cycle's wisdom verse

    for reply in deity_replies:
        if phase == "understand":
            if _has_verse(reply):
                phase, post = "post_wisdom", 0   # wisdom actually landed
            else:
                u += 1
        else:  # post_wisdom
            post += 1
            if post >= LISTEN_TURNS + 1:         # wisdom + listens + practice done
                phase, u = "understand", 0       # new cycle begins

    if phase == "understand":
        return WISDOM if u >= UNDERSTAND_TURNS else UNDERSTAND
    return PRACTICE if post >= LISTEN_TURNS else LISTEN
