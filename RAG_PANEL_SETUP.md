# RAG Admin v3 — Final Setup Guide

Complete integration: backend services + React/Vite admin panel matching your uploaded JSX design, with split view, fullscreen toggle, real analytics, config profiles, and auth skeleton.

## What's in this bundle

```
rag-admin-v3/
├── backend/
│   ├── app/
│   │   ├── services/
│   │   │   ├── analytics_service.py          NEW — real aggregates (fixes "(0)" bug)
│   │   │   ├── config_profile_service.py     NEW — named prompt bundles
│   │   │   ├── admin_user_service.py         NEW — bcrypt, roles, invites
│   │   │   ├── admin_session_service.py      NEW — opaque session tokens
│   │   │   └── llm.py                        REPLACE — reads active profile
│   │   └── routers/
│   │       └── admin_api_v2.py               REPLACE — all new endpoints
│   └── scripts/
│       └── seed_profiles.py                  NEW — seeds Default/Diwali/Navratri/Premium
└── frontend/                                 NEW — React+Vite admin panel
    ├── package.json
    ├── vite.config.js
    ├── index.html
    └── src/
        ├── main.jsx, App.jsx
        ├── lib/ (api.js, theme.js, icons.jsx, styles.js)
        ├── components/ (Sidebar, primitives, SectionEditor, ChatPreview)
        └── pages/ (LoginScreen, PromptEditor, Scripture, Analytics, Configs, Settings, Clients)
```

## Part 1 — Backend integration

### File placement (your repo → this bundle mapping)

```
rag-engine/
├── app/
│   ├── services/
│   │   ├── analytics_service.py          ← COPY from bundle (NEW)
│   │   ├── config_profile_service.py     ← COPY from bundle (NEW)
│   │   ├── admin_user_service.py         ← COPY from bundle (NEW)
│   │   ├── admin_session_service.py      ← COPY from bundle (NEW)
│   │   ├── api_key_service.py            ← From previous bundle (NEW — if not done)
│   │   ├── archive_service.py            ← From previous bundle (NEW — if not done)
│   │   ├── remote_config_service.py      ← From previous bundle (NEW — if not done)
│   │   └── llm.py                        ← OVERWRITE from bundle (replaces your current llm.py)
│   └── routers/
│       └── admin_api_v2.py               ← OVERWRITE from bundle
└── scripts/
    ├── create_api_key.py                 ← From previous bundle (fixed version)
    └── seed_profiles.py                  ← COPY from bundle (NEW)
```

### Required edits to existing files

**`app/main.py`** — register the router:
```python
from app.routers import admin_api_v2
app.include_router(admin_api_v2.router)
```

**`app/middleware/auth.py`** — already good (you fixed the `"/"` bug). Keep as-is.

**`requirements.txt`** — add:
```
bcrypt>=4.0.0
firebase-admin>=6.4.0
```

### One-time bootstrap commands

```bash
# 1. Install deps
pip install -r requirements.txt

# 2. Create your first API key
python scripts/create_api_key.py --project YOUR_GCP_PROJECT --name team-admin

# 3. Seed the default profile with your current prompts
python scripts/seed_profiles.py --project YOUR_GCP_PROJECT

# 4. (Optional) Create your first admin user for email/password login
python -c "
import asyncio, os
from google.cloud.firestore_v1 import AsyncClient
from app.services.admin_user_service import create_user

async def go():
    db = AsyncClient(project=os.environ['GOOGLE_CLOUD_PROJECT'], database='harehare-ai')
    user = await create_user(
        db, email='you@example.com', name='Vansh',
        role='super_admin', password='change-me-now', created_by='bootstrap',
    )
    print('Created:', user)

asyncio.run(go())
"
```

## Part 2 — Frontend setup (one-time)

You've never used Vite, so here's the full walkthrough.

### Install Node.js

Mac:
```bash
brew install node          # Gets node 20+ and npm
node -v                    # should print v20.x or v22.x
```

Verify:
```bash
node -v
npm -v
```

### Copy the frontend folder to your machine

```bash
# Say your repo is at ~/Code/rag-engine
# Copy the frontend/ folder NEXT TO your rag-engine, NOT inside it
cp -r rag-admin-v3/frontend ~/Code/rag-engine-admin
cd ~/Code/rag-engine-admin

# Install React, Vite, and their deps (lives in node_modules/, ~200MB, on YOUR laptop only)
npm install
```

This creates `node_modules/` on your laptop. **It does NOT go to your Cloud Run server** — only the built output goes there.

### Dev workflow (day-to-day editing)

Start the dev server:
```bash
npm run dev
```

Output:
```
VITE v5.x ready in 300 ms
➜ Local: http://localhost:5173
```

Open that URL. Edit any `.jsx` file → hot reload automatically.

**For dev to hit your backend**: start your RAG engine locally on port 8080:
```bash
# In the rag-engine repo
cd ~/Code/rag-engine
uvicorn app.main:app --reload --port 8080
```

`vite.config.js` proxies `/admin/api/*` calls from the dev server (5173) to your backend (8080) — so login + API calls just work.

### Build for production

When you're happy with changes:

```bash
# Option A — build into dist/ then copy manually
npm run build
cp -r dist/* ~/Code/rag-engine/static/

# Option B — build directly into rag-engine/static/
OUT_DIR=~/Code/rag-engine/static npm run build
```

Then commit the `static/` folder in your rag-engine repo and redeploy.

**The built output is ~220KB of JS and a single index.html.** No `node_modules`, no build tools on the server. Cloud Run just serves static files, same as before.

### Deploy script (optional)

Add this to your package.json if you want one command:
```json
"scripts": {
  "deploy": "OUT_DIR=../rag-engine/static vite build"
}
```

Adjust the path depending on where your rag-engine repo sits relative to rag-engine-admin.

## Part 3 — What each page does

### Login
- Two modes: API key (for your team, using the shared key from `create_api_key.py`) OR email+password (for developers you invite via Settings → Team)
- Both hit real backend endpoints. Session is persisted in localStorage.

### LLM Prompts (PromptEditorPage)
- **Split view:** editor on left, chat preview on right. 3 view modes via icon buttons:
  - 🖋 Editor only — hides preview (full width for editing)
  - ◫ Split — 50/50
  - 👁 Preview only — hides editor (full width for chat)
- **Profile selector** (top right) — switches between Default/Diwali/Navratri/Premium. Each profile is a separate document in `config_profiles` Firestore collection.
- **3 prompt tabs:** System / Query (augmented) / Greet. Each with toggleable sections + toggleable bullet lines, plus a "raw" toggle for direct text editing.
- **Save** writes the entire profile back to Firestore. `llm.py` reads it on the very next user query — no redeploy.

### Scriptures
- Bulk upload with multi-file select
- Preflight detects new vs replace, shows existing chunk count
- Backup-before-replace option (goes to `chunks_archive`)
- RC sync option (publishes new gods/books to Firebase Remote Config)
- Table below shows all ingested books with **real per-language chunk counts** (counted from the `chunks` collection directly — **fixes the `(0)` bug**)

### Analytics
- **Real data** from `analytics_service`:
  - Total books / gods / chunks / queries-this-week (stat cards)
  - Weekly queries bar chart (last 7 days from `chat_sessions`)
  - Trending queries (top 10 from last 30 days of `chat_sessions`)
  - Scripture breakdown per book, per language — live from `chunks`
- Badges indicate "live" vs "no data" for each section, since `chat_sessions` might not be populated yet

### Config Profiles
- Cards for each profile with active toggle
- "New Profile" creates a profile initialized with default's content — edit in LLM Prompts page after
- Can't delete the `default` profile (backend blocks it)
- Explains activation priority at the bottom

### Settings
- **Account** — Name, Email, Role, API Key (if logged in via key), Client ID. No more "key: unknown".
- **Appearance** — Dark/Light theme toggle
- **Team** (super_admin / client_admin) — invite developer with email + name, shows temp password, lists existing team members, delete
- **API Keys** (super_admin only) — generate new keys, revoke, reactivate
- **System** (super_admin only) — archive retention, force RC sync
- **Remote Config Snapshot** — shows current gods + god_books

### API Clients
- Skeleton — backend returns mock data until you add a real `clients` collection
- Clearly labeled with warning banner + roadmap for Tier 2/3

## Part 4 — How the prompt flow works end-to-end

1. You edit "Default" profile in the UI → toggle some section off → click Save
2. Frontend POSTs to `/admin/api/profiles/default` with the new prompt text
3. Backend writes to `config_profiles/default` in Firestore
4. Next time ANY user sends a message to your mobile app:
   - RAG engine's WebSocket handler invokes `LLMService.generate_stream`
   - `generate_stream` calls `_load_active_profile`
   - `_load_active_profile` calls `config_profile_service.resolve_active_profile`
   - Resolver returns the `default` profile (or a festival if one's active)
   - Gemini model is recreated with the new `system_prompt` (if changed)
   - User gets their response using YOUR just-edited prompt

No redeploy. No restart. Edits are live.

## Part 5 — Fixing the "(0)" bug explanation

Your screenshot showed `en (0), sa (0), hi (0)` but total 485 for krishna/gita.

**Why it happened:** Your `ingest_bulk.py` uses `uuid.uuid4()` as doc_id. It creates ONE `documents` record per file with `total_chunks: 485` and `language: "en"` (or whatever). The old listing endpoint tried to group by language by reading `total_chunks` off separate per-language document records — but those don't exist for bulk-ingested data.

**Why it's fixed:** The new `analytics_service.scriptures_summary` counts chunks directly from the `chunks` collection, grouping by `(god, book, language)` extracted from each chunk's `metadata`. Source of truth is now the actual chunks, not the document records. Works regardless of how the data was ingested.

## Part 6 — Checklist

Before you deploy:

- [ ] All 7 backend files copied to correct locations
- [ ] `app/main.py` registers `admin_api_v2` router
- [ ] `firebase_admin.initialize_app()` is called somewhere on startup (needed for RC)
- [ ] `bcrypt` and `firebase-admin` in `requirements.txt`
- [ ] Cloud Run service account has `roles/cloudconfig.admin`
- [ ] Firestore composite indexes deployed (see PLACEMENT_GUIDE.md from v2 bundle)
- [ ] Ran `scripts/create_api_key.py` to get your first key
- [ ] Ran `scripts/seed_profiles.py` to populate config_profiles collection
- [ ] Ran `npm install` in the frontend folder on your laptop
- [ ] Ran `npm run build` and copied `dist/*` to `rag-engine/static/`
- [ ] Opened the admin URL in browser, logged in, verified identity shows correctly

## Part 7 — Roadmap (what's still TODO for "full production")

- **Email delivery** for invite flow (SendGrid/Mailgun — would complete the invite UX)
- **Password reset** flow (email with one-time token)
- **Client-scoped data isolation** — currently any logged-in super_admin/client_admin sees ALL scriptures/prompts. When you have real clients, every query needs a `client_id` filter.
- **Per-client API keys** linked via `client_id`
- **Usage metering** per client for billing
- **Stripe integration** for subscriptions
- **Chat session logging** — your `chat_sessions` collection probably isn't populated yet. Once it is, analytics light up.

None of this blocks day-1 usage. Your team gets:
- Real prompt editing that takes effect live
- Real scripture upload with backup
- Real analytics (where data exists)
- Profile switching for festivals
- API key management
- Role-based UI skeleton ready to light up when you wire the data layer

That's what "tier 1 done well, tier 2/3 as skeleton" means in practice.
