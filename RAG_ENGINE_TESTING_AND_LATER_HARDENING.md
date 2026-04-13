# RAG Engine — Testing (Local/Docker/Prod) + “Later Hardening” Notes

This document is intentionally practical.

- Local dev stays permissive by default (easy for senior dev flows).
- Production can enforce API keys (already supported via `ENFORCE_API_KEYS=1`).
- Security hardening is documented here for later; not enforced right now.

## Current behavior (important)

- HTTP API key enforcement is controlled by `ENFORCE_API_KEYS`.
  - `0` (default locally): no API key required for HTTP routes.
  - `1` (prod): API key required on non-exempt HTTP routes.
- WebSocket `/ws/chat` *always* requires an initial `auth` message with an `api_key` field.
  - When `ENFORCE_API_KEYS=0`, that key is not validated, but it still must be present.

## Environment variables

Primary variables used by the app:

- `GOOGLE_CLOUD_PROJECT`
- `GOOGLE_CLOUD_REGION`
- `FIRESTORE_AI_DATABASE` (preferred)
- `VERTEX_EMBEDDING_MODEL`
- `VERTEX_LLM_MODEL`
- `ENFORCE_API_KEYS` (`0` or `1`)

Compatibility note:

- The app also accepts `FIRESTORE_DATABASE` as a legacy alias for `FIRESTORE_AI_DATABASE`.

## Local testing (run via uvicorn)

From the `rag-engine/` folder:

1) Install + run:

- `python -m venv .venv && source .venv/bin/activate`
- `pip install -r requirements.txt`
- `uvicorn app.main:app --reload --port 8080`

2) Quick checks:

- `curl http://localhost:8080/health`
- `curl http://localhost:8080/ready`
- Open `http://localhost:8080/` (redirects to the static UI at `/static/index.html`).

### WebSocket chat test

You can use `wscat` (Node) or `websocat`.

Example with `wscat`:

- Install once: `npm i -g wscat`
- Connect: `wscat -c ws://localhost:8080/ws/chat`

Then send:

1) Auth message (required even in dev):

```json
{"type":"auth","api_key":"dev"}
```

2) Query message:

```json
{"query":"What is karma?","session_id":"local-test","language":"en","uid":"debug"}
```

Expected stream:

- Many `{ "type": "token", "content": "..." }`
- One `{ "type": "sources", "sources": [...] }`
- One `{ "type": "done" }`

## Local testing (Docker)

### Build + run the container directly

From the repo root:

- `docker build -t rag-engine ./rag-engine`
- `docker run --rm -p 8090:8080 --env-file ./rag-engine/.env rag-engine`

Then:

- `curl http://localhost:8090/health`
- `wscat -c ws://localhost:8090/ws/chat`

### Run via docker-compose (recommended for full local stack)

From repo root:

- `docker compose up --build`

Ports:

- RAG engine: `http://localhost:8090` (host) → `:8080` (container)
- Server API: `http://localhost:8080`

Networking note:

- In `docker-compose.yml`, the server is configured with `RAG_API_URL=ws://rag:8080/ws/chat` (service-to-service DNS).

### Credentials note (local)

RAG engine calls Firestore + Vertex AI.

- In Cloud Run, do not mount JSON keys; it should use the Cloud Run service account.
- Locally in Docker, mount credentials (ADC or service-account JSON) the same way the `docker-compose.yml` comments describe.

## Production sanity checks (Cloud Run)

1) Confirm service is healthy:

- `GET /health` should return `{"status":"ok",...}`
- `GET /ready` should return `ok` or `degraded` with Firestore details

2) Confirm API key enforcement:

- If `ENFORCE_API_KEYS=1`, a protected HTTP route without `X-API-Key` should return `401`.

3) WebSocket:

- Connect to `/ws/chat` and send the `auth` message with a real API key.

## Later hardening (do NOT implement now)

If/when you want to tighten security:

- Restrict Cloud Run ingress from `all` to internal or load-balancer only (depending on architecture).
- Stop serving the admin UI publicly (or protect it behind auth/IAP).
- Require API keys everywhere (`ENFORCE_API_KEYS=1`) and remove/limit exempt paths.
- Consider rate limiting (especially for `/ws/chat`) to avoid abuse/cost blowups.
- Consider disabling public `/docs` + `/openapi.json` in production, or restrict access.
- Revisit CORS config (avoid `allow_credentials=true` with wildcard origins if you ever need credentialed browser requests).

## Common failure modes

- `ready` shows Firestore errors: credentials missing/incorrect, or wrong `FIRESTORE_AI_DATABASE`.
- WebSocket closes immediately with `First message must be auth`: client didn’t send the required auth JSON.
- `Invalid or inactive API key` (prod): create/activate a key in Firestore `api_keys`.
