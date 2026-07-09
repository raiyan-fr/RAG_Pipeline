"""Deterministic stage machine: UNDERSTAND ×3 → WISDOM → LISTEN ×2 → PRACTICE, repeat."""
from app.services.chat_flow import decide_stage, UNDERSTAND, WISDOM, LISTEN, PRACTICE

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
