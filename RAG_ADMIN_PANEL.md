# HareHareAI — RAG Admin Panel Guide

## ⚠️ Key Decisions Before Reading

- **Client-selling logic is SCRAPPED.** The "Clients / API Keys" tab and multi-tenant client_api logic were designed for selling the RAG API to external clients. This will **not** be pursued (Aryaman Sir decision). Ignore any code referencing `client_admin`, `client_api`, or per-client API key scoping. The super-admin / dev roles remain — only the client-selling tier is dropped.
- **Analytics tab current state is wrong** — the data it shows (books and god-related details) is not what was intended. Planned analytics: user behavior insights (what users ask, query patterns), A/B testing signals, suggestion generation. Not yet implemented correctly.
- **Scripture Upload is incomplete** — the UI exists but pulls some fields from the Analytics session incorrectly. Uploading works via `scripts/ingest_bulk.py` locally; the panel upload path needs fixing.
- **All admin panel flows need integration testing** before relying on them in production.

## Architecture Overview

```
┌─────────────────────────────────────────────────────────────────────┐
│  ADMIN PANEL (TSX)                                                  │
│  rag-admin-panel.tsx                                                │
│                                                                     │
│  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐ │
│  │ Prompts  │ │Scripture │ │Analytics │ │ Clients  │ │ Settings │ │
│  │ Editor   │ │ Upload   │ │ (Live)   │ │ API Keys │ │ RC Sync  │ │
│  └────┬─────┘ └────┬─────┘ └────┬─────┘ └────┬─────┘ └────┬─────┘ │
└───────┼────────────┼────────────┼────────────┼────────────┼────────┘
        │            │            │            │            │
        ▼            ▼            ▼            ▼            ▼
   /admin/api/*  /admin/api/*  /admin/api/*  /admin/api/*  /admin/api/*
        │            │            │            │            │
┌───────┴────────────┴────────────┴────────────┴────────────┴────────┐
│  BACKEND (FastAPI)                                                  │
│                                                                     │
│  admin_api.py          → Prompts CRUD, Auth, Analytics, API Keys   │
│  admin_api_v2.py       → Scripture Upload, Remote Config Sync      │
│  auth_middleware.py    → API key validation, /admin path exempt     │
│                                                                     │
│  ┌─────────────────────────┐  ┌────────────────────────────────┐   │
│  │ scripture_ingestion_    │  │ remote_config_service.py       │   │
│  │ service.py              │  │                                │   │
│  │                         │  │ • Read gods from RC            │   │
│  │ • Parse god_book_lang   │  │ • Auto-add new gods            │   │
│  │ • Chunk (512 chars)     │  │ • Push any parameter           │   │
│  │ • Embed (Vertex AI)     │──│ • Called after scripture upload │   │
│  │ • Store in Firestore    │  │                                │   │
│  │   "chunks" collection   │  └────────────┬───────────────────┘   │
│  └─────────────┬───────────┘               │                       │
│                │                            │                       │
│  ┌─────────────▼───────────┐  ┌────────────▼───────────────────┐   │
│  │ EmbeddingService        │  │ Firebase Admin SDK             │   │
│  │ (Vertex AI text-embed)  │  │ remote_config module           │   │
│  └─────────────────────────┘  └────────────────────────────────┘   │
└────────────────────────────────────────────────────────────────────┘
        │                                     │
        ▼                                     ▼
┌────────────────────┐             ┌─────────────────────┐
│ Firestore          │             │ Firebase Remote      │
│                    │             │ Config               │
│ • chunks           │             │                      │
│ • documents        │             │ • gods (JSON array)  │
│ • prompts          │             │ • festivals          │
│ • api_keys         │             │ • supported_languages│
│ • admin_users      │             │ • feature flags      │
│ • chat_sessions    │             └──────────┬──────────┘
└────────┬───────────┘                        │
         │                                    ▼
         │                          ┌─────────────────────┐
         ▼                          │ Mobile/Web Frontend  │
┌────────────────────┐              │ (TSX)                │
│ LLM Service        │              │                      │
│ (Gemini via Vertex)│              │ RemoteConfigContext   │
│                    │              │ reads gods, festivals │
│ • Reads "prompts"  │              │ from RC on app start  │
│   collection live  │              └─────────────────────┘
│ • Uses active      │
│   system_prompt    │
│ • Falls back to    │
│   hardcoded        │
└────────────────────┘
```

## Data Flow: Admin Edits Prompt → User Gets Updated Response

```
1. Admin opens Prompt Editor
2. Changes system prompt text
3. Clicks "Save" → POST /admin/api/prompts
4. admin_api.py saves to Firestore "prompts" collection
5. User sends a chat message
6. LLM service calls get_active_prompt_config()
7. Reads latest prompt from "prompts" collection
8. Uses it as system_instruction for Gemini
9. User gets response with updated personality/rules
```

## Data Flow: Admin Uploads Scripture → User Can Chat About It

```
1. Admin opens Scripture Management
2. Fills god="durga", book="saptashati"
3. Uploads 3 txt files (english, hindi, sanskrit)
4. Clicks "Upload & Process" → POST /admin/api/scriptures/upload

5. Backend (background task):
   a. ScriptureIngestionService.ingest_scripture_bundle()
   b. For each language file:
      - Delete old chunks for this doc+language
      - ScriptureChunker.chunk_text() → ~N chunks of 512 chars
      - EmbeddingService.embed_batch() → Vertex AI vectors
      - Store each chunk in Firestore "chunks" collection
      - Update "documents" collection with status=ready

   c. RemoteConfigService.ensure_god_exists("durga")
      - Reads current gods list from Firebase Remote Config
      - "durga" not found → creates entry with known translations
      - Publishes updated Remote Config template

6. Mobile/web frontend:
   - RemoteConfigContext fetches on next app open (or 12h interval)
   - Sees new "Durga" in gods list
   - Shows Durga as a selectable deity in the UI

7. User selects Durga, asks "What is Durga Saptashati about?"
   - RetrievalService.retrieve() → KNN search in "chunks"
   - Finds Durga Saptashati chunks
   - LLM generates response using those chunks + active prompt
```

## Files to Add/Modify

### NEW files to add:

| File | Location | Purpose |
|------|----------|---------|
| `scripture_ingestion_service.py` | `app/services/` | Chunking + embedding pipeline for admin uploads |
| `remote_config_service.py` | `app/services/` | Firebase Remote Config read/write |
| `admin_api_v2.py` | `app/routers/` | Scripture upload + RC sync endpoints |
| `rag-admin-panel.tsx` | `admin/src/` | Full TSX admin panel (replaces JSX) |

### EXISTING files to modify:

| File | Changes |
|------|---------|
| `app/services/llm.py` | Apply prompt-from-Firestore patch (see llm_service_patch_v2.py) |
| `app/main.py` | Add `from app.routers import admin_api_v2` and `app.include_router(admin_api_v2.router)` |
| `app/dependencies.py` | Add `get_embedding_service()` getter if not already present |

### Files that DON'T change:

| File | Why |
|------|-----|
| `admin_api.py` | All existing endpoints remain as-is; v2 extends them |
| `auth_middleware.py` | Already exempts `/admin` paths — no changes needed |
| `retrieval.py` | Already reads from "chunks" collection — our new chunks match the schema |
| `ingestion.py` | Existing ingestion router stays for non-scripture uploads |
| `RemoteConfigContext.tsx` | Frontend RC reader stays as-is — it already parses gods JSON |


## Setup Steps

### 1. Install dependencies (if not already present)

```bash
pip install firebase-admin  # For Remote Config server-side sync
```

### 2. Firebase Admin SDK initialization

In your `app/dependencies.py` or startup code, ensure firebase-admin is initialized:

```python
import firebase_admin
from firebase_admin import credentials

# If running on GCP (Cloud Run), this uses the default service account:
if not firebase_admin._apps:
    firebase_admin.initialize_app()

# If running locally with a service account key:
# cred = credentials.Certificate("path/to/service-account-key.json")
# firebase_admin.initialize_app(cred)
```

The service account needs these IAM roles:
- `Firebase Remote Config Admin` (to read/write Remote Config)
- `Cloud Datastore User` (for Firestore — you already have this)

### 3. Add the new router to main.py

```python
from app.routers import admin_api_v2
app.include_router(admin_api_v2.router)
```

### 4. Apply the LLM patch

Follow the steps in `llm_service_patch_v2.py` to modify your `app/services/llm.py`.

### 5. Bootstrap the admin system

Call once to create the first super admin:

```bash
curl -X POST "https://your-app/admin/api/bootstrap?master_key=YOUR_CHOSEN_KEY&admin_email=you@email.com"
```

Then use `YOUR_CHOSEN_KEY` to log into the admin panel.

### 6. Build the admin panel

```bash
cd admin
npm run build
# Output goes to static/admin/ which is already mounted in main.py
```


## Auth Model

```
┌─────────────────────────────────────────────────────┐
│ Super Admin (your team)                             │
│ • Full access to everything                         │
│ • Can generate API keys for clients                 │
│ • Can sync Remote Config                            │
│ • Can delete scriptures                             │
│ • Login: API key (the master key from bootstrap)    │
├─────────────────────────────────────────────────────┤
│ Client Admin (RAG service buyers)                   │
│ • Can edit prompts for their scope                  │
│ • Can upload scriptures                             │
│ • Can view analytics                                │
│ • Cannot manage API keys or Remote Config           │
│ • Login: API key (generated by super admin)         │
├─────────────────────────────────────────────────────┤
│ Developer (client's dev team)                       │
│ • Can view analytics only                           │
│ • Can view settings                                 │
│ • Cannot edit prompts or upload scriptures           │
│ • Login: email + password (set by client admin)     │
└─────────────────────────────────────────────────────┘
```

## Firestore Collections Schema

### `chunks` (existing — matches your RetrievalService)
```
{
  chunk_id: "krishna_gita_en_0042",
  doc_id: "krishna_gita",
  text: "When meditation is mastered...",
  embedding: Vector([0.012, -0.034, ...]),  // 768-dim
  language: "en",
  chunk_index: 42,
  char_start: 21504,
  char_end: 22016,
  metadata: {
    god: "krishna",
    book: "gita",
    title: "Bhagavad Gita",
    chapter: "6",
    verse: "20",
    source_language: "english",
    checksum: "a3b4c5d6"
  },
  created_at: Timestamp
}
```

### `prompts` (new)
```
{
  config_id: "uuid",
  name: "default",
  system_prompt: "You are a compassionate...",
  augmented_query_template: "INTERNAL RETRIEVED SOURCES...",
  greeting_template: "RESPONSE MODE: GREETING_ONLY...",
  active: true,
  config_type: "base",          // base | festival | subscription
  target_audience: "all",       // all | premium | specific_client
  activation_start: null,       // for festival configs
  activation_end: null,
  created_by: "admin@harehareai.com",
  created_at: Timestamp,
  updated_at: Timestamp
}
```

### `api_keys` (new)
```
{
  key_hash: "sha256_of_raw_key",
  name: "Temple App Inc.",
  email: "admin@templeapp.in",
  plan: "pro",
  default_role: "client_admin",
  active: true,
  created_at: Timestamp,
  created_by: "admin@harehareai.com",
  total_queries: 0
}
```

---

## Scripture Translation Pipeline

### How content is stored

Each scripture is ingested in up to 3 languages: Hindi (`hi`), English (`en`), Sanskrit (`sa`). For every language file, the pipeline:

1. Parses the file — expected naming convention: `god_book_language.txt` (e.g. `krishna_gita_en.txt`)
2. Chunks text into ~512 character segments with 64-char overlap (`CHUNK_SIZE`, `CHUNK_OVERLAP` env vars)
3. Embeds each chunk via Vertex AI `text-multilingual-embedding-002` → 768-dim vector
4. Stores in Firestore `chunks` collection:
   ```json
   {
     "chunk_id": "krishna_gita_en_0042",
     "doc_id": "krishna_gita",
     "text": "When meditation is mastered...",
     "embedding": "<768-dim vector>",
     "language": "en",
     "chunk_index": 42,
     "metadata": { "god": "krishna", "book": "gita", "title": "Bhagavad Gita" }
   }
   ```

### What the translations actually are

**Current state**: The 3-language versions (Hindi, English, Sanskrit) are **translations of the same scripture**, not explanations from different explanatory books. All three share the same meaning — the multilingual embedding model finds them for cross-language queries because semantically similar text produces similar vectors.

**Planned (not yet possible)**: Different explanatory books from different scholarly traditions in different languages, giving richer and more nuanced RAG results. Blocked by not having access to enough digitized commentary texts.

**Practical consequence**: A user asking in Telugu gets results primarily from the Sanskrit/Hindi/English chunks, but the multilingual embedding model handles the semantic bridge. Response quality is good for queries about the ingested texts; less so for queries outside the corpus.

### Bulk ingest (local, currently)

```bash
cd rag-engine
python scripts/ingest_bulk.py --project harehare-d441a --dir ./data/scriptures
```

File naming: `god_book_language.txt`. Language codes: `hi`, `en`, `sa`.

The plan is to do this through the admin panel Scripture Upload tab, but that path is incomplete. Until fixed, do bulk ingests locally.

---

## Prompt Management

### How it works

The LLM system prompt is **not baked into the code** — it is read live from Firestore `prompts` collection at query time. This means:
- Changing a prompt in the admin panel takes effect **immediately** for the next user query
- No redeploy required
- The active prompt is determined by `active: true` on the prompt document

### Prompt types planned (partial implementation)

| Type | Purpose | Status |
|---|---|---|
| Default | Base personality and behavior | ✅ working |
| God-specific | Different tone for Krishna vs Shiva queries | 📋 planned |
| Occasion-specific | Diwali, Navratri special responses | 📋 planned |
| A/B variant | Test two prompt styles | 📋 planned |
| Location-specific | Regional language preferences | 📋 planned |

The Firestore schema supports `config_type` and `target_audience` fields for these variants — but the LLM service currently only reads the single `active: true` prompt. The multi-prompt selection logic needs to be added to `app/services/llm.py`.

---

## Admin Panel Session Details

### What's working vs tested

| Session | Backend | Frontend UI | Integration tested |
|---|---|---|---|
| Prompt Editor | ✅ | ✅ | ❌ needs full test |
| Scripture Upload | 🟡 incomplete | 🟡 | ❌ |
| Analytics | 🟡 wrong data | 🟡 | ❌ |
| API Keys | ✅ | ✅ | ❌ (client logic scrapped) |
| Settings / RC Sync | ✅ | ✅ | ❌ needs test |

Do not trust the admin panel in production without first running integration tests on each section.
