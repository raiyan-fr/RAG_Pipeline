# 🕉️ HareHareAI — Multilingual Scripture RAG System

A production-grade Retrieval-Augmented Generation (RAG) system for Q&A over Hindu scriptures in Hindi, Sanskrit, and English. Built with FastAPI, Vertex AI, Firestore Vector Search, and deployed on GCP.

## Architecture

```
[Browser / Client]
       │  WebSocket  │  HTTP
       ▼             ▼
 ┌─────────────────────────────┐
 │      FastAPI (Container)    │
 │  - WebSocket streaming chat │
 │  - Admin ingestion API      │
 │  - Web UI (static)          │
 │  - API key middleware (optional) │
 └──────────┬──────────────────┘
            │
     ┌──────┴───────┐
     ▼              ▼
Vertex AI        Firestore
text-           ├─ chunks/       (Vector Search index)
multilingual-   ├─ documents/    (metadata)
embedding-002   ├─ chat_sessions/(conversation history)
     │          └─ api_keys/     (auth)
     ▼
gemini-2.5-flash
(streaming)
```

## Prerequisites

- Python 3.11+
- [gcloud CLI](https://cloud.google.com/sdk/docs/install) authenticated
- GCP project with billing enabled

## Deployment Guide

All setup and deployment instructions are maintained in [deployment.md](deployment.md), including:

- local setup for GCP deployment
- GCR image build and push
- GKE provisioning and app rollout
- environment variables used by this project
- secrets/keys required for GitHub Actions and runtime

## Local Development

```bash
# Clone and setup
git clone <repo>
cd HareHareAI
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

# Configure
cp .env.example .env
# Edit .env with your GOOGLE_CLOUD_PROJECT

# Run
uvicorn app.main:app --reload --port 8080
# Open http://localhost:8080
```

## Creating API Keys

```bash
python scripts/create_api_key.py --project YOUR_PROJECT_ID --name "my-app"
# Prints the plaintext key once — store it securely
```

Notes:
- The API key is stored in the Firestore database configured by `FIRESTORE_AI_DATABASE`.
- To actually enforce keys in the API/middleware, set `ENFORCE_API_KEYS=1`.

## Ingesting Scriptures

### Bulk ingest from directory
```bash
# File naming: Title_language.txt  (e.g. BhagavadGita_sa.txt, Upanishads_hi.txt)
python scripts/ingest_bulk.py --project YOUR_PROJECT_ID --dir ./data/scriptures
```

### Via Admin API
```bash
curl -X POST http://localhost:8080/admin/ingest/text \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Bhagavad Gita",
    "source": "Mahabharata, Book 6",
    "text_content": "कर्मण्येवाधिकारस्ते...",
    "language": "sa"
  }'
```

## WebSocket Protocol

```
Client → Server: {"type": "auth", "api_key": "YOUR_KEY"}
Client → Server: {"query": "कृष्ण ने अर्जुन को क्या बताया?", "session_id": "uuid"}

Server → Client: {"type": "token", "content": "कृष्ण"}  (streamed, many)
Server → Client: {"type": "sources", "sources": [{"chunk_id": "...", "title": "Bhagavad Gita", ...}]}
Server → Client: {"type": "done"}

# On error:
Server → Client: {"type": "error", "message": "..."}
```

## Firestore Data Model

| Collection | Document | Key Fields |
|---|---|---|
| `chunks` | `{chunk_id}` | `embedding` (Vector), `text`, `doc_id`, `language`, `metadata` |
| `documents` | `{doc_id}` | `title`, `status`, `total_chunks`, `language` |
| `chat_sessions/{id}/messages` | auto-id | `role`, `content`, `timestamp` |
| `api_keys` | `{sha256(key)}` | `name`, `active`, `created_at` |

## Troubleshooting

**Cold start WebSocket drops**: In prod, consider `minScale >= 1` (e.g. 2) + `sessionAffinity: true`. For dev/cost-saving, keep `minScale: 0` (scale-to-zero).

**Embedding errors**: Verify `GOOGLE_CLOUD_PROJECT` is set and the service account has `roles/aiplatform.user`.

**Auth failures (401)**: Regenerate key with `create_api_key.py`; ensure Firestore has the `api_keys` collection.

**Devanagari garbled**: All text is NFC-normalized on ingest; ensure source files are UTF-8 encoded.

**"Missing vector index configuration" (Firestore Vector Search)**: Your Firestore database is missing the vector index for `chunks.embedding`.

Create it via `gcloud` (note the non-default database name `harehare-ai`):

```bash
gcloud firestore indexes composite create \
  --project=harehare-d441a \
  --database=harehare-ai \
  --collection-group=chunks \
  --query-scope=collection \
  --field-config=field-path=embedding,vector-config={dimension=768,flat}
```

Alternatively, deploy indexes from this repo (from the `rag-engine/` folder):

```bash
firebase deploy --only firestore:indexes --project harehare-d441a
```
