# 🕉️ HareHareAI — Multilingual Scripture RAG System

A production-grade Retrieval-Augmented Generation (RAG) system for Q&A over Hindu scriptures in Hindi, Sanskrit, and English. Built with FastAPI, Vertex AI, Firestore Vector Search, and deployed on Cloud Run.

## Architecture

```
[Browser / Client]
       │  WebSocket  │  HTTP
       ▼             ▼
 ┌─────────────────────────────┐
 │       FastAPI (Cloud Run)   │
 │  - WebSocket streaming chat │
 │  - Admin ingestion API      │
 │  - Web UI (static)          │
 │  - API key middleware        │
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
gemini-1.5-flash
(streaming)
```

## Prerequisites

- Python 3.11+
- [gcloud CLI](https://cloud.google.com/sdk/docs/install) authenticated
- GCP project with billing enabled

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

## GCP Setup

### 1. Enable APIs
```bash
gcloud services enable firestore.googleapis.com \
  aiplatform.googleapis.com \
  run.googleapis.com \
  artifactregistry.googleapis.com \
  cloudbuild.googleapis.com
```

### 2. Create Service Account
```bash
gcloud iam service-accounts create harehareaai-sa \
  --display-name "HareHareAI Service Account"

for role in roles/datastore.user roles/aiplatform.user; do
  gcloud projects add-iam-policy-binding PROJECT_ID \
    --member="serviceAccount:harehareaai-sa@PROJECT_ID.iam.gserviceaccount.com" \
    --role="$role"
done
```

### 3. Create Artifact Registry
```bash
gcloud artifacts repositories create harehareaai \
  --repository-format=docker \
  --location=asia-south1
```

### 4. Deploy Firestore Indexes
```bash
# Install Firebase CLI: npm install -g firebase-tools
firebase deploy --only firestore:indexes
```

### 5. Create Vector Index for Chunks
```bash
# Firestore Vector Search index is defined in firestore.indexes.json
# The embedding field (768-dim) is indexed automatically via Firebase deploy
```

## Creating API Keys

```bash
python scripts/create_api_key.py --project YOUR_PROJECT_ID --name "my-app"
# Prints the plaintext key once — store it securely
```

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

## Cloud Run Deployment

```bash
# Replace PROJECT_ID in cloudrun.yaml
sed -i 's/PROJECT_ID/your-actual-project/g' cloudrun.yaml

# Deploy via Cloud Build
gcloud builds submit --config cloudbuild.yaml \
  --substitutions=_REGION=asia-south1
```

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `GOOGLE_CLOUD_PROJECT` | *(required)* | GCP project ID |
| `GOOGLE_CLOUD_REGION` | `asia-south1` | Vertex AI region |
| `FIRESTORE_DATABASE` | `(default)` | Firestore database name |
| `VERTEX_EMBEDDING_MODEL` | `text-multilingual-embedding-002` | Embedding model |
| `VERTEX_LLM_MODEL` | `gemini-1.5-flash` | LLM model |
| `API_KEY_HEADER` | `X-API-Key` | Auth header name |
| `LOG_LEVEL` | `INFO` | Logging level |
| `MAX_RETRIEVAL_DOCS` | `20` | KNN candidates before rerank |
| `RERANK_TOP_K` | `5` | Chunks sent to LLM |
| `CHUNK_SIZE` | `512` | Tokens per chunk |
| `CHUNK_OVERLAP` | `64` | Overlap tokens between chunks |
| `MAX_HISTORY_TURNS` | `10` | Conversation turns to retain |

## Firestore Data Model

| Collection | Document | Key Fields |
|---|---|---|
| `chunks` | `{chunk_id}` | `embedding` (Vector), `text`, `doc_id`, `language`, `metadata` |
| `documents` | `{doc_id}` | `title`, `status`, `total_chunks`, `language` |
| `chat_sessions/{id}/messages` | auto-id | `role`, `content`, `timestamp` |
| `api_keys` | `{sha256(key)}` | `name`, `active`, `created_at` |

## Troubleshooting

**Cold start WebSocket drops**: Ensure `minScale: 2` in cloudrun.yaml and `sessionAffinity: true`.

**Embedding errors**: Verify `GOOGLE_CLOUD_PROJECT` is set and the service account has `roles/aiplatform.user`.

**Auth failures (401)**: Regenerate key with `create_api_key.py`; ensure Firestore has the `api_keys` collection.

**Devanagari garbled**: All text is NFC-normalized on ingest; ensure source files are UTF-8 encoded.
