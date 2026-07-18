# RAG Engine — Architecture & Teaching Guide

This document explains how the RAG engine works end-to-end: how a user query
flows through retrieval, language handling, and Gemini, and how scripture
ingestion, config profiles, and the admin panel connect to it all.

Read this before touching anything in `rag-engine/app/`.

---

## Directory Map

```
rag-engine/
└── app/
    ├── main.py                    # FastAPI entry, lifespan, static UI at /
    ├── config.py                  # Pydantic Settings (all env vars)
    ├── dependencies.py            # Service singletons (lru_cache + async init)
    ├── middleware/
    │   └── auth.py                # APIKeyMiddleware + validate_ws_api_key
    ├── models/
    │   ├── document.py            # DocumentChunk, Document Pydantic models
    │   └── schemas.py             # WebSocket protocol + HTTP schemas
    ├── routers/
    │   ├── chat.py                # /ws/chat WebSocket endpoint
    │   ├── health.py              # /health (liveness) + /ready (readiness)
    │   ├── ingestion.py           # /admin/ingest/* (background task)
    │   ├── languages.py           # GET /api/languages
    │   └── admin_api_v2.py        # /admin/api/* (all admin panel endpoints)
    ├── services/
    │   ├── retrieval.py           # KNN search + dot-product rerank
    │   ├── llm.py                 # Gemini streaming, config_profiles, 200-word cap
    │   ├── embedding.py           # Vertex AI batching, Devanagari token estimation
    │   ├── ingestion.py           # clean→chunk→embed→store pipeline
    │   ├── chat_history.py        # chat_sessions Firestore subcollection
    │   ├── language_config.py     # Firestore languages collection, startup load
    │   ├── remote_config_service.py # Firebase RC sync after scripture upload
    │   ├── config_profile_service.py # config_profiles priority system
    │   ├── analytics_service.py   # chunks + chat_sessions aggregations
    │   └── api_key_service.py     # SHA-256 API key CRUD
    └── utils/
        ├── chunking.py            # ScriptureChunker, shloka boundary awareness
        ├── text_utils.py          # NFC normalize, Devanagari detect, clean
        └── logging.py             # structured JSON logging setup
```

---

## Startup Sequence

```
uvicorn app.main:app
  │
  ├── firebase_admin.initialize_app()  ← ADC credentials (Cloud Run) or FIREBASE_KEY_PATH
  │
  └── lifespan():
        ├── init_vertex_ai()           ← vertexai.init(project, region) from Settings
        └── init_language_config()     ← loads Firestore `languages` collection into
                                          LanguageConfigService singleton
                                          (fallback: 6 hardcoded languages if Firestore empty)
```

All service singletons (`EmbeddingService`, `RetrievalService`, `LLMService`,
`ChatHistoryService`) are lazily created on first request via `@lru_cache`
in `dependencies.py`. They are created once and reused for the process lifetime.

---

## Flow 1: Chat Query (the core product path)

The server calls this engine over WebSocket for every user message.

```
Server's rag_service.py opens WebSocket to wss://<rag-engine-url>/ws/chat
  │
  ├── Frame 1 (auth): { "type": "auth", "api_key": "hhai_..." }
  │     └── validate_ws_api_key() → SHA-256 hash → Firestore api_keys lookup
  │         If invalid → close(code=4003)
  │
  └── Frame 2 (query): { "query": "...", "session_id": "...", "language": "hi", "uid": "..." }
        │
        ├── 1. RetrievalService.retrieve(query)
        │       ├── EmbeddingService.embed_text(query)  → Vertex AI → 768-dim vector
        │       ├── Firestore chunks.find_nearest(COSINE, limit=20)  → candidates
        │       └── dot-product rerank → top 5 DocumentChunks
        │
        ├── 2. ChatHistoryService.get_history(session_id)
        │       └── chat_sessions/{id}/messages ordered by timestamp, last 20 messages
        │
        ├── 3. LLMService.generate_stream(query, chunks, history, language)
        │       ├── _load_active_profile() from config_profiles:
        │       │     resolve_live_prompt(): base (pointer or DEFAULT_PROFILE_ID="v12") + optional festival overlay composed on top. Subscription tier is NOT consulted for the live prompt.
        │       │     fallback: hardcoded _FALLBACK_* prompts if Firestore unreachable
        │       ├── LanguageConfigService.get_language_name("hi") → "Hindi"
        │       │     → builds language instruction: "You MUST respond ENTIRELY in Hindi"
        │       ├── _is_simple_greeting(query) → True/False
        │       │     → chooses greeting_template or augmented_query_template
        │       ├── Gemini stream (run_in_executor to avoid blocking event loop):
        │       │     system_prompt + history + augmented_query → GenerativeModel.generate_content()
        │       └── 200-word cap: count word spans in streamed output, stop at word 200
        │
        ├── Server streams token frames: { "type": "token", "content": "..." }
        ├── Server sends:                { "type": "sources", "sources": [...] }
        ├── Server sends:                { "type": "done" }
        │
        └── ChatHistoryService.add_message() × 2 (user + assistant)
              └── chat_sessions/{id}/messages/{auto_id}
```

**Retrieval fallback:** if KNN fails (e.g. Firestore vector index missing),
`chunks=[]` is passed to `LLMService` — the model answers from its own knowledge
without retrieval context. This keeps the chat alive even during index issues.

---

## Flow 2: Language Handling

Language flows through every layer, always as an ISO 639-1 code string.

```
Server sends: { "language": "hi" }
  │
  ├── RetrievalService: no language filter at retrieval time.
  │     KNN searches ALL chunks regardless of language.
  │     (Semantic similarity works cross-language with multilingual embeddings.)
  │
  ├── LLMService.generate_stream(language="hi"):
  │     LanguageConfigService.get_language_name("hi") → "Hindi"
  │     → injects into template: "You MUST respond ENTIRELY in Hindi."
  │     This instruction overrides whatever language the user typed in.
  │
  └── Sources returned to server: each SourceReference includes chunk.language
        so the frontend can show which scripture language was used.
```

**Where the language list lives:** Firestore `languages` collection, loaded
at startup by `LanguageConfigService`. The admin panel can add new languages
by writing to this collection — no code change or redeploy needed.

---

## Flow 3: Scripture Ingestion

Admin uploads a scripture file via the admin panel.

```
POST /admin/api/scriptures/upload (admin_api_v2.py)
  │
  ├── Filename parsed: {god}_{book}_{language}.txt → ("krishna", "gita", "en")
  │
  └── IngestionService.ingest_document(title, text, source, language, metadata)
        │
        ├── 1. Create documents/{doc_id}  status="processing"
        │
        ├── 2. clean_scripture_text(text)
        │       └── strip page numbers, === headers, NFC normalize
        │
        ├── 3. ScriptureChunker.chunk_text(cleaned, metadata)
        │       ├── _split_into_sentences(): split at ॥ (shloka) then . ! ? ।
        │       ├── Greedy packing into ~512-token windows (tiktoken cl100k_base)
        │       └── 64-token overlap between adjacent chunks
        │
        ├── 4. EmbeddingService.embed_batch(texts)
        │       ├── Devanagari-aware token estimation (1 tok/char vs 1/4 for Latin)
        │       ├── Greedy batching: max 250 instances AND max 15,000 tokens per request
        │       └── Vertex AI text-multilingual-embedding-002 → 768-dim vectors
        │
        ├── 5. RetrievalService.store_chunk() × N
        │       └── Firestore chunks/{chunk_id}  with embedding stored as Vector type
        │
        ├── 6. Update documents/{doc_id}  status="ready", total_chunks=N
        │
        └── 7. RemoteConfigService.sync_after_scripture_upload(god, book, ...)
                ├── Checks if god already in RC "gods" parameter → appends if new
                ├── Checks if book already in RC "god_books" map → appends if new
                └── Publishes to Firebase Remote Config immediately
                    Mobile app sees new deity on next RC fetch (12h or restart)
```

**Ingestion is a background task** — the HTTP endpoint returns 202 immediately.
Document status can be polled via `GET /admin/documents/{doc_id}`.

---

## Flow 4: Config Profiles (Live Prompt Switching)

Config profiles let you change what Gemini is told to do without redeploying.

```
Firestore collection: config_profiles
  │
  ├── "default"   type=base,     active=true   ← always present, fallback
  ├── "diwali"    type=festival, active=false  ← can activate during festivals
  └── "premium"   type=subscription, users=premium, active=false

On every generate_stream() call:
  _load_active_profile(user_tier="all")
    1. Query festival where active=True → if found, use it
    2. Query subscription where active=True AND users=user_tier → if found, use it
    3. Query base where active=True → use the first match
    4. None found → use hardcoded _FALLBACK_* constants
```

**Activating a festival profile automatically deactivates other festival profiles**
(enforced by `upsert_profile()` in `config_profile_service.py`).

The Gemini `GenerativeModel` instance is only recreated when the `system_prompt`
string changes — so switching profiles mid-traffic has no cold-start overhead
beyond a single model recreation.

---

## Flow 5: Admin Panel

The admin UI is a compiled React bundle served as static files by the RAG engine itself.

```
Static files: rag-engine/static/   ← compiled output, served at /
Source:       rag-engine/frontend/ ← React/TS source (npm run build → static/)
```

**Admin panel tabs and their backend endpoints:**

| Tab | What it does | Backend |
|---|---|---|
| Scriptures | Upload scripture files, view chunk counts | `POST /admin/api/scriptures/upload` |
| Analytics | Queries/day, trending, chunk totals | `GET /admin/api/analytics/overview` |
| Profiles | Edit/activate prompt bundles | `/admin/api/profiles/*` |
| API Keys | Generate/revoke API keys | `/admin/api/keys/*` |
| Languages | (reads from same Firestore as GET /api/languages) | — |
| Settings / RC Sync | Force-sync all gods/books to Firebase RC | `POST /admin/api/rc/sync` |

**Auth model for admin panel:**
- Machine callers: `X-API-Key: hhai_...` header
- Human admins: `X-Admin-Session: <token>` (email/password login via `/admin/api/auth/login`)
- `_resolve_identity()` in `admin_api_v2.py` checks session first, then API key name

---

## Authentication: Two Layers

### Layer 1 — HTTP (APIKeyMiddleware)

Every HTTP request runs through `APIKeyMiddleware` in `middleware/auth.py`.
Exempt paths: `/health`, `/ready`, `/docs`, `/redoc`, `/openapi.json`, `/static`, `/ws`.

When `ENFORCE_API_KEYS=false` (default in dev), the middleware is a no-op.
When `ENFORCE_API_KEYS=1` (production), every non-exempt path must include a valid
`X-API-Key` header.

### Layer 2 — WebSocket (in-protocol)

WebSocket connections are HTTP-exempt because WebSocket auth happens inside
the protocol itself (the two-frame approach). The middleware would have no way
to read the WebSocket body before upgrade, so `/ws` is excluded from middleware.

```
validate_ws_api_key(api_key):
  SHA-256(raw_key) → lookup in Firestore api_keys collection
  doc must exist AND active=True → return True
  Otherwise → close(code=4003)
```

---

## Key Firestore Collections (harehare-ai DB)

| Collection | Owned by | Purpose |
|---|---|---|
| `chunks` | RAG engine | Embedded scripture chunks (Vector field for KNN) |
| `documents` | RAG engine | Ingestion metadata and status tracking |
| `chat_sessions/{id}/messages` | RAG engine | Conversation history per session |
| `config_profiles` | RAG engine | Named prompt bundles for LLM |
| `api_keys` | RAG engine | Hashed API keys with active/revoked status |
| `languages` | Shared | Language config read by RAG engine and server |
| `prompts` | RAG engine | (legacy) — superseded by config_profiles |

Note: the **server** uses a different Firestore database (`(default)`) for user
profiles, subscriptions, and puja bookings. The RAG engine uses a **separate DB**
(`harehare-ai`, set via `FIRESTORE_AI_DATABASE` env var).

---

## Environment Variables

| Variable | Default | Purpose |
|---|---|---|
| `GOOGLE_CLOUD_PROJECT` | `harehare-d441a` | Vertex AI + Firestore project |
| `GOOGLE_CLOUD_REGION` | `asia-south1` | Vertex AI region |
| `FIRESTORE_AI_DATABASE` | `harehare-ai` | Separate Firestore DB for RAG data |
| `VERTEX_EMBEDDING_MODEL` | `text-multilingual-embedding-002` | 768-dim multilingual model |
| `VERTEX_LLM_MODEL` | `gemini-2.5-flash` | Gemini model for follow-up **suggestion chips only** — NOT the main chat model |
| `OPENROUTER_API_KEY` / `GLM_API_KEY` | _(empty)_ | Enables the OpenRouter route when set; main chat stays on Gemini if empty |
| `GLM_MODEL` / `OPENROUTER_DEFAULT_MODEL` | `z-ai/glm-5.2` | Main chat model for the per-language "glm" route (hi/hinglish/en by default) |
| `OPENROUTER_CHAT_MODEL` | `google/gemini-3-flash-preview` | Main chat fallback/"auto" model via OpenRouter |
| `ENFORCE_API_KEYS` | `false` | Require X-API-Key on all non-exempt HTTP requests |
| `MAX_RETRIEVAL_DOCS` | `20` | KNN candidates before reranking |
| `RERANK_TOP_K` | `5` | Final chunks passed to Gemini |
| `CHUNK_SIZE` | `512` | Max tokens per chunk (tiktoken cl100k_base) |
| `CHUNK_OVERLAP` | `64` | Overlap tokens between adjacent chunks |
| `MAX_HISTORY_TURNS` | `10` | Conversation turns kept in Gemini context |
| `ENV` / `ENVIRONMENT` | — | Set to "development" to allow plain ws:// and skip wss:// enforcement |

---

## Common Debugging

**Retrieval returns no chunks:**
- Firestore vector index may be missing — check Cloud Console > Firestore > Indexes.
- `chunks` collection may be empty — check `GET /admin/documents` for ingestion status.
- KNN failure is caught and logged as `retrieval_failed_fallback`; chat continues with LLM-only mode.

**LLM responds in wrong language:**
- Check that the `language` field is being sent correctly in the WS query frame.
- Check `LanguageConfigService` loaded correctly at startup — logs `language_config_loaded`.
- Check active config_profile's `augmented_query_template` includes `{lang_instruction}` placeholder.

**New god not showing in mobile app after upload:**
- Check `RemoteConfigService.sync_after_scripture_upload()` logs in Cloud Run.
- Check that the service account has "Firebase Remote Config Admin" IAM role.
- Mobile app fetches RC every 12h or on restart — force a fresh fetch for testing.

**Admin panel shows "(0)" chunk counts:**
- `analytics_service.scriptures_summary()` reads chunks directly — old docs without
  `metadata.god` / `metadata.book` fields are skipped. Re-ingest with correct filename format.

**503 on first request after deploy:**
- Firestore client init failed — check ADC credentials and project ID in env vars.
- Vertex AI init failed — check `GOOGLE_CLOUD_REGION` and that the service account
  has `roles/aiplatform.user`.

---

*For cross-service flows (how the server calls this engine), see `ARCHITECTURE.md` at the project root.*
*For deploy commands, see `DEPLOYMENT.md` at the project root.*
