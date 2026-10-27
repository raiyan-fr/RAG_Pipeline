# RAG Engine — Test Suite Documentation

**Location:** `rag-engine/tests/`
**Runner:** pytest + pytest-asyncio
**Run command:** `cd rag-engine && pytest tests/ -v`

Fixtures for Firestore and embedding service mocks live in `tests/conftest.py`.

---

## Test Files

### `test_chat.py` — Health Endpoints + WebSocket Happy Path

Tests the app entry point (`app/main.py`) with all heavy dependencies patched out at import time.

**`_make_app()` factory** patches:
- `init_vertex_ai` — prevents real GCP calls during import
- `init_language_config` — no-op coroutine
- `AsyncClient` — no real HTTP client
- `EmbeddingService.__init__` / `LLMService.__init__` — skip constructor side-effects

**Health/Readiness:**

| Test | Endpoint | Assertion |
|------|----------|-----------|
| `test_health_endpoint` | `GET /health` | `status: ok`, `checks.process: ok`, `version` present |
| `test_ready_endpoint_ok` | `GET /ready` | `status: ok`, `checks.firestore: ok` |
| `test_ready_endpoint_degraded_on_firestore_error` | `GET /ready` | `status: degraded`, `checks.firestore` starts with `"error:"` |

The readiness endpoint degrades gracefully — it never crashes on a Firestore failure, which is why the app uses `degraded` instead of `503`.

**WebSocket smoke test:**
`test_ws_chat_happy_path_streams_tokens_sources_done` — verifies the full message sequence: `token → token → sources → done`. Also asserts that `history_svc.add_message` is called twice (user + assistant).

`test_ws_chat_rejects_invalid_auth_key` — bad API key → `{"type": "error", "message": "Invalid or inactive API key"}`.

---

### `test_chat_ws.py` — WebSocket Protocol (Detailed)

Tests `app/routers/chat.py` in depth. Uses `_build_rag_app()` context manager that wires fake retrieval, LLM, and history services and patches `validate_ws_api_key`.

#### Auth Handshake (`TestWSAuth`)

```
Client connects
    │
    └── Must send {"type": "auth", "api_key": "..."}  ← FIRST message
              │
              ├── Missing → error: "auth required"
              ├── No api_key field → error
              └── Invalid key (validate_ws_api_key returns False) → error: "invalid"
```

#### Query Flow (`TestWSQueryFlow`)

Full cycle: auth → query → receive stream → verify sequence is `token...sources...done`.

**Validated failure modes:**
- Missing `query` field → `{"type": "error", "message": "... required ..."}`
- Missing `session_id` → error
- Invalid JSON in second message → `{"type": "error", "message": "... json ..."}`

#### History Persistence (`TestWSHistoryPersistence`)

After a successful exchange, `history_svc.messages` must contain exactly 2 entries:
1. `{"role": "user", "content": <original query>}`
2. `{"role": "assistant", "content": <assembled LLM output>}`

This guards against regressions where the assistant response isn't persisted (breaking multi-turn context).

#### Sources Extraction (`TestWSSources`)

Passes `FakeChunk` objects with different titles and verifies the `sources` message contains all of them. The title set must match exactly — ensures the router is mapping chunk metadata correctly.

---

### `test_retrieval.py` — Retrieval Service

Tests `app/services/retrieval.py` (`RetrievalService`).

Uses `mock_firestore` and `mock_embedding_service` fixtures from `conftest.py`.

**`_make_chunk_doc(i)`** — factory for a Firestore document mock with realistic chunk fields including a 768-dim embedding.

| Test | What it verifies |
|------|-----------------|
| `test_retrieve_returns_top_k` | `retrieve(query, top_k=5)` returns exactly 5 `DocumentChunk` objects; highest index chunk is first (cosine similarity order) |
| `test_retrieve_empty_returns_empty` | Firestore returns no docs → `[]`, no crash |
| `test_retrieve_handles_docs_without_embedding` | A chunk with `embedding: []` is still returned (empty embedding is valid stored state) |
| `test_store_chunk_raises_without_embedding` | `store_chunk()` raises `ValueError: has no embedding` when `embedding is None` — prevents storing unchunked docs |
| `test_store_chunk_persists_to_firestore` | `store_chunk()` calls Firestore `.set()` exactly once with the correct data |

The `rerank_top_k=5` limit is enforced **after** Firestore retrieves `max_retrieval_docs=20`, so the service always fetches more than needed and re-ranks locally.

---

### `test_ingestion.py` — Chunking Pipeline

Tests `app/utils/chunking.py` and `app/utils/text_utils.py`. No async, no Firestore.

**`ScriptureChunker`:**

| Test | What it verifies |
|------|-----------------|
| `test_chunk_english_text` | English text splits into multiple chunks; each chunk has non-empty `text` and `chunk_id` |
| `test_chunk_devanagari_shloka` | Sanskrit/Hindi text chunks correctly; `metadata.title` is preserved on each chunk |
| `test_chunk_overlap` | Overlap is applied; metadata propagated to all chunks |

**Text utilities:**

| Test | What it verifies |
|------|-----------------|
| `test_normalize_devanagari` | NFC normalisation is idempotent on already-normalised Devanagari |
| `test_is_devanagari_true` | Hindi text correctly identified |
| `test_is_devanagari_false` | ASCII text correctly rejected |

Language detection matters because the RAG engine routes to different embedding models or prompt templates depending on script — a false positive here would mis-route an English query.

---

### `test_v24.py` — V24 astro feature (profile `v24`, off until Aryaman switches it)

No network and no Firestore: VedicSpace answers are recorded fixtures in `tests/fixtures/astro/` (recorded 2026-10-27; the kundli answer is trimmed to the Moon and the lagna sign), the cache is a fake. Covers: golden chart lines for four sample births (en, hi-en), name present/absent, the problem line per category, today's tara shown/omitted, all 27 star lines, text checks (no em dashes, no dates, no "health"), date/time/place parsing in English, Hinglish and Hindi, the `c_birth` states (`ask`, `collect`, `fix`, `recheck`; yes, correction, two failed rounds, place without time, skip, ask once ever), frame over cache, stage order, no book search on `c_birth`, the practice reply (chart lines on top, come-back line last, no code-added question), the fallbacks (no details, unconfirmed, API down or junk, time unknown), Gemini never receiving a chart fact, the astro-talk detector and the STARS note, and that `v23` is untouched.
