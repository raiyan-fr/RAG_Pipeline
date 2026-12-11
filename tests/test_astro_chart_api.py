"""[RG-H186] POST /admin/api/astro/chart: the Astro screen's chart (Aryaman's handover v2, 2026-12-02).

The server sends the stored birth details + the user's "kab" message; the engine answers with the
code-written birth check ("Is this right?") and the chart lines. No model call. No network: VedicSpace
answers are the recorded fixtures of test_v24 (four sample births).
"""
from __future__ import annotations

from unittest.mock import AsyncMock, patch

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.services import astro, astro_text
from tests.test_v24 import _GOLDEN, CASES, env  # noqa: F401  (env = recorded VedicSpace fixture)

M = "app.routers.astro_chart"


@pytest.fixture
def client(env):  # noqa: F811
    from app.routers.astro_chart import router

    app = FastAPI()
    app.include_router(router)
    with patch(f"{M}._resolve_identity", AsyncMock(return_value={"role": "super_admin"})), \
         patch(f"{M}.get_firestore_client", return_value=None):
        yield TestClient(app)


def _body(case="a", place="Delhi", **over):
    d, t, _, _ = CASES[case]
    b = {"uid": "u1", "birth_date": d, "birth_time": t, "birth_time_known": True, "birth_place": place}
    b.update(over)
    return b


def _post(client, **kw):
    r = client.post("/admin/api/astro/chart", json=_body(**kw))
    assert r.status_code == 200, r.text
    return r.json()


# The Astro screen shows the chart alone, so it drops the two practice-only phrases of the chat's
# chart block: "before you begin" in the lead and the closer "Keep this in mind as you do this."
# (owner 3 Dec phone test: the closer pointed at a practice that never came). The chat keeps both.
def _screen(chat_text: str, lead: str, screen_lead: str) -> str:
    body, closer = chat_text.rsplit("\n", 1)
    assert closer in astro_text._CLOSERS
    assert body.startswith(lead)
    return screen_lead + body[len(lead):]


def test_english_kab_question_gives_the_golden_lines_and_the_birth_check(client):
    out = _post(client, message="When will I get a job?", language="en")
    assert out["status"] == "ok"
    assert out["lang"] == "en"
    assert out["ask"] == "You were born on 14 June 1996 at 6:40 AM in Delhi. Is this right?"
    assert out["lines"] == _screen(_GOLDEN["a_en"], "Before you begin, see", "See")


def test_hinglish_message_gives_hinglish_lines_for_a_tum_god(client):
    out = _post(client, message="meri naukri kab lagegi", language="en", god="krishna")
    assert out["lang"] == "hi-en"
    assert out["lines"] == _screen(_GOLDEN["a_hi-en"], "Shuru karne se pehle, dekho", "Dekho")


def test_tu_god_uses_tu_forms(client):
    out = _post(client, message="meri naukri kab lagegi", god="khatu_shyam")
    assert out["lines"].startswith("Dekh abhi tu kahan khada hai:")
    assert "Tere kaam ke liye aaj Surya tere saath hain." in out["lines"]


def test_first_name_leads_both_texts(client):
    out = _post(client, message="When will I get a job?", language="en", name="Raju Kumar")
    assert out["ask"].startswith("Raju, you were born on 14 June 1996")
    assert out["lines"].startswith("Raju, see where you stand right now:")


def test_area_line_comes_from_the_kab_message(client):
    out = _post(client, case="c", place="Mumbai", message="meri shaadi kab hogi")
    assert "Tumhari shaadi ke liye aaj Shukra tumhare saath hain." in out["lines"]


def test_no_message_falls_back_to_the_app_language(client):
    assert _post(client, language="hi")["lang"] == "hi-en"     # same fallback as the chat
    assert _post(client, language="te")["lang"] == "en"
    assert "For your" not in _post(client, language="en")["lines"]   # no message: no area line


def test_missing_place_asks_for_details_without_calling_vedicspace(client, env):  # noqa: F811
    out = _post(client, place="", message="kab")
    assert out["status"] == "needs_details"
    assert "place" in out["missing"]
    assert env.posts == []


def test_missing_date_and_time_are_listed(client):
    out = _post(client, birth_date="", birth_time="", birth_time_known=None)
    assert out["status"] == "needs_details"
    assert {"date", "time"} <= set(out["missing"])


def test_place_the_geocoder_cannot_find_counts_as_missing(client, env):  # noqa: F811
    out = _post(client, place="Nowhereville")
    assert out == {"status": "needs_details", "missing": ["place"]}
    assert env.posts == []


def test_unknown_birth_time_shows_only_the_certain_facts_and_no_check(client):
    out = _post(client, birth_time="", birth_time_known=False, language="en")
    assert out["status"] == "ok"
    assert out["ask"] == ""
    assert astro_text.NO_TIME_LINE["en"] in out["lines"]


def test_vedicspace_down_gives_no_lines_not_an_error(client, env):  # noqa: F811
    env.down = True
    out = _post(client, message="kab")
    assert out["status"] == "unavailable"     # not "needs_details": their place may be fine
    assert out["lines"] == ""


def test_needs_an_api_key(env):  # noqa: F811
    from app.routers.astro_chart import router

    app = FastAPI()
    app.include_router(router)
    with patch(f"{M}._resolve_identity", AsyncMock(side_effect=HTTPException(status_code=401))):
        r = TestClient(app).post("/admin/api/astro/chart", json=_body())
    assert r.status_code == 401


def test_texts_carry_no_dates_of_periods_and_no_em_dashes(client):
    for case, place in (("a", "Delhi"), ("c", "Mumbai")):
        lines = _post(client, case=case, place=place, message="naukri kab")["lines"]
        assert "—" not in lines
        assert not any(y in lines for y in ("2026", "2027", "2028", "2029", "2031", "2032"))


def test_screen_text_never_ends_on_a_practice_closer_in_any_language(client):
    for message, start in (("When will I get a job?", "See where you stand right now:"),
                           ("meri naukri kab lagegi", "Dekho abhi tum kahan khade ho:"),
                           ("मेरी नौकरी कब लगेगी", "देखो अभी तुम कहाँ खड़े हो:")):
        lines = _post(client, message=message, god="krishna")["lines"]
        assert lines.startswith(start)
        assert lines.split("\n")[-1].startswith("- ")
        assert not any(c in lines for c in astro_text._CLOSERS)


# Owner 11 Dec: the outside team's partner key may call this route with birth details it types in.
# It must never reach a real user's chart: the uid it sends is ignored and the cache is not read.
@pytest.fixture
def partner(env):  # noqa: F811
    from app.routers.astro_chart import router

    app = FastAPI()
    app.include_router(router)
    who = {"kind": "api_key", "name": "vendor-partner", "role": "partner"}
    with patch(f"{M}._resolve_identity", AsyncMock(return_value=who)), \
         patch(f"{M}.get_firestore_client", return_value=None):
        yield TestClient(app)


def test_partner_key_never_gets_a_real_users_stored_birth_details(partner, env):  # noqa: F811
    env.cache = {"birth_date": "1996-06-14", "birth_time": "06:40", "birth_time_known": True,
                 "birth_place": "Delhi", "birth_lat": 28.61, "birth_lon": 77.21}
    r = partner.post("/admin/api/astro/chart", json={"uid": "real-user-uid", "message": "kab"})
    assert r.status_code == 200
    assert r.json()["status"] == "needs_details"
    assert env.posts == []


def test_partner_key_chart_is_the_same_text_and_lands_on_the_test_id(partner, monkeypatch):
    written = []

    async def merge_write(db, uid, fields):
        written.append(uid)

    monkeypatch.setattr(astro, "_merge_write", merge_write)
    out = _post(partner, uid="real-user-uid", message="When will I get a job?", language="en")
    assert out["status"] == "ok"
    assert out["lines"] == _screen(_GOLDEN["a_en"], "Before you begin, see", "See")
    assert written and set(written) == {"partner-test"}
