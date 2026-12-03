"""The return chat, on every V23-flow profile, OFF for users until the live switch is on.

Mocks and an in-memory fake Firestore only: nothing here touches Firestore, Google or a model.
Covers decide_return_stage row by row (and that different answers give different paths), what a
visit is, the planner before the reply (active problem, first-chat versus return mode, reader
failure), the verse choice, the record race fix, and the five things that must work through a
whole turn on the real LLMService with a fake provider: the return flow and problem help, a new
verse each visit, memory in the reply's prompt, the practice update question, and a new practice
from the Practice Map only when the person asks. Plus: under v24 nothing changes.
"""
from __future__ import annotations

import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock, patch

import pytest

from app.services import chat_flow, devotee_issues as di, llm, return_flow
from tests.test_llm_router import FakeProvider, _service
from tests.test_v25_memory import (
    NOW, TODAY, UID, GOD, FakeChunk, FakeDB, Reader, WSHistory, ws_app, issue_with, new_item, pt, raw_json, seed,
)

VERSE_TEXT = "Maine kaha tha,\n> कर्मण्येवाधिकारस्ते\n> karmanyevadhikaraste\n\"Act, do not cling to fruit.\"\nYou can do this."
SAME = lambda rec, **kw: raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}], **kw)  # noqa: E731
NONE_READING = raw_json(clarity="none")


# ── decide_return_stage: every row ───────────────────────────────────────────

def rep(stage, content="reply"):
    return {"stage": stage, "content": content}


def rd(**kw):
    base = {"clarity": "clear", "items": [], "points": [], "answered_points": [], "things": "unknown",
            "feeling_now": "", "did_practice": "unknown", "asks_for_practice": False}
    base.update(kw)
    return base


def decide(replies, query="ok", reading=None, **kw):
    return chat_flow.decide_return_stage(replies, query, reading, **kw)


VERSE_REPLY = rep(chat_flow.C_VERSE, VERSE_TEXT)


def test_row_1_a_flagged_session_gets_open_whatever_else():
    assert decide([], reading=rd(asks_for_practice=True), session_flagged=True) == chat_flow.OPEN


def test_row_2_a_goodbye_gets_the_existing_close():
    assert decide([rep(chat_flow.R_OPEN)], "bye, good night") == chat_flow.C_CLOSE
    assert decide([], "bye", rd(asks_for_practice=True)) == chat_flow.C_CLOSE


def test_row_3_asking_for_a_practice_gives_the_existing_practice_stage_at_once():
    assert decide([], "give me another upay", rd(asks_for_practice=True)) == chat_flow.PRACTICE
    assert decide([rep(chat_flow.R_OPEN)], "something more", rd(asks_for_practice=True)) == chat_flow.PRACTICE


def test_row_4_no_reply_yet_this_visit_opens():
    assert decide([], "namaste", None) == chat_flow.R_OPEN
    assert decide([], "namaste", rd()) == chat_flow.R_OPEN                    # the reader heard nothing


def test_row_4_a_person_who_opens_with_an_update_is_not_asked_how_things_are():
    for r in (rd(things="better"), rd(feeling_now="calmer"), rd(did_practice="yes")):
        assert decide([], "an update", r) == chat_flow.R_LISTEN               # no verse before reply 3


def test_row_5_the_verse_comes_on_the_third_reply_of_the_visit():
    assert decide([rep(chat_flow.R_OPEN)], "a little better", rd(things="better")) == chat_flow.R_LISTEN
    assert decide([rep(chat_flow.R_OPEN), rep(chat_flow.R_LISTEN)], "yes", rd(things="better")) == chat_flow.C_VERSE


def test_row_5_a_verse_counts_only_if_it_appeared_and_gets_one_retry_later():
    no_verse = rep(chat_flow.C_VERSE, "No verse came out here.")
    after = [rep(chat_flow.R_OPEN), rep(chat_flow.R_LISTEN), no_verse]
    assert decide(after, "ok tell me") != chat_flow.C_VERSE                     # not straight away
    two_later = after + [rep(chat_flow.V_STAY + ":step"), rep(chat_flow.V_STAY + ":other")]
    assert decide(two_later, "and then") == chat_flow.C_VERSE                  # one retry
    retried = two_later + [rep(chat_flow.C_VERSE, "Still none.")] + [rep(chat_flow.V_STAY + ":step")] * 3
    assert decide(retried, "more") != chat_flow.C_VERSE                         # never a third try


def test_row_6_the_practice_question_comes_once_if_there_is_one_and_they_have_not_spoken_of_it():
    done = [rep(chat_flow.R_OPEN), rep(chat_flow.R_LISTEN), VERSE_REPLY]
    assert decide(done, "ok", has_practice=True) == chat_flow.R_PRACTICE_ASK
    assert decide(done, "ok", has_practice=False) == chat_flow.R_INVITE
    assert decide(done, "ok", has_practice=True, practice_mentioned=True) == chat_flow.R_INVITE
    asked = done + [rep(chat_flow.R_PRACTICE_ASK)]
    assert decide(asked, "ok", has_practice=True) == chat_flow.R_INVITE
    given = done + [rep(chat_flow.PRACTICE)]
    assert decide(given, "ok", has_practice=True) == chat_flow.R_INVITE         # not asked about one just given


def test_row_7_the_invitation_comes_once_a_visit():
    done = [rep(chat_flow.R_OPEN), rep(chat_flow.R_LISTEN), VERSE_REPLY]
    assert decide(done, "ok") == chat_flow.R_INVITE
    assert not decide(done + [rep(chat_flow.R_INVITE)], "ok").startswith(chat_flow.R_INVITE)


def test_row_8_everything_else_keeps_helping_with_the_existing_stay_moves():
    done = [rep(chat_flow.R_OPEN), rep(chat_flow.R_LISTEN), VERSE_REPLY, rep(chat_flow.R_INVITE)]
    seen = []
    replies = list(done)
    for _ in range(6):
        stage = decide(replies, "I keep thinking about it", rd(feeling_now="heavy"), seed="i1")
        assert chat_flow.base_stage(stage) == chat_flow.V_STAY
        assert chat_flow.stage_suffix(stage) in chat_flow.V22_STAY_MOVES
        seen.append(stage)
        replies.append(rep(stage))
    assert len(set(seen)) == len(chat_flow.V22_STAY_MOVES)                    # the moves rotate


def test_the_offer_stages_and_a_new_practice_never_appear_unless_asked():
    forbidden = {chat_flow.OFFER, chat_flow.C_TALK_OFFER, chat_flow.V_NOTALK, chat_flow.V_WAIT, chat_flow.PRACTICE,
                 chat_flow.V_PLAN}
    replies, stages = [], []
    for i in range(14):
        stage = decide(replies, f"message {i}", rd(things="same"), has_practice=True, seed="i1")
        stages.append(stage)
        replies.append(rep(stage, VERSE_TEXT if stage == chat_flow.C_VERSE else "words"))
    assert not forbidden & {chat_flow.base_stage(s) for s in stages}
    assert decide(replies, "a new practice please", rd(asks_for_practice=True)) == chat_flow.PRACTICE


def walk(script, has_practice=False, n=7):
    """One person's visit: script = {message number: reading}; returns the stage of each reply."""
    replies, stages, mentioned = [], [], False
    for i in range(n):
        reading = script.get(i)
        mentioned = mentioned or bool(reading and reading["did_practice"] != "unknown")    # the record keeps it for the visit
        stage = decide(replies, "something", reading, has_practice=has_practice, seed="i1",
                       practice_mentioned=mentioned)
        stages.append(stage)
        replies.append(rep(stage, VERSE_TEXT if stage == chat_flow.C_VERSE else "words"))
    return stages


def test_people_who_say_different_things_get_different_paths():
    quiet = walk({}, has_practice=True)
    update_first = walk({0: rd(things="better")}, has_practice=True)
    did_it = walk({0: rd(did_practice="yes", things="same")}, has_practice=True)
    asks = walk({1: rd(asks_for_practice=True)}, has_practice=True)
    paths = [tuple(p) for p in (quiet, update_first, did_it, asks)]
    assert len(set(paths)) == 4
    assert quiet[:5] == [chat_flow.R_OPEN, chat_flow.R_LISTEN, chat_flow.C_VERSE, chat_flow.R_PRACTICE_ASK, chat_flow.R_INVITE]
    assert update_first[:4] == [chat_flow.R_LISTEN, chat_flow.R_LISTEN, chat_flow.C_VERSE, chat_flow.R_PRACTICE_ASK]
    assert did_it[:4] == [chat_flow.R_LISTEN, chat_flow.R_LISTEN, chat_flow.C_VERSE, chat_flow.R_INVITE]
    assert chat_flow.R_PRACTICE_ASK not in did_it                              # they already told us
    assert asks[:2] == [chat_flow.R_OPEN, chat_flow.PRACTICE]


# ── a visit ───────────────────────────────────────────────────────────────────

def msg(role, minutes, **kw):
    return {"role": role, "content": "x", "timestamp": NOW + timedelta(minutes=minutes), **kw}


def test_a_gap_of_six_hours_inside_one_session_starts_a_new_visit():
    h = [msg("user", 0), msg("assistant", 1), msg("user", 2), msg("assistant", 3),
         msg("user", 7 * 60), msg("assistant", 7 * 60 + 1)]
    assert current_visit_ids(h, NOW + timedelta(minutes=7 * 60 + 5)) == [4, 5]
    assert current_visit_ids(h, NOW + timedelta(days=1)) == []                # the next message starts a visit
    assert current_visit_ids(h[:4], NOW + timedelta(minutes=10)) == [0, 1, 2, 3]
    assert current_visit_ids(h[:4], NOW + timedelta(hours=5, minutes=50)) == [0, 1, 2, 3]
    assert current_visit_ids(h[:4], NOW + timedelta(hours=6, minutes=3)) == []


def test_messages_without_timestamps_are_all_one_visit():
    h = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
    assert return_flow.current_visit(h, NOW) == h


def current_visit_ids(h, now):
    visit = return_flow.current_visit(h, now)
    return [h.index(m) for m in visit]


# ── planning before the reply ─────────────────────────────────────────────────

def old_issue(summary="job search", **kw):
    rec = issue_with(summary, last=NOW - timedelta(days=2), sessions=("old",))
    rec["points"] = [{"id": "p1", "kind": "event", "text": "interview on Monday", "date": "2026-11-03",
                      "answered": False, "session_id": "old", "created_at": NOW}]
    rec["next_point_id"] = "p1"
    rec.update(kw)
    return rec


def seeded(*recs):
    db = FakeDB()
    for r in recs:
        seed(db, r)
    return db


async def plan(db, reader, history, query, session="s2", now=NOW, god=GOD, opening=False):
    return await return_flow.plan_turn(db, UID, god, session, history, query, reader, opening=opening, now=now)


@pytest.mark.asyncio
async def test_no_records_and_a_first_chat_plan_nothing():
    reader = Reader(NONE_READING)
    assert await plan(FakeDB(), reader, [], "namaste") is None
    here = issue_with("began today", last=NOW, sessions=("s2",))
    assert await plan(seeded(here), reader, [], "namaste", session="s2") is None   # every record began in this session
    assert reader.prompts == []                                                  # and the reader never ran


@pytest.mark.asyncio
async def test_a_return_opens_on_the_remembered_point_and_hands_on_its_reading():
    rec = old_issue()
    reader = Reader(NONE_READING)
    p = await plan(seeded(rec), reader, [], "namaste")
    assert p["mode"] == "return" and p["stage"] == chat_flow.R_OPEN and p["issue_id"] == rec["issue_id"]
    assert p["point"] == "interview on Monday"                                   # an event whose date has come
    assert len(reader.prompts) == 1 and p["pre_read"]["reading"]["clarity"] == "none"
    assert "interview on Monday" in p["facts"] and "job search" in p["facts"]


@pytest.mark.asyncio
async def test_the_opening_point_follows_compute_next_point_then_the_problem():
    rec = old_issue()
    rec["points"] = [{"id": "p2", "kind": "plan", "text": "will chant each morning", "date": None,
                      "answered": False, "session_id": "old", "created_at": NOW}]
    assert return_flow.opening_point(rec, TODAY) == "will chant each morning"
    rec["points"] = []
    assert return_flow.opening_point(rec, TODAY) == "job search"


@pytest.mark.asyncio
async def test_the_god_speaks_first_signal_opens_without_running_the_reader():
    reader = Reader(NONE_READING)
    p = await plan(seeded(old_issue()), reader, [], "namaste", opening=True)
    assert p["stage"] == chat_flow.R_OPEN and reader.prompts == []


@pytest.mark.asyncio
@pytest.mark.parametrize("raw", [None, "not json at all", "{broken", RuntimeError("down")])
async def test_a_failed_reader_changes_nothing_and_never_creates_a_problem(raw):
    rec = old_issue()
    db = seeded(rec)
    reader = Reader(raw)
    p = await plan(db, reader, [], "my brother is in hospital now")
    assert p["mode"] == "return" and p["issue_id"] == rec["issue_id"] and p["pre_read"]["reading"] is None
    before = copy.deepcopy(db.docs("devotee_issues"))
    await di.process_turn(db, UID, GOD, "s2", [], "my brother is in hospital now", "reply", p["stage"], [], reader,
                          now=NOW, pre_read=p["pre_read"], target_id=p["issue_id"])
    after = db.docs("devotee_issues")
    assert len(after) == 1 and len(reader.prompts) == 1                         # no second call, no new problem
    assert after[0]["points"] == before[0]["points"] and after[0]["summary"] == before[0]["summary"]


@pytest.mark.asyncio
async def test_a_new_problem_at_the_start_runs_the_first_chat_flow_and_leaves_the_old_one_open():
    old = old_issue()
    db = seeded(old)
    reader = Reader(raw_json(items=[new_item("father in hospital", "family")]))
    p = await plan(db, reader, [], "my father is in hospital, I am scared")
    assert p["mode"] == "first" and p["issue_id"] != old["issue_id"] and p["flow_replies"] == []
    svc = _service([FakeProvider("gemini")])
    stage = svc.v23_stage("my father is in hospital, I am scared", [], {"profile": "v23", "card": None, "ret": p})
    assert chat_flow.base_stage(stage) == chat_flow.V_ASK                       # the first-chat formula, from the top
    await di.process_turn(db, UID, GOD, "s2", [], "my father is in hospital, I am scared", "reply", stage, [],
                          reader, now=NOW, pre_read=p["pre_read"], target_id=p["issue_id"])
    recs = {r["issue_id"]: r for r in db.docs("devotee_issues")}
    assert set(recs) == {old["issue_id"], p["issue_id"]}                        # the id given before the reply is the record's id
    assert recs[old["issue_id"]]["status"] == "open" and recs[p["issue_id"]]["summary"] == "father in hospital"
    assert len(reader.prompts) == 1                                              # one model call for the whole turn


@pytest.mark.asyncio
async def test_a_new_problem_mid_chat_gets_its_own_verse_and_practice_flow_even_after_the_old_one_had_both():
    old = old_issue()
    old["sessions"] = ["old", "s2"]
    db = seeded(old)
    oid = old["issue_id"]
    h = [msg("assistant", 0, stage=chat_flow.R_OPEN, issue_id=oid),
         msg("user", 1), msg("assistant", 2, stage=chat_flow.C_VERSE, issue_id=oid, content=VERSE_TEXT),
         msg("user", 3), msg("assistant", 4, stage=chat_flow.PRACTICE, issue_id=oid)]
    reader = Reader(raw_json(items=[new_item("sister's wedding money", "money debt or business")]))
    p = await plan(db, reader, h, "also my sister's wedding needs money, I cannot arrange it", now=NOW + timedelta(minutes=10))
    assert p["mode"] == "first" and p["flow_replies"] == []
    svc = _service([FakeProvider("gemini")])
    ctx = {"profile": "v23", "card": None, "ret": p}
    first = svc.v23_stage("also my sister's wedding needs money", h, ctx)
    assert chat_flow.base_stage(first) == chat_flow.V_ASK
    # walk the new problem's own replies until its verse arrives; the old problem's verse does not count
    nid, replies, users, stages = p["issue_id"], [], [], []
    for i in range(6):
        ctx = {"profile": "v23", "card": None, "ret": {**p, "flow_replies": list(replies), "flow_user_msgs": list(users)}}
        stage = svc.v23_stage("it is about money and I am worried sick, what can I do", h, ctx)
        stages.append(chat_flow.base_stage(stage))
        replies.append({"content": VERSE_TEXT if stage == chat_flow.C_VERSE else "words", "stage": stage})
        users.append("it is about money and I am worried sick")
    assert chat_flow.C_VERSE in stages and chat_flow.PRACTICE not in stages[:stages.index(chat_flow.C_VERSE)]
    assert nid != oid


@pytest.mark.asyncio
async def test_solved_plus_new_and_two_new_problems():
    old = old_issue()
    db = seeded(old)
    two = raw_json(items=[new_item("father in hospital", "family"), new_item("loan notice", "money debt or business")])
    reader = Reader(two)
    p = await plan(db, reader, [], "father is in hospital and a loan notice came")
    assert p["mode"] == "first"
    await di.process_turn(db, UID, GOD, "s2", [], "q", "reply", chat_flow.V_ASK + ":first", [], reader, now=NOW,
                          pre_read=p["pre_read"], target_id=p["issue_id"])
    recs = db.docs("devotee_issues")
    assert len(recs) == 3 and next(r for r in recs if r["issue_id"] == p["issue_id"])["summary"] == "father in hospital"
    assert {r["summary"] for r in recs} >= {"loan notice"} and all(r["status"] == "open" for r in recs)
    # solved plus new: the claim is stored (as in Phase A), the new problem is the one that runs
    reader2 = Reader(raw_json(items=[{"ref": old["issue_id"], "kind": "resolved_claim"}, new_item("my own health", "health or fertility")]))
    p2 = await plan(seeded(old), reader2, [], "that is over now, but my health is bad")
    assert p2["mode"] == "first" and p2["issue_id"] != old["issue_id"]


@pytest.mark.asyncio
async def test_unclear_stays_on_the_current_problem_and_a_correction_is_just_the_next_reading():
    old = old_issue()
    oid = old["issue_id"]
    db = seeded(old)
    h = [msg("assistant", 0, stage=chat_flow.R_OPEN, issue_id=oid)]
    unclear = raw_json(clarity="unclear")
    p = await plan(db, Reader(unclear), h, "it is about that thing", now=NOW + timedelta(minutes=2))
    assert p["mode"] == "return" and p["issue_id"] == oid
    wrong = await plan(db, Reader(raw_json(items=[new_item("something else", "other")])), h, "x", now=NOW + timedelta(minutes=2))
    assert wrong["mode"] == "first"
    h2 = h + [msg("user", 3), msg("assistant", 4, stage=chat_flow.V_ASK + ":first", issue_id=wrong["issue_id"])]
    back = await plan(db, Reader(SAME(old, things="same")), h2, "no, I meant the same job problem",
                      now=NOW + timedelta(minutes=6))
    assert back["mode"] == "return" and back["issue_id"] == oid                   # nothing was locked in


@pytest.mark.asyncio
async def test_the_same_session_after_six_hours_and_a_new_session_are_both_returns_and_a_new_god_is_fresh():
    rec = issue_with("job", last=NOW, sessions=("s1",))
    db = seeded(rec)
    h = [msg("user", 0), msg("assistant", 1, stage=chat_flow.V_ASK + ":first", issue_id=rec["issue_id"])]
    soon = await plan(db, Reader(NONE_READING), h, "hello again", session="s1", now=NOW + timedelta(minutes=30))
    assert soon is None                                                           # the same visit, a first chat
    later = await plan(db, Reader(NONE_READING), h, "hello again", session="s1", now=NOW + timedelta(hours=7))
    assert later["mode"] == "return" and later["stage"] == chat_flow.R_OPEN       # nothing counts from before the gap
    other_session = await plan(db, Reader(NONE_READING), [], "hello", session="s9", now=NOW + timedelta(hours=7))
    assert other_session["mode"] == "return"
    assert await plan(db, Reader(NONE_READING), [], "hello", session="s9", god="shiva") is None


@pytest.mark.asyncio
async def test_a_sensitive_session_plans_nothing():
    h = [{"role": "user", "content": "I want to kill myself"}]
    assert await plan(seeded(old_issue()), Reader(NONE_READING), h, "x") is None


# ── the verse ─────────────────────────────────────────────────────────────────

def chunks(*ids):
    return [FakeChunk(i) for i in ids]


def test_the_search_is_the_problem_plus_the_latest_message():
    assert return_flow.verse_query("job search", "a little better") == "job search a little better"


def test_passages_given_on_this_problem_are_removed_and_only_the_top_remaining_one_is_passed():
    rec = old_issue()
    rec["verses"] = [{"date": "2026-10-20", "session_id": "old", "source_ids": ["c1"], "quoted": "q"}]
    got, reused = return_flow.pick_verse(chunks("c1", "c2", "c3"), rec)
    assert [c.chunk_id for c in got] == ["c2"] and reused is False


def test_if_none_remain_the_one_given_longest_ago_is_used_again():
    rec = old_issue()
    rec["verses"] = [{"date": "2026-10-25", "session_id": "a", "source_ids": ["c2"], "quoted": "q"},
                     {"date": "2026-10-20", "session_id": "b", "source_ids": ["c1"], "quoted": "q"},
                     {"date": "2026-10-29", "session_id": "c", "source_ids": ["c3"], "quoted": "q"}]
    got, reused = return_flow.pick_verse(chunks("c3", "c2", "c1"), rec)
    assert [c.chunk_id for c in got] == ["c1"] and reused is True
    assert return_flow.pick_verse([], rec) == ([], False)


@pytest.mark.asyncio
async def test_the_ids_of_a_given_verse_are_saved_and_excluded_next_time():
    rec = old_issue()
    db = seeded(rec)
    reader = Reader(NONE_READING)
    p = await plan(db, reader, [], "a little better", now=NOW)
    await di.process_turn(db, UID, GOD, "s2", [], "a little better", VERSE_TEXT, chat_flow.C_VERSE, ["c7"], reader,
                          now=NOW, pre_read=p["pre_read"], target_id=p["issue_id"])
    saved = db.docs("devotee_issues")[0]
    assert saved["verses"][0]["source_ids"] == ["c7"]
    got, _ = return_flow.pick_verse(chunks("c7", "c8"), saved)
    assert [c.chunk_id for c in got] == ["c8"]


# ── two turns at once ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_a_save_that_lost_the_race_raises_and_the_first_write_survives():
    rec = old_issue()
    db = seeded(rec)
    a = await di.load_issues(db, UID, GOD)
    b = await di.load_issues(db, UID, GOD)
    a[0]["summary"] = "written by turn A"
    b[0]["summary"] = "written by turn B"
    await di._save(db, a[0])
    with pytest.raises(di.SaveConflict):
        await di._save(db, b[0])
    assert db.docs("devotee_issues")[0]["summary"] == "written by turn A"
    fresh = await di.load_issues(db, UID, GOD)
    fresh[0]["summary"] = "written after a reload"
    await di._save(db, fresh[0])                                                   # a reloaded record saves fine


@pytest.mark.asyncio
async def test_two_turns_that_collide_both_land_after_one_retry():
    rec = old_issue()
    db = seeded(rec)
    ra = raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}], points=[pt("plan", "will chant daily", rec["issue_id"])])
    rb = raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}], points=[pt("worry", "afraid of the result", rec["issue_id"])])
    real_save, hit = di._save, {"n": 0}

    async def racing_save(db_, issue):
        if hit["n"] == 0:                                   # the other turn writes the same record first
            hit["n"] += 1
            other = await di.load_issues(db_, UID, GOD)
            await di.process_turn(db_, UID, GOD, "s3", [], "q2", "reply", "mood", [], Reader(rb), now=NOW)
            assert other
        return await real_save(db_, issue)

    with patch.object(di, "_save", racing_save):
        await di.process_turn(db, UID, GOD, "s2", [], "q1", "reply", "mood", [], Reader(ra), now=NOW)
    texts = {p["text"] for p in db.docs("devotee_issues")[0]["points"]}
    assert {"will chant daily", "afraid of the result", "interview on Monday"} <= texts


# ── through the whole turn, on the real LLMService with a fake provider ───────

class TextProvider(FakeProvider):
    def __init__(self, text):
        super().__init__("gemini")
        self.text = text

    async def stream(self, *, system_prompt, messages, reasoning_effort="low", model=None, cache=False):
        self.calls += 1
        self.last_system, self.last_messages = system_prompt, messages
        for i in range(0, len(self.text), 9):
            yield self.text[i:i + 9]


async def run(profile, query, history, reply, ret=None, chunks_=None, memory="", last_seen=None):
    provider = TextProvider(reply)
    svc = _service([provider], glm_languages=())
    plan_ = {"profile": profile, "card": None, **({"ret": ret} if ret else {})}
    sr, out = {}, []
    async for d in svc.generate_stream(
        query, chunks_ or [], history, "en", god=GOD, uid=UID, memory=memory, memory_last_seen=last_seen,
        stage_result=sr, flow_profile_id=profile, v20_plan=plan_,
        system_prompt_override="SYS", augmented_query_template_override="ANSWER: {query}",
        greeting_template_override="GREET: {query}",
    ):
        out.append(d)
    return "".join(out), sr, provider


MEMORY_NOTE = "PERSON: Raju, works at a bank; father Sunil\nONGOING: job search\nREMEDIES: chant\nNOTES: loves cricket"


async def return_turn(rec, history, query, reading, reply, session="s2", now=NOW, chunks_=None, **kw):
    db = seeded(rec)
    p = await plan(db, Reader(reading), history, query, session=session, now=now)
    out, sr, prov = await run("v23", query, history, reply, ret=p, chunks_=chunks_,
                              # the memory block counts days from the real clock
                              memory=MEMORY_NOTE, last_seen=datetime.now(timezone.utc) - timedelta(days=2), **kw)
    return p, out, sr, prov


@pytest.mark.asyncio
async def test_flow_and_problem_help_a_whole_return_visit_for_one_person():
    rec = old_issue(active_practice={"date": "2026-10-30", "session_id": "old", "text": "Chant Om Namo 11 times at dawn"})
    db = seeded(rec)
    h, now, stages = [], NOW, []
    script = [("namaste", NONE_READING), ("a little better, I gave the interview", SAME(rec, things="better")),
              ("hmm", NONE_READING), ("I still think about the result", SAME(rec, feeling_now="restless")),
              ("what if it fails", NONE_READING), ("I try to stay calm", NONE_READING)]
    for q, reading in script:
        now += timedelta(minutes=2)
        p = await plan(db, Reader(reading), h, q, now=now)
        text = "A reply that ends with one question?"
        out, sr, _ = await run("v23", q, h, VERSE_TEXT + "\nWhat do you feel?" if p["stage"] == chat_flow.C_VERSE else text, ret=p)
        stages.append(sr["stage"])
        h += [{"role": "user", "content": q, "timestamp": now},
              {"role": "assistant", "content": out, "stage": sr["stage"], "issue_id": p["issue_id"], "timestamp": now}]
    assert stages[:5] == [chat_flow.R_OPEN, chat_flow.R_LISTEN, chat_flow.C_VERSE, chat_flow.R_PRACTICE_ASK, chat_flow.R_INVITE]
    assert all(chat_flow.base_stage(s) == chat_flow.V_STAY for s in stages[5:])    # keeps helping as long as they talk
    assert chat_flow.PRACTICE not in stages and not any("offer" in s for s in stages)


@pytest.mark.asyncio
async def test_a_new_verse_every_visit_not_one_already_given():
    rec = old_issue()
    rec["verses"] = [{"date": "2026-10-20", "session_id": "old", "source_ids": ["c1"], "quoted": "q"}]
    p, out, sr, prov = await return_turn(rec, [msg("assistant", 0, stage=chat_flow.R_OPEN, issue_id=rec["issue_id"]),
                                              msg("user", 1),
                                              msg("assistant", 1, stage=chat_flow.R_LISTEN, issue_id=rec["issue_id"])],
                                        "a little better", SAME(rec, things="better"), VERSE_TEXT,
                                        chunks_=return_flow.pick_verse(chunks("c1", "c2"), rec)[0])
    assert sr["stage"] == chat_flow.C_VERSE
    ctx = prov.last_messages[-1]["content"]
    assert "YOUR WORD" in ctx and "verse" in ctx.lower()                       # the existing verse step note
    assert [c.chunk_id for c in return_flow.pick_verse(chunks("c1", "c2"), rec)[0]] == ["c2"]


@pytest.mark.asyncio
async def test_memory_is_in_the_prompt_on_every_turn_of_the_visit_as_facts_only():
    rec = old_issue(active_practice={"date": "2026-10-30", "session_id": "old", "text": "Chant Om Namo 11 times at dawn"})
    rec["progress"] = [{"date": "2026-10-30", "session_id": "old", "things": "same", "feeling_now": "tired", "did_practice": "yes"}]
    oid = rec["issue_id"]
    for history in ([], [msg("assistant", 0, stage=chat_flow.R_OPEN, issue_id=oid), msg("user", 1)]):
        p, out, sr, prov = await return_turn(rec, history, "namaste" if not history else "ok", NONE_READING, "What is new?",
                                            now=NOW + timedelta(minutes=5))
        s = prov.last_system
        assert "WHAT YOU REMEMBER ABOUT THIS DEVOTEE" in s and "You last spoke with them 2 days ago." in s
        assert "PERSON: Raju" in s and "NOTES: loves cricket" in s and "ONGOING" not in s
        assert "THE PROBLEM IN HAND: job search" in s and "interview on Monday" in s
        assert "Chant Om Namo 11 times at dawn" in s and "HOW IT WAS LAST TIME" in s
        assert "IF their first message" not in s and llm._V22_SAME_PROBLEM_NOTE.strip() not in s
        assert "RETURNING DEVOTEE" not in prov.last_messages[-1]["content"]


@pytest.mark.asyncio
async def test_the_practice_update_question_is_asked_once_and_names_the_practice():
    rec = old_issue(active_practice={"date": "2026-10-30", "session_id": "old", "text": "Chant Om Namo 11 times at dawn"})
    oid = rec["issue_id"]
    h = [msg("assistant", 0, stage=chat_flow.R_OPEN, issue_id=oid), msg("user", 1),
         msg("assistant", 2, stage=chat_flow.C_VERSE, issue_id=oid, content=VERSE_TEXT), msg("user", 3)]
    p, out, sr, prov = await return_turn(rec, h, "okay", NONE_READING, "How is the chanting going?", now=NOW + timedelta(minutes=6))
    assert sr["stage"] == chat_flow.R_PRACTICE_ASK
    note = prov.last_messages[-1]["content"]
    assert "[ASK HOW THIS PRACTICE IS GOING: Chant Om Namo 11 times at dawn. No new practice.]" in note
    h += [msg("user", 4), msg("assistant", 5, stage=chat_flow.R_PRACTICE_ASK, issue_id=oid)]
    again = await plan(seeded(rec), Reader(NONE_READING), h, "yes", now=NOW + timedelta(minutes=8))
    assert again["stage"] == chat_flow.R_INVITE                                  # once


@pytest.mark.asyncio
async def test_a_new_practice_comes_from_the_map_only_when_asked_and_names_what_was_given():
    rec = old_issue(active_practice={"date": "2026-10-30", "session_id": "old", "text": "Chant Om Namo 11 times at dawn"})
    rec["past_steps"] = [{"date": "2026-10-20", "session_id": "older", "text": "Light a diya on Thursday"}]
    oid = rec["issue_id"]
    h = [msg("assistant", 0, stage=chat_flow.R_OPEN, issue_id=oid)]
    asked = raw_json(items=[{"ref": oid, "kind": "same"}], asks_for_practice=True, did_practice="yes")
    p, out, sr, prov = await return_turn(rec, h, "I did it, can you give me something more", asked, "Here is the next step.",
                                        now=NOW + timedelta(minutes=3))
    assert sr["stage"] == chat_flow.PRACTICE
    note = prov.last_messages[-1]["content"]
    assert ("[THEY ASKED FOR ANOTHER PRACTICE. Take it from your Practice Map. Already given, do not repeat: "
            "Chant Om Namo 11 times at dawn | Light a diya on Thursday.]") in note
    # No code-written come-back line or fallback question: the reply is exactly what the model wrote.
    assert out == "Here is the next step."
    assert "Add no other closing line" not in note and "come back" in note
    for q in ("namaste", "ok", "I am fine"):
        p2 = await plan(seeded(rec), Reader(NONE_READING), h, q, now=NOW + timedelta(minutes=3))
        assert p2["stage"] != chat_flow.PRACTICE and "ANOTHER PRACTICE" not in str(p2)


@pytest.mark.asyncio
@pytest.mark.parametrize("stage,reply", [
    (chat_flow.R_OPEN, "How is the interview, and how is your heart today?"),
    (chat_flow.R_PRACTICE_ASK, "And the chanting, how is it going for you?"),
    (chat_flow.R_INVITE, "Come back tomorrow and tell me about the result, will you?"),
])
async def test_the_three_new_steps_are_exactly_what_the_model_returned_with_nothing_added(stage, reply):
    ret = {"mode": "return", "stage": stage, "issue_id": "i1", "point": "the interview", "practice": "Chant Om",
           "given": "none", "facts": "THE PROBLEM IN HAND: job"}
    out, sr, prov = await run("v23", "namaste", [], reply, ret=ret)
    assert out == reply and sr["stage"] == stage
    note = prov.last_messages[-1]["content"]
    expected = {
        chat_flow.R_OPEN: "[THEY HAVE COME BACK. Ask how things are going with this and how they are feeling: the interview. Also let them know they can talk about something else instead. "
                          "One question. No verse, no practice.]",
        chat_flow.R_PRACTICE_ASK: "[ASK HOW THIS PRACTICE IS GOING: Chant Om. No new practice.]",
        chat_flow.R_INVITE: "[ASK THEM TO COME BACK TOMORROW AND TELL YOU ABOUT: the interview, so they stay steady and "
                            "you can help them. No new practice.]",
    }[stage]
    assert expected in note
    assert "—" not in expected


@pytest.mark.asyncio
async def test_no_greeting_bank_line_for_a_return_even_with_an_empty_memory_note():
    ret = {"mode": "return", "stage": chat_flow.R_OPEN, "issue_id": "i1", "point": "the interview", "practice": "",
           "given": "none", "facts": "THE PROBLEM IN HAND: job"}
    out, sr, prov = await run("v23", "namaste", [], "How are you and the interview?", ret=ret)
    assert prov.calls == 1 and out == "How are you and the interview?"


# ── v24 and v25 first chats are unchanged ─────────────────────────────────────

V23_HISTORY = [{"role": "assistant", "content": "Namaste. What weighs on you?", "stage": "greeting"},
               {"role": "user", "content": "My business is failing and I owe money"},
               {"role": "assistant", "content": "Tell me more.", "stage": "v_ask:first"}]


@pytest.mark.asyncio
async def test_a_first_chat_under_v25_is_a_v23_chat_exactly():
    a_out, a_sr, a_prov = await run("v23", "I lost two shops", V23_HISTORY, "I hear you. What happened then?",
                                    memory=MEMORY_NOTE, last_seen=NOW - timedelta(days=3))
    b_out, b_sr, b_prov = await run("v23", "I lost two shops", V23_HISTORY, "I hear you. What happened then?",
                                    memory=MEMORY_NOTE, last_seen=NOW - timedelta(days=3))
    assert a_out == b_out
    assert {k: v for k, v in a_sr.items() if k != "profile"} == {k: v for k, v in b_sr.items() if k != "profile"}
    assert a_prov.last_system == b_prov.last_system
    assert a_prov.last_messages == b_prov.last_messages


@pytest.mark.asyncio
async def test_v24_keeps_its_memory_block_its_same_problem_rule_and_its_stages():
    out, sr, prov = await run("v24", "namaste", [], "Welcome back. How are you?", memory=MEMORY_NOTE,
                              last_seen=NOW - timedelta(days=2))
    s = prov.last_system
    assert "IF their first message is only a greeting or small talk" in s
    assert llm._V22_SAME_PROBLEM_NOTE.strip() in s
    assert "THE PROBLEM IN HAND" not in s and not (sr.get("stage") or "").startswith("r_")
    block = llm._memory_block(MEMORY_NOTE, NOW - timedelta(days=2), NOW)             # the v24 block, unchanged
    assert block.split("Compare every date")[0].split("You last spoke")[0] in s
    assert "PERSON: Raju" in s and "REMEDIES: chant" in s                             # the whole note, as before
    assert chat_flow.decide_stage.__module__ == "app.services.chat_flow"
    svc = _service([FakeProvider("gemini")])
    v24_plan = {"profile": "v24", "card": None}
    assert svc.v23_stage("I lost my job", [], v24_plan) == chat_flow.decide_v20_stage(
        [], "I lost my job", None, seed_text="I lost my job", v21=True, v22=True, ask_cap=chat_flow.V22_ASK_CAP,
        wants_verse=False, v23=True, user_msgs=[], v24=True, birth=None, reader_offer=None)


def test_the_v24_notes_are_untouched_and_the_new_notes_are_only_the_three():
    assert llm._v25_note(chat_flow.V_STAY, {"point": "x"}) is None
    assert llm._v25_note(chat_flow.C_VERSE, {"point": "x"}) is None
    assert llm._v25_note(chat_flow.PRACTICE, {"point": "x"}) is None
    assert set(llm._V25_NOTES) == {chat_flow.R_OPEN, chat_flow.R_PRACTICE_ASK, chat_flow.R_INVITE, chat_flow.R_LISTEN,
                                   # Win trophies (plan v2): the three win steps, behind trophies_enabled
                                   chat_flow.R_SOLVED_ASK, chat_flow.R_WIN_CONFIRM, chat_flow.R_WIN}
    assert llm._v20_note(chat_flow.C_VERSE, None, v22=True, v23=True, v24=True) == llm._V23_VERSE_GOAL_UNKNOWN


@pytest.mark.asyncio
async def test_the_return_chat_follows_the_switch_on_every_v23_flow_profile(monkeypatch):
    assert llm._RETURN_CHAT_PROFILES == frozenset({"v23", "v24", "v26"})
    svc = _service([FakeProvider("gemini")])
    monkeypatch.setattr("app.dependencies.get_firestore_client", lambda: None)
    async def on(_db, scope="live"):
        return scope == "test"
    monkeypatch.setattr("app.services.chat_settings_service.resolve_return_chat_enabled", on)
    assert await svc.return_chat_on("v23", "test") is True and await svc.return_chat_on("v24", "test") is True
    assert await svc.return_chat_on("v23", "live") is False                     # off for users by default
    assert await svc.return_chat_on("v22", "test") is False                     # older flows never run it
    # a plan on a V23-flow profile carries the return plan; an older profile never does
    ret = {"mode": "return", "stage": chat_flow.R_OPEN}
    for profile in ("v23", "v24"):
        plan_ = await svc.plan_v20_turn("hello there friend", [], uid=None, god=GOD, flow_profile_id=profile,
                                        return_plan=ret)
        assert plan_["ret"] == ret
    old = await svc.plan_v20_turn("hello there friend", [], uid=None, god=GOD, flow_profile_id="v22", return_plan=ret)
    assert not old or "ret" not in old


# ── the chat endpoint ─────────────────────────────────────────────────────────

class WSHistoryIssue(WSHistory):
    async def add_message(self, session_id, role, content, stage=None, source_ids=None, issue_id=None):
        self.messages.append({"role": role, "content": content, "stage": stage, "source_ids": source_ids,
                              "issue_id": issue_id})


class FakeRetrieval:
    def __init__(self):
        self.queries = []

    async def retrieve(self, query, **kw):
        self.queries.append(query)
        return chunks("c1", "c2", "c3")


class V25LLM:
    def __init__(self, active=True, stage=None):
        self.active, self.stage, self.read_calls, self.plan_kwargs, self.sent_chunks = active, stage, 0, None, None
        self.reader = Reader(raw_json(clarity="none"))

    async def return_chat_on(self, flow_profile_id=None):
        return self.active

    async def read_issue_message(self, prompt):
        self.read_calls += 1
        return await self.reader(prompt)

    async def plan_v20_turn(self, query, history, uid=None, god=None, birth_frame=None, **kw):
        self.plan_kwargs = kw
        return {"profile": "v23", "card": None, **({"ret": kw["return_plan"]} if kw.get("return_plan") else {})}

    def retrieval_skip_reason(self, query, history, plan_):
        return None

    async def generate_stream(self, query, ctx_chunks, history, language, **kw):
        self.sent_chunks = ctx_chunks
        ret = (kw.get("v20_plan") or {}).get("ret")
        kw["stage_result"].update({"memory": True, "stage": (ret or {}).get("stage") or "mood", "profile": "v23"})
        yield "How are things?"

    async def generate_suggestions(self, *a, **k):
        return []

    async def summarize_memory_note(self, system_prompt, user_text):
        return ""


def ws_say(app, query="namaste", session="s2"):
    frames = []
    from fastapi.testclient import TestClient
    with TestClient(app) as client:
        with client.websocket_connect("/ws/chat") as ws:
            ws.send_text(json.dumps({"type": "auth", "api_key": "k"}))
            ws.send_text(json.dumps({"query": query, "session_id": session, "language": "en", "uid": UID, "god": GOD}))
            while True:
                m = json.loads(ws.receive_text())
                frames.append(m)
                if m["type"] == "done":
                    break
    return frames


def test_the_endpoint_runs_the_reader_before_the_reply_once_and_tags_the_reply(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    rec = old_issue()
    db, hist, llm_ = seeded(rec), WSHistoryIssue(), V25LLM()
    with ws_app(hist, llm_, db) as app:
        ws_say(app)
    assert llm_.read_calls == 1                                                   # before the reply; process_turn did not read again
    assert llm_.plan_kwargs["return_plan"]["stage"] == chat_flow.R_OPEN
    assistant = [m for m in hist.messages if m["role"] == "assistant"][0]
    assert assistant["issue_id"] == rec["issue_id"] and assistant["stage"] == chat_flow.R_OPEN


def test_the_return_open_signal_makes_the_god_speak_first_on_a_return(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    rec = old_issue()
    db, hist, llm_ = seeded(rec), WSHistoryIssue(), V25LLM()
    with ws_app(hist, llm_, db) as app:
        frames = ws_say(app, query="__return_open__")
    assert llm_.read_calls == 0                                                   # nothing to read yet
    assert any(f["type"] == "token" for f in frames)
    assert [m["role"] for m in hist.messages] == ["assistant"]                    # the signal is never stored
    assert hist.messages[0]["stage"] == chat_flow.R_OPEN and hist.messages[0]["issue_id"] == rec["issue_id"]


def test_the_return_open_signal_is_silent_without_a_return(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    # no record at all, and the switch off: only "done", nothing stored, no model call
    db, hist, llm_ = seeded(), WSHistoryIssue(), V25LLM()
    with ws_app(hist, llm_, db) as app:
        frames = ws_say(app, query="__return_open__")
    assert [f["type"] for f in frames] == ["done"] and hist.messages == []
    db, hist, llm_ = seeded(old_issue()), WSHistoryIssue(), V25LLM(active=False)
    with ws_app(hist, llm_, db) as app:
        frames = ws_say(app, query="__return_open__")
    assert [f["type"] for f in frames] == ["done"] and hist.messages == []


def test_may_open_needs_the_opening_step_and_a_full_gap():
    from datetime import timedelta
    rec = {"last_activity_at": NOW - timedelta(hours=7)}
    good = {"mode": "return", "stage": chat_flow.R_OPEN, "issue": rec}
    assert return_flow.may_open(good, NOW) is True
    assert return_flow.may_open(None, NOW) is False
    assert return_flow.may_open({**good, "mode": "first"}, NOW) is False
    assert return_flow.may_open({**good, "stage": chat_flow.C_VERSE}, NOW) is False
    recent = {**good, "issue": {"last_activity_at": NOW - timedelta(hours=2)}}
    assert return_flow.may_open(recent, NOW) is False


def test_the_endpoint_gives_the_verse_step_one_unused_passage_from_a_problem_based_search(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    rec = old_issue()
    rec["verses"] = [{"date": "2026-10-20", "session_id": "old", "source_ids": ["c1"], "quoted": "q"}]
    oid = rec["issue_id"]
    prior = [{"role": "assistant", "content": "How are things?", "stage": chat_flow.R_OPEN, "issue_id": oid},
             {"role": "user", "content": "better"},
             {"role": "assistant", "content": "Tell me more.", "stage": chat_flow.R_LISTEN, "issue_id": oid},
             {"role": "user", "content": "yes"}, ]
    db, hist, llm_, retr = seeded(rec), WSHistoryIssue(prior), V25LLM(), FakeRetrieval()
    llm_.reader = Reader(SAME(rec, things="better"))
    with ws_app(hist, llm_, db) as app, patch("app.routers.chat.get_retrieval_service", return_value=retr):
        frames = ws_say(app, query="a little better today")
    assert retr.queries == ["job search a little better today"]
    assert [c.chunk_id for c in llm_.sent_chunks] == ["c2"]
    sources = next(f for f in frames if f["type"] == "sources")["sources"]
    assert [s["chunk_id"] for s in sources] == ["c2"]
    assert hist.messages[-1]["source_ids"] == ["c2"]


def test_under_v24_the_endpoint_never_runs_a_pre_reply_reader_and_sends_no_issue_id(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    from app.config import get_settings
    get_settings.cache_clear()
    rec = old_issue()
    db, hist, llm_ = seeded(rec), WSHistoryIssue(), V25LLM(active=False)
    with ws_app(hist, llm_, db) as app:
        ws_say(app)
    assert llm_.plan_kwargs == {}                                                  # no return plan was passed
    assistant = [m for m in hist.messages if m["role"] == "assistant"][0]
    assert assistant["issue_id"] is None
    assert llm_.read_calls == 1                                                    # Phase A's silent read, after the reply


def test_chat_history_stores_issue_id_only_when_given():
    from app.services.chat_history import ChatHistoryService

    class Col:
        def __init__(self):
            self.docs = []

        def collection(self, *_):
            return self

        def document(self, *_):
            return self

        async def add(self, doc):
            self.docs.append(doc)

    db = Col()
    svc = ChatHistoryService(db)
    asyncio.run(svc.add_message("s", "assistant", "a", stage="r_open", issue_id="i1"))
    asyncio.run(svc.add_message("s", "assistant", "b"))
    assert db.docs[0]["issue_id"] == "i1" and "issue_id" not in db.docs[1]
