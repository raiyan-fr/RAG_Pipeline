# HareHareAI Deployment (Local -> GCP with GCR, Cloud Run, and GKE)

This document is the canonical deployment guide for this repository.

## Targets

- Registry image: `gcr.io/PROJECT_ID/rag-engine`
- Cloud Run service: `rag-engine` in `asia-south1`
- GKE cluster: `harehareaai-gke` in `asia-south1-a`
- GKE namespace: `harehareaai`
- Runtime GCP service account: `harehareaai-sa@PROJECT_ID.iam.gserviceaccount.com`
- Runtime GKE service account: `harehareaai-ksa`

## Required Local Tooling

- `gcloud`
- `docker`
- `kubectl`
- `gke-gcloud-auth-plugin`
- `firebase` CLI

## 1) Shared Setup (Required for both Cloud Run and GKE)

Set project and common variables:

```bash
export PROJECT_ID="PROJECT_ID"
export REGION="asia-south1"
export ZONE="asia-south1-a"

export IMAGE_NAME="rag-engine"
export IMAGE_URI="gcr.io/${PROJECT_ID}/${IMAGE_NAME}"

export SERVICE_NAME="rag-engine"
export GSA_NAME="harehareaai-sa"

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
  containerregistry.googleapis.com \
  iam.googleapis.com
```

Create Firestore database used by this app (`harehare-ai`):

```bash
gcloud firestore databases create \
  --database="harehare-ai" \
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

Build and push image to GCR:

```bash
gcloud auth configure-docker gcr.io --quiet

docker build -t "${IMAGE_URI}:latest" .
docker push "${IMAGE_URI}:latest"
```

Optional tagged image:

```bash
export RELEASE_TAG="v2026.03.14.1"
docker tag "${IMAGE_URI}:latest" "${IMAGE_URI}:${RELEASE_TAG}"
docker push "${IMAGE_URI}:${RELEASE_TAG}"
```

## 2) Deploy to Cloud Run

Deploy image directly to Cloud Run:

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
  --min-instances 2 \
  --max-instances 100 \
  --set-env-vars "GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_REGION=asia-south1,FIRESTORE_AI_DATABASE=harehare-ai,VERTEX_EMBEDDING_MODEL=text-multilingual-embedding-002,VERTEX_LLM_MODEL=gemini-2.0-flash,API_KEY_HEADER=X-API-Key,LOG_LEVEL=INFO,MAX_RETRIEVAL_DOCS=20,RERANK_TOP_K=5,CHUNK_SIZE=512,CHUNK_OVERLAP=64,MAX_HISTORY_TURNS=10"
```

Optional deployment using repository YAML:

```bash
gcloud run services replace cloudrun.yaml --region "${REGION}"
```

Verify Cloud Run service:

```bash
export CLOUDRUN_URL="$(gcloud run services describe ${SERVICE_NAME} --region ${REGION} --format='value(status.url)')"
curl "${CLOUDRUN_URL}/health"
curl "${CLOUDRUN_URL}/ready"
```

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
  namespace: harehareaai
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
      serviceAccountName: harehareaai-ksa
      containers:
        - name: app
          image: gcr.io/PROJECT_ID/rag-engine:latest
          imagePullPolicy: Always
          ports:
            - containerPort: 8080
          env:
            - name: GOOGLE_CLOUD_PROJECT
              value: PROJECT_ID
            - name: GOOGLE_CLOUD_REGION
              value: asia-south1
            - name: FIRESTORE_AI_DATABASE
              value: harehare-ai
            - name: VERTEX_EMBEDDING_MODEL
              value: text-multilingual-embedding-002
            - name: VERTEX_LLM_MODEL
              value: gemini-2.0-flash
            - name: API_KEY_HEADER
              value: X-API-Key
            - name: LOG_LEVEL
              value: INFO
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
  namespace: harehareaai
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
  namespace: harehareaai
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

Replace `PROJECT_ID` in the manifest above before applying.

Verify GKE deployment:

```bash
kubectl -n "${NAMESPACE}" get pods
kubectl -n "${NAMESPACE}" get svc rag-engine
kubectl -n "${NAMESPACE}" logs deploy/rag-engine --tail=100

export GKE_URL="http://$(kubectl -n ${NAMESPACE} get svc rag-engine -o jsonpath='{.status.loadBalancer.ingress[0].ip}')"
curl "${GKE_URL}/health"
curl "${GKE_URL}/ready"
```

## 4) Ingest Initial Data (Cloud Run or GKE)

From repository root:

```bash
python scripts/ingest_bulk.py --project "${PROJECT_ID}" --dir ./data/scriptures
```

## 5) GitHub Action Flows

This repository includes [.github/workflows/release-gcr.yml](.github/workflows/release-gcr.yml) and [.github/workflows/deploy-cloudrun-from-release-tag.yml](.github/workflows/deploy-cloudrun-from-release-tag.yml).

What it does:

- Creates a git tag
- Updates `cloudrun.yaml` image tag
- Commits and pushes config update
- Builds and pushes image to `gcr.io/harahareai/rag-engine`

Required repository secret:

- `GCP_SA_KEY`: service account JSON key used by GitHub Actions for GCR push/auth

Create GCR authentication for GitHub Actions (one-time setup):

```bash
export PROJECT_ID="PROJECT_ID"
export CI_SA_NAME="github-actions-gcr"
export REPO_OWNER="YOUR_GITHUB_OWNER"
export REPO_NAME="YOUR_GITHUB_REPO"

gcloud config set project "${PROJECT_ID}"

gcloud iam service-accounts create "${CI_SA_NAME}" \
  --display-name "GitHub Actions GCR Publisher"

gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
  --member="serviceAccount:${CI_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com" \
  --role="roles/storage.admin"

gcloud iam service-accounts keys create ./gcp-github-actions-key.json \
  --iam-account="${CI_SA_NAME}@${PROJECT_ID}.iam.gserviceaccount.com"

gh secret set GCP_SA_KEY \
  --repo "${REPO_OWNER}/${REPO_NAME}" \
  < ./gcp-github-actions-key.json

rm -f ./gcp-github-actions-key.json
```

Notes:

- This secret is consumed by `google-github-actions/auth@v2` in GitHub workflows.
- If using only Artifact Registry (not GCR), replace storage permissions with Artifact Registry roles.

Manual run:

- GitHub -> Actions -> `Release To GCR` -> `Run workflow`
- Optional input `release_tag`
- Optional input `push_latest`

Cloud Run deploy workflow:

- Workflow: `Deploy Cloud Run From Release Tag`
- Trigger: manual only (`workflow_dispatch`)
- Required input: `release_tag`
- Validation: deployment fails if the tag does not exist in git or is not a GitHub Release tag
- Action: deploys `gcr.io/harahareai/rag-engine:<release_tag>` to Cloud Run service `rag-engine` in `asia-south1` (overridable by input)

## 6) Environment Variables Used by This Project

- `GOOGLE_CLOUD_PROJECT` (required)
- `GOOGLE_CLOUD_REGION` (default used: `asia-south1`)
- `FIRESTORE_AI_DATABASE` (default used: `harehare-ai`)
- `VERTEX_EMBEDDING_MODEL` (default used: `text-multilingual-embedding-002`)
- `VERTEX_LLM_MODEL` (default used: `gemini-2.0-flash`)
- `API_KEY_HEADER` (default used: `X-API-Key`)
- `LOG_LEVEL` (default used: `INFO`)
- `MAX_RETRIEVAL_DOCS` (default used: `20`)
- `RERANK_TOP_K` (default used: `5`)
- `CHUNK_SIZE` (default used: `512`)
- `CHUNK_OVERLAP` (default used: `64`)
- `MAX_HISTORY_TURNS` (default used: `10`)

## 7) Secrets and Keys Used by This Project

- Cloud Run runtime: no JSON key file required when using `--service-account`.
- GKE runtime: no JSON key file required when using Workload Identity.
- GitHub Actions secret: `GCP_SA_KEY`.
- Application API keys are generated by `scripts/create_api_key.py` and stored hashed in Firestore collection `api_keys`.
