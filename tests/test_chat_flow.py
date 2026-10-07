"""Deterministic stage machine: UNDERSTAND ×2 → WISDOM → LISTEN ×2 → PRACTICE, then OPEN (no repeat)."""
from app.services.chat_flow import (
    decide_stage, is_safety_signal, UNDERSTAND, WISDOM, LISTEN, PRACTICE, OPEN,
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


def _reply(content: str = "", stage: str | None = None) -> dict:
    return {"content": content, "stage": stage}


# Legacy-row helpers: no recorded "stage" (rows saved before stage persistence
# existed, or turns where the stage machine was skipped) — decide_stage() must
# fall back to verse detection for these.
VERSE = _reply("The soul is eternal. I told Arjun —\n> na jayate\nmeaning here")
Q = _reply("Tell me — what has changed between you?")

# Tagged replies: the stage that was actually injected/recorded for that turn,
# regardless of whether the content happens to contain a verse. This is how
# every reply is recorded going forward (see chat.py / chat_history.py).
TAGGED_WISDOM_WITH_VERSE = _reply(
    "The soul is eternal. I told Arjun —\n> na jayate\nmeaning here", stage=WISDOM
)
TAGGED_WISDOM_NO_VERSE = _reply(
    "Khatu Shyam's own story of surrender, no scripture verse at all.", stage=WISDOM
)
TAGGED_UNDERSTAND = _reply("What happened between you two?", stage=UNDERSTAND)
TAGGED_LISTEN = _reply("That sounds heavy. What did you feel after?", stage=LISTEN)
TAGGED_PRACTICE = _reply("Light a lamp tonight and tell me how it felt.", stage=PRACTICE)


def _stages_over_full_cycle():
    """Simulate an obedient model with NO recorded stage (legacy rows) and
    collect the stage decided at each turn for two full cycles (12 replies)."""
    replies: list[dict] = []
    seen: list[str] = []
    for _ in range(12):
        stage = decide_stage(replies)
        seen.append(stage)
        replies.append(VERSE if stage == WISDOM else Q)  # model obeys the directive
    return seen


def test_single_cycle_shape():
    assert _stages_over_full_cycle()[:6] == [
        UNDERSTAND, UNDERSTAND, WISDOM, LISTEN, LISTEN, PRACTICE,
    ]


def test_arc_does_not_repeat_after_practice():
    # After the single practice the machine enters OPEN conversation and STAYS
    # there — it must NOT restart the understand arc (the post-puja restart loop)
    # and must NOT fire a second practice.
    assert _stages_over_full_cycle()[6:12] == [OPEN, OPEN, OPEN, OPEN, OPEN, OPEN]


def test_first_reply_is_understand():
    assert decide_stage([]) == UNDERSTAND


def test_greeting_counts_as_first_understand_turn():
    # Sequence: greeting(Q) → understand(Q) → the 3rd reply is WISDOM.
    # (The caller passes the greeting reply in, so it is one of these Q entries.)
    # This is WHY UNDERSTAND_TURNS is 2 and not 1: the greeting already spends one
    # understand turn, so 2 puts the verse on the 3rd reply — the product target —
    # while 1 would fire wisdom on the 2nd, before the user has answered a single
    # real question.
    greeting = _reply("Hello! I am right here with you. What is weighing on your heart today?")
    assert decide_stage([greeting]) == UNDERSTAND          # 2nd reply
    assert decide_stage([greeting, Q]) == WISDOM           # 3rd reply → wisdom


def test_wisdom_forced_after_two_understands():
    assert decide_stage([Q, Q]) == WISDOM
    # and it stays forced if more understand turns somehow accumulate
    assert decide_stage([Q, Q, Q]) == WISDOM


def test_legacy_rows_self_correct_when_model_ignores_wisdom_directive():
    # Legacy rows (no recorded stage): we told it WISDOM but it produced
    # another question (no verse) → stay forcing WISDOM.
    assert decide_stage([Q, Q, Q, Q]) == WISDOM
    assert decide_stage([Q, Q, Q, Q, Q]) == WISDOM


def test_practice_only_after_two_listens():
    assert decide_stage([Q, Q, Q, VERSE]) == LISTEN          # first follow-up
    assert decide_stage([Q, Q, Q, VERSE, Q]) == LISTEN       # second follow-up
    assert decide_stage([Q, Q, Q, VERSE, Q, Q]) == PRACTICE  # then practice


# --- RG-H53 regression: verse-less "STORY-ONLY" wisdom blocks (Khatu Shyam) ---

def test_tagged_wisdom_without_verse_still_advances_the_cycle():
    # This is the exact bug: a WISDOM-stage reply with NO "> " verse (a Khatu
    # Shyam STORY-ONLY block) must still be recognised as "wisdom delivered"
    # because its stage was recorded as WISDOM, not re-derived from the text.
    replies = [TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_WISDOM_NO_VERSE]
    assert decide_stage(replies) == LISTEN
    assert decide_stage(replies + [TAGGED_LISTEN]) == LISTEN
    assert decide_stage(replies + [TAGGED_LISTEN, TAGGED_LISTEN]) == PRACTICE


def test_tagged_wisdom_enters_open_after_practice():
    # A full tagged arc (verse-less STORY-ONLY wisdom included) must end in OPEN
    # conversation, never restart UNDERSTAND and never fire a second practice.
    replies = [TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_WISDOM_NO_VERSE,
               TAGGED_LISTEN, TAGGED_LISTEN, TAGGED_PRACTICE]
    assert decide_stage(replies) == OPEN


def test_stays_open_across_many_post_practice_turns():
    # Ten more turns of anything after the practice — always OPEN, never PRACTICE
    # or UNDERSTAND again.
    replies = [TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_WISDOM_WITH_VERSE,
               TAGGED_LISTEN, TAGGED_LISTEN, TAGGED_PRACTICE]
    tail: list[dict] = []
    for _ in range(10):
        s = decide_stage(replies + tail)
        assert s == OPEN, s
        tail.append(_reply("still here with you", stage=OPEN))


def test_tagged_wisdom_with_verse_behaves_same_as_untagged():
    # Sanity: for deities whose wisdom always has a verse (Krishna/Shiva), the
    # tagged and legacy paths agree.
    replies = [TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_UNDERSTAND, TAGGED_WISDOM_WITH_VERSE]
    assert decide_stage(replies) == LISTEN


# ── ACK exception: a bare "ok" gets a short reply outside the arc ─────────────
from app.services import chat_flow  # noqa: E402

def _r(stage):
    return {"content": "...", "stage": stage}


def test_is_acknowledgment():
    for t in ("ok", "thank you", "haan ji", "🙏", "हाँ", "theek hai", "Thanks!"):
        assert chat_flow.is_acknowledgment(t), t
    for t in ("ok but what should I do", "mera boss", "thank you, par ab kya karu main"):
        assert not chat_flow.is_acknowledgment(t), t


def test_ack_replaces_due_arc_stage():
    replies = [_r(chat_flow.UNDERSTAND), _r(chat_flow.UNDERSTAND)]
    assert chat_flow.decide_stage(replies) == chat_flow.WISDOM
    assert chat_flow.apply_ack_exception("ok", replies, chat_flow.WISDOM) == chat_flow.ACK
    assert chat_flow.apply_ack_exception("mera boss daantta hai", replies, chat_flow.WISDOM) == chat_flow.WISDOM


def test_ack_reply_does_not_advance_the_arc():
    replies = [_r(chat_flow.UNDERSTAND), _r(chat_flow.UNDERSTAND), _r(chat_flow.ACK)]
    assert chat_flow.decide_stage(replies) == chat_flow.WISDOM  # wisdom still due


def test_second_ack_in_a_row_resumes_the_arc():
    replies = [_r(chat_flow.UNDERSTAND), _r(chat_flow.UNDERSTAND), _r(chat_flow.ACK)]
    assert chat_flow.apply_ack_exception("ok", replies, chat_flow.WISDOM) == chat_flow.WISDOM


def test_ack_never_overrides_open_or_crisis():
    assert chat_flow.apply_ack_exception("ok", [], chat_flow.OPEN) == chat_flow.OPEN
    flagged = [_r(chat_flow.SAFETY)]
    assert chat_flow.decide_stage(flagged) == chat_flow.OPEN
    assert chat_flow.apply_ack_exception("ok", flagged, chat_flow.decide_stage(flagged)) == chat_flow.OPEN


# ── V14 mood flow ─────────────────────────────────────────────────────────────

def test_mood_flow_defaults_to_mood():
    assert chat_flow.decide_mood_stage([], "mera mann pareshan hai") == chat_flow.MOOD


def test_mood_flow_practice_on_request_after_first_reply():
    assert chat_flow.decide_mood_stage([], "koi upay batao") == chat_flow.MOOD  # nothing heard yet
    assert chat_flow.decide_mood_stage([_r(chat_flow.MOOD)], "koi upay batao") == chat_flow.PRACTICE
    assert chat_flow.decide_mood_stage([_r(chat_flow.MOOD)], "कोई उपाय बताओ") == chat_flow.PRACTICE


def test_mood_flow_practice_at_the_arcs_usual_point():
    replies = [_r(chat_flow.MOOD)] * chat_flow.MOOD_PRACTICE_AFTER
    assert chat_flow.decide_mood_stage(replies, "hmm theek") == chat_flow.PRACTICE
    # ACK replies don't count toward it
    assert chat_flow.decide_mood_stage(replies[:-1] + [_r(chat_flow.ACK)], "achha") == chat_flow.MOOD


def test_mood_flow_one_practice_per_session():
    replies = [_r(chat_flow.MOOD), _r(chat_flow.PRACTICE)] + [_r(chat_flow.MOOD)] * 6
    assert chat_flow.decide_mood_stage(replies, "koi aur puja?") == chat_flow.MOOD


def test_mood_flow_crisis_session_stays_open():
    assert chat_flow.decide_mood_stage([_r(chat_flow.SAFETY)], "koi upay") == chat_flow.OPEN


def test_ack_applies_in_mood_flow():
    assert chat_flow.apply_ack_exception("ok", [_r(chat_flow.MOOD)], chat_flow.MOOD) == chat_flow.ACK


def test_questions_in_a_row():
    q = {"content": "Kya hua?", "stage": "mood"}
    s = {"content": "Main yahin hoon.", "stage": "mood"}
    assert chat_flow.questions_in_a_row([s, q, q]) == 2
    assert chat_flow.questions_in_a_row([q, s]) == 0


# ── Companion decision table (README §4) ──────────────────────────────────────
def _r(stage, content="x"):
    return {"role": "assistant", "stage": stage, "content": content}


def test_companion_decision_table():
    d = chat_flow.decide_companion_stage
    assert d([], "i am sad") == chat_flow.C_FIND
    assert d([], "i lost my job and my wife is angry with me") == chat_flow.C_CONFIRM
    assert d([_r(chat_flow.C_FIND)], "pata nahi") == chat_flow.C_FIND_CHOICES
    assert d([_r(chat_flow.C_FIND), _r(chat_flow.C_FIND)], "sad") == chat_flow.C_CONFIRM
    # the model judged the check still vague and asked what it is about → their answer is checked
    assert d([_r(chat_flow.C_FIND), _r(chat_flow.C_CLARIFY)], "kaam") == chat_flow.C_CONFIRM
    assert d([], "give me a mantra") == chat_flow.C_FIND_ASK_FIRST
    assert d([_r(chat_flow.C_CONFIRM)], "haan") == chat_flow.C_VERSE
    assert d([_r(chat_flow.C_CONFIRM)], "no one talks to me") == chat_flow.C_VERSE
    assert d([_r(chat_flow.C_CONFIRM)], "no") == chat_flow.C_FIND
    assert d([_r(chat_flow.C_CONFIRM)], "no, it is that i feel it is my fault") == chat_flow.C_CONFIRM
    # the verse is compulsory: after CONFIRM_CAP checks, a "no" no longer loops
    two_checks = [_r(chat_flow.C_CONFIRM), _r(chat_flow.C_CONFIRM)]
    assert d(two_checks, "no") == chat_flow.C_VERSE
    assert d(two_checks, "no, it is that i feel it is my fault") == chat_flow.C_VERSE
    verse_turn = {"content": "> shloka\n> — Gita\nok?", "stage": chat_flow.C_VERSE}  # a verse appeared
    assert d([verse_turn], "that helps") == chat_flow.C_TALK_OFFER
    assert d([_r(chat_flow.C_TALK_OFFER)], "yes") == chat_flow.PRACTICE
    assert d([_r(chat_flow.C_TALK_OFFER)], "not now") == chat_flow.C_TALK
    assert d([_r(chat_flow.C_VERSE)], "kya karu ab") == chat_flow.PRACTICE
    assert d([_r(chat_flow.PRACTICE)], "anything") == chat_flow.OPEN
    assert d([_r(chat_flow.C_TALK)], "bye") == chat_flow.C_CLOSE


# ── Companion: every god message ends on a question (2026-10-02) ──────────────
def test_companion_fallback_question_and_fixed_chips():
    import asyncio
    from app.services import llm

    ask = llm._companion_fallback_question
    assert ask(chat_flow.C_TALK, "en", "I hear you.") == "What feels hardest about it right now?"
    assert ask(chat_flow.C_TALK, "hi-en", "Main samajh raha hoon.") == "Abhi sabse mushkil kya lag raha hai?"
    assert ask(chat_flow.C_TALK, "en", "What happened then?") == ""        # already asked
    assert ask(chat_flow.C_CONFIRM, "en", "So it is work.") == ""          # code-owned line

    svc = llm.LLMService.__new__(llm.LLMService)
    chips = asyncio.run(svc.generate_suggestions(
        "haan", "So your boss shouts at you.\n\nIs that right?", "en",
        stage=chat_flow.C_CONFIRM, companion=True,
    ))
    assert chips == ["Yes", "Not quite"]


def test_v16_offers_practice_instead_of_forcing_it():
    m = lambda s="mood": {"content": "x.", "stage": s}  # noqa: E731
    five = [m() for _ in range(5)]
    # where v14/v15 force the practice, v16 offers it
    assert chat_flow.decide_mood_stage(five, "office mein dost se ladai") == chat_flow.PRACTICE
    assert chat_flow.decide_light_stage(five, "office mein dost se ladai") == chat_flow.OFFER
    # yes to the offer → practice; no → keep talking
    offered = five + [m(chat_flow.OFFER)]
    assert chat_flow.decide_light_stage(offered, "haan") == chat_flow.PRACTICE
    assert chat_flow.decide_light_stage(offered, "abhi nahi, pehle baat karni hai") == chat_flow.MOOD
    # a declined offer comes back only after 3 more replies
    declined = offered + [m()]
    assert chat_flow.decide_light_stage(declined, "hmm theek") == chat_flow.MOOD
    assert chat_flow.decide_light_stage(declined + [m(), m()], "aur kya") == chat_flow.OFFER
    # asking for an upay gives it at once, no offer
    assert chat_flow.decide_light_stage(five[:2], "koi upay batao") == chat_flow.PRACTICE



def test_v17_verse_once_they_say_what_is_wrong():
    m = lambda s="mood": {"content": "x?", "stage": s}  # noqa: E731
    said = "meri dost se ladai ho gayi woh baat nahi kar raha"
    v = lambda r, q: chat_flow.decide_light_stage(r, q, verse_moment=True)  # noqa: E731
    assert v([m()], said) == chat_flow.MOOD                                 # still the greeting
    two = [m(), m()]
    assert v(two, "kya hi batau") == chat_flow.MOOD                         # vague
    assert v(two, "main bata dunga to aap kya karoge") == chat_flow.MOOD    # asking back
    assert v(two, said) == chat_flow.MOOD                                   # named: understand it first
    vu = lambda r, q, u: chat_flow.decide_light_stage(r, q, verse_moment=True, user_msgs=u)  # noqa: E731
    assert vu([m()] * 3, "kal raat se", ["hi", said]) == chat_flow.L_VERSE   # one exchange later: verse
    rich = "meri best friend se kal bahut badi ladai ho gayi aur ab woh mera phone bhi nahi utha rahi"
    assert v(two, rich) == chat_flow.L_VERSE                                # rich message: verse at once
    assert v([m()] * 4, "bas aise hi baat karne ka mann tha") == chat_flow.MOOD   # small talk, no problem named
    assert v([m()] * 5, "bas aise hi") == chat_flow.L_VERSE                  # 5 replies, no verse: it comes now
    assert v(two + [m(chat_flow.L_VERSE)], "haan woh bahut gussa hai mujhpe") == chat_flow.MOOD  # once
    assert chat_flow.decide_light_stage(two, rich) == chat_flow.MOOD        # v16: no verse moment



def test_v17_verse_retried_once_if_the_verse_turn_had_none():
    m = lambda s="mood", c="x?": {"content": c, "stage": s}  # noqa: E731
    v = lambda r, q: chat_flow.decide_light_stage(r, q, verse_moment=True)  # noqa: E731
    skipped = [m(), m(), m(chat_flow.L_VERSE, "No verse here, just comfort?")]
    assert v(skipped, "haan woh baat nahi karta") == chat_flow.MOOD            # 1 reply later: not yet
    assert v(skipped + [m()], "haan woh baat nahi karta") == chat_flow.L_VERSE  # 2 later: retry
    retried = skipped + [m(), m(chat_flow.L_VERSE, "Still none?")]
    assert v(retried + [m(), m()], "aur kya karu bataiye zara") != chat_flow.L_VERSE  # only one retry
    landed = [m(), m(), m(chat_flow.L_VERSE, "> shloka\n> — Gita\nok?")]
    assert v(landed + [m()], "haan woh baat nahi karta") == chat_flow.MOOD     # verse appeared: done

def test_companion_retries_verse_once_when_none_appeared():
    r = lambda s, c="x?": {"content": c, "stage": s}  # noqa: E731
    skipped = [r(chat_flow.C_FIND), r(chat_flow.C_CONFIRM), r(chat_flow.C_VERSE, "Comfort only?")]
    assert chat_flow.decide_companion_stage(skipped, "haan, woh baat nahi karti") == chat_flow.C_TALK
    talked = skipped + [r(chat_flow.C_TALK)]
    assert chat_flow.decide_companion_stage(talked, "roz jhagda hota hai paison par") == chat_flow.C_VERSE
    retried = talked + [r(chat_flow.C_VERSE, "Still none?")]
    assert chat_flow.decide_companion_stage(retried, "haan") == chat_flow.C_TALK_OFFER   # only one retry
    landed = [r(chat_flow.C_FIND), r(chat_flow.C_CONFIRM), r(chat_flow.C_VERSE, "> shloka\n> — Gita\nok?")]
    assert chat_flow.decide_companion_stage(landed, "haan") == chat_flow.C_TALK_OFFER    # unchanged when it landed



def test_v17_verse_fires_on_named_problem_not_word_count():
    m = lambda s="mood": {"content": "x?", "stage": s}  # noqa: E731
    v = lambda r, q, u: chat_flow.decide_light_stage(r, q, verse_moment=True, user_msgs=u)  # noqa: E731
    # the CEO's chat: short words, a real problem
    assert v([m()] * 3, "a while", ["hi", "dont know", "feeling sad"]) == chat_flow.MOOD
    assert v([m()] * 4, "failing", ["hi", "dont know", "feeling sad", "a while"]) == chat_flow.L_VERSE
    # small talk, many words: no verse
    assert v([m()] * 3, "nahi nahi it was a regular day nothign special",
             ["hello bagwan", "aur kya chal raha hai", "kuch khas nahi"]) == chat_flow.MOOD



def test_short_typed_nods_are_acknowledgments():
    for q in ["hn", "thik h", "tk", "hanji", "okie", "achaa"]:
        assert chat_flow.is_acknowledgment(q), q
    m = lambda s="mood": {"content": "x?", "stage": s}  # noqa: E731
    assert chat_flow.decide_light_stage([m()] * 4, "hn", verse_moment=True,
                                        user_msgs=["feeling sad", "failing"]) != chat_flow.L_VERSE
    assert not chat_flow.is_acknowledgment("h mujhe job nahi mili")   # real content still counts


def test_v17_verse_waits_for_what_happened_not_a_feeling():
    m = lambda s="mood": {"content": "x?", "stage": s}  # noqa: E731
    v = lambda r, q, u: chat_flow.decide_light_stage(r, q, verse_moment=True, user_msgs=u)  # noqa: E731
    # the panel chat (2026-10-06): feelings only → no verse yet
    assert v([m()] * 3, "bahut kuch ho chuka hain", ["Kaise ho aap", "Main thoda preshan hu"]) == chat_flow.MOOD
    assert v([m()] * 3, "tension bhi hai", ["hi", "pareshan hoon"]) == chat_flow.MOOD
    # a situation arrives → understand it first, the verse comes on the next turn
    assert v([m()] * 3, "office mein boss roz daant-ta hai", ["hi", "pareshan hoon"]) == chat_flow.MOOD
    assert v([m()] * 4, "sabke saamne", ["hi", "pareshan hoon", "office mein boss roz daant-ta hai"]) == chat_flow.L_VERSE
    assert v([m()] * 3, "dost ne dhokha diya", ["hi", "kuch nahi"]) == chat_flow.MOOD
    assert v([m()] * 4, "haan", ["hi", "kuch nahi", "dost ne dhokha diya"]) == chat_flow.MOOD   # a bare nod: not yet
    # feelings only for 4 replies → the verse still comes (it is compulsory)
    assert v([m()] * 4, "bas mann bhaari hai", ["hi", "pareshan hoon", "pata nahi", "bahut kuch"]) == chat_flow.L_VERSE
    # domain words alone are not a feeling: small talk about office/job gets no verse
    assert v([m()] * 3, "office se aaya, job theek hai", ["hi", "exam khatam"]) == chat_flow.MOOD


def test_v17_verse_comes_even_when_no_word_list_matches():
    # Krishna panel chat 2026-10-07: 7 turns + an upay, never a verse — no message hit a word list.
    users = ["Hello", "kaise ho aap", "Kuch theek nhi hain sab khatm hote ja raha hain",
             "Main jis ladki se pyar karta hu vo kisi or se shadi kar rhi hain", "kya hi btau ab apko",
             "Ghar vale hi to nhi maan rahe uske"]
    replies, stages = [], []
    for i, q in enumerate(users):
        stage = chat_flow.decide_light_stage(replies, q, verse_moment=True, user_msgs=users[:i])
        stages.append(stage)
        replies.append({"content": "x?", "stage": stage})
    assert stages[-1] == chat_flow.L_VERSE and chat_flow.L_VERSE not in stages[:-1]
    five = [{"content": "x?", "stage": "mood"}] * 5
    assert chat_flow.decide_light_stage(five, "hn", verse_moment=True) != chat_flow.L_VERSE        # a nod
    assert chat_flow.decide_light_stage(five, "aap kya karoge", verse_moment=True) != chat_flow.L_VERSE  # asks back
