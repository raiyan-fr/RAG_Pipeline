"""[R-H81] The god named the wrong day: "Toh kal Somvaar se shuru karo" on a Monday (owner's
Mahadev chat, 23 Nov 2026 14:41 IST). The date line now spells out tomorrow and the Hindi day
names, and after a practice the god is told the exact first day: the same Day 1 the server's
practice push (server checkin_service, P2) will use.
"""
from __future__ import annotations

import datetime as dt

import pytest

from app.services import chat_flow, llm, practice_days
from tests.test_llm_router import FakeProvider, _service

_IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
MON_1441 = dt.datetime(2026, 11, 23, 14, 41, tzinfo=_IST)   # the owner's chat
SUN_1441 = dt.datetime(2026, 11, 22, 14, 41, tzinfo=_IST)
SHIVA = ("Har Somvaar mere saamne Adi Shankaracharya ka Ardhanarishvara Stotram padho. "
         "11 Somvaar tak yeh karo.\n\nMain us ghar mein tumhare saath hoon.")
KHATU_MORNING = 'Har subah Haare ka Sahara mantra 108 baar jap: "Haare ka sahara". 21 din tak yeh kar.'
KHATU_EVENING = 'Har shaam "Om Shri Shyam Devaya Namah" 108 baar jap. 21 shaam tak yeh kar.'
UNTIL_EXAM = 'Har baar padhai se pehle Shyam Gayatri 108 baar jap. Exam tak roz yeh kar.'


def test_date_line_names_tomorrow_and_the_hindi_days():
    line = llm._date_line(MON_1441)
    assert line.startswith("TODAY: Monday (Somvaar, सोमवार), 23 November 2026, 02:41 PM (India time).")
    assert "TOMORROW: Tuesday (Mangalvaar, मंगलवार), 24 November." in line
    assert "never work out a day yourself" in line


def test_a_weekly_practice_given_on_its_own_weekday_starts_next_week():
    note = practice_days.start_day_note(SHIVA, MON_1441)
    assert "Mondays" in note and "Monday 30 November" in note
    assert "today's Monday has gone past" in note
    assert 'never say "kal"' in note


def test_a_weekly_practice_given_the_day_before_starts_tomorrow():
    note = practice_days.start_day_note(SHIVA, SUN_1441)
    assert "Monday 23 November" in note and "tomorrow (kal)" in note


def test_a_morning_practice_given_in_the_afternoon_starts_tomorrow_morning():
    note = practice_days.start_day_note(KHATU_MORNING, MON_1441)
    assert "Tuesday 24 November" in note and "tomorrow (kal)" in note


def test_an_evening_practice_given_in_the_afternoon_starts_this_evening():
    note = practice_days.start_day_note(KHATU_EVENING, MON_1441)
    assert "Monday 23 November" in note and "today (aaj)" in note


def test_no_day_count_no_start_line():
    assert practice_days.start_day_note(UNTIL_EXAM, MON_1441) is None


@pytest.mark.parametrize("text, want", [   # same answers as the server's parser (P2 fixture rows)
    (SHIVA, {"days": 11, "weekday": 0, "slot": "day"}),
    (KHATU_MORNING, {"days": 21, "weekday": None, "slot": "morning"}),
    (KHATU_EVENING, {"days": 21, "weekday": None, "slot": "evening"}),
    ("आज से 21 दिन तक रोज़ सुबह यह जप करो।", {"days": 21, "weekday": None, "slot": "morning"}),
    ("2 din pehle jo hua uske liye 108 baar jap", None),
])
def test_the_parser_matches_the_server(text, want):
    assert practice_days.parse_practice_plan(text) == want


@pytest.mark.asyncio
async def test_the_turn_after_a_practice_gets_the_start_day():
    gemini = FakeProvider("gemini", words=3)
    svc = _service([gemini], glm_languages=())
    card = {"what": "ghar mein tension", "who": "", "when": "", "where": "", "summary": ""}
    hist = [{"role": "user", "content": "ghar mein roz jhagda"},
            {"role": "assistant", "stage": chat_flow.PRACTICE, "content": SHIVA},
            ]
    _ = [d async for d in svc.generate_stream(
        "Theek hain", [], hist, "hi", system_prompt_override="SYS",
        augmented_query_template_override="ANSWER: {query}", greeting_template_override="GREET: {query}",
        flow_profile_id="v26", god="shiva",
        v20_plan={"profile": "v26", "card": card, "asks": "other", "stage": chat_flow.V_PLAN})]
    last = gemini.last_messages[-1]["content"]
    assert "START DAY:" in last and "Mondays" in last
