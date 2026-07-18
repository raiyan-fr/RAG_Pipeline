# HareHare — New Dev Onboarding (secrets & local setup)

Welcome! This repo **never** commits real credentials. Every service ships a
`.env.example` with the variable names and blank/placeholder values. You copy it
to the real filename and fill in values from our **shared secret vault**.

> Golden rule: if a value is secret, it goes in the vault — never in git, Slack,
> or a screenshot. `.env`, `.env.local`, `.env.*.local` and every
> `service-account*.json` are gitignored. Keep it that way.

---

## 1. What's secret vs. what's safe

| File / value | Secret? | Notes |
|---|---|---|
| `*/service-account*.json`, `harehare-sheets-key.json` | 🔴 **Very** | GCP private keys. Never commit, never Slack. Prefer **not having them locally at all** (see §3). |
| `GLM_API_KEY`, `RAZORPAY_*_SECRET`, `ADMIN_SECRET*`, `SESSION_SECRET`, `SMTP_APP_PASSWORD`, `RAG_API_KEY` (`hhai_*`), `CRON_SECRET`, `WHATSAPP_ACCESS_TOKEN` | 🔴 Secret | From the vault. |
| `VITE_FIREBASE_*` / `NEXT_PUBLIC_FIREBASE_*` (web config) | 🟡 Public-safe | Bundled into client JS anyway, but still not committed. |
| `firebase.json` (in each service) | 🟢 Not secret | Just Firestore/emulator CLI config — safe to commit. |

---

## 2. Where the real values come from

We use **Google Secret Manager** (same GCP project, region `asia-south1`).

**Is it free?** Effectively yes at our scale. Free tier = **6 active secret
versions** and **10,000 access operations/month** at no cost; beyond that it's
~$0.06 per active secret version/month and ~$0.03 per 10k accesses. A two-person
team pulling secrets a few times a day stays inside free tier.

### One-time: get access
Ask the owner (Vansh) to grant your Google account:
```
roles/secretmanager.secretAccessor      # read secret values
roles/datastore.user                    # Firestore, for local dev
```

### Pull a secret value
```bash
gcloud auth login                                   # your Google account
gcloud config set project <PROJECT_ID>
gcloud secrets versions access latest --secret=SERVER_ENV      # example name
```

We store each service's env as one secret (e.g. `SERVER_ENV`, `RAG_ENV`,
`PUJA_BOOKING_ENV`). Pull it and write it to the right file:
```bash
gcloud secrets versions access latest --secret=SERVER_ENV > server/.env
```

> No Secret Manager access yet? As a stopgap, the owner sends the `.env` files
> over 1Password/Bitwarden — **never** plain email or Slack.

---

## 3. The service-account JSON problem on localhost — **read this**

The GCP service-account JSON is the #1 local-setup headache. **You almost never
need it locally.** Instead of a key file, use **Application Default Credentials
(ADC)** — Google's built-in local auth:

```bash
gcloud auth application-default login
```

This logs in **your own Google account** as the local credential. As long as you
have `roles/datastore.user` (and Vertex access for rag-engine), Firestore,
Vertex, and Storage all "just work" — no JSON file, nothing to leak, nothing to
rotate if your laptop is lost.

**So for `server/` and `rag-engine/` local dev:**
- Do **not** set `GOOGLE_APPLICATION_CREDENTIALS`.
- Leave the JSON path lines commented in `.env`.
- Just run `gcloud auth application-default login` once.

**Only if you truly need a key file** (e.g. testing a specific service account):
1. Get it from the vault (never from git).
2. Save it **outside** the repo, or to a path that's gitignored.
3. Point to it explicitly and never commit that path:
   ```
   GOOGLE_APPLICATION_CREDENTIALS=/absolute/path/to/service-account.json
   ```

**puja-booking** reads `FIREBASE_SERVICE_ACCOUNT_JSON` as an inline string. For
local dev you can leave it blank and rely on ADC; only paste the real blob
(from the vault) if you're specifically exercising the Admin SDK path.

**On Cloud Run** none of this applies — the service account is *attached* to the
service, so the app authenticates automatically with no key file at all.

---

## 4. Per-service quickstart

```bash
# Backend auth (do once)
gcloud auth login
gcloud auth application-default login
gcloud config set project <PROJECT_ID>

# server
cp server/.env.example server/.env          # then fill from vault
# rag-engine
cp rag-engine/.env.example rag-engine/.env   # runs on :8090 locally
# frontend
cp frontend/.env.example frontend/.env.development.local
# puja-booking
cp puja_services/puja-booking/.env.example puja_services/puja-booking/.env.local
```

Then follow `docs/prev ones/FINAL_RUNBOOK.md` for the run commands (ports, order
of services, etc.).

---

## 5. Don'ts
- ❌ Don't remove entries from `.gitignore` to "make sharing easier".
- ❌ Don't commit any `.env`, `.env.local`, or `*service-account*.json`.
- ❌ Don't put secrets in `VITE_*` / `NEXT_PUBLIC_*` — those ship to the browser.
- ✅ Do rotate a key immediately if it ever lands in git history or a chat.
