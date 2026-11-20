"""POST /admin/api/feedback: old message-only callers and the new in-app pop-up fields."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

M = "app.routers.feedback"


@pytest.fixture
def ctx():
    from app.routers.feedback import router

    ref = MagicMock()
    ref.id = "fb1"
    ref.set = AsyncMock()
    db = MagicMock()
    db.collection.return_value.document.return_value = ref

    app = FastAPI()
    app.include_router(router)
    with patch(f"{M}._resolve_identity", AsyncMock(return_value={"role": "admin"})), \
         patch(f"{M}.get_firestore_client", return_value=db):
        yield TestClient(app), ref


def _saved(ref):
    return ref.set.await_args.args[0]


def test_message_only_still_works(ctx):
    client, ref = ctx
    r = client.post("/admin/api/feedback", json={"uid": "u1", "message": "  hello  "})
    assert r.status_code == 200 and r.json() == {"ok": True, "id": "fb1"}
    doc = _saved(ref)
    assert doc["message"] == "hello"
    assert doc["rating"] is None
    assert doc["noted"] is False and doc["fixed"] is False


def test_popup_style(ctx):
    client, ref = ctx
    r = client.post("/admin/api/feedback", json={
        "uid": "u1", "rating": 3, "recommend": "yes",
        "liked": "The verse fit my problem", "day": 1, "source": "popup"})
    assert r.status_code == 200 and r.json()["ok"] is True
    doc = _saved(ref)
    assert doc["message"] is None
    assert doc["rating"] == 3 and doc["recommend"] == "yes"
    assert doc["liked"] == "The verse fit my problem"
    assert doc["day"] == 1 and doc["source"] == "popup"
    assert doc["disliked"] is None and doc["to_add"] is None


def test_whitespace_only_is_empty(ctx):
    client, ref = ctx
    r = client.post("/admin/api/feedback", json={"uid": "u1", "message": "   ", "liked": "  "})
    assert r.status_code == 400 and r.json()["detail"] == "feedback is empty"
    ref.set.assert_not_awaited()


def test_fully_empty_body_is_400(ctx):
    client, ref = ctx
    r = client.post("/admin/api/feedback", json={"uid": "u1"})
    assert r.status_code == 400
    ref.set.assert_not_awaited()


@pytest.mark.parametrize("rating", [5, 0])
def test_rating_out_of_range_is_422(ctx, rating):
    client, _ = ctx
    r = client.post("/admin/api/feedback", json={"uid": "u1", "rating": rating})
    assert r.status_code == 422


def test_bad_recommend_is_422(ctx):
    client, _ = ctx
    r = client.post("/admin/api/feedback", json={"uid": "u1", "recommend": "sure"})
    assert r.status_code == 422


def test_text_fields_are_stripped(ctx):
    client, ref = ctx
    r = client.post("/admin/api/feedback", json={"uid": "u1", "disliked": "  long wait  "})
    assert r.status_code == 200
    assert _saved(ref)["disliked"] == "long wait"
