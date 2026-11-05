"""V25 Phase A: problem memory (devotee_issues), running silently.

Mocks and an in-memory fake Firestore only: nothing here touches Firestore, Google
or a model. Covers the reader parser, the merge rules, recorded facts, when the
reader runs, the safety skip and kill switch, account deletion, tidy_note, and
that the chat path is unchanged with the feature on or off."""
from __future__ import annotations

import copy
import datetime as dt
import json
from contextlib import contextmanager
from datetime import date, datetime, timedelta, timezone
from itertools import count
from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from google.api_core import exceptions as gexc

from app.services import chat_flow, devotee_issues as di, devotee_memory

NOW = datetime(2026, 11, 4, 10, 0, tzinfo=timezone.utc)
TODAY = date(2026, 11, 4)
UID, GOD = "u1", "krishna"


# ── an in-memory Firestore ────────────────────────────────────────────────────

class FakeSnap:
    def __init__(self, ref, data):
        self.reference, self._d, self.exists, self.id = ref, data, data is not None, ref.id
        self.update_time = ref.db.ver.get(ref.path)

    def to_dict(self):
        return copy.deepcopy(self._d) if self._d is not None else {}


class FakeRef:
    def __init__(self, db, path):
        self.db, self.path, self.id = db, path, path.rsplit("/", 1)[-1]

    async def get(self):
        return FakeSnap(self, self.db.store.get(self.path))

    async def set(self, data, merge=False):
        if merge and self.path in self.db.store:
            self.db.store[self.path].update(copy.deepcopy(data))
        else:
            self.db.store[self.path] = copy.deepcopy(data)
        self.db.bump(self.path)

    async def create(self, data):
        if self.path in self.db.store:
            raise gexc.AlreadyExists("exists")
        await self.set(data)

    async def update(self, data, option=None):
        """Firestore update: the document must exist; with last_update_time it must be unchanged."""
        if self.path not in self.db.store:
            raise gexc.NotFound("missing")
        if option is not None and self.db.ver.get(self.path) != option[1]:
            raise gexc.FailedPrecondition("changed")
        self.db.store[self.path].update(copy.deepcopy(data))
        self.db.bump(self.path)

    async def delete(self):
        self.db.store.pop(self.path, None)

    def collection(self, name):
        return FakeQuery(self.db, f"{self.path}/{name}")


class FakeQuery:
    def __init__(self, db, path, filters=()):
        self.db, self.path, self.filters = db, path, tuple(filters)

    def where(self, *_a, filter=None, **_k):
        return FakeQuery(self.db, self.path, self.filters + ((filter.field_path, filter.op_string, filter.value),))

    def document(self, doc_id=None):
        return FakeRef(self.db, f"{self.path}/{doc_id or 'auto%d' % next(self.db.seq)}")

    async def add(self, data):
        ref = self.document()
        await ref.set(data)
        return None, ref

    async def stream(self):
        for path, data in list(self.db.store.items()):
            if path.rsplit("/", 1)[0] != self.path:
                continue
            if all(op == "==" and data.get(f) == v for f, op, v in self.filters):
                yield FakeSnap(FakeRef(self.db, path), data)


class FakeDB:
    def __init__(self):
        self.store: dict[str, dict] = {}
        self.seq = count(1)
        self.ver: dict[str, int] = {}
        self._clock = count(1)

    def bump(self, path):
        self.ver[path] = next(self._clock)

    def write_option(self, last_update_time=None):
        return ("last_update_time", last_update_time)

    def collection(self, name):
        return FakeQuery(self, name)

    def docs(self, name):
        return [v for p, v in self.store.items() if p.rsplit("/", 1)[0] == name]


# ── builders ──────────────────────────────────────────────────────────────────

def reading(**kw) -> dict:
    base = {"clarity": "clear", "items": [], "points": [], "answered_points": [], "things": "unknown",
            "feeling_now": "", "did_practice": "unknown", "asks_for_practice": False}
    base.update(kw)
    return base


def new_item(summary="job search is hard", topic="job or exams", sensitivity="normal"):
    return {"ref": "new", "kind": "new", "summary": summary, "topic": topic, "sensitivity": sensitivity}


def pt(kind, text, ref="new", date_=None):
    return {"ref": ref, "kind": kind, "text": text, "date": date_}


def merge(issues, rd, session="s1", now=NOW):
    return di.merge_reading(issues, rd, UID, GOD, session, now, TODAY)


def issue_with(summary="a", last=NOW, status="open", sessions=("old",)):
    rec = di.new_issue(UID, GOD, summary, "other", "normal", last)
    rec["status"], rec["sessions"], rec["visits"] = status, list(sessions), 1
    return rec


def raw_json(**kw) -> str:
    d = {"clarity": "clear", "items": [], "points": [], "answered_points": [], "things": "unknown",
         "feeling_now": "", "did_practice": "unknown", "asks_for_practice": False}
    d.update(kw)
    return json.dumps(d)


# ── parser ────────────────────────────────────────────────────────────────────

def test_parser_strips_fences_and_reads_a_valid_reading():
    raw = "```json\n" + raw_json(
        items=[{"ref": "new", "kind": "new", "summary": "fear after father's accident",
                "topic": "family", "sensitivity": "normal"}],
        points=[{"ref": "new", "kind": "event", "text": "father's operation", "date": "2026-11-05"}],
        things="worse", feeling_now="very scared", did_practice="no", asks_for_practice=True,
    ) + "\n```"
    r = di.parse_reader(raw, ["i1"], ["p1"])
    assert r["clarity"] == "clear" and r["things"] == "worse" and r["did_practice"] == "no"
    assert r["items"][0]["topic"] == "family" and r["points"][0]["date"] == "2026-11-05"
    assert r["asks_for_practice"] is True and r["feeling_now"] == "very scared"


def test_parser_drops_bad_enums():
    raw = raw_json(
        clarity="maybe", things="great", did_practice="sure", asks_for_practice="yes",
        items=[{"ref": "i1", "kind": "bogus"}, {"ref": "new", "kind": "new", "summary": "x y",
                                               "topic": "astrology", "sensitivity": "severe"}],
        points=[{"ref": "i1", "kind": "mood", "text": "hello", "date": None}],
    )
    r = di.parse_reader(raw, ["i1"], [])
    assert r["clarity"] == "clear" and r["things"] == "unknown" and r["did_practice"] == "unknown"  # a valid new item
    assert di.parse_reader(raw_json(clarity="maybe"), [], [])["clarity"] == "none"
    assert r["asks_for_practice"] is False                         # only a real true counts
    assert r["items"] == [{"ref": "new", "kind": "new", "summary": "x y", "topic": "other",
                           "sensitivity": "normal"}]
    assert r["points"] == []


def test_parser_drops_unknown_refs_and_point_ids():
    raw = raw_json(
        items=[{"ref": "zzz", "kind": "same"}, {"ref": "i1", "kind": "resolved_claim"},
               {"ref": "i1", "kind": "new", "summary": "wrong ref for new"}],
        points=[pt("situation", "kept", ref="i1"), pt("situation", "lost", ref="nope")],
        answered_points=["p1", "p9", 4],
    )
    r = di.parse_reader(raw, ["i1"], ["p1"])
    assert r["items"] == [{"ref": "i1", "kind": "resolved_claim"}]
    assert [p["text"] for p in r["points"]] == ["kept"]
    assert r["answered_points"] == ["p1"]


def test_parser_drops_bad_event_dates_and_nulls_other_dates():
    raw = raw_json(points=[
        pt("event", "ok date", date_="2026-11-05"),
        pt("event", "feb 30", date_="2026-02-30"),
        pt("event", "words", date_="tomorrow"),
        pt("event", "no date", date_=None),
        pt("plan", "not an event", date_="2026-11-06"),
    ])
    r = di.parse_reader(raw, [], [])
    assert [(p["text"], p["date"]) for p in r["points"]] == [
        ("ok date", "2026-11-05"), ("no date", None), ("not an event", None)]


def test_parser_caps_lengths_and_counts():
    long_text = " ".join(f"w{i}" for i in range(30))
    raw = raw_json(
        items=[new_item(summary=long_text)] * 3,
        points=[pt("situation", long_text)] + [pt("feeling", f"f{i}") for i in range(5)],
        feeling_now=long_text,
    )
    r = di.parse_reader(raw, [], [])
    assert len(r["items"]) == 2 and len(r["items"][0]["summary"].split()) == 8
    assert len(r["points"]) == 3 and len(r["points"][0]["text"].split()) == 12
    assert len(r["feeling_now"].split()) == 6


def test_parser_new_item_needs_a_summary():
    r = di.parse_reader(raw_json(items=[{"ref": "new", "kind": "new", "summary": "  "}]), [], [])
    assert r["items"] == []


@pytest.mark.parametrize("raw", [None, "", "hello there", "{not json", "[1, 2]", "```json\n```", 5])
def test_parser_garbage_returns_none(raw):
    assert di.parse_reader(raw, ["i1"], []) is None


def test_prompt_is_verbatim_and_fills_placeholders_with_replace():
    assert di.ISSUE_READER_PROMPT.startswith("You read a conversation between a person and their god.")
    assert 'each {"ref": "...", "kind": "..."}' in di.ISSUE_READER_PROMPT
    rec = issue_with("job worry")
    rec["points"].append({"id": "p1", "kind": "plan", "text": "will apply", "answered": False})
    rec["points"].append({"id": "p2", "kind": "plan", "text": "done already", "answered": True})
    out = di.build_reader_prompt([rec], "How are you?", "I {problems} feel {fine}", TODAY)
    assert "{today}" not in out and "TODAY: Wednesday, 2026-11-04" in out
    assert f"{rec['issue_id']} | open | job worry\n  p1 | plan | will apply" in out
    assert "done already" not in out                               # only unanswered points are listed
    assert "ACTIVE PRACTICE: none" in out
    assert "I (problems) feel (fine)" in out                       # braces in a message cannot hijack a slot
    assert di.build_reader_prompt([], "", "hi", TODAY).count("\nnone\n") == 1


# ── merge ─────────────────────────────────────────────────────────────────────

def test_new_creates_a_record_and_new_points_attach():
    issues: list[dict] = []
    res = merge(issues, reading(items=[new_item()], points=[pt("situation", "lost my job in October")]))
    assert res["created"] == 1 and len(issues) == 1
    rec = issues[0]
    assert rec["status"] == "open" and rec["visits"] == 1 and rec["sessions"] == ["s1"]
    assert rec["summary"] == "job search is hard" and rec["topic"] == "job or exams"
    assert [p["text"] for p in rec["points"]] == ["lost my job in October"]
    assert rec["points"][0]["answered"] is False and rec["points"][0]["session_id"] == "s1"
    assert res["changed"] == {rec["issue_id"]} and rec["next_point_id"] == rec["points"][0]["id"]


def test_same_updates_the_known_record():
    rec = issue_with("job worry")
    res = merge([rec], reading(items=[{"ref": rec["issue_id"], "kind": "same"}],
                               points=[pt("feeling", "feels hopeless", ref=rec["issue_id"])]), session="s2")
    assert res["created"] == 0 and rec["visits"] == 2 and "s2" in rec["sessions"]
    assert rec["points"][0]["kind"] == "feeling"


def test_resolved_claim_only_stores_the_moment():
    rec = issue_with("job worry")
    merge([rec], reading(items=[{"ref": rec["issue_id"], "kind": "resolved_claim"}]), session="s2")
    assert rec["resolved_claim_at"] == NOW and rec["status"] == "open"


def test_new_plus_resolved_claim_in_one_message():
    rec = issue_with("job worry")
    issues = [rec]
    merge(issues, reading(items=[{"ref": rec["issue_id"], "kind": "resolved_claim"}, new_item("father in hospital")],
                          points=[pt("situation", "father admitted today")]), session="s2")
    assert rec["resolved_claim_at"] is not None and rec["status"] == "open"
    assert len(issues) == 2 and issues[1]["summary"] == "father in hospital"
    assert issues[1]["points"][0]["text"] == "father admitted today"


def test_two_new_items_make_two_records_and_new_points_go_to_the_first():
    issues: list[dict] = []
    merge(issues, reading(items=[new_item("job search"), new_item("sister marriage")],
                          points=[pt("situation", "named first")]))
    assert [i["summary"] for i in issues] == ["job search", "sister marriage"]
    assert len(issues[0]["points"]) == 1 and issues[1]["points"] == []


def test_the_same_new_problem_read_twice_does_not_duplicate():
    issues: list[dict] = []
    merge(issues, reading(items=[new_item("Job search")]))
    merge(issues, reading(items=[new_item("job  search!")]), session="s1")
    assert len(issues) == 1 and issues[0]["visits"] == 1


@pytest.mark.parametrize("clarity", ["unclear", "none"])
def test_unclear_or_none_creates_nothing_but_known_points_still_attach(clarity):
    rec = issue_with("job worry")
    issues = [rec]
    res = merge(issues, reading(clarity=clarity, items=[new_item("something new")],
                                points=[pt("worry", "afraid of failing", ref=rec["issue_id"]),
                                        pt("situation", "orphan", ref="new")]), session="s2")
    assert len(issues) == 1 and res["created"] == 0
    assert [p["text"] for p in rec["points"]] == ["afraid of failing"]


def test_cap_of_three_pauses_the_least_recently_active_and_never_deletes():
    base = NOW - timedelta(days=5)
    recs = [issue_with(f"p{i}", last=base + timedelta(days=i)) for i in range(3)]
    issues = list(recs)
    merge(issues, reading(items=[new_item("fourth problem")]), session="s9")
    assert len(issues) == 4
    assert recs[0]["status"] == "paused"
    assert {r["status"] for r in recs[1:] + [issues[3]]} == {"open"}
    assert sum(1 for i in issues if i["status"] in ("open", "improving")) == 3


def test_a_ref_to_a_paused_problem_reopens_it_and_can_pause_another():
    base = NOW - timedelta(days=5)
    recs = [issue_with(f"p{i}", last=base + timedelta(days=i)) for i in range(4)]
    recs[0]["status"] = "paused"
    merge(recs, reading(items=[{"ref": recs[0]["issue_id"], "kind": "same"}]), session="s9")
    assert recs[0]["status"] == "open"
    assert recs[1]["status"] == "paused"                            # the least recently active of the rest
    assert sum(1 for i in recs if i["status"] == "open") == 3


def test_visits_count_once_per_session_and_again_after_six_hours():
    issues: list[dict] = []
    merge(issues, reading(items=[new_item()]), session="s1", now=NOW)
    rec = issues[0]
    ref = {"ref": rec["issue_id"], "kind": "same"}
    merge(issues, reading(items=[ref]), session="s1", now=NOW + timedelta(hours=1))
    merge(issues, reading(items=[ref]), session="s1", now=NOW + timedelta(hours=1, minutes=30))
    assert rec["visits"] == 1
    merge(issues, reading(items=[ref]), session="s1", now=NOW + timedelta(hours=1, minutes=30) + di.RETURN_GAP)
    assert rec["visits"] == 2
    merge(issues, reading(items=[ref]), session="s2", now=NOW + timedelta(days=1))
    assert rec["visits"] == 3 and rec["last_activity_at"] == NOW + timedelta(days=1)


# ── points ────────────────────────────────────────────────────────────────────

def test_points_are_deduplicated_on_normalised_text_per_record():
    rec = issue_with()
    added = [di.add_point(rec, "situation", t, None, "s1", NOW)[0]
             for t in ["Partner has not spoken", "  partner HAS not spoken!! ", "different thing"]]
    assert added == [True, False, True]
    other = issue_with("b")
    assert di.add_point(other, "situation", "Partner has not spoken", None, "s1", NOW)[0] is True


def test_eleventh_point_is_dropped_when_none_answered():
    rec = issue_with()
    for i in range(10):
        di.add_point(rec, "situation", f"point {i}", None, "s1", NOW)
    assert di.add_point(rec, "situation", "point 10", None, "s1", NOW) == (False, 1)
    assert len(rec["points"]) == 10 and all(p["text"] != "point 10" for p in rec["points"])


def test_eleventh_point_drops_the_oldest_answered():
    rec = issue_with()
    for i in range(10):
        di.add_point(rec, "situation", f"point {i}", None, "s1", NOW)
    rec["points"][3]["answered"] = rec["points"][6]["answered"] = True
    assert di.add_point(rec, "situation", "point 10", None, "s1", NOW) == (True, 0)
    texts = [p["text"] for p in rec["points"]]
    assert len(texts) == 10 and "point 3" not in texts and "point 6" in texts and texts[-1] == "point 10"


def test_answered_points_are_marked_and_a_plan_stays_unanswered_until_then():
    rec = issue_with("job")
    merge([rec], reading(items=[{"ref": rec["issue_id"], "kind": "same"}],
                         points=[pt("plan", "will chant every morning", ref=rec["issue_id"])]), session="s2")
    plan = rec["points"][0]
    assert plan["kind"] == "plan" and plan["answered"] is False
    merge([rec], reading(items=[{"ref": rec["issue_id"], "kind": "same"}], things="same"), session="s2",
          now=NOW + timedelta(minutes=5))
    assert plan["answered"] is False                                # saying nothing about it changes nothing
    merge([rec], reading(answered_points=[plan["id"]]), session="s3", now=NOW + timedelta(days=1))
    assert plan["answered"] is True


# ── progress and status ───────────────────────────────────────────────────────

def test_one_progress_entry_per_session_and_a_later_label_overrides():
    rec = issue_with("job")
    item = [{"ref": rec["issue_id"], "kind": "same"}]
    merge([rec], reading(items=item, things="worse", feeling_now="low"), session="s2")
    merge([rec], reading(items=item, things="better", did_practice="partly"), session="s2")
    merge([rec], reading(items=item, things="unknown", feeling_now="", did_practice="unknown"), session="s2")
    assert len(rec["progress"]) == 1
    assert rec["progress"][0] == {"date": "2026-11-04", "session_id": "s2", "things": "better",
                                  "feeling_now": "low", "did_practice": "partly"}


def test_progress_goes_to_the_problem_the_session_was_labelled_with_when_no_item_is_given():
    rec = issue_with("job")
    merge([rec], reading(items=[{"ref": rec["issue_id"], "kind": "same"}]), session="s2")
    merge([rec], reading(clarity="none", things="better"), session="s2")
    assert rec["progress"][0]["things"] == "better"


def test_did_practice_count_goes_up_once_per_session():
    rec = issue_with("job")
    item = [{"ref": rec["issue_id"], "kind": "same"}]
    merge([rec], reading(items=item, did_practice="yes"), session="s2")
    merge([rec], reading(items=item, did_practice="yes"), session="s2")
    merge([rec], reading(items=item, did_practice="no"), session="s2")
    merge([rec], reading(items=item, did_practice="yes"), session="s2")
    assert rec["did_practice_count"] == 1
    merge([rec], reading(items=item, did_practice="partly"), session="s3")
    assert rec["did_practice_count"] == 1
    merge([rec], reading(items=item, did_practice="yes"), session="s4")
    assert rec["did_practice_count"] == 2


def test_improving_after_two_better_visits_in_a_row_and_back_to_open_after_worse():
    rec = issue_with("job")
    item = [{"ref": rec["issue_id"], "kind": "same"}]
    merge([rec], reading(items=item, things="better"), session="s2")
    assert rec["status"] == "open"
    merge([rec], reading(items=item, things="better"), session="s3")
    assert rec["status"] == "improving"
    merge([rec], reading(items=item, things="same"), session="s4")
    assert rec["status"] == "improving"                             # "same" is not "worse"
    merge([rec], reading(items=item, things="worse"), session="s5")
    assert rec["status"] == "open"


def test_a_better_then_same_then_better_is_not_two_in_a_row():
    rec = issue_with("job")
    item = [{"ref": rec["issue_id"], "kind": "same"}]
    for s, t in [("s2", "better"), ("s3", "same"), ("s4", "better")]:
        merge([rec], reading(items=item, things=t), session=s)
    assert rec["status"] == "open"


def test_phase_a_never_sets_solved():
    rec = issue_with("job")
    item = [{"ref": rec["issue_id"], "kind": "same"}, ]
    for n in range(6):
        merge([rec], reading(items=item + [{"ref": rec["issue_id"], "kind": "resolved_claim"}],
                             things="better", did_practice="yes"), session=f"s{n}")
    assert rec["status"] != "solved" and rec["resolved_claim_at"] is not None


# ── next point ────────────────────────────────────────────────────────────────

def _with_points(*specs):
    rec = issue_with()
    for kind, text, when in specs:
        di.add_point(rec, kind, text, when, "s1", NOW)
    return rec


def test_next_point_prefers_a_due_event_then_a_plan_then_situation_or_worry():
    rec = _with_points(("situation", "s1", None), ("plan", "plan old", None), ("worry", "w1", None),
                       ("plan", "plan new", None), ("event", "far", "2026-11-20"), ("event", "tomorrow", "2026-11-05"))
    pid = lambda text: next(p["id"] for p in rec["points"] if p["text"] == text)  # noqa: E731
    assert di.compute_next_point(rec, TODAY) == pid("tomorrow")
    rec["points"][-1]["answered"] = True                            # event answered: far event is not due
    assert di.compute_next_point(rec, TODAY) == pid("plan new")
    for p in rec["points"]:
        if p["kind"] == "plan":
            p["answered"] = True
    assert di.compute_next_point(rec, TODAY) == pid("w1")           # newest of situation/worry
    for p in rec["points"]:
        p["answered"] = True
    assert di.compute_next_point(rec, TODAY) is None


def test_next_point_event_dates_passed_today_or_tomorrow_all_qualify():
    for when in ("2026-10-01", "2026-11-04", "2026-11-05"):
        rec = _with_points(("plan", "a plan", None), ("event", "e", when))
        assert di.compute_next_point(rec, TODAY) == rec["points"][1]["id"]
    rec = _with_points(("plan", "a plan", None), ("event", "e", "2026-11-06"))
    assert di.compute_next_point(rec, TODAY) == rec["points"][0]["id"]


def test_next_point_feeling_and_person_kinds_are_not_chosen():
    rec = _with_points(("feeling", "sad", None), ("person", "father", None), ("change", "went out", None))
    assert di.compute_next_point(rec, TODAY) is None


# ── recorded facts ────────────────────────────────────────────────────────────

def test_a_practice_stage_reply_becomes_the_active_practice_and_moves_the_old_one():
    rec = issue_with()
    long = "Chant Om Namah Shivaya 21 times every morning. " * 10
    first = {"stage": chat_flow.PRACTICE, "content": long}
    assert di.apply_facts(rec, "s1", [first], TODAY) is True
    assert rec["active_practice"] == {"date": "2026-11-04", "session_id": "s1", "text": long.strip()[:200]}
    second = {"stage": chat_flow.PRACTICE, "content": "Light a diya at dusk."}
    di.apply_facts(rec, "s2", [second], TODAY)
    assert rec["active_practice"]["text"] == "Light a diya at dusk."
    assert [s["text"] for s in rec["past_steps"]] == [long.strip()[:200]]


@pytest.mark.parametrize("stage", ["v_talk:step", "v_talk:ground", "v_plan", "c_talk_offer", "mood", "open", None])
def test_other_stages_and_talk_steps_are_not_practices(stage):
    rec = issue_with()
    assert di.apply_facts(rec, "s1", [{"stage": stage, "content": "Try to breathe slowly today."}], TODAY) is False
    assert rec["active_practice"] is None and rec["past_steps"] == []


def test_a_verse_reply_saves_source_ids_and_the_first_quoted_line():
    rec = issue_with()
    content = "Here is what I said.\n\n> You have a right to your work, never to its fruits.\n> second line\n\nThis means..."
    for stage in (chat_flow.C_VERSE, chat_flow.L_VERSE, chat_flow.WISDOM, "c_verse:x"):
        assert di.apply_facts(rec, f"s-{stage}", [{"stage": stage, "content": content, "source_ids": ["c1", "c2"]}], TODAY)
    assert len(rec["verses"]) == 4
    assert rec["verses"][0] == {"date": "2026-11-04", "session_id": "s-c_verse", "source_ids": ["c1", "c2"],
                                "quoted": "You have a right to your work, never to its fruits."}


def test_a_verse_stage_without_a_verse_or_a_quote_in_another_stage_is_not_a_verse():
    rec = issue_with()
    assert not di.apply_facts(rec, "s1", [{"stage": chat_flow.C_VERSE, "content": "No quote here."}], TODAY)
    assert not di.apply_facts(rec, "s1", [{"stage": chat_flow.C_TALK, "content": "> quoted\ntext"}], TODAY)
    assert rec["verses"] == []


def test_recording_facts_is_idempotent_by_session_and_content():
    rec = issue_with()
    p1 = {"stage": chat_flow.PRACTICE, "content": "Practice one."}
    v1 = {"stage": chat_flow.C_VERSE, "content": "> A verse", "source_ids": ["c1"]}
    p2 = {"stage": chat_flow.PRACTICE, "content": "Practice two."}
    assert di.apply_facts(rec, "s1", [p1, v1, p2], TODAY) is True
    snapshot = copy.deepcopy(rec)
    assert di.apply_facts(rec, "s1", [p1, v1, p2], TODAY) is False  # replaying the whole session
    assert di.apply_facts(rec, "s1", [p1], TODAY) is False          # an older reply must not flip the active one
    assert rec == snapshot
    assert rec["active_practice"]["text"] == "Practice two." and [s["text"] for s in rec["past_steps"]] == ["Practice one."]


# ── when the reader runs ──────────────────────────────────────────────────────

def test_return_detection():
    assert di.detect_return([], "s1", NOW) == (False, False)
    other = issue_with(sessions=("old",), last=NOW - timedelta(minutes=5))
    assert di.detect_return([other], "s1", NOW) == (True, False)    # a new session is a return, however recent
    other["sessions"].append("s1")                                  # ...and stays one after the first message touches it
    assert di.detect_return([other], "s1", NOW) == (True, False)
    mine = issue_with(sessions=("s1",), last=NOW - timedelta(hours=5, minutes=59))
    assert di.detect_return([mine], "s1", NOW) == (False, False)    # born in this very chat, recent: a first chat
    mine["last_activity_at"] = NOW - timedelta(hours=6)
    assert di.detect_return([mine], "s1", NOW) == (True, True)      # same chat reopened after 6 hours
    fresh = issue_with(sessions=("s1",), last=NOW)
    old_untouched = issue_with(sessions=("old",), last=NOW - timedelta(days=3))
    assert di.detect_return([fresh, old_untouched], "s1", NOW) == (True, False)   # a new problem in a return chat
    backfilled = issue_with(sessions=("backfill",), last=NOW - timedelta(days=9))
    assert di.detect_return([backfilled], "s1", NOW) == (True, False)


def _hist(n_user):
    out = [{"role": "assistant", "content": "greeting", "stage": "greeting"}]
    for i in range(n_user):
        out += [{"role": "user", "content": f"m{i}"}, {"role": "assistant", "content": f"r{i}", "stage": "mood"}]
    return out


def _read(is_return, first, history, query, stage="mood"):
    convo = history + [{"role": "user", "content": query}, {"role": "assistant", "content": "reply"}]
    return di.messages_to_read(is_return, first, history, query, stage, convo)


def test_first_chat_reads_only_at_the_existing_update_moments():
    assert _read(False, False, _hist(0), "hello") == []                       # 1st message
    assert _read(False, False, _hist(1), "m-two") == ["m0", "m-two"]          # 2nd: the two since the last read
    assert _read(False, False, _hist(2), "m-three") == []                     # 3rd
    assert _read(False, False, _hist(3), "m-four") == ["m2", "m-four"]        # 4th
    assert _read(False, False, _hist(2), "m-three", stage="practice") == ["m-three"]   # the practice turn
    assert _read(False, False, _hist(0), "just one", stage="practice") == ["just one"]


def test_return_chat_reads_every_message_except_a_plain_acknowledgement():
    h = _hist(2)
    assert _read(True, False, h, "my son failed his exam") == ["my son failed his exam"]
    assert _read(True, False, h, "ok") == []
    assert _read(True, False, h, "haan ji") == []


def test_return_chat_always_reads_the_first_message_even_a_bare_yes():
    assert _read(True, True, _hist(0), "yes") == ["yes"]
    assert _read(True, True, _hist(0), "ok") == ["ok"]


# ── process_turn: the whole silent pass, on a fake Firestore ──────────────────

class Reader:
    """A fake helper model: returns queued raw texts, records the prompts it was given."""

    def __init__(self, *raws):
        self.raws, self.prompts = list(raws), []

    async def __call__(self, prompt):
        self.prompts.append(prompt)
        r = self.raws.pop(0) if self.raws else None
        if isinstance(r, Exception):
            raise r
        return r


async def turn(db, reader, history, query, answer="reply", stage="mood", session="s1", source_ids=None,
               now=NOW, god=GOD, opening=False):
    await di.process_turn(db, UID, god, session, history, query, answer, stage, source_ids or [], reader,
                          opening=opening, now=now)


def seed(db, rec):
    path = f"devotee_issues/{di.doc_id(rec['uid'], rec['god'], rec['issue_id'])}"
    db.store[path] = copy.deepcopy(rec)
    db.bump(path)


NEW_JOB = raw_json(items=[{"ref": "new", "kind": "new", "summary": "lost job, searching", "topic": "job or exams",
                           "sensitivity": "normal"}],
                   points=[{"ref": "new", "kind": "situation", "text": "secretive-words-xyz lost my job", "date": None}],
                   feeling_now="anxious and tired", things="same")


@pytest.mark.asyncio
async def test_first_chat_creates_a_record_at_the_second_message_and_writes_the_label_log():
    db = FakeDB()
    reader = Reader(NEW_JOB)
    await turn(db, reader, _hist(0), "hello")
    assert reader.prompts == [] and db.docs("devotee_issues") == []           # 1st message: no read
    await turn(db, reader, _hist(1), "secretive-words-xyz lost my job")
    recs = db.docs("devotee_issues")
    assert len(recs) == 1 and recs[0]["summary"] == "lost job, searching" and recs[0]["god"] == GOD
    path = next(p for p in db.store if p.startswith("devotee_issues/"))
    assert path == f"devotee_issues/{UID}__{GOD}__{recs[0]['issue_id']}"
    assert "secretive-words-xyz lost my job" in reader.prompts[0]
    assert recs[0]["progress"][0]["things"] == "same"


@pytest.mark.asyncio
async def test_god_is_normalised_like_devotee_memory():
    db = FakeDB()
    await turn(db, Reader(NEW_JOB), _hist(1), "second", god="  Krishna ")
    rec = db.docs("devotee_issues")[0]
    assert rec["god"] == "krishna"
    assert next(iter(db.store)).startswith("devotee_issues/" + devotee_memory._doc_id(UID, "Krishna") + "__")


@pytest.mark.asyncio
async def test_label_log_holds_labels_and_counts_but_no_free_text():
    db = FakeDB()
    await turn(db, Reader(NEW_JOB), _hist(1), "secretive-words-xyz lost my job")
    labels = db.docs("devotee_issue_labels")
    assert len(labels) == 1
    row = labels[0]
    assert set(row) == {"uid", "god", "session_id", "created_at", "is_return", "labels", "ms"}
    assert row["is_return"] is False and row["session_id"] == "s1" and row["labels"]["clarity"] == "clear"
    assert row["labels"]["items"] == [{"ref": "new", "kind": "new"}] and row["labels"]["points"] == 1
    assert row["labels"]["points_by_kind"] == {"situation": 1} and row["labels"]["things"] == "same"
    blob = json.dumps(row, default=str)
    for secret in ("secretive", "lost job", "anxious", "tired", "searching"):
        assert secret not in blob


@pytest.mark.asyncio
async def test_a_return_chat_reads_the_first_message_and_skips_later_acknowledgements():
    db = FakeDB()
    rec = issue_with("job worry", last=NOW - timedelta(days=2), sessions=("old",))
    seed(db, rec)
    same = raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}], things="better")
    reader = Reader(same, same)
    await turn(db, reader, [{"role": "assistant", "content": "welcome back", "stage": "greeting"}], "yes", session="s2")
    assert len(reader.prompts) == 1                                           # a bare "yes" as the first message
    assert "welcome back" in reader.prompts[0] and rec["issue_id"] in reader.prompts[0]
    h = _hist(1)
    await turn(db, reader, h, "ok", session="s2")                             # an acknowledgement later: no read
    assert len(reader.prompts) == 1
    await turn(db, reader, h, "interview went well today", session="s2")
    assert len(reader.prompts) == 2
    saved = db.docs("devotee_issues")[0]
    assert saved["visits"] == 2 and "s2" in saved["sessions"]
    assert db.docs("devotee_issue_labels")[0]["is_return"] is True


@pytest.mark.asyncio
async def test_the_same_chat_reopened_after_six_hours_is_a_return_visit():
    db = FakeDB()
    rec = issue_with("job worry", last=NOW - timedelta(hours=7), sessions=("s1",))
    seed(db, rec)
    reader = Reader(raw_json(items=[{"ref": rec["issue_id"], "kind": "same"}]))
    await turn(db, reader, _hist(3), "ok", session="s1")
    assert len(reader.prompts) == 1                                           # first message of the new visit
    assert db.docs("devotee_issues")[0]["visits"] == 2


@pytest.mark.asyncio
async def test_a_crisis_in_the_session_skips_everything():
    db = FakeDB()
    reader = Reader(NEW_JOB)
    hist = _hist(1)
    hist[1]["content"] = "I want to kill myself"
    await turn(db, reader, hist, "second message")
    await turn(db, reader, _hist(1), "second message", stage="safety")
    h2 = _hist(1)
    h2[2]["stage"] = chat_flow.SAFETY
    await turn(db, reader, h2, "third")
    await turn(db, reader, _hist(1), "I will kill myself")
    assert reader.prompts == [] and db.store == {}


@pytest.mark.asyncio
async def test_reader_failure_writes_nothing_and_creates_no_problem():
    for raw in (None, "total garbage", RuntimeError("boom"), "{bad json"):
        db = FakeDB()
        await turn(db, Reader(raw), _hist(1), "second")
        assert db.store == {}, raw


@pytest.mark.asyncio
async def test_a_reading_with_no_clear_problem_creates_none():
    db = FakeDB()
    await turn(db, Reader(raw_json(clarity="unclear", items=[])), _hist(1), "second")
    assert db.docs("devotee_issues") == []


@pytest.mark.asyncio
async def test_a_failing_database_does_not_raise():
    class Broken:
        def collection(self, *_a, **_k):
            raise RuntimeError("down")

    await turn(Broken(), Reader(NEW_JOB), _hist(1), "second")               # must simply return


@pytest.mark.asyncio
async def test_the_opening_signal_is_not_read():
    db = FakeDB()
    reader = Reader(NEW_JOB)
    await turn(db, reader, [], "namaste", opening=True)
    assert reader.prompts == [] and db.store == {}


@pytest.mark.asyncio
async def test_facts_wait_for_a_labelled_problem_then_attach_on_a_later_read():
    db = FakeDB()
    practice = "Chant Om Namah Shivaya 11 times."
    hist = [{"role": "assistant", "content": "welcome", "stage": "greeting"},
            {"role": "user", "content": "hi"}, {"role": "assistant", "content": practice, "stage": chat_flow.PRACTICE},
            {"role": "user", "content": "thanks"},
            {"role": "assistant", "content": "A verse.\n\n> Lift yourself.\n\nMeaning.", "stage": chat_flow.C_VERSE,
             "source_ids": ["gita-6-5"]},
            {"role": "user", "content": "I see"}, {"role": "assistant", "content": "Good.", "stage": "mood"}]
    reader = Reader(NEW_JOB)
    # a practice-stage reply with no problem labelled yet: nothing to attach to
    await di.process_turn(db, UID, GOD, "s1", hist[:2], "x", practice, chat_flow.PRACTICE, [], Reader(None), now=NOW)
    assert db.docs("devotee_issues") == []
    await turn(db, reader, hist, "my job is gone", stage="mood")
    rec = db.docs("devotee_issues")[0]
    assert rec["active_practice"]["text"] == practice
    # process_turn dates a verse by the real clock, so the test must not fix the day.
    assert rec["verses"] == [{"date": devotee_memory._today_ist().isoformat(), "session_id": "s1", "source_ids": ["gita-6-5"],
                              "quoted": "Lift yourself."}]


@pytest.mark.asyncio
async def test_facts_are_recorded_even_when_the_reader_does_not_run():
    db = FakeDB()
    rec = issue_with("job", sessions=("s1",), last=NOW - timedelta(minutes=10))
    seed(db, rec)
    reader = Reader()
    await turn(db, reader, _hist(2), "ok", answer="> A verse about work\n\nmeaning", stage=chat_flow.C_VERSE,
               source_ids=["c9"])
    assert reader.prompts == []                                               # 3rd message of a first chat
    saved = db.docs("devotee_issues")[0]
    assert saved["verses"][0]["source_ids"] == ["c9"] and saved["verses"][0]["quoted"] == "A verse about work"


@pytest.mark.asyncio
async def test_process_turn_is_idempotent_for_recorded_facts():
    db = FakeDB()
    rec = issue_with("job", sessions=("s1",), last=NOW - timedelta(minutes=10))
    seed(db, rec)
    for _ in range(3):
        await turn(db, Reader(), _hist(2), "ok", answer="Do this daily.", stage=chat_flow.PRACTICE)
    saved = db.docs("devotee_issues")[0]
    assert saved["active_practice"]["text"] == "Do this daily." and saved["past_steps"] == []


# ── account deletion ──────────────────────────────────────────────────────────

def _seed_everything(db):
    for uid in ("u1", "u2"):
        for god in ("krishna", "shiva"):
            db.store[f"devotee_memory/{uid}__{god}"] = {"uid": uid, "god": god, "memory": "x"}
            db.store[f"devotee_issues/{uid}__{god}__i1"] = {"uid": uid, "god": god, "issue_id": "i1"}
            db.store[f"devotee_issue_labels/l-{uid}-{god}"] = {"uid": uid, "god": god}


@pytest.mark.asyncio
async def test_deleting_an_account_clears_notes_records_and_label_logs():
    db = FakeDB()
    _seed_everything(db)
    await devotee_memory.delete_memory(db, "u1")
    for name in ("devotee_memory", "devotee_issues", "devotee_issue_labels"):
        assert {d["uid"] for d in db.docs(name)} == {"u2"}, name
        assert len(db.docs(name)) == 2


@pytest.mark.asyncio
async def test_deleting_one_gods_data_leaves_the_others():
    db = FakeDB()
    _seed_everything(db)
    await devotee_memory.delete_memory(db, "u1", "Krishna")
    for name in ("devotee_memory", "devotee_issues", "devotee_issue_labels"):
        left = {(d["uid"], d["god"]) for d in db.docs(name)}
        assert left == {("u1", "shiva"), ("u2", "krishna"), ("u2", "shiva")}, name


# ── memory note accuracy ──────────────────────────────────────────────────────

def test_summary_prompt_carries_the_four_accuracy_rules_verbatim():
    p = devotee_memory.MEMORY_SUMMARY_PROMPT
    for rule in (
        'REMEDIES status: write "done" ONLY if the devotee said they have ALREADY done it. Agreeing to start is '
        '"not yet known, agreed to start YYYY-MM-DD".',
        "A plan stays a plan: never write that the devotee started or did something unless they said it already happened.",
        "REMEDIES lists only chants, pujas, practices or verses the deity gave. A wish or a hope goes in NOTES.",
        "Write each fact once. If a line already says it, do not write it again. Write each section heading once.",
    ):
        assert f"- {rule}\n" in p


def test_tidy_note_merges_headings_orders_sections_and_drops_duplicate_lines():
    messy = (
        "NOTES: loves Janmashtami\n"
        "ONGOING: 2026-10-01 first mentioned: job search — ongoing\n"
        "PERSON: Ravi, works in sales\n"
        "REMEDIES: 2026-10-02: Om Namah Shivaya, 11 times — not yet known\n"
        "ONGOING:\n"
        "2026-10-05 first mentioned: father ill — ongoing\n"
        "  2026-10-01  FIRST mentioned: job search — ongoing  \n"
        "NOTES: Loves  janmashtami\n"
        "\n"
        "PERSON: father is Mohan\n"
    )
    assert devotee_memory.tidy_note(messy) == (
        "PERSON: Ravi, works in sales\n"
        "father is Mohan\n"
        "ONGOING: 2026-10-01 first mentioned: job search — ongoing\n"
        "2026-10-05 first mentioned: father ill — ongoing\n"
        "REMEDIES: 2026-10-02: Om Namah Shivaya, 11 times — not yet known\n"
        "NOTES: loves Janmashtami"
    )


def test_tidy_note_edge_shapes():
    assert devotee_memory.tidy_note("") == ""
    assert devotee_memory.tidy_note("PERSON:\nONGOING:") == ""
    assert devotee_memory.tidy_note("loose line\nNOTES: a") == "loose line\nNOTES: a"
    clean = "PERSON: a\nONGOING: b\nREMEDIES: c\nNOTES: d"
    assert devotee_memory.tidy_note(clean) == clean


@pytest.mark.asyncio
async def test_build_note_tidies_before_the_length_cap():
    async def fake(_system, _user):
        return "NOTES: a\nPERSON: p\nNOTES: a\nNOTES: " + "x" * 3000

    note = await devotee_memory.build_note("", [{"role": "user", "content": "hi"}], fake, dt.date(2026, 11, 4))
    assert note.startswith("PERSON: p\nNOTES: a") and len(note) <= devotee_memory.MEMORY_MAX_CHARS


# ── the chat path: unchanged with the feature on or off ───────────────────────

class WSHistory:
    """History service that accepts the new optional source_ids field."""

    def __init__(self, prior=None):
        self.prior, self.messages = prior or [], []

    async def get_history(self, session_id):
        return list(self.prior)

    async def add_message(self, session_id, role, content, stage=None, source_ids=None):
        self.messages.append({"role": role, "content": content, "stage": stage, "source_ids": source_ids})


class OldStyleHistory(WSHistory):
    """An existing caller's fake: add_message has no source_ids parameter."""

    async def add_message(self, session_id, role, content, stage=None):
        self.messages.append({"role": role, "content": content, "stage": stage})


class FakeChunk:
    def __init__(self, chunk_id):
        self.chunk_id, self.text, self.language = chunk_id, "text", "en"
        self.metadata = {"title": "Gita", "god": "krishna", "book": "Gita"}


class WSLLM:
    def __init__(self, stage="mood"):
        self.stage, self.read_calls = stage, 0

    async def generate_stream(self, query, chunks, history, language, **kw):
        kw["stage_result"].update({"memory": True, "stage": self.stage, "profile": "v24"})
        for t in ["Stay ", "with ", "me."]:
            yield t

    async def generate_suggestions(self, *a, **k):
        return []

    async def summarize_memory_note(self, system_prompt, user_text):
        return ""

    async def read_issue_message(self, prompt):
        self.read_calls += 1
        return NEW_JOB


@contextmanager
def ws_app(history, llm, db, settings_env=None):
    from app.routers.chat import router

    app = FastAPI()
    app.include_router(router)
    with patch("app.routers.chat.get_llm_service", return_value=llm), \
         patch("app.routers.chat.get_chat_history_service", return_value=history), \
         patch("app.routers.chat.get_firestore_client", return_value=db), \
         patch("app.routers.chat.validate_ws_api_key", new_callable=AsyncMock, return_value=True):
        yield app


def run_turn(app):
    frames = []
    with TestClient(app) as client:
        with client.websocket_connect("/ws/chat") as ws:
            ws.send_text(json.dumps({"type": "auth", "api_key": "k"}))
            ws.send_text(json.dumps({"query": "my job is gone", "session_id": "s1", "language": "en",
                                     "uid": UID, "god": GOD}))
            while True:
                m = json.loads(ws.receive_text())
                if m["type"] not in ("suggestions",):
                    frames.append(m)
                if m["type"] == "done":
                    break
    return frames


def test_reply_content_and_stage_are_identical_with_the_feature_on_and_off(monkeypatch):
    prior = [{"role": "assistant", "content": "welcome", "stage": "greeting"},
             {"role": "user", "content": "hi"}, {"role": "assistant", "content": "tell me", "stage": "mood"}]
    out = {}
    for flag in ("true", "false"):
        monkeypatch.setenv("ISSUE_MEMORY_ENABLED", flag)
        from app.config import get_settings
        get_settings.cache_clear()
        db, hist, llm = FakeDB(), WSHistory(prior), WSLLM()
        with ws_app(hist, llm, db) as app:
            frames = run_turn(app)
        out[flag] = (frames, hist.messages, llm.read_calls, db)
    on, off = out["true"], out["false"]
    assert on[0] == off[0]                                                    # every frame the person sees
    assert on[1] == off[1]                                                    # the stored messages, stage included
    assert "".join(f["content"] for f in on[0] if f["type"] == "token") == "Stay with me."
    assert off[2] == 0 and off[3].docs("devotee_issues") == [] and off[3].docs("devotee_issue_labels") == []
    assert on[2] == 1 and len(on[3].docs("devotee_issues")) == 1 and len(on[3].docs("devotee_issue_labels")) == 1


def test_kill_switch_defaults_on_and_turns_off_by_env(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("ISSUE_MEMORY_ENABLED", raising=False)
    assert Settings().issue_memory_enabled is True
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "false")
    assert Settings().issue_memory_enabled is False


def test_kill_switch_off_never_starts_the_pass(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "false")
    db, hist = FakeDB(), WSHistory()
    with ws_app(hist, WSLLM(), db) as app, patch("app.routers.chat.devotee_issues.process_turn",
                                                    new_callable=AsyncMock) as proc:
        run_turn(app)
    proc.assert_not_called()


def test_the_pass_gets_the_reply_stage_and_source_ids(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    db, hist = FakeDB(), WSHistory()
    llm = WSLLM(stage=chat_flow.C_VERSE)
    with ws_app(hist, llm, db) as app, patch("app.routers.chat.devotee_issues.process_turn",
                                                new_callable=AsyncMock) as proc:
        run_turn(app)
    args = proc.await_args.args
    assert args[1:4] == (UID, GOD, "s1") and args[7] == chat_flow.C_VERSE and args[8] == []


def test_existing_callers_of_add_message_still_work_without_source_ids(monkeypatch):
    monkeypatch.setenv("ISSUE_MEMORY_ENABLED", "true")
    db, hist = FakeDB(), OldStyleHistory()
    with ws_app(hist, WSLLM(), db) as app:
        frames = run_turn(app)
    assert frames[-1]["type"] == "done"
    assert [m["role"] for m in hist.messages] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_chat_history_stores_source_ids_only_when_given():
    from app.services.chat_history import ChatHistoryService

    db = FakeDB()
    svc = ChatHistoryService(db)
    await svc.add_message("s1", "user", "hi")
    await svc.add_message("s1", "assistant", "plain", stage="mood")
    await svc.add_message("s1", "assistant", "verse", stage="c_verse", source_ids=["c1", "c2"])
    rows = db.docs("chat_sessions/s1/messages")
    assert "source_ids" not in rows[0] and "source_ids" not in rows[1]
    assert rows[1]["stage"] == "mood" and rows[2]["source_ids"] == ["c1", "c2"]
    assert set(rows[0]) == {"role", "content", "timestamp", "stage"}          # the stored shape is unchanged


# ── scripts ───────────────────────────────────────────────────────────────────

def test_backfill_attaches_only_the_latest_remedy_when_one_problem_is_ongoing():
    from scripts import backfill_issues as bf

    note = ("PERSON: Ravi\nONGOING: 2026-10-01 first mentioned: job search is hard — ongoing\n"
            "REMEDIES: 2026-10-02: Om Namah Shivaya 11 times — not yet known\n"
            "2026-10-09: Hanuman Chalisa daily — not yet known\n2026-10-05: light a diya — done\n"
            "NOTES: loves Janmashtami")
    recs = bf.records_from_note("u1", "krishna", note)
    assert len(recs) == 1 and recs[0]["summary"] == "job search is hard"
    assert recs[0]["active_practice"]["text"].startswith("2026-10-09: Hanuman Chalisa")
    assert [s["text"][:10] for s in recs[0]["past_steps"]] == ["2026-10-02", "2026-10-05"]


def test_backfill_attaches_no_remedy_with_several_problems_and_pauses_beyond_three():
    from scripts import backfill_issues as bf

    note = "\n".join(
        ["ONGOING: 2026-10-0%d first mentioned: problem %d — ongoing" % (d, d) for d in range(1, 5)]
        + ["ONGOING: 2026-10-09 first mentioned: old one — resolved",
           "REMEDIES: 2026-10-02: a chant — not yet known"])
    recs = bf.records_from_note("u1", "krishna", note)
    assert len(recs) == 4 and all(r["active_practice"] is None and r["past_steps"] == [] for r in recs)
    assert [r["status"] for r in recs] == ["paused", "open", "open", "open"]


def test_backfill_skips_a_note_with_a_crisis_line():
    from scripts import backfill_issues as bf

    assert bf.records_from_note("u1", "krishna", "ONGOING: 2026-10-01 first mentioned: x\nNOTES: wants to kill myself") is None


def test_eval_script_scoring_and_sample_file():
    from scripts import eval_issue_reader as ev

    rows = [("en", True, True)] * 19 + [("en", True, False)] + [("en", False, False)] * 20
    r = ev.score(rows)["en"]
    assert r["new_caught"] == 0.95 and r["wrongly_new"] == 0.0 and r["pass"] is True
    bad = ev.score([("hi", False, True)] * 1 + [("hi", False, False)] * 10)["hi"]
    assert bad["pass"] is False
    cases = json.load(open("tests/fixtures/issue_reader_sample.json", encoding="utf-8"))
    assert len(cases) == 2
    for c in cases:
        assert "ISSUE" not in ev.prompt_for(c, TODAY) and c["person_message"] in ev.prompt_for(c, TODAY)
    new_raw = raw_json(items=[{"ref": "new", "kind": "new", "summary": "brother accident"}])
    assert ev.read_new(cases[0], new_raw) is True and ev.read_new(cases[0], "junk") is None


def test_new_item_marked_unclear_is_still_new():
    # Real run, 2026-11-04: a new hospital problem came back with clarity "unclear" and was lost.
    raw = json.dumps({
        "clarity": "unclear",
        "items": [{"ref": "new", "kind": "new", "summary": "father in hospital", "topic": "family",
                   "sensitivity": "normal"}],
    })
    reading = di.parse_reader(raw, [], [])
    assert reading["clarity"] == "clear"
    assert reading["items"][0]["kind"] == "new"


def test_reader_prompt_gives_the_weekday():
    # Real run, 2026-11-04: "Friday" was dated a day late without the weekday in the prompt.
    from datetime import date
    prompt = di.build_reader_prompt([], "", "hello", date(2026, 11, 4))
    assert "TODAY: Wednesday, 2026-11-04" in prompt
