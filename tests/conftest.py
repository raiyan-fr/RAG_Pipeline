"""Shared pytest fixtures for HareHareAI tests."""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from app.config import Settings, get_settings


class _FakeFirestoreDoc:
    """A missing Firestore document — exists=False, empty payload."""
    exists = False

    def __init__(self, doc_id: str = "fake") -> None:
        self.id = doc_id

    def to_dict(self) -> dict:
        return {}


class _FakeFirestoreQuery:
    """Chainable async Firestore stand-in that returns an empty collection.

    Query builders (where/order_by/limit/select/…) return self; terminal reads
    (get/stream/list_documents) resolve to empty, and writes are no-ops. This
    keeps router/integration tests hermetic: code that reads config/settings from
    Firestore takes its normal 'missing doc → fallback' path with no network.
    """
    def __init__(self, doc_id: str = "fake") -> None:
        self._doc_id = doc_id

    # builder methods → chainable
    def collection(self, *_a, **_k):
        return self

    def document(self, doc_id: str = "fake", *_a, **_k):
        return _FakeFirestoreQuery(doc_id)

    def where(self, *_a, **_k):
        return self

    def order_by(self, *_a, **_k):
        return self

    def limit(self, *_a, **_k):
        return self

    def select(self, *_a, **_k):
        return self

    def offset(self, *_a, **_k):
        return self

    # terminal reads → empty
    async def get(self, *_a, **_k):
        return _FakeFirestoreDoc(self._doc_id)

    async def stream(self, *_a, **_k):
        for _ in ():
            yield _

    async def list_documents(self, *_a, **_k):
        return []

    # writes → no-op
    async def set(self, *_a, **_k):
        return None

    async def update(self, *_a, **_k):
        return None

    async def delete(self, *_a, **_k):
        return None

    async def add(self, *_a, **_k):
        return (None, _FakeFirestoreQuery())


@pytest.fixture(autouse=True)
def _hermetic_gcp():
    """Make GCP access hermetic so the suite needs no ADC and no network.

    On a dev machine real Application Default Credentials paper over the fact that
    parts of the app reach out to GCP at construction time. In a credential-less
    environment (e.g. GitHub CI, which has no auth step) those calls fail. This
    fixture stubs them at the library boundary — so it works no matter which module
    imported the name — closing three gaps:

      1. google.auth.default() → anonymous credentials, so any client can be built
         without ADC (no token is ever minted; the real RPCs are stubbed below).
      2. The Firestore AsyncClient → an empty in-memory stub, so router/integration
         tests (e.g. /ws/chat reading config/settings) take their normal
         'missing doc → fallback' path instead of hitting the network.
      3. Vertex TextEmbeddingModel.from_pretrained() → a mock, so building the
         embedding/retrieval singletons in the chat path does no network I/O.

    Tests that patch these themselves (their `with patch(...)` wins for the
    duration) or pass their own `db` are unaffected. Locally this is a harmless
    no-op — behaviour is identical to before.
    """
    import app.dependencies as deps
    from google.auth.credentials import AnonymousCredentials

    fake_creds = (AnonymousCredentials(), "test-project")
    # Reset cached singletons so they rebuild against the stubs below.
    deps._firestore_client = None
    deps.get_embedding_service.cache_clear()
    deps.get_retrieval_service.cache_clear()

    with patch("google.auth.default", return_value=fake_creds), \
         patch("google.auth._default.default", return_value=fake_creds), \
         patch("app.dependencies.AsyncClient", return_value=_FakeFirestoreQuery()), \
         patch("vertexai.language_models.TextEmbeddingModel.from_pretrained",
               return_value=MagicMock()):
        yield

    deps._firestore_client = None
    deps.get_embedding_service.cache_clear()
    deps.get_retrieval_service.cache_clear()


@pytest.fixture(autouse=True)
def _reset_settings_cache():
    """Clear the lru_cache on get_settings before every test.

    Prevents a test that runs first from locking in settings (e.g. enforce_api_keys=True)
    that then bleed into later tests regardless of env patches.
    """
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


@pytest.fixture
def mock_settings() -> Settings:
    return Settings(
        google_cloud_project="test-project",
        google_cloud_region="us-central1",
        vertex_embedding_model="text-multilingual-embedding-002",
        vertex_llm_model="gemini-2.5-flash",
    )


@pytest.fixture
def mock_embedding_service():
    svc = MagicMock()
    svc.embed_text = AsyncMock(return_value=[0.0] * 768)
    svc.embed_batch = AsyncMock(side_effect=lambda texts: [[0.0] * 768] * len(texts))
    return svc


@pytest.fixture
def mock_firestore():
    db = MagicMock()
    doc_ref = MagicMock()
    doc_ref.set = AsyncMock()
    doc_ref.get = AsyncMock(return_value=MagicMock(exists=True, to_dict=lambda: {}))
    db.collection.return_value.document.return_value = doc_ref
    return db


@pytest.fixture
def test_client():
    with patch("app.dependencies.init_vertex_ai"), \
         patch("app.dependencies.get_firestore_client"), \
         patch("app.dependencies.get_embedding_service"), \
         patch("app.dependencies.get_retrieval_service"), \
         patch("app.dependencies.get_llm_service"):
        from app.main import app  # noqa: PLC0415
        with TestClient(app) as client:
            yield client
