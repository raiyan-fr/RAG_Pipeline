"""Health/readiness and WebSocket chat endpoint tests."""
from __future__ import annotations

import json
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch

from fastapi.testclient import TestClient

from app.models.document import DocumentChunk


def _make_app():
    async def _noop():
        pass

    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.init_language_config", side_effect=_noop), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415
        return app


def _mock_db_for_ready(ok: bool = True) -> MagicMock:
    db = MagicMock()
    doc_ref = MagicMock()
    if ok:
        doc_ref.get = AsyncMock(return_value=MagicMock(exists=True))
    else:
        doc_ref.get = AsyncMock(side_effect=RuntimeError("firestore unavailable"))
    db.collection.return_value.document.return_value = doc_ref
    return db


def _sample_chunk() -> DocumentChunk:
    return DocumentChunk(
        chunk_id="chunk-1",
        doc_id="doc-1",
        text="Sample scripture excerpt",
        embedding=None,
        language="en",
        chunk_index=0,
        char_start=0,
        char_end=24,
        metadata={"title": "Bhagavad Gita"},
        created_at=datetime.utcnow(),
    )


def test_health_endpoint():
    app = _make_app()
    with TestClient(app) as client:
        r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"]["process"] == "ok"
    assert "version" in body


def test_ready_endpoint_ok():
    app = _make_app()
    with patch("app.dependencies.get_firestore_client", return_value=_mock_db_for_ready(ok=True)):
        with TestClient(app) as client:
            r = client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "ok"
    assert body["checks"]["firestore"] == "ok"


def test_ready_endpoint_degraded_on_firestore_error():
    app = _make_app()
    with patch("app.dependencies.get_firestore_client", return_value=_mock_db_for_ready(ok=False)):
        with TestClient(app) as client:
            r = client.get("/ready")
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "degraded"
    assert body["checks"]["firestore"].startswith("error:")


def test_ws_chat_happy_path_streams_tokens_sources_done():
    app = _make_app()

    retrieval_svc = MagicMock()
    retrieval_svc.retrieve = AsyncMock(return_value=[_sample_chunk()])

    async def _gen(*_args, **_kwargs):
        yield "Hare"
        yield " Krishna"

    llm_svc = MagicMock()
    llm_svc.generate_stream = _gen

    history_svc = MagicMock()
    history_svc.get_history = AsyncMock(return_value=[])
    history_svc.add_message = AsyncMock()

    with patch("app.routers.chat.validate_ws_api_key", AsyncMock(return_value=True)), \
         patch("app.routers.chat.get_retrieval_service", return_value=retrieval_svc), \
         patch("app.routers.chat.get_llm_service", return_value=llm_svc), \
         patch("app.routers.chat.get_chat_history_service", return_value=history_svc):
        with TestClient(app) as client:
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "valid-key"}))
                ws.send_text(json.dumps({"query": "What is bhakti?", "session_id": "s1", "uid": "u1"}))

                msg1 = json.loads(ws.receive_text())
                msg2 = json.loads(ws.receive_text())
                msg3 = json.loads(ws.receive_text())
                msg4 = json.loads(ws.receive_text())

    assert [msg1["type"], msg2["type"], msg3["type"], msg4["type"]] == [
        "token",
        "token",
        "sources",
        "done",
    ]
    assert msg3["sources"][0]["title"] == "Bhagavad Gita"
    assert history_svc.add_message.await_count == 2


def test_ws_chat_rejects_invalid_auth_key():
    app = _make_app()
    with patch("app.routers.chat.validate_ws_api_key", AsyncMock(return_value=False)):
        with TestClient(app) as client:
            with client.websocket_connect("/ws/chat") as ws:
                ws.send_text(json.dumps({"type": "auth", "api_key": "bad-key"}))
                msg = json.loads(ws.receive_text())

    assert msg["type"] == "error"
    assert "Invalid or inactive API key" in msg["message"]
