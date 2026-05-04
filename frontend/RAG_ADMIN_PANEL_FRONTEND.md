# RAG Admin Panel — Frontend

Internal tool for managing the HareHare RAG engine. Accessible at `/admin` on the
RAG Engine Cloud Run URL. No app store, no versioning — deploy a new build and it
is live for all admins immediately.

---

## What This Is

A standalone React (JSX, no TypeScript) single-page application that gives the
HareHare team control over:

- **LLM Prompts** — write and test the system prompt Gemini uses for every chat
- **Scriptures** — upload PDFs/text to be chunked, embedded, and stored in Firestore
- **Configs** — manage RAG profiles (which prompt set is active)
- **Analytics** — view usage stats, scripture chunk counts per language
- **Settings** — identity, theme, team management, Remote Config sync
- **Clients** — multi-tenant client management (skeleton)

This is entirely separate from the Ionic mobile app. It shares no code with the
frontend consumer app.

---

## Architecture

```
rag-engine/frontend/
├── src/
│   ├── main.jsx              Entry point — mounts <App> in StrictMode
│   ├── App.jsx               Root: ThemeContext + AuthContext + page state machine
│   ├── lib/
│   │   ├── api.js            Central fetch wrapper (dual auth: API key + session)
│   │   ├── icons.jsx         Inline SVG icon set (no external icon library)
│   │   ├── styles.js         gCSS(theme) — global CSS injected as a <style> tag
│   │   └── theme.js          Dark/light theme definitions + ThemeContext
│   ├── components/
│   │   ├── Sidebar.jsx       Role-filtered nav, collapse, theme toggle, user chip
│   │   ├── SectionEditor.jsx Structured prompt editor (## section toggle + edit)
│   │   ├── ChatPreview.jsx   Live chat preview panel (simulated responses)
│   │   └── primitives.jsx    Btn / Toggle / Badge / Toast (no external UI library)
│   └── pages/
│       ├── LoginScreen.jsx   API key OR email+password login
│       ├── PromptEditorPage.jsx  Split view: section editor + chat preview
│       ├── ScripturePage.jsx Upload + manage scripture files + chunk counts
│       ├── ConfigsPage.jsx   Profile list, create, activate/deactivate, delete
│       ├── AnalyticsPage.jsx Usage stats from analytics_service
│       ├── SettingsPage.jsx  Identity, theme, RC sync, API keys
│       └── ClientsPage.jsx   Multi-tenant clients (skeleton)
```

---

## How Auth Works

Two modes — both store credentials in `localStorage`:

| Mode | localStorage key | Header sent |
|------|-----------------|-------------|
| API Key | `rag_admin_api_key` | `X-API-Key: hhai_...` |
| Email + Password | `rag_admin_session_token` | `X-Admin-Session: <token>` |

The `auth` object in `lib/api.js` handles all read/write to localStorage.
Whichever credential is present, the `api` fetch wrapper sends it on every request.

**Role-based access:**

| Role | Pages visible |
|------|--------------|
| `SUPER_ADMIN` | All pages |
| `CLIENT_ADMIN` | Scriptures + Configs only |

---

## Routing — Page State Machine

There is no URL router. Routing is a single `activePage` string in `App.jsx`.
Sidebar calls `setPage('scriptures')`. App renders the matching page component.

This is intentional: the admin panel is a tool, not a navigable website. Bookmarking
specific pages is not a requirement. Back button has no meaning here.

---

## Key Concepts

### No External UI Library

All UI primitives are in `components/primitives.jsx`:
- `Btn` — variants: default, outline, ghost, danger, primary
- `Toggle` — on/off switch
- `Badge` — status chip
- `Toast` — auto-dismiss notification

All styling is inline JavaScript objects, not Tailwind or CSS modules.
Theme colors come from `useTheme()` and are applied inline at render time.

### CSS Injection via gCSS()

`lib/styles.js` exports `gCSS(theme)` which returns a CSS string.
`App.jsx` injects this into a `<style>` tag on mount and whenever the theme changes.
This sets fonts, scrollbar styles, animations, and global resets — without a CSS file.

### Prompt Editor Split View

`PromptEditorPage.jsx` is the core feature:
- Left panel: `SectionEditor` — parses the raw prompt into `## Section` blocks,
  lets admins toggle sections on/off and edit content in isolation
- Right panel: `ChatPreview` — simulated responses using the current prompt text

Both panels have independent fullscreen toggles. Changes are saved to the backend
profile via `api.savePrompt()`.

`parseSections(text)` and `sectionsToText(sections)` handle serialization between
the raw string stored in Firestore and the structured editor state.

### Scripture Upload Flow

`ScripturePage.jsx` manages scripture ingestion:
1. Admin selects file + metadata (god, book title, language)
2. Preflight check validates file size and format
3. Upload POSTs to `/admin/scriptures/upload` (multipart)
4. Backend chunks, embeds, and stores in Firestore `harehare-ai` DB
5. Page refreshes chunk counts from `analytics_service.scriptures_summary`

Per-language chunk counts are fetched live — not from the upload response — because
chunking is async and the count is only accurate after the pipeline completes.

---

## Deploying

The admin panel is built with Vite and its `dist/` output is served by the RAG
Engine's FastAPI `StaticFiles` mount at `/admin`.

```bash
cd rag-engine/frontend
npm run build        # builds to dist/
# Then deploy the RAG Engine Cloud Run service — dist/ is bundled with it
```

No separate hosting. No Firebase Hosting. Lives inside the RAG Engine container.

---

## Differences from the Consumer App

| | Consumer App | Admin Panel |
|---|---|---|
| Language | TypeScript | JavaScript (JSX) |
| Framework | Ionic + React | React only |
| Routing | HashRouter (React Router) | Page state machine (no router) |
| UI library | shadcn/ui + Tailwind | Inline styles + primitives.jsx |
| Auth | Firebase Phone OTP | API Key or Email+Password |
| Deployment | Firebase Hosting | Bundled inside RAG Engine container |
| Users | End users (public) | Internal team only |
