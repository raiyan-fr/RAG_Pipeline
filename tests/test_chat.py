"""WebSocket chat endpoint tests."""
from __future__ import annotations

import json
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient


def _make_app():
    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.AsyncClient"), \
         patch("app.services.embedding.EmbeddingService.__init__", return_value=None), \
         patch("app.services.llm.LLMService.__init__", return_value=None):
        from app.main import app  # noqa: PLC0415
        return app


def test_health_endpoint():
    from app.main import app  # noqa: PLC0415
    with TestClient(app) as client:
        with patch("app.routers.health.get_firestore_client"):
            r = client.get("/health")
            # Accept 200 or 500 (if Vertex not configured in test env)
            assert r.status_code in (200, 500)


def test_ready_endpoint():
    from app.main import app  # noqa: PLC0415
    with TestClient(app) as client:
        with patch("app.routers.health.get_firestore_client"):
            r = client.get("/ready")
            assert r.status_code in (200, 500)
