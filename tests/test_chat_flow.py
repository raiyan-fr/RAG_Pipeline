"""Deterministic stage machine: UNDERSTAND ×3 → WISDOM → LISTEN ×2 → PRACTICE, repeat."""
from app.services.chat_flow import (
    decide_stage, is_safety_signal, UNDERSTAND, WISDOM, LISTEN, PRACTICE,
)


def test_safety_signals_are_detected():
    for msg in [
        "I don't want to be here anymore",
        "sometimes I just want to die",
        "what's the point of living",
        "I keep thinking about hurting myself",
        "mujhe marna chahta hoon",
        "मैं जीना नहीं चाहता",
    ]:
        assert is_safety_signal(msg), msg


def test_ordinary_messages_are_not_safety_signals():
    for msg in [
        "my father died last week and I feel alone",
        "I lost my job today, what should I do",
        "I want to do a puja for my family",
        "work has been really stressful lately",
    ]:
        assert not is_safety_signal(msg), msg

VERSE = "The soul is eternal. I told Arjun —\n> na jayate\nmeaning here"   # a wisdom reply
Q = "Tell me — what has changed between you?"                              # a non-verse reply


def _stages_over_full_cycle():
    """Simulate an obedient model and collect the stage decided at each turn for
    two full cycles (14 replies)."""
    replies: list[str] = []
    seen: list[str] = []
    for _ in range(14):
        stage = decide_stage(replies)
        seen.append(stage)
        replies.append(VERSE if stage == WISDOM else Q)  # model obeys the directive
    return seen


def test_single_cycle_shape():
    assert _stages_over_full_cycle()[:7] == [
        UNDERSTAND, UNDERSTAND, UNDERSTAND, WISDOM, LISTEN, LISTEN, PRACTICE,
    ]


def test_cycle_repeats_from_understand():
    # replies 8..14 must repeat the same arc
    assert _stages_over_full_cycle()[7:14] == [
        UNDERSTAND, UNDERSTAND, UNDERSTAND, WISDOM, LISTEN, LISTEN, PRACTICE,
    ]


def test_first_reply_is_understand():
    assert decide_stage([]) == UNDERSTAND


def test_greeting_counts_as_first_understand_turn():
    # Sequence: greeting(Q) → understand(Q) → understand(Q) → the 4th reply is WISDOM.
    # (The caller passes the greeting reply in, so it is one of these Q entries.)
    greeting = "Hello! I am right here with you. What is weighing on your heart today?"
    assert decide_stage([greeting]) == UNDERSTAND          # 2nd reply
    assert decide_stage([greeting, Q]) == UNDERSTAND       # 3rd reply
    assert decide_stage([greeting, Q, Q]) == WISDOM        # 4th reply → wisdom


def test_wisdom_forced_after_three_understands():
    assert decide_stage([Q, Q, Q]) == WISDOM


def test_self_corrects_when_model_ignores_wisdom_directive():
    # We told it WISDOM but it produced another question (no verse) → stay forcing WISDOM.
    assert decide_stage([Q, Q, Q, Q]) == WISDOM
    assert decide_stage([Q, Q, Q, Q, Q]) == WISDOM


def test_practice_only_after_two_listens():
    assert decide_stage([Q, Q, Q, VERSE]) == LISTEN          # first follow-up
    assert decide_stage([Q, Q, Q, VERSE, Q]) == LISTEN       # second follow-up
    assert decide_stage([Q, Q, Q, VERSE, Q, Q]) == PRACTICE  # then practice
