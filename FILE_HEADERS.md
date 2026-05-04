# RAG Engine File Headers — Quick Reference

All top-of-file comments from every rag-engine Python file, collected in one place.
Use this as a fast index when you need to know which file owns a piece of logic.

---

## Entry & Config

### `app/main.py`
FastAPI application entry point for the RAG engine.

Startup (lifespan):
1. Initializes Vertex AI SDK (project + region from Settings)
2. Loads language config from Firestore `languages` collection
3. Mounts all routers: health, chat (WS), ingestion, languages, admin_api_v2

Static admin UI: compiled React bundle is mounted at `/` via StaticFiles.
APIKeyMiddleware runs on every HTTP request; WebSocket handles auth in-protocol.
Firebase Admin SDK is initialized once at module load using ADC credentials.

Local dev: `uvicorn app.main:app --reload --port 8090`

### `app/config.py`
All configuration for the RAG engine via Pydantic BaseSettings.
Values are read from environment variables or .env file (local dev only).

Key settings:
- `google_cloud_project` / `google_cloud_region` — Vertex AI and Firestore target
- `firestore_ai_database` — separate DB from server ("harehare-ai")
- `vertex_embedding_model` — text-multilingual-embedding-002 (768-dim)
- `vertex_llm_model` — gemini-2.5-flash
- `max_retrieval_docs=20`, `rerank_top_k=5` — retrieval pipeline tunables
- `chunk_size=512`, `chunk_overlap=64` — ingestion chunking tunables
- `enforce_api_keys` — when True, APIKeyMiddleware validates X-API-Key header

`get_settings()` is `@lru_cached` — single instance for the process lifetime.

### `app/dependencies.py`
Singleton service providers for FastAPI dependency injection.
All services are created once and reused for the process lifetime.

Services:
- `get_firestore_client()` — async Firestore client (harehare-ai DB)
- `get_language_config_service()` — must be loaded at startup via `init_language_config()`
- `get_embedding_service()` — EmbeddingService wrapping Vertex AI
- `get_retrieval_service()` — RetrievalService (KNN + rerank)
- `get_llm_service()` — LLMService (Gemini streaming)
- `get_chat_history_service()` — ChatHistoryService (Firestore subcollection)

`init_vertex_ai()` — called once in lifespan to init Vertex AI SDK.
`init_language_config()` — async, must be awaited in lifespan before first request.

---

## Middleware

### `app/middleware/auth.py`
API key authentication for HTTP and WebSocket connections.

`APIKeyMiddleware` (HTTP):
- Validates `X-API-Key` header against Firestore `api_keys` collection.
- Raw key is SHA-256 hashed before lookup — raw key never stored.
- Exempt paths: `/health`, `/ready`, `/docs`, `/redoc`, `/openapi.json`, `/static`, `/ws`
- `/ws` is exempt because WebSocket handles auth in-protocol (two-frame protocol).
- When `ENFORCE_API_KEYS=false` (default), middleware is a no-op.

`validate_ws_api_key(api_key)` (WebSocket):
- Called by `chat.py` during the auth frame validation step.
- Same Firestore lookup; returns bool.

---

## Routers

### `app/routers/chat.py`
WebSocket endpoint: `GET /ws/chat`

Two-frame protocol (connection lifecycle):
- Frame 1 (auth):  `{ "type": "auth", "api_key": "..." }`
- Frame 2+ (query): `{ "query": "...", "session_id": "...", "language": "en", "uid": "..." }`

Server streams back per query:
- Many: `{ "type": "token", "content": "..." }`
- `{ "type": "sources", "sources": [...] }`
- `{ "type": "done" }`
- On error: `{ "type": "error", "message": "..." }`

Subscription/token gating is NOT done here — the server's `chat_service.py`
calls `check_and_deduct_token()` BEFORE establishing this WebSocket connection.

Retrieval fallback: if Firestore vector index is missing or KNN fails,
`chunks=[]` is passed to LLM (LLM-only mode, no RAG context).

### `app/routers/admin_api_v2.py`
Admin panel HTTP API — all routes under `/admin/api/*`.

Auth: accepts EITHER `X-API-Key` (machine clients) OR `X-Admin-Session` (human login).

Route groups:
- `/admin/api/scriptures` — list uploaded documents + per-language chunk counts
- `/admin/api/scriptures/upload` — scripture file upload → ingest pipeline
- `/admin/api/analytics` — dashboard_overview, queries_per_day, trending queries
- `/admin/api/profiles/*` — CRUD for config_profiles (prompt bundles)
- `/admin/api/keys/*` — generate, list, revoke, reactivate API keys
- `/admin/api/auth/*` — admin email/password login (admin-session tokens)
- `/admin/api/rc/sync` — force-sync Firebase Remote Config from Firestore docs
- `/admin/api/whoami` — identity check (returns key name or admin email)

Filename parsing convention for uploads: `{god}_{book}_{language}.txt`
e.g. `krishna_gita_english.txt` → god="krishna", book="gita", language="en"

### `app/routers/ingestion.py`
Admin ingestion endpoints — thin HTTP controller over `IngestionService`.

- `POST /admin/ingest/text` (202): raw text + metadata, background task processing.
- `POST /admin/ingest/file` (202): `.txt` or `.pdf` upload, PyPDF2 for PDF extraction.
- `GET /admin/documents`: list all document records (with optional status filter).
- `GET /admin/documents/{doc_id}`: get status/details for a specific document.

These endpoints require `X-API-Key` (or `X-Admin-Session`) unless `ENFORCE_API_KEYS=false`.

### `app/routers/health.py`
Cloud Run health probes.

- `GET /health` — liveness: always returns `{ status: "ok" }` if the process is running.
- `GET /ready` — readiness: pings Firestore (`_health/ping` doc read). Returns "degraded" if Firestore is unreachable.

### `app/routers/languages.py`
`GET /api/languages` — returns all active language configs.

Data comes from `LanguageConfigService` (loaded from Firestore `languages` collection
at startup). The admin UI and mobile app should call this instead of hardcoding
language lists. Same data that `LLMService` uses to build language instructions.

---

## Services

### `app/services/retrieval.py`
Two-stage retrieval pipeline for scripture chunks.

Stage 1 — KNN search (Firestore `find_nearest`):
Embeds the user query, then queries the `chunks` collection using Firestore's native
vector search (COSINE distance). Returns up to `max_retrieval_docs=20` candidates.

Stage 2 — Dot-product rerank:
Re-scores each candidate using dot product of query embedding and chunk embedding,
then returns only the top `rerank_top_k=5`. Two-stage design: KNN casts wide net
cheaply, rerank refines precisely.

`store_chunk(chunk)`: persists a `DocumentChunk` to Firestore with embedding as
a Firestore `Vector` type (required for native KNN queries to work).

### `app/services/llm.py`
Gemini streaming service with live prompt profile resolution.

On every `generate_stream()` call:
1. `_load_active_profile()` fetches the active config_profile from Firestore:
   priority: festival (active) → subscription (active, matching tier) → base (active)
2. Resolved `system_prompt` is injected into `GenerativeModel`.
   Model is recreated only when system_prompt changes string-for-string.
3. Language instruction built from `LanguageConfigService.get_language_name(code)`
   and injected into the augmented query template.
4. Greeting detection: simple greeting → `greeting_template` (no scripture context).
5. 200-word hard cap enforced by counting word spans in streamed output.

Fallbacks: if `config_profiles` is empty or Firestore unreachable, `_FALLBACK_*`
constants (defined in this file) are used silently.

### `app/services/embedding.py`
Vertex AI embedding service with script-aware batching.

Model: `text-multilingual-embedding-002` (768-dim vectors).
Limits per Vertex AI request: max 250 instances AND max 20,000 tokens.

Batching strategy:
Chunks are greedily packed until either cap would be exceeded.
Token estimation is script-aware: Devanagari chars counted 1 token/char
(vs 1/4 for Latin) — Devanagari tokenizes much more densely.
Oversized single chunks are sent alone (logged as warnings).

Retry: tenacity `@retry` (3 attempts, exponential backoff 1–10s) on Vertex errors.

### `app/services/ingestion.py`
Full scripture ingestion pipeline: clean → chunk → embed → store.

`ingest_document()` steps:
1. Create `documents/{doc_id}` with status="processing"
2. `clean_scripture_text()` — strip page numbers, decorative headers, NFC normalize
3. `ScriptureChunker.chunk_text()` — shloka-aware chunking into ~512-token windows
4. `EmbeddingService.embed_batch()` — Vertex AI batched embedding (768-dim)
5. `RetrievalService.store_chunk()` — persist each chunk as Firestore Vector doc
6. Update document status to "ready" (or "error" on any failure)

Language: if `language="auto"`, `detect_language()` sniffs the cleaned text.

### `app/services/chat_history.py`
Per-session conversation history stored in Firestore.

Firestore path: `chat_sessions/{session_id}/messages/{auto_id}`
Each message doc: `{ role, content, timestamp }`

- `get_history(session_id)`: returns the last `max_history_turns*2` messages, ordered by timestamp.
- `add_message(session_id, role, content)`: appends a new message doc (auto-ID).
- `clear_session(session_id)`: deletes all messages for a session.

The RAG engine owns this subcollection for conversation context fed into LLM calls.
This is separate from the server's `users/{uid}/chat_sessions` (user-facing session list).

### `app/services/language_config.py`
Supported language configuration loaded from Firestore at startup.

Firestore collection: `languages` (shared with the server and mobile UI).
Each doc: `{ code, name, native, flag, active, display_order }`.

`load()` is called once in app lifespan via `init_language_config()`.
Falls back to 6 hardcoded languages (en, hi, te, ta, bn, mr) if Firestore is empty.

Public API used by `LLMService`:
- `get_language_name("hi")` → "Hindi" (for building the language instruction string)
- `is_supported("hi")` → True
- `list_active()` → sorted list for `GET /api/languages` response

### `app/services/remote_config_service.py`
Firebase Remote Config sync — called after every scripture upload.

`sync_after_scripture_upload(god, book, ...)`:
Checks if god/book exist in RC "gods" and "god_books" parameters.
If new, appends and publishes immediately — no deploy needed.
Returns a changelog dict for the admin panel's verification toast.

`force_sync_all()`:
Scans all Firestore `documents` records to rebuild gods/books from scratch.
Triggered from Settings > "Sync Now" button in the admin panel.

`_KNOWN_GODS`: hardcoded metadata for 8 gods in 7 languages.
Unknown gods get a generic stub entry with empty translations.
Mobile app reads RC parameters on next fetch (default 12h interval or restart).

### `app/services/config_profile_service.py`
Named prompt bundle service — controls what Gemini is told to do.

Each profile in Firestore `config_profiles` bundles:
`system_prompt + augmented_query_template + greeting_template`
Live editing via admin panel takes effect immediately (no redeploy).

`resolve_active_profile(db, user_tier)` — the selector called by `llm.py`:
Priority: festival(active) → subscription(active, user_tier match) → base(active).
Returns None if no profile matches (llm.py then uses hardcoded fallbacks).

`upsert_profile()`: activating a festival automatically deactivates other festivals.
`delete_profile()`: "default" profile cannot be deleted (safety guard).

### `app/services/analytics_service.py`
Analytics aggregations for the admin panel dashboard.

- `scriptures_summary(db)`: reads ALL chunks, groups by (god, book, language).
  Uses `chunks` (not `documents.total_chunks`) as source of truth.
- `queries_per_day(db, days=7)`: 7-day histogram broken down by language.
  Reads `chat_sessions.messages[]` (role=user). Degrades gracefully to empty.
- `trending_queries(db, limit=10, days=30)`: top-N most frequent user queries.
- `dashboard_overview(db)`: single call aggregating all three for the Analytics tab.

### `app/services/api_key_service.py`
API key CRUD — shared by the CLI bootstrap script and the admin panel HTTP endpoint.

Security model:
- Raw key: `secrets.token_urlsafe(32)` with "hhai_" prefix.
- SHA-256 hash of the raw key is the Firestore document ID. Raw key never stored.
- Revocation sets `active=False` (doc is NOT deleted, for audit trail).

- `create_api_key()`: generates raw key, stores hash + metadata, returns raw_key once.
- `list_api_keys()`: returns `key_hash_preview` (first 8 chars only).
- `revoke_api_key(key_hash_preview)`: matches by prefix, sets `active=False`.
- `reactivate_api_key(key_hash_preview)`: re-enables a revoked key.

---

## Models

### `app/models/document.py`
Core data models for ingested documents and their chunks.

- `DocumentChunk`: a single embedded slice of scripture text. Stored in `chunks/{chunk_id}`.
  `embedding` field (768-dim) stored as Firestore `Vector` type by `RetrievalService.store_chunk()`.
- `Document`: metadata record for the parent document. Stored in `documents/{doc_id}`.
  `status`: "processing" → "ready" | "error" (updated by `IngestionService`).

### `app/models/schemas.py`
Pydantic models for the WebSocket protocol and HTTP API.

WebSocket protocol messages (used by `chat.py`):
- `WSAuthMessage` — `{ type: "auth", api_key: "..." }`
- `WSTokenMessage` — `{ type: "token", content: "..." }` ← server streams many of these
- `WSSourcesMessage` — `{ type: "sources", sources: [SourceReference] }`
- `WSDoneMessage` — `{ type: "done" }`
- `WSErrorMessage` — `{ type: "error", message: "..." }`

HTTP schemas: `IngestTextRequest`, `IngestResponse`, `DocumentListItem`, `DocumentDetail`, `HealthResponse`

---

## Utils

### `app/utils/chunking.py`
Scripture-aware text chunker that respects verse boundaries.

`ScriptureChunker.chunk_text(text, metadata)`:
1. `normalize_text()` — NFC normalize, collapse whitespace
2. `_split_into_sentences()` — split at `॥` (shloka boundary) then `.!?।`
3. Greedy packing into ~512-token windows (tiktoken `cl100k_base`)
4. 64-token overlap between adjacent chunks
5. Hard split: single sentences exceeding `chunk_size` are token-split directly

Returns list of chunk dicts: `chunk_id, text, metadata, language, chunk_index, char_start, char_end`.
Language is auto-detected per chunk.

### `app/utils/text_utils.py`
Text normalization and language detection for multilingual scripture text.

- `normalize_text(text)`: NFC normalization + collapse whitespace/newlines.
- `detect_language(text)`: langdetect on first 500 chars. Fallback: Devanagari → "hi".
- `clean_scripture_text(text)`: removes page numbers and `===` headers common in scripture PDFs.
- `is_devanagari(text)`: checks for Unicode chars U+0900–U+097F. Used by `embedding.py`.

---

*For the full architectural explanation of how these files connect, see `RAG_ENGINE.md`.*
