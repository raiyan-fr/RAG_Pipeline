"""Win trophies (plan v2, 2026-11-23): a solved problem earns a trophy from the god who helped.

Gemini (the reader) says what the person meant; code picks the step. The trophy line is
one of the approved lines, picked by the helper model, with a code fallback. Behind the
trophies_enabled switch: on for the panel's test scope, off for real users.
"""
from __future__ import annotations

import json
from datetime import timedelta

import pytest

from app.models.schemas import WSDoneMessage
from app.services import chat_flow, chat_settings_service, devotee_issues as di, devotee_memory, llm, return_flow
from tests.test_v25_memory import NOW, TODAY, UID, GOD, FakeDB, Reader, issue_with, raw_json, seed


def rep(stage, content="reply"):
    return {"stage": stage, "content": content}


def reading(**kw):
    base = {"clarity": "clear", "items": [], "points": [], "answered_points": [], "things": "unknown",
            "feeling_now": "", "did_practice": "unknown", "asks_for_practice": False,
            "confirms_solved": "unknown"}
    base.update(kw)
    return base


OVER = lambda iid: reading(items=[{"ref": iid, "kind": "resolved_claim"}])  # noqa: E731


# ── decide_win_stage ─────────────────────────────────────────────────────────

def test_they_say_it_is_over_the_god_confirms_once():
    assert chat_flow.decide_win_stage([], OVER("i1"), "i1") == chat_flow.R_WIN_CONFIRM


def test_a_claim_about_another_problem_is_not_this_problems_win():
    assert chat_flow.decide_win_stage([], OVER("i2"), "i1") is None


def test_things_are_better_the_god_asks_if_it_is_solved():
    assert chat_flow.decide_win_stage([], reading(things="better"), "i1") == chat_flow.R_SOLVED_ASK


def test_a_yes_after_either_ask_is_the_win():
    for ask in (chat_flow.R_WIN_CONFIRM, chat_flow.R_SOLVED_ASK):
        got = chat_flow.decide_win_stage([rep(ask)], reading(confirms_solved="yes"), "i1")
        assert got == chat_flow.R_WIN


def test_no_or_unclear_after_the_ask_goes_back_to_helping_and_is_not_asked_again_this_visit():
    for answer in ("no", "unknown"):
        assert chat_flow.decide_win_stage([rep(chat_flow.R_WIN_CONFIRM)], reading(confirms_solved=answer), "i1") is None
    later = [rep(chat_flow.R_SOLVED_ASK), rep(chat_flow.R_LISTEN)]
    assert chat_flow.decide_win_stage(later, OVER("i1"), "i1") is None
    assert chat_flow.decide_win_stage(later, reading(things="better"), "i1") is None


def test_an_acknowledgement_between_does_not_hide_the_ask():
    replies = [rep(chat_flow.R_WIN_CONFIRM), rep(chat_flow.ACK)]
    assert chat_flow.decide_win_stage(replies, reading(confirms_solved="yes"), "i1") == chat_flow.R_WIN


def test_nothing_after_a_win_and_nothing_for_a_solved_problem():
    assert chat_flow.decide_win_stage([rep(chat_flow.R_WIN)], OVER("i1"), "i1") is None
    assert chat_flow.decide_win_stage([], OVER("i1"), "i1", solved=True) is None


def test_no_labels_no_win_step():
    assert chat_flow.decide_win_stage([], None, "i1") is None
    assert chat_flow.decide_win_stage([], reading(things="same"), "i1") is None


# ── the reader ───────────────────────────────────────────────────────────────

def test_the_reader_asks_for_the_confirm_answer_and_reads_grief_as_healing():
    p = di.ISSUE_READER_PROMPT
    assert '"confirms_solved"' in p
    assert "found peace or can carry on" in p


def test_confirms_solved_is_parsed_and_anything_else_is_unknown():
    for raw, want in (("yes", "yes"), ("No", "no"), ("maybe", "unknown"), (None, "unknown")):
        got = di.parse_reader(raw_json(confirms_solved=raw), [], [])
        assert got["confirms_solved"] == want
    assert di.parse_reader(raw_json(), [], [])["confirms_solved"] == "unknown"
    assert "confirms_solved" in di.label_summary(di.parse_reader(raw_json(confirms_solved="yes"), [], []))


# ── the trophy line ──────────────────────────────────────────────────────────

def test_every_topic_has_three_lines_in_every_language():
    assert set(di.TROPHY_LINES) == set(di.TOPICS)
    for by_lang in di.TROPHY_LINES.values():
        assert set(by_lang) == set(di.TROPHY_LANGS)
        for lines in by_lang.values():
            assert len(lines) == 3 and all(2 <= len(x.split()) <= 5 for x in lines)
            assert all("—" not in x and "–" not in x for x in lines)


def test_the_approved_lines_lead_their_topics():
    assert di.TROPHY_LINES["job or exams"]["hinglish"][0] == "Nayi shuruaat"
    assert di.TROPHY_LINES["grief"]["hinglish"][0] == "Dil ko sukoon mila"
    assert di.TROPHY_LINES["health or fertility"]["hinglish"][0] == "Phir se taaqat mili"


def test_the_chat_language_picks_the_trophy_language():
    assert di.trophy_lang("en") == "english"
    assert di.trophy_lang("hi-en") == "hinglish"
    assert di.trophy_lang("hi") == "hindi"
    assert di.trophy_lang(None) == "hinglish"


def test_choices_leave_out_lines_the_person_already_has_until_all_are_taken():
    all3 = di.TROPHY_LINES["family"]["english"]
    assert di.trophy_choices("family", "english", [all3[0]]) == all3[1:]
    assert di.trophy_choices("family", "english", list(all3)) == all3
    assert di.trophy_choices("not a topic", "hindi") == di.TROPHY_LINES["other"]["hindi"]


def test_the_pick_must_be_one_of_the_numbers():
    ch = ["A", "B", "C"]
    assert di.parse_pick("2", ch) == "B"
    assert di.parse_pick("Line 3.", ch) == "C"
    assert di.parse_pick("4", ch) is None
    assert di.parse_pick("none", ch) is None
    assert di.parse_pick(None, ch) is None


def test_the_pick_prompt_lists_the_choices_and_no_problem_words_reach_the_trophy():
    p = di.pick_prompt("lost job", "naukri lag gayi!", ["Nayi shuruaat", "Raasta khul gaya"])
    assert "1. Nayi shuruaat" in p and "2. Raasta khul gaya" in p and "naukri lag gayi" in p
    rec = issue_with("lost job")
    rec["topic"] = "job or exams"
    t = di.make_trophy(rec, "Krishna", "Nayi shuruaat", "hinglish", TODAY)
    # issue_id (2 Dec): the server keys its copy on it, so a repeat or a repair never doubles a
    # trophy and the two copies can be matched exactly. An id, not words the person wrote.
    assert set(t) == {"line", "lang", "god", "topic", "solved_on", "days", "issue_id"}
    assert t["god"] == "krishna" and t["solved_on"] == TODAY.isoformat()
    assert t["issue_id"] == rec["issue_id"]


def test_days_count_from_the_day_the_problem_began():
    rec = issue_with("x", last=NOW - timedelta(days=40))
    rec["started_at"] = NOW - timedelta(days=40)
    assert di.make_trophy(rec, GOD, "L", "english", TODAY)["days"] == 41
    assert di.make_trophy(issue_with("y"), GOD, "L", "english", TODAY)["days"] == 1


def test_a_problem_is_solved_once():
    rec = issue_with("x")
    t = {"line": "Nayi shuruaat", "days": 3}
    assert di.mark_solved(rec, t, NOW) is True
    assert rec["status"] == di.STATUS_SOLVED and rec["trophy"]["line"] == "Nayi shuruaat" and rec["solved_at"] == NOW
    assert di.mark_solved(rec, {"line": "Other"}, NOW) is False and rec["trophy"]["line"] == "Nayi shuruaat"
    assert di.mark_solved(issue_with("y"), {}, NOW) is False


@pytest.mark.asyncio
async def test_pick_trophy_uses_the_helper_pick_and_falls_back_when_it_fails():
    rec = issue_with("lost job")
    rec["topic"] = "job or exams"
    picked = await return_flow.pick_trophy(rec, GOD, "naukri lag gayi", "hi-en", Reader("2"), [], TODAY)
    assert picked["line"] == "Mehnat rang laayi" and picked["lang"] == "hinglish"
    bad = await return_flow.pick_trophy(rec, GOD, "got the job", "en", Reader("I like it"), [], TODAY)
    assert bad["line"] == "A new beginning"

    async def boom(_):
        raise RuntimeError("down")
    down = await return_flow.pick_trophy(rec, GOD, "x", "hi", boom, ["नई शुरुआत"], TODAY)
    assert down["line"] == "मेहनत रंग लाई"


# ── the return chat, end to end in the plan ──────────────────────────────────

def old_issue(summary="job search"):
    rec = issue_with(summary, last=NOW - timedelta(days=2), sessions=("old",))
    rec["topic"] = "job or exams"
    rec["started_at"] = NOW - timedelta(days=9)
    return rec


async def plan(db, reader, history, query, trophies=True, chat_lang="hi-en"):
    return await return_flow.plan_turn(db, UID, GOD, "s2", history, query, reader, now=NOW,
                                       trophies=trophies, chat_lang=chat_lang)


@pytest.mark.asyncio
async def test_switch_off_a_problem_over_message_takes_the_normal_return_step():
    rec = old_issue()
    db = FakeDB()
    seed(db, rec)
    over = raw_json(items=[{"ref": rec["issue_id"], "kind": "resolved_claim"}])
    got = await plan(db, Reader(over), [], "naukri lag gayi!", trophies=False)
    assert got["stage"] not in (chat_flow.R_WIN_CONFIRM, chat_flow.R_WIN) and "trophy" not in got


@pytest.mark.asyncio
async def test_switch_on_problem_over_then_yes_gives_the_win_with_its_trophy():
    rec = old_issue()
    db = FakeDB()
    seed(db, rec)
    over = raw_json(items=[{"ref": rec["issue_id"], "kind": "resolved_claim"}])
    first = await plan(db, Reader(over), [], "naukri lag gayi!")
    assert first["stage"] == chat_flow.R_WIN_CONFIRM and "trophy" not in first

    history = [
        {"role": "user", "content": "naukri lag gayi!", "timestamp": NOW},
        {"role": "assistant", "content": "Sach mein? Poori tarah hal ho gayi?", "stage": chat_flow.R_WIN_CONFIRM,
         "issue_id": rec["issue_id"], "timestamp": NOW},
    ]
    yes = raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}], confirms_solved="yes")
    second = await plan(db, Reader(yes, "1"), history, "haan, poori tarah")
    assert second["stage"] == chat_flow.R_WIN
    days = (devotee_memory._today_ist() - (NOW - timedelta(days=9)).date()).days + 1
    assert second["trophy"]["line"] == "Nayi shuruaat" and second["trophy"]["days"] == days


# ── the god's notes ──────────────────────────────────────────────────────────

def test_the_win_notes_carry_only_the_step_and_facts():
    ret = {"summary": "job search", "trophy": {"days": 10}}
    ask = llm._v25_note(chat_flow.R_SOLVED_ASK, ret)
    confirm = llm._v25_note(chat_flow.R_WIN_CONFIRM, ret)
    win = llm._v25_note(chat_flow.R_WIN, ret)
    assert "job search" in ask and "fully solved" in ask
    assert "job search" in confirm and "Confirm" in confirm
    assert "job search" in win and "10 days" in win and "Celebrate" in win
    for note in (ask, confirm, win):
        assert "no verse, no practice" in note.lower()


# ── the switch and the app message ───────────────────────────────────────────

def test_the_switch_is_off_for_real_users_and_on_for_the_panel():
    assert chat_settings_service._DEFAULTS["trophies_enabled"] is False
    assert chat_settings_service._SCOPE_DEFAULTS["test"]["trophies_enabled"] is True


def test_the_done_message_carries_the_trophy_only_when_there_is_one():
    t = {"line": "Nayi shuruaat", "lang": "hinglish", "god": "krishna", "topic": "job or exams",
         "solved_on": "2026-11-04", "days": 10}
    msg = json.loads(WSDoneMessage(stage=chat_flow.R_WIN, trophy=t).model_dump_json())
    assert msg["trophy"] == t
    assert json.loads(WSDoneMessage(stage="practice").model_dump_json())["trophy"] is None


# ── trophy language (owner, 2 Dec) ───────────────────────────────────────────
# The chat language comes from llm._resolve_chat_language: "hindi" | "hinglish" | "en" | None.
# Bengali, Marathi, Tamil and Telugu have no lines of their own: English when the chat
# language is unclear and the app is set to one of them.

def test_trophy_language_reads_the_engines_own_language_names():
    assert di.trophy_lang("hindi") == "hindi"        # a Devanagari chat got the Roman Hinglish line
    assert di.trophy_lang("hinglish") == "hinglish"
    assert di.trophy_lang("en") == "english"


def test_bengali_marathi_tamil_telugu_app_users_get_english():
    for app_lang in ("bn", "mr", "ta", "te"):
        assert di.trophy_lang(None, app_lang) == "english"
    assert di.trophy_lang("hinglish", "bn") == "hinglish"  # the chat's own language still wins
    assert di.trophy_lang(None, "hi") == "hinglish"
    assert di.trophy_lang(None, None) == "hinglish"


@pytest.mark.asyncio
async def test_a_tamil_app_user_wins_an_english_trophy_through_the_whole_plan():
    rec = old_issue()
    db = FakeDB()
    seed(db, rec)
    over = raw_json(items=[{"ref": rec["issue_id"], "kind": "resolved_claim"}])
    first = await return_flow.plan_turn(db, UID, GOD, "s2", [], "வேலை கிடைத்தது", Reader(over), now=NOW,
                                        trophies=True, chat_lang=None, app_lang="ta")
    assert first["stage"] == chat_flow.R_WIN_CONFIRM
    history = [
        {"role": "user", "content": "வேலை கிடைத்தது", "timestamp": NOW},
        {"role": "assistant", "content": "Sach mein? Poori tarah hal ho gayi?", "stage": chat_flow.R_WIN_CONFIRM,
         "issue_id": rec["issue_id"], "timestamp": NOW},
    ]
    yes = raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}], confirms_solved="yes")
    got = await return_flow.plan_turn(db, UID, GOD, "s2", history, "aama, ellam sari aayiduchu", Reader(yes, "1"), now=NOW,
                                      trophies=True, chat_lang=None, app_lang="ta")
    assert got["stage"] == chat_flow.R_WIN
    assert got["trophy"]["lang"] == "english" and got["trophy"]["line"] == "A new beginning"


# ── the trophy rides only on the celebrate reply ──────────────────────────────
# The win plan is made BEFORE the reply. If the reply then takes another step (a loose
# safety signal in the same message makes generate_stream drop the return stage), the
# trophy must not go out: the app would show a card under a non-celebration reply and the
# server would save a trophy the engine never marks solved (process_turn needs R_WIN).

def _win_turn_frames(reply_stage):
    from unittest.mock import AsyncMock, patch

    from tests.test_shared_turn import _LLM, _live

    class _WinLLM(_LLM):
        async def return_chat_on(self, *args, **kwargs):
            return True

        async def generate_stream(self, query, context_chunks, history, language="en", **kwargs):
            kwargs["stage_result"]["stage"] = reply_stage
            yield self.reply

    trophy = di.make_trophy({"issue_id": "i-1", "topic": "job or exams"}, GOD, "Nayi shuruaat",
                            "hinglish", TODAY)
    plan = {"mode": "return", "stage": chat_flow.R_WIN, "trophy": trophy, "issue_id": "i-1",
            "pre_read": None}
    with patch("app.services.return_flow.plan_turn", AsyncMock(return_value=plan)), \
         patch("app.services.devotee_issues.process_turn", AsyncMock(return_value=None)):
        frames = _live(_WinLLM(), query="haan, ho gaya")
    return [f for f in frames if f["type"] == "done"][-1]


def test_the_celebrate_reply_carries_its_trophy():
    assert _win_turn_frames(chat_flow.R_WIN)["trophy"]["issue_id"] == "i-1"


def test_no_trophy_when_the_reply_took_another_step():
    assert _win_turn_frames(None).get("trophy") is None
    assert _win_turn_frames(chat_flow.C_VERSE).get("trophy") is None
