# HareHare RAG Engine

FastAPI (Python 3.12) service that powers AI-driven devotional chat. Handles document ingestion, vector retrieval from Firestore, Gemini LLM streaming, and multilingual response generation across Hindi, Sanskrit, and English.

**Not called by the mobile app directly.** The Server connects to this service over WebSocket (`/ws/chat`). The mobile app never holds the RAG engine URL.

Deployed to **Google Cloud Run** (`asia-south1`) as a separate service from the Server.

---

## Tech Stack

| Layer | Technology |
|---|---|
| Framework | FastAPI 0.115 + Uvicorn |
| Language | Python 3.12 |
| Vector DB | Google Cloud Firestore (native KNN search) |
| Embeddings | Vertex AI `text-multilingual-embedding-002` (768-dim) |
| LLM | Vertex AI Gemini 2.5 Flash (streaming) |
| Auth | SHA-256 API key stored in Firestore `api_keys` collection |
| Admin UI | Static React bundle served at `/` |
| Containerisation | Docker (python:3.12-slim) |
| Deploy | Google Cloud Run via `gcloud run services replace` |
| CI | GitHub Actions (lint + pytest + docker build on every push) |

---

## Prerequisites

| Tool | Install |
|---|---|
| Python 3.12 | `pyenv install 3.12` or system package |
| pip | comes with Python |
| Docker Desktop | docs.docker.com/get-docker |
| gcloud CLI | cloud.google.com/sdk/docs/install |
| GCP project access | `gcloud auth application-default login` |

---

## Local Development (Uvicorn)

### 1. Create and activate virtual environment

```bash
cd rag-engine
python -m venv venv
source venv/bin/activate       # macOS/Linux
# or: venv\Scripts\activate    # Windows
```

### 2. Install dependencies

```bash
pip install -r requirements.txt
```

### 3. Configure environment

```bash
cp .env.example.new.A-uvicorn .env
```

Edit `.env` with your values:

```env
GOOGLE_CLOUD_PROJECT=harehare-d441a
GOOGLE_CLOUD_REGION=asia-south1
FIRESTORE_AI_DATABASE=harehare-ai

VERTEX_EMBEDDING_MODEL=text-multilingual-embedding-002
VERTEX_LLM_MODEL=gemini-2.5-flash

# Set to 0 to skip API key checks for local dev
ENFORCE_API_KEYS=0

# Retrieval tuning (these are the production defaults)
MAX_RETRIEVAL_DOCS=20
RERANK_TOP_K=5
CHUNK_SIZE=512
CHUNK_OVERLAP=64
MAX_HISTORY_TURNS=10

LOG_LEVEL=INFO
```

> **GCP credentials:** The service uses Application Default Credentials (ADC).
> Run `gcloud auth application-default login` once locally. In Cloud Run, ADC is
> provided automatically by the attached service account — no JSON key file needed.

### 4. Start the server

```bash
uvicorn app.main:app --reload --port 8090
```

| URL | Purpose |
|---|---|
| `http://localhost:8090/` | RAG Admin Panel |
| `http://localhost:8090/health` | Liveness probe |
| `http://localhost:8090/ready` | Readiness probe (checks Firestore) |
| `http://localhost:8090/docs` | Swagger UI |
| `ws://localhost:8090/ws/chat` | WebSocket chat endpoint |

When `ENFORCE_API_KEYS=0`, the admin panel auto-connects without typing a key.

---

## Local Development (Docker)

```bash
cd rag-engine

docker build -t harehare-rag .

docker run -p 8090:8090 \
  -e GOOGLE_CLOUD_PROJECT=harehare-d441a \
  -e GOOGLE_CLOUD_REGION=asia-south1 \
  -e FIRESTORE_AI_DATABASE=harehare-ai \
  -e VERTEX_EMBEDDING_MODEL=text-multilingual-embedding-002 \
  -e VERTEX_LLM_MODEL=gemini-2.5-flash \
  -e ENFORCE_API_KEYS=0 \
  -v ~/.config/gcloud:/root/.config/gcloud:ro \
  harehare-rag
```

> The `-v` mount gives the container access to your local ADC credentials for
> Firestore and Vertex AI. Without it, all GCP calls will fail with 401.

Or with Docker Compose (from repo root):

```bash
docker compose up --build
# RAG engine available at http://localhost:8090
```

---

## Environment Variables

### Required in production

| Variable | Description |
|---|---|
| `GOOGLE_CLOUD_PROJECT` | GCP project ID (`harehare-d441a`) |
| `GOOGLE_CLOUD_REGION` | GCP region (`asia-south1`) |
| `FIRESTORE_AI_DATABASE` | Firestore DB ID — **separate** from the main app DB (`harehare-ai`) |
| `VERTEX_EMBEDDING_MODEL` | `text-multilingual-embedding-002` |
| `VERTEX_LLM_MODEL` | `gemini-2.5-flash` |

### Optional / tuning

| Variable | Default | Description |
|---|---|---|
| `ENFORCE_API_KEYS` | `1` | `0` disables API key checks (dev only) |
| `API_KEY_HEADER` | `X-API-Key` | HTTP header name for API key |
| `MAX_RETRIEVAL_DOCS` | `20` | Docs fetched from Firestore KNN before reranking |
| `RERANK_TOP_K` | `5` | Docs passed to Gemini after reranking |
| `CHUNK_SIZE` | `512` | Characters per chunk during ingestion |
| `CHUNK_OVERLAP` | `64` | Overlap between consecutive chunks |
| `MAX_HISTORY_TURNS` | `10` | Chat turns kept in context for the LLM |
| `LOG_LEVEL` | `INFO` | Python logging level |
| `APP_VERSION` | — | Shown in `/health` response |

### Cloud Run resources (from `cloudrun.yaml`)

| Setting | Value |
|---|---|
| Memory | 2 GiB |
| CPU | 2 vCPU |
| Max instances | 5 |
| Min instances | 0 (scales to zero) |
| CPU throttling | **Disabled** (`run.googleapis.com/cpu-throttling: "false"`) |
| Concurrency | 80 |
| Timeout | 3600 s |

> CPU throttling is off to reduce cold-start latency for WebSocket connections.
> Revert this if cost is a concern.

---

## Project Structure

```
rag-engine/
├── app/
│   ├── main.py                    # FastAPI entry, lifespan startup, static UI mount
│   ├── config.py                  # Pydantic Settings — all env vars (lru_cached)
│   ├── dependencies.py            # Service singletons via lru_cache + async init
│   ├── middleware/
│   │   └── auth.py                # APIKeyMiddleware (HTTP) + validate_ws_api_key (WS)
│   ├── models/
│   │   ├── document.py            # DocumentChunk, Document Pydantic models
│   │   └── schemas.py             # WebSocket protocol + HTTP schemas
│   ├── routers/
│   │   ├── chat.py                # /ws/chat  ← core WebSocket endpoint
│   │   ├── health.py              # /health (liveness) + /ready (readiness)
│   │   ├── ingestion.py           # /admin/ingest/* (background ingestion task)
│   │   ├── languages.py           # GET /api/languages
│   │   └── admin_api_v2.py        # /admin/api/* (admin panel REST endpoints)
│   ├── services/
│   │   ├── retrieval.py           # KNN search + dot-product rerank
│   │   ├── llm.py                 # Gemini streaming, config profiles, 200-word cap
│   │   ├── embedding.py           # Vertex AI batch embed, Devanagari token estimation
│   │   ├── ingestion.py           # clean → chunk → embed → store pipeline
│   │   ├── chat_history.py        # Firestore chat_sessions subcollection
│   │   ├── language_config.py     # Firestore languages collection, startup load
│   │   ├── config_profile_service.py # Festival/subscription/base prompt profiles
│   │   ├── analytics_service.py   # Chunk + chat aggregations for admin panel
│   │   └── api_key_service.py     # SHA-256 API key CRUD
│   └── utils/
│       ├── chunking.py            # ScriptureChunker (shloka boundary-aware)
│       ├── text_utils.py          # NFC normalise, Devanagari detect, clean
│       └── logging.py             # Structured JSON logging
├── static/                        # Compiled admin panel React bundle (served at /)
├── scripts/
│   └── create_api_key.py          # Generate + store SHA-256 API key in Firestore
├── data/                          # Scripture source files for ingestion
├── tests/
├── requirements.txt
├── Dockerfile
├── cloudrun.yaml                  # Cloud Run service spec (envsubst template)
└── ruff.toml
```

---

## WebSocket Protocol

The Server's `src/services/rag_service.py` is the only authorised client.

```
Connect to wss://<rag-engine-url>/ws/chat
  │
  Frame 1 (auth)  → { "type": "auth",  "api_key": "<plaintext-key>" }
  Frame 2 (query) → { "query": "...",  "session_id": "...", "language": "hi", "uid": "..." }
  │
  ← { "type": "token",   "content": "..." }   (many, streamed as Gemini outputs)
  ← { "type": "sources", "sources": [{"title": "...", "chunk_id": "...", ...}] }
  ← { "type": "done" }
  │
  on error:
  ← { "type": "error", "message": "..." }
```

---

## Ingesting Scripture

### Via the Admin Panel

Open `http://localhost:8090/` → Upload or paste text → choose language → ingest.

### Via the Admin API (curl)

```bash
curl -X POST http://localhost:8090/admin/ingest/text \
  -H "X-API-Key: YOUR_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "title": "Bhagavad Gita",
    "source": "Mahabharata, Book 6",
    "text_content": "कर्मण्येवाधिकारस्ते मा फलेषु कदाचन।",
    "language": "sa"
  }'
```

### Bulk ingest from files

File naming convention: `{god}_{book}_{language}.txt` (e.g. `krishna_gita_english.txt`, `hanuman_hanumanchalisa_hindi.txt`)

There are two translated corpus locations. Use whichever fits your situation:

**Option A — `data/translated_corpus` (legacy, committed to git)**

This corpus was generated earlier and pushed directly into the repo. It is a flat directory — no subdirectories.

```bash
# Dry run first to verify parsed metadata
python scripts/ingest_bulk.py --project harehare-d441a \
  --dir ./data/translated_corpus --dry-run

# Real ingest
python scripts/ingest_bulk.py --project harehare-d441a \
  --dir ./data/translated_corpus
```

**Option B — `Translation Pipeline/translated_corpus` (preferred going forward)**

Fresh output from the Translation Pipeline. Files exist both at the root and inside god-specific subdirectories (`hanuman/`, `krishna/`, etc.), so pass `--recursive`.

```bash
# Dry run first
python scripts/ingest_bulk.py --project harehare-d441a \
  --dir "./Translation Pipeline/translated_corpus" --recursive --dry-run

# Real ingest
python scripts/ingest_bulk.py --project harehare-d441a \
  --dir "./Translation Pipeline/translated_corpus" --recursive
```

> Quote the path — the space in `Translation Pipeline` will break the shell otherwise.

---

## Generating an API Key

```bash
cd rag-engine
python scripts/create_api_key.py --project harehare-d441a --name "server-prod"
# Prints the plaintext key once — copy it immediately.
# The SHA-256 hash is written to Firestore api_keys/{hash}.
```

This plaintext key goes into the **Server's** `RAG_API_KEY` environment variable.

---

## Firestore Data Model (harehare-ai DB)

| Collection | Key fields |
|---|---|
| `chunks/{chunk_id}` | `embedding` (Vector 768-dim), `text`, `doc_id`, `language`, `metadata` |
| `documents/{doc_id}` | `title`, `status`, `total_chunks`, `language` |
| `chat_sessions/{id}/messages/{mid}` | `role`, `content`, `timestamp` |
| `api_keys/{sha256(key)}` | `name`, `active`, `created_at` |
| `prompts/{id}` | System prompt variants (editable live without redeploy) |
| `languages/{code}` | Language config (name, display name) |

### Creating the Firestore vector index

The `chunks` collection requires a composite vector index before KNN search works:

```bash
gcloud firestore indexes composite create \
  --project=harehare-d441a \
  --database=harehare-ai \
  --collection-group=chunks \
  --query-scope=collection \
  --field-config=field-path=embedding,vector-config='{"dimension":"768","flat": {}}'
```

Or deploy via Firebase CLI (from the `rag-engine/` directory):

```bash
firebase deploy --only firestore:indexes --project harehare-d441a
```

---

## Testing

```bash
cd rag-engine
pytest tests/ -v
```

Run a specific file:

```bash
pytest tests/test_chat_ws.py -v
pytest tests/test_retrieval.py -v
```

All tests mock Vertex AI and Firestore — no real GCP credentials needed.

**Test coverage:**

| File | What it tests |
|---|---|
| `test_chat.py` | Health/readiness endpoints, WebSocket smoke test |
| `test_chat_ws.py` | WS auth handshake, query flow, history persistence, sources |
| `test_retrieval.py` | KNN retrieval, reranking, store_chunk validation |
| `test_ingestion.py` | ScriptureChunker, Devanagari detection, text normalisation |

See `TESTS.md` for detailed documentation of every test file.

---

## Deployment — Google Cloud Run

> Deploy the RAG engine **before** the Server. The Server derives `RAG_API_URL`
> from this service's Cloud Run URL at deploy time.
>
> GitHub Actions deploy is currently broken. Use the manual steps below.

### Prerequisites

```bash
gcloud auth login
gcloud auth configure-docker asia-south1-docker.pkg.dev --quiet

# envsubst is required for cloudrun.yaml template substitution
brew install gettext    # macOS
# or: apt-get install gettext-base   # Linux/WSL
```

> **Apple Silicon:** Always use `--platform linux/amd64` when building.
> Without it, Cloud Run rejects the ARM image silently.

### Deploy steps

```bash
cd rag-engine

export PROJECT_ID="harehare-d441a"
export REGION="asia-south1"
export IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/harehareaai/rag-engine"
export TAG="1.x.x"    # bump for every deploy (e.g. 1.0.4 → 1.0.5)

# 1. Build for Cloud Run
docker build --no-cache --platform linux/amd64 \
  -t "${IMAGE_URI}:${TAG}" \
  -t "${IMAGE_URI}:latest" \
  .

# 2. Push to Artifact Registry
docker push "${IMAGE_URI}:${TAG}"
docker push "${IMAGE_URI}:latest"

# 3. Set env vars for cloudrun.yaml substitution
export SERVICE_ACCOUNT="<rag-sa-name>@${PROJECT_ID}.iam.gserviceaccount.com"
export GCP_PROJECT_ID="${PROJECT_ID}"
export GCP_REGION="${REGION}"
export FIRESTORE_AI_DATABASE="harehare-ai"
export VERTEX_EMBEDDING_MODEL="text-multilingual-embedding-002"
export VERTEX_LLM_MODEL="gemini-2.5-flash"
export APP_VERSION="${TAG}"

# 4. Resolve template and deploy
envsubst < cloudrun.yaml > cloudrun-resolved.yaml
gcloud run services replace cloudrun-resolved.yaml --region "${REGION}"
rm -f cloudrun-resolved.yaml

# 5. Verify
curl "$(gcloud run services describe rag-engine \
  --region ${REGION} --format='value(status.url)')/health"
```

### IAM — Service account roles (three required)

```bash
SA="<rag-sa>@${PROJECT_ID}.iam.gserviceaccount.com"

# Firestore read/write
gcloud projects add-iam-policy-binding ${PROJECT_ID} \
  --member="serviceAccount:${SA}" --role="roles/datastore.user"

# Vertex AI (embeddings + Gemini)
gcloud projects add-iam-policy-binding ${PROJECT_ID} \
  --member="serviceAccount:${SA}" --role="roles/aiplatform.user"

# Cloud Run log writing
gcloud projects add-iam-policy-binding ${PROJECT_ID} \
  --member="serviceAccount:${SA}" --role="roles/logging.logWriter"
```

> Do **not** add `roles/firestore.serviceAgent` manually — GCP manages that internally.

### Checking the running deployment

```bash
# Which image tag is live
gcloud run services describe rag-engine \
  --region asia-south1 \
  --format='value(spec.template.spec.containers[0].image)'

# Live logs
gcloud run services logs read rag-engine --region asia-south1 --limit 50

# Rollback to previous revision
gcloud run services update-traffic rag-engine \
  --to-revisions PREVIOUS=100 --region asia-south1
```

---

## Troubleshooting

| Symptom | Likely cause | Fix |
|---|---|---|
| WebSocket drops on cold start | Scale-to-zero delay | Set `minScale: 1` in `cloudrun.yaml` for prod |
| `401` on all requests | API key not in Firestore | Regenerate with `create_api_key.py` |
| `Missing vector index` error | Firestore index not created | Run `gcloud firestore indexes composite create ...` above |
| Garbled Devanagari output | Non-UTF-8 source file | Ensure source files are UTF-8 encoded |
| `roles/aiplatform.user` missing | SA lacks Vertex AI role | Add the role via `gcloud` command above |

---

## Key Documentation

| Doc | Purpose |
|---|---|
| `RAG_ENGINE.md` | Full architecture and teaching guide |
| `FILE_HEADERS.md` | Quick index of every source file |
| `TESTS.md` | Detailed test suite documentation |
| `RAG_ADMIN_PANEL.md` | Admin panel guide, translation pipeline, prompt management |
| `RAG_ENGINE_TESTING_AND_LATER_HARDENING.md` | Hardening roadmap |
| `../DEPLOYMENT.md` | Full deploy guide covering all three services |
| `../FINAL_RUNBOOK.md` | Local dev setup — all three services together |
| `../ARCHITECTURE.md` | Cross-service flow diagrams |
