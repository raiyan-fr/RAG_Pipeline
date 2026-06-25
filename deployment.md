# HareHareAI Deployment (Local → GCP with Artifact Registry, Cloud Run, and GKE)

This document is the canonical deployment guide for this repository.

## Targets

- **Registry**: `<REGION>-docker.pkg.dev/<PROJECT_ID>/<ARTIFACT_REPO>`
- **Cloud Run service**: `rag-engine` in `<REGION>`
- **GKE cluster**: `<CLUSTER_NAME>` in `<ZONE>`
- **GKE namespace**: `harehareaai`
- **Runtime GCP service account**: `<GSA_NAME>@<PROJECT_ID>.iam.gserviceaccount.com`
- **Runtime GKE service account**: `harehareaai-ksa`

## Required Local Tooling

- `gcloud`
- `docker`
- `kubectl`
- `gke-gcloud-auth-plugin`
- `firebase` CLI

---

## 1) Shared Setup (Required for both Cloud Run and GKE)

Set project and common variables:

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="<YOUR_REGION>"
export ZONE="<YOUR_ZONE>"

export REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/harehareaai"
export IMAGE_NAME="rag-engine"
export IMAGE_URI="${REGISTRY}/${IMAGE_NAME}"

export SERVICE_NAME="rag-engine"
export GSA_NAME="<YOUR_SERVICE_ACCOUNT_NAME>"

export CLUSTER_NAME="harehareaai-gke"
export NAMESPACE="harehareaai"
export KSA_NAME="harehareaai-ksa"

gcloud config set project "${PROJECT_ID}"
gcloud config set compute/region "${REGION}"
gcloud config set compute/zone "${ZONE}"
```

Enable APIs:

```bash
gcloud services enable \
  run.googleapis.com \
  container.googleapis.com \
  compute.googleapis.com \
  firestore.googleapis.com \
  aiplatform.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  iam.googleapis.com
```

Create Firestore database used by this app:

```bash
gcloud firestore databases create \
  --database="<YOUR_FIRESTORE_DB>" \
  --location="${REGION}" \
  --type=firestore-native
```

Deploy Firestore indexes from this repository:

```bash
firebase use "${PROJECT_ID}"
firebase deploy --only firestore:indexes
```

Create runtime service account and IAM:

```bash
gcloud iam service-accounts create "${GSA_NAME}" \
  --display-name "HareHareAI Service Account"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/datastore.user"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/aiplatform.user"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/logging.logWriter"
```

Build and push image to Artifact Registry:

> **Apple Silicon Mac users**: Always include `--platform linux/amd64` when building for Cloud Run / GKE. Without it the image is built for ARM and Cloud Run will fail with `exec format error`.

```bash
gcloud auth configure-docker ${REGION}-docker.pkg.dev --quiet

docker build --platform linux/amd64 -t "${IMAGE_URI}:latest" .
docker push "${IMAGE_URI}:latest"
```

Optional tagged image:

```bash
export RELEASE_TAG="latest"
docker tag "${IMAGE_URI}:latest" "${IMAGE_URI}:${RELEASE_TAG}"
docker push "${IMAGE_URI}:${RELEASE_TAG}"
```

---

## 2) Deploy to Cloud Run

### Option A: Deploy using `cloudrun.yaml` (recommended)

> **CRITICAL**: `cloudrun.yaml` uses `${VARIABLE}` placeholders that are resolved at deploy time via `envsubst`. Make sure all required environment variables are exported before running the deploy command. See the GitHub Actions workflow for the full list.

Ensure all env vars are set, then:

```bash
envsubst < cloudrun.yaml > cloudrun-resolved.yaml
gcloud run services replace cloudrun-resolved.yaml --region "${REGION}"
rm -f cloudrun-resolved.yaml
```

### Option B: Deploy using inline command

```bash
gcloud run deploy "${SERVICE_NAME}" \
  --image "${IMAGE_URI}:latest" \
  --region "${REGION}" \
  --platform managed \
  --allow-unauthenticated \
  --service-account "${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --port 8080 \
  --concurrency 80 \
  --timeout 3600 \
  --cpu 2 \
  --memory 2Gi \
  --min-instances 0 \
  --max-instances 100 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_REGION=${REGION},FIRESTORE_AI_DATABASE=<YOUR_FIRESTORE_DB>,VERTEX_EMBEDDING_MODEL=text-multilingual-embedding-002,VERTEX_LLM_MODEL=gemini-2.5-flash,API_KEY_HEADER=X-API-Key,ENFORCE_API_KEYS=1,LOG_LEVEL=INFO,MAX_RETRIEVAL_DOCS=20,RERANK_TOP_K=5,CHUNK_SIZE=512,CHUNK_OVERLAP=64,MAX_HISTORY_TURNS=10"
```

### Verify Cloud Run service

```bash
export CLOUDRUN_URL="$(gcloud run services describe ${SERVICE_NAME} --region ${REGION} --format='value(status.url)')"
curl "${CLOUDRUN_URL}/health"
curl "${CLOUDRUN_URL}/ready"
```

### Troubleshooting

Check which image is deployed:

```bash
gcloud run services describe ${SERVICE_NAME} --region ${REGION} --format='value(spec.template.spec.containers[0].image)'
```

Check logs:

```bash
gcloud run services logs read ${SERVICE_NAME} --region ${REGION} --limit 50
```

List revisions (useful for rollback):

```bash
gcloud run revisions list --service ${SERVICE_NAME} --region ${REGION}
```

Rollback to a previous revision:

```bash
gcloud run services update-traffic ${SERVICE_NAME} \
  --to-revisions PREVIOUS_REVISION_NAME=100 \
  --region ${REGION}
```

---

## 3) Deploy to GKE

Create cluster:

```bash
gcloud container clusters create "${CLUSTER_NAME}" \
  --zone "${ZONE}" \
  --num-nodes 2 \
  --machine-type e2-standard-4 \
  --workload-pool "${PROJECT_ID}.svc.id.goog"
```

Connect `kubectl`:

```bash
gcloud container clusters get-credentials "${CLUSTER_NAME}" --zone "${ZONE}"
```

Configure Workload Identity:

```bash
kubectl create namespace "${NAMESPACE}" --dry-run=client -o yaml | kubectl apply -f -
kubectl -n "${NAMESPACE}" create serviceaccount "${KSA_NAME}" --dry-run=client -o yaml | kubectl apply -f -

gcloud iam service-accounts add-iam-policy-binding \
  "${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/iam.workloadIdentityUser" \
  --member="serviceAccount:${PROJECT_ID}.svc.id.goog[${NAMESPACE}/${KSA_NAME}]"

kubectl annotate serviceaccount \
  --namespace "${NAMESPACE}" \
  "${KSA_NAME}" \
  iam.gke.io/gcp-service-account="${GSA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --overwrite
```

Deploy app, service, and autoscaling:

```bash
cat <<EOF | kubectl apply -f -
apiVersion: apps/v1
kind: Deployment
metadata:
  name: rag-engine
  namespace: ${NAMESPACE}
spec:
  replicas: 2
  selector:
    matchLabels:
      app: rag-engine
  template:
    metadata:
      labels:
        app: rag-engine
    spec:
      serviceAccountName: ${KSA_NAME}
      containers:
        - name: app
          image: ${IMAGE_URI}:latest
          imagePullPolicy: Always
          ports:
            - containerPort: 8080
          env:
            - name: GOOGLE_CLOUD_PROJECT
              value: "${PROJECT_ID}"
            - name: GOOGLE_CLOUD_REGION
              value: "${REGION}"
            - name: FIRESTORE_AI_DATABASE
              value: "<YOUR_FIRESTORE_DB>"
            - name: VERTEX_EMBEDDING_MODEL
              value: "text-multilingual-embedding-002"
            - name: VERTEX_LLM_MODEL
              value: "gemini-2.5-flash"
            - name: API_KEY_HEADER
              value: "X-API-Key"
            - name: LOG_LEVEL
              value: "INFO"
            - name: MAX_RETRIEVAL_DOCS
              value: "20"
            - name: RERANK_TOP_K
              value: "5"
            - name: CHUNK_SIZE
              value: "512"
            - name: CHUNK_OVERLAP
              value: "64"
            - name: MAX_HISTORY_TURNS
              value: "10"
          readinessProbe:
            httpGet:
              path: /ready
              port: 8080
            initialDelaySeconds: 10
            periodSeconds: 10
          livenessProbe:
            httpGet:
              path: /health
              port: 8080
            initialDelaySeconds: 20
            periodSeconds: 20
          resources:
            requests:
              cpu: "500m"
              memory: "1Gi"
            limits:
              cpu: "2"
              memory: "2Gi"
---
apiVersion: v1
kind: Service
metadata:
  name: rag-engine
  namespace: ${NAMESPACE}
spec:
  type: LoadBalancer
  selector:
    app: rag-engine
  ports:
    - name: http
      port: 80
      targetPort: 8080
---
apiVersion: autoscaling/v2
kind: HorizontalPodAutoscaler
metadata:
  name: rag-engine
  namespace: ${NAMESPACE}
spec:
  scaleTargetRef:
    apiVersion: apps/v1
    kind: Deployment
    name: rag-engine
  minReplicas: 2
  maxReplicas: 20
  metrics:
    - type: Resource
      resource:
        name: cpu
        target:
          type: Utilization
          averageUtilization: 70
EOF
```

Verify GKE deployment:

```bash
kubectl -n "${NAMESPACE}" get pods
kubectl -n "${NAMESPACE}" get svc rag-engine
kubectl -n "${NAMESPACE}" logs deploy/rag-engine --tail=100

export GKE_URL="http://$(kubectl -n ${NAMESPACE} get svc rag-engine -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"
curl "${GKE_URL}/health"
curl "${GKE_URL}/ready"
```

---

## 4) Ingest Initial Data (Cloud Run or GKE)

From repository root:

```bash
python scripts/ingest_bulk.py --project "${PROJECT_ID}" --dir ./data/scriptures
```

---

## 5) GitHub Actions CI/CD

This repository includes a deployment workflow:

- [`.github/workflows/deploy.yml`](.github/workflows/deploy.yml) — builds, pushes image, and deploys to Cloud Run

### How the release flow works

CD is **live**. The workflow triggers on any of:
- **Push to the `deployment` branch** → builds and deploys automatically (this is the normal path — merge your PR into `deployment`).
- **Git tag push** (`git tag v1.1.0 && git push origin v1.1.0`) → deploys that exact version.
- **Manual** → GitHub → Actions → "Deploy RAG Engine to Cloud Run" → Run workflow (optional `version_override`; leave empty to auto-increment the patch from the highest Artifact Registry tag).

The workflow:
   - Determines version (auto-increment or override)
   - Creates and pushes a git tag
   - Authenticates to GCP via Workload Identity Federation
   - Builds and pushes Docker image to Artifact Registry
   - Substitutes secrets into `cloudrun.yaml` via `envsubst`
   - Deploys to Cloud Run
5. Alternatively, push a tag (`git tag v1.1.0 && git push origin v1.1.0`) to trigger automatically.

> **Note**: The workflow can also be triggered manually for safety. This allows the team to verify before deploying to production.

### Required GitHub Secrets

| Secret | Description |
|--------|-------------|
| `GCP_PROJECT_ID` | Your GCP project ID |
| `GCP_REGION` | Deployment region (e.g., `asia-south1`) |
| `GCP_SERVICE_ACCOUNT` | Runtime service account email |
| `ARTIFACT_REPO` | Artifact Registry repository name |
| `FIRESTORE_AI_DATABASE` | Firestore database name |
| `VERTEX_EMBEDDING_MODEL` | Embedding model name |
| `VERTEX_LLM_MODEL` | LLM model name |
| `WIF_PROVIDER` | Workload Identity Federation provider |
| `WIF_SERVICE_ACCOUNT` | WIF service account for GitHub Actions auth |
| `GLM_API_KEY` | OpenRouter API key (`sk-or-v1-…`) for GLM 5.2. Optional — leave unset to keep all chat on Gemini. |

### One-time setup: Workload Identity Federation (recommended over SA keys)

```bash
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REPO_OWNER="<YOUR_GITHUB_OWNER>"
export REPO_NAME="<YOUR_GITHUB_REPO>"

# Create workload identity pool
gcloud iam workload-identity-pools create "github-actions" \
  --location="global" \
  --display-name="GitHub Actions"

# Create OIDC provider
gcloud iam workload-identity-pools providers create-oidc "github" \
  --location="global" \
  --workload-identity-pool="github-actions" \
  --display-name="GitHub" \
  --attribute-mapping="google.subject=assertion.sub,attribute.repository=assertion.repository" \
  --issuer-uri="https://token.actions.githubusercontent.com"

# Create CI service account
export CI_SA_NAME="github-actions-deploy"
gcloud iam service-accounts create "${CI_SA_NAME}" \
  --display-name "GitHub Actions Deploy"

# Grant required roles
for ROLE in roles/artifactregistry.writer roles/run.admin roles/iam.serviceAccountUser; do
  gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
    --member="serviceAccount:${CI_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
    --role="${ROLE}"
done

# Allow GitHub repo to impersonate the SA
gcloud iam service-accounts add-iam-policy-binding \
  "${CI_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/iam.workloadIdentityUser" \
  --member="principalSet://iam.googleapis.com/projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/github-actions/attribute.repository/${REPO_OWNER}/${REPO_NAME}"
```

Then set the `WIF_PROVIDER` and `WIF_SERVICE_ACCOUNT` secrets in GitHub:
- `WIF_PROVIDER`: `projects/<PROJECT_NUMBER>/locations/global/workloadIdentityPools/github-actions/providers/github`
- `WIF_SERVICE_ACCOUNT`: `<CI_SA_NAME>@<PROJECT_ID>.iam.gserviceaccount.com`

---

## 6) Environment Variables

| Variable | Default | Required |
|----------|---------|----------|
| `GOOGLE_CLOUD_PROJECT` | — | Yes |
| `GOOGLE_CLOUD_REGION` | `asia-south1` | No |
| `FIRESTORE_AI_DATABASE` | — | Yes |
| `VERTEX_EMBEDDING_MODEL` | `text-multilingual-embedding-002` | No |
| `VERTEX_LLM_MODEL` | `gemini-2.5-flash` | No |
| `API_KEY_HEADER` | `X-API-Key` | No |
| `LOG_LEVEL` | `INFO` | No |
| `MAX_RETRIEVAL_DOCS` | `20` | No |
| `RERANK_TOP_K` | `5` | No |
| `CHUNK_SIZE` | `512` | No |
| `CHUNK_OVERLAP` | `64` | No |
| `MAX_HISTORY_TURNS` | `10` | No |
| `APP_VERSION` | set in `config.py` | No |
| `GLM_API_KEY` | `""` (empty → Gemini only) | No |
| `GLM_BASE_URL` | `https://openrouter.ai/api/v1` | No |
| `GLM_MODEL` | `z-ai/glm-5.2` | No |
| `GLM_LANGUAGES` | `hi,hinglish,en` (detected tags routed to GLM) | No |
| `DEFAULT_CHAT_PROVIDER` | `gemini` | No |
| `LLM_REASONING_EFFORT` | `low` | No |

> **Chat provider routing**: the main reply is generated by GLM 5.2 for languages
> in `GLM_LANGUAGES` (detected from the user's message) and by Gemini otherwise;
> follow-up suggestion chips always use Gemini. GLM activates only when
> `GLM_API_KEY` is set — otherwise everything stays on Gemini. On a GLM
> error/throttle the turn falls back to Gemini if nothing has streamed yet.

> **Important**: Keep `config.py` defaults, `.env`, and `cloudrun.yaml` env vars in sync. The `cloudrun.yaml` values override `config.py` defaults at runtime.

---

## 7) Secrets and Keys

- **Cloud Run runtime**: no JSON key file required when using `--service-account`
- **GKE runtime**: no JSON key file required when using Workload Identity
- **GitHub Actions**: Workload Identity Federation (no long-lived keys)
- **Application API keys**: generated by `scripts/create_api_key.py`, stored hashed in Firestore collection `api_keys`

> **Security note**: Never commit `.env`, `firebase_key.json`, or any credentials file. All secrets should be managed via GitHub Secrets and injected at deploy time. If this repo is made public, audit git history with `git log --all --diff-filter=A -- '*.json' '*.env'` to ensure no secrets were ever committed.

---

## Quick Reference: Manual Deploy from Local (Mac)

```bash
# 1. Set your environment variables
export PROJECT_ID="<YOUR_PROJECT_ID>"
export REGION="<YOUR_REGION>"
export IMAGE_URI="${REGION}-docker.pkg.dev/${PROJECT_ID}/harehareaai/rag-engine"

# 2. Test locally
docker build --platform linux/amd64 -t rag-engine:local-test .
docker run -p 8080:8080 --env-file .env rag-engine:local-test
curl http://localhost:8080/health

# 3. Build and push to Artifact Registry
gcloud auth configure-docker ${REGION}-docker.pkg.dev --quiet
docker build --no-cache --platform linux/amd64 \
  -t "${IMAGE_URI}:<TAG>" .
docker push "${IMAGE_URI}:<TAG>"

# 4. Deploy to Cloud Run
envsubst < cloudrun.yaml > cloudrun-resolved.yaml
gcloud run services replace cloudrun-resolved.yaml --region "${REGION}"
rm -f cloudrun-resolved.yaml

# 5. Verify
CLOUDRUN_URL="$(gcloud run services describe rag-engine --region ${REGION} --format='value(status.url)')"
curl "${CLOUDRUN_URL}/health"
curl "${CLOUDRUN_URL}/ready"

# 6. If all good, push to GitHub
git add .
git commit -m "your message"
git push origin main
```

Replace `<TAG>` with your version (e.g., `1.0.2`). Always use `--platform linux/amd64` on Apple Silicon Macs.