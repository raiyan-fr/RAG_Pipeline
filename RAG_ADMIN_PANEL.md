# HareHareAI — Admin Panel Integration Guide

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
