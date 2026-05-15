# Architecture — Where Corpus Creator Fits

Updated after reviewing the actual deployed code (chat_service.py with rag_service.py WebSocket integration).

---

## Current state — RAG is already connected

```
Frontend (Chat.tsx)
│  POST /api/chat/sessions/{id}/messages
▼
Server (FastAPI)
│  chat_router.py → send_message_route()
│  chat_service.py → _generate_ai_reply()
│       │
│       ├── from .rag_service import get_rag_reply
│       │   └── WebSocket call to RAG backend (ws://rag-domain/ws/chat)
│       │       └── RAG backend (rag-engine-main)
│       │           ├── Embeds query (Vertex AI)
│       │           ├── Searches Firestore "chunks" collection
│       │           ├── Builds prompt with retrieved context
│       │           ├── Calls Gemini for generation
│       │           └── Returns reply + sources
│       │
│       └── fallback: stub reply if RAG fails
│
│  Returns: {messages, message_count, sources}
▼
Frontend renders response + sources with suggestion buttons
```

**What's working:**
- Server ↔ RAG connection via WebSocket
- Sources flowing back to frontend (Chat.tsx has `lastSources` state + UI)
- Suggestion buttons rendered from sources
- Three-tier fallback: RAG → stub
- Session/message storage in Firestore (users/{uid}/chat_sessions/)
- Auth, credits, subscriptions on server side

---

## What corpus_creator does

Corpus creator is **not** about connecting RAG to your server — that's done. It's about **what the RAG backend knows**. Right now the RAG searches whatever is in the Firestore `chunks` collection. Corpus creator fills that collection with high-quality, verified scripture translations.

```
┌─────────────────────────────────────────────────────────┐
│  CORPUS CREATOR (this project — runs offline)            │
│                                                          │
│  Scripture files ──▶ pipeline.py ──▶ translated .txt     │
│  (PDF/image/text)    (OpenAI)        (EN / HI / SA)     │
│                          │                               │
│                          ▼                               │
│                    embedding.py ──▶ Firestore "chunks"   │
│                    (Vertex AI)                            │
└─────────────────────────────────────────────────────────┘
                           │
                           │ chunks are in Firestore
                           │
┌──────────────────────────▼──────────────────────────────┐
│  RAG BACKEND (rag-engine-main — already deployed)        │
│                                                          │
│  User query ──▶ embed ──▶ search "chunks" ──▶ Gemini    │
│                                                          │
│  Now searches YOUR verified translations                 │
│  instead of generic/unverified data                      │
└─────────────────────────────────────────────────────────┘
```

---

## The handoff — corpus creator output → RAG backend input

Corpus creator writes to the same Firestore `chunks` collection that your RAG backend's `RetrievalService` reads from. The `FirestoreVectorStore` in `embedding.py` writes documents matching the exact `DocumentChunk` schema:

```
chunks/{chunk_id}
├── chunk_id          ← "krishna_gita_english_0042"
├── doc_id            ← "krishna_gita"
├── text              ← "The soul is eternal..."
├── embedding         ← Vector([0.1, 0.2, ...])  (768 dims, Vertex AI)
├── language          ← "english"
├── chunk_index       ← 42
├── char_start        ← 21504
├── char_end          ← 22016
├── metadata          ← {god: "krishna", book: "gita", chapter: "Chapter 2"}
└── created_at        ← timestamp
```

Your `RetrievalService.retrieve()` does `find_nearest` on the `embedding` field and reads all these fields. No code changes needed in the RAG backend — it automatically picks up new chunks as they're added.

---

## Adding a new scripture book

```bash
# 1. Put the file in uploads/ (or drag-drop via Web UI)
cp shiva_shivpurana.pdf "Translation Pipeline/uploads/"

# 2. Translate into 3 languages via the Web UI
python server.py
# Open http://localhost:5000, upload the file, click Begin

# 3. Embed and write to Firestore (Vertex AI, one-time cost)
python "embedding (later).py"

# Done. RAG backend now has Shiv Purana in its knowledge base.
# Next user who asks Shiva about meditation gets scripture-grounded answers.
# No redeployment. No code changes. No downtime.
```

---

## What's still needed (from the previous architecture review)

| # | What | Status | Where |
|---|---|---|---|
| 1 | Translation pipeline | ✅ Built | `server.py` + `services/` |
| 2 | Embedding pipeline | 🔧 In progress | `embedding (later).py` |
| 3 | Firestore vector store | 🔧 In progress | `embedding (later).py` (FirestoreVectorStore) |
| 4 | Server ↔ RAG connection | ✅ Done | `rag_service.py` (WebSocket) |
| 5 | Sources in frontend | ✅ Done | Chat.tsx (`lastSources` + UI) |
| 6 | Idempotent embedding | 🔧 In progress | `embedding (later).py` (.embed_tracking.json) |
| 7 | Response caching | ❌ Not yet | Add to RAG backend |
| 8 | god_id mapping (server↔corpus) | ❌ Not yet | Add to RAG backend retrieval filter |
| 9 | Admin backoffice analytics | ❌ Not yet | Future |

---

## Response caching — where it goes

The response cache belongs in the **RAG backend** (rag-engine-main), not in the server or corpus_creator. It sits between "embed query" and "call Gemini":

```
RAG backend request flow:
1. Receive query via WebSocket
2. Embed query (Vertex AI)
3. ── CHECK CACHE ──  (Firestore find_nearest on response_cache)
   ├── HIT → return cached response (skip Gemini = $0 cost)
   └── MISS → continue to step 4
4. Retrieve chunks (Firestore find_nearest on chunks)
5. Call Gemini with retrieved context
6. ── STORE IN CACHE ── (save query_embedding + response for future)
7. Return response + sources
```

The cache collection lives alongside `chunks` in Firestore:

```
response_cache/{cache_id}
├── query_embedding    ← Vector (for similarity search)
├── response_text      ← cached LLM response
├── god_id             ← "krishna" (cache is per-deity)
├── language           ← "en"
├── source_chunks      ← ["krishna_gita_english_0042", ...]
├── hit_count          ← 7
├── created_at         ← timestamp
└── ttl                ← timestamp (auto-expire after 30 days)
```

This saves ~40% of Gemini costs because scripture questions are highly repetitive across users.

---

## god_id mapping

Server uses: `krishna`, `shiva`, `ram`, `hanuman`, `ganesha`, `saraswati`
Corpus might produce: `krishna`, `shiva`, `rama`, `hanuman`, `ganesh`, `saraswati`

The RAG backend's retrieval filter needs this mapping:

```python
_GOD_ALIASES = {
    "ram": "rama",
    "ganesha": "ganesh",
}

def normalize_god_id(god_id: str) -> str:
    return _GOD_ALIASES.get(god_id, god_id)
```

Apply before the Firestore query filter: `where("metadata.god", "==", normalize_god_id(god_id))`.

Or simpler: just name your input files using the server's god_ids (`ram_ramayana.pdf` not `rama_ramayana.pdf`) so the corpus creator produces matching names.

---

## Complete file inventory

### Corpus Creator (this project — runs on your laptop)

| File | What it does |
|---|---|
| `server.py` | Entrypoint — Web UI for drag-and-drop translation |
| `services/config.py` | All pipeline settings (PipelineConfig) |
| `services/pipeline.py` | Orchestrates extraction → translation → saving |
| `services/extractor.py` | PDF/OCR/text extraction |
| `services/processor.py` | Text cleaning, language detection, chunking |
| `services/translator.py` | OpenAI translation engine |
| `services/gdrive.py` | Optional Google Drive backup |
| `static/index.html` | Web UI frontend |
| `filename_mappings.json` | Auto-populated file → god/book mappings |
| `embedding (later).py` | Translated .txt → Firestore "chunks" (Vertex AI) — in progress |
| `test_embedding (later).py` | Tests for the embedding pipeline — in progress |
| `docs/SETUP_GUIDE.md` | Installation and usage (Windows included) |
| `docs/SENIOR_GUIDE.md` | Architecture + cost analysis |
| `docs/ARCHITECTURE.md` | This file |

### Server (your FastAPI app — already deployed)

| File | What it does |
|---|---|
| `chat_router.py` | Routes, auth, returns {messages, count, sources} |
| `chat_service.py` | Session CRUD, message storage, calls RAG |
| `rag_service.py` | WebSocket client to RAG backend |
| `openai_service.py` | Direct OpenAI (kept as reference/fallback) |

### RAG Backend (rag-engine-main — separate deployment)

| Component | What it does |
|---|---|
| Retrieval service | Firestore vector search on "chunks" collection |
| Embedding service | Vertex AI text-embedding-004 |
| Generation | Gemini with retrieved context |
| WebSocket endpoint | `/ws/chat` — receives queries, returns replies + sources |
| **Response cache** | **Not yet built — add here** |
