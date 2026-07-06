# HareHareAI — RAG Admin Panel Guide

A plain-language tour of the admin panel (the "RAG panel") for product folks. It explains
what each page does, how pages connect, and what every Settings section controls.

The panel is served by the RAG engine at `/` (React app) and talks to it over `/admin/api/*`.

---

## The one idea that explains everything: **Test vs Live**

Almost every control exists in two flavours:

- **Test / preview** — lets you try something *inside the panel* without touching real users.
- **Live / production** — what real app users actually get.

Nothing you edit in the prompt/profile editors reaches users until you promote it in **Settings**.
Keep this split in mind and the whole panel makes sense.

---

## Who sees what (roles)

| Role | Can open |
|---|---|
| **Super Admin** | Everything |
| **Client Admin** | Prompts, Scriptures, Analytics, Config Profiles, Voice Profiles, Deity Mappings, Deity Personas, Language Words, Settings |
| **Developer** | Analytics, Feedback, Settings |

---

## The pages (left sidebar)

| Page | What it does | Linked to |
|---|---|---|
| **LLM Prompts** | The core editor. Left = structured prompt editing; right = a **live test chat** to try changes. **Test-only** — editing here never affects real users. | Uses profiles from **Config Profiles**; layers in **Deity Personas**; retrieves from **Scriptures**. Promote to live in **Settings → Production Prompt**. |
| **Scriptures** | Upload PDFs/text; the system splits them into chunks and embeds them. This **is the corpus** the RAG retrieves from. Shows chunk counts per language. | Feeds retrieval for every deity. Governed per-deity by **Deity Mappings**. Backups appear in **Settings → Recent Archives**. |
| **Analytics** | Usage dashboards — users, messages, chunks per language, query volume, trending questions. | Read-only view over live usage. |
| **Config Profiles** | Manages saved **prompt profiles** (e.g. base versions, festival overlays). Create / edit / delete. The `active` toggle here is only the **editor's test selection**. | Profiles are edited in **LLM Prompts**; set live in **Settings → Production Prompt**. |
| **Voice Profiles** | Per-deity **TTS voice** — voice name, tempo, and speaking style. Also custom deities. | Drives spoken replies in the app. Separate from the chat persona. |
| **Deity Mappings** | Maps an app deity id to its **corpus** (which ingested god's chunks + which books) the RAG may pull for that deity. | Controls what **Scriptures** content each deity retrieves. If empty/wrong, that deity gets no grounding. |
| **Deity Personas** | The per-deity **chat identity** — who the deity is, its voice/personality, and its allowed/forbidden scriptures. | Layered on top of the base prompt from **LLM Prompts** at every reply. |
| **API Clients** | List of tenants/clients using the system (currently a skeleton). | — |
| **Feedback** | User feedback triage for the dev team — filter and flag submissions. | Comes from real app users. |
| **Language Words** | Tunes the Romanized-Hindi (Hinglish) word list used to detect the user's language. Takes effect immediately. | Improves language detection in chat + voice. |
| **Settings** | Account, team, appearance, and all **production controls** (see below). | The place where test changes become live. |

---

## The RAG request, end to end (how the pages connect)

```
Scriptures (ingest chunks)
        │
Deity Mappings (which chunks a deity may use)
        │
   RAG retrieval  ──► LLM Prompts (base) + Deity Personas (identity) + Voice Profiles (spoken)
        │
   Settings: Production Prompt / Chat Model / RAG & Chat Behaviour  ── decides what is LIVE
        │
   App chat (real users)
```

---

## Settings — section by section

Settings is where the panel's "Live" switches live. Sections (Super Admin sees all):

| Section | What it controls |
|---|---|
| **Account** | Your identity — name, email, role, API key, client id. Read-only. |
| **Appearance** | Dark / light theme for the panel. |
| **Team** | Invite developers (issues a temp password). *(Not for Developer role.)* |
| **API Keys** | Generate / revoke keys apps use to call the RAG engine. |
| **Production Prompt — affects live users** | The **base prompt** every user query gets, plus an optional **festival overlay** on top. This is one of the only two things that change what users receive. |
| **Production Chat Model — affects live users** | Which LLM serves live replies. "Auto" = per-language routing; or force one model. Also the model registry (add/enable/remove models). |
| **RAG & Chat Behaviour** | **Two independent scopes**: **Test panel** (the preview chat here) and **Live app** (real users). Each has **Retrieval (RAG)** on/off and **Verse numbers** on/off. Retrieval OFF = pure LLM with no scripture grounding. Tune in Test, then flip Live. |
| **System** | **Archive retention** (days to keep chunk backups) and **Remote Config → Sync Now** (push god/book lists to the mobile app's Firebase Remote Config). |
| **Remote Config Snapshot** | Read-only view of the current gods / god_books published to the app. |
| **Recent Archives** | Recent scripture-upload backups, with one-click **Rollback**. |

---

## Common "how do I…" quick answers

- **Turn RAG on/off for real users** → Settings → *RAG & Chat Behaviour* → Live app → Retrieval.
- **Try RAG off without affecting users** → same section → Test panel → Retrieval.
- **Show/hide verse numbers** → same section (Test and Live are separate).
- **Change the live prompt** → Settings → *Production Prompt* (edit/test first in **LLM Prompts**).
- **Change the live model** → Settings → *Production Chat Model* (try first via the preview's Test model dropdown).
- **Give a deity new scripture** → upload in **Scriptures**, then add the book to that deity in **Deity Mappings**.
- **Change how a deity speaks/quotes** → **Deity Personas** (text) or **Voice Profiles** (spoken voice).

---

*Note: "Sync Now" (Remote Config publishing) is currently limited — reads work, but publishing
gods/books to Firebase Remote Config needs a separate integration. It does not affect chat, retrieval,
or the RAG/verse toggles.*
