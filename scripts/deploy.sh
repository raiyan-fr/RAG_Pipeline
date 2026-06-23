#!/usr/bin/env bash
# HareHare — RAG Engine GCloud Deploy
#
# Interactive deploy script. Each step only runs after the previous one succeeds.
# Prompts you to enter the new tag, reminds you to open Docker, then builds,
# pushes, and deploys via cloudrun.yaml + envsubst.
#
# Run from the rag-engine/ directory:
#   ../scripts/rag-deploy.sh

set -e  # abort immediately on any error

# ─── Colour helpers ───────────────────────────────────────────────────────────
bold='\033[1m'; reset='\033[0m'; yellow='\033[33m'; green='\033[32m'; red='\033[31m'

# ─── Guard: must run from rag-engine/ ─────────────────────────────────────────
[ -f app/main.py ] || {
  echo -e "${red}❌ Run this from the rag-engine/ directory.${reset}"
  echo "   cd rag-engine && bash scripts/deploy.sh"
  exit 1
}
[ -f cloudrun.yaml ] || {
  echo -e "${red}❌ cloudrun.yaml not found in rag-engine/ — aborting.${reset}"
  exit 1
}

# ─── Constants ────────────────────────────────────────────────────────────────
PROJECT_ID="harehare-d441a"
REGION="asia-south1"
REGISTRY="${REGION}-docker.pkg.dev/${PROJECT_ID}/harehareaai"
IMAGE_REPO="${REGISTRY}/rag-engine"
RAG_SA="harehareaai-sa@${PROJECT_ID}.iam.gserviceaccount.com"

echo ""
echo -e "${bold}════════════════════════════════════════════════════${reset}"
echo -e "${bold}   HareHare — RAG Engine Deploy to Cloud Run        ${reset}"
echo -e "${bold}════════════════════════════════════════════════════${reset}"

# ─── 0. GCloud auth ───────────────────────────────────────────────────────────
echo ""
echo -e "${bold}=== Step 0 · GCloud auth ===${reset}"
gcloud auth login
echo "✅ auth login done"

gcloud auth configure-docker "${REGION}-docker.pkg.dev"
echo "✅ Docker registry configured"

gcloud config set project "${PROJECT_ID}"
echo "✅ Project set to ${PROJECT_ID}"

# ─── 1. Show current tags & serving image ─────────────────────────────────────
echo ""
echo -e "${bold}=== Step 1 · Tags in Artifact Registry ===${reset}"
gcloud artifacts docker images list \
  "${IMAGE_REPO}" \
  --include-tags \
  --sort-by="~createTime" \
  --format="table(digest.slice(7:19),tags,createTime)"

echo ""
echo -e "${bold}--- Currently serving on Cloud Run ---${reset}"
SERVING_IMAGE=$(gcloud run services describe rag-engine \
  --region="${REGION}" \
  --format='value(spec.template.spec.containers[0].image)' 2>/dev/null || echo "N/A")
echo -e "  Serving: ${yellow}${SERVING_IMAGE}${reset}"

# ─── 2. Prompt for new tag ────────────────────────────────────────────────────
echo ""
echo -e "${bold}=== Step 2 · New tag ===${reset}"
read -rp "Enter new tag (format x.x.x): " TAG

if ! [[ "$TAG" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
  echo -e "${red}❌ Invalid tag '${TAG}'. Format must be x.x.x (e.g. 1.0.6)${reset}"
  exit 1
fi

IMAGE_TAG="${IMAGE_REPO}:${TAG}"
IMAGE_LATEST="${IMAGE_REPO}:latest"
export IMAGE_URI="${IMAGE_TAG}"
echo "✅ Will build and push → ${IMAGE_TAG}"

# ─── 3. Docker Desktop reminder ───────────────────────────────────────────────
echo ""
echo -e "${yellow}╔══════════════════════════════════════════════════════════╗"
echo -e "║  🐳  OPEN DOCKER DESKTOP BEFORE CONTINUING!               ║"
echo -e "║  Make sure Docker Desktop is running and fully started.   ║"
echo -e "║  Then come back here and press Enter.                     ║"
echo -e "╚══════════════════════════════════════════════════════════╝${reset}"
read -rp "Press Enter once Docker Desktop is running ▸ "

# ─── 4. Build (no cache, linux/amd64) ────────────────────────────────────────
echo ""
echo -e "${bold}=== Step 4 · docker build ===${reset}"
echo "  Building ${IMAGE_TAG} + :latest (linux/amd64, --no-cache) …"
docker build --no-cache --platform linux/amd64 \
  -t "${IMAGE_TAG}" \
  -t "${IMAGE_LATEST}" \
  .
echo -e "✅ Build done"

# ─── 5. Push both tags ────────────────────────────────────────────────────────
echo ""
echo -e "${bold}=== Step 5 · docker push ===${reset}"
docker push "${IMAGE_TAG}"
docker push "${IMAGE_LATEST}"
echo -e "✅ Pushed ${IMAGE_TAG} and :latest"

# ─── 5.5. ENFORCE_API_KEYS review — last gate before deploy ──────────────────
echo ""
echo -e "${bold}=== Step 5.5 · Review ENFORCE_API_KEYS in cloudrun.yaml ===${reset}"
CURRENT_VAL=$(awk '
  /name: ENFORCE_API_KEYS/ { found=1; next }
  found && /value:/ { match($0, /"[^"]*"/); print substr($0, RSTART+1, RLENGTH-2); exit }
' cloudrun.yaml)
if [ -z "$CURRENT_VAL" ]; then
  CURRENT_VAL="(not found in cloudrun.yaml)"
fi
echo ""
echo -e "  Current ENFORCE_API_KEYS → ${yellow}\"${CURRENT_VAL}\"${reset}"
echo ""
echo "  • \"1\" = enforce — every non-exempt HTTP path requires X-API-Key, and"
echo "          WS chat auth checks the api_keys collection in Firestore."
echo "  • \"0\" = off — middleware is a no-op (admin panel root URL loads"
echo "          without a key, WS chat lets any caller through)."
echo ""
read -rp "Enter new value (0 or 1), or press Enter to keep as-is: " NEW_VAL

if [ -n "$NEW_VAL" ]; then
  if [[ "$NEW_VAL" != "0" && "$NEW_VAL" != "1" ]]; then
    echo -e "${red}❌ Value must be 0 or 1. Aborting.${reset}"
    exit 1
  fi
  TMP=$(mktemp)
  awk -v nv="$NEW_VAL" '
    /name: ENFORCE_API_KEYS/ { found=1; print; next }
    found && /value:/ { sub(/"[^"]*"/, "\"" nv "\""); found=0 }
    { print }
  ' cloudrun.yaml > "$TMP"
  mv "$TMP" cloudrun.yaml
  echo -e "  ✅ ENFORCE_API_KEYS updated to ${yellow}\"${NEW_VAL}\"${reset} in cloudrun.yaml"
  echo -e "  ${yellow}⚠️  Note: this edits cloudrun.yaml in-place — the change persists.${reset}"
  echo -e "  ${yellow}    Commit + push if you want CD to inherit the same default.${reset}"
else
  echo "  ✅ Keeping current value — no changes made."
fi

# ─── 6. Set envsubst vars + deploy ───────────────────────────────────────────
echo ""
echo -e "${bold}=== Step 6 · Deploying rag-engine:${TAG} via cloudrun.yaml ===${reset}"

export SERVICE_ACCOUNT="${RAG_SA}"
export GCP_PROJECT_ID="${PROJECT_ID}"
export GCP_REGION="${REGION}"
export FIRESTORE_AI_DATABASE="harehare-ai"
export VERTEX_EMBEDDING_MODEL="text-multilingual-embedding-002"
export VERTEX_LLM_MODEL="gemini-2.5-flash"
export APP_VERSION="${TAG}"
# IMAGE_URI already exported above

RESOLVED="cloudrun-resolved.yaml"
envsubst < cloudrun.yaml > "${RESOLVED}"
gcloud run services replace "${RESOLVED}" --region "${REGION}"
rm -f "${RESOLVED}"
echo "✅ cloudrun-resolved.yaml applied and cleaned up"

# ─── 7. Verify ────────────────────────────────────────────────────────────────
echo ""
echo -e "${bold}=== Step 7 · Verify ===${reset}"
CLOUDRUN_URL="$(gcloud run services describe rag-engine \
  --region "${REGION}" \
  --format='value(status.url)')"
echo "  Hitting ${CLOUDRUN_URL}/health …"
curl -sf "${CLOUDRUN_URL}/health" && echo "" || { echo -e "${red}❌ Health check failed${reset}"; exit 1; }

# ─── 7.5 · Verify traffic actually reached the new revision ──────────────────
# `gcloud run services replace` normally migrates 100% of traffic to the new
# revision too, but the same rollback trap applies: if a prior
# `gcloud run services update-traffic --to-revisions=...` pinned traffic to a
# named revision, this deploy can build, push, pass health checks, and still
# never serve a single real request — Cloud Run keeps the old pinned revision
# active underneath. (This bit puja-booking for a full day on 2026-06-18.)
echo ""
echo -e "${bold}=== Step 7.5 · Verify traffic reached the new revision ===${reset}"
TRAFFIC_CHECK="$(gcloud run services describe rag-engine \
  --region "${REGION}" --format=json | python3 -c '
import json, sys
d = json.load(sys.stdin)["status"]
latest = d.get("latestCreatedRevisionName", "")
pct = sum(t.get("percent", 0) for t in (d.get("traffic") or []) if t.get("revisionName") == latest)
print(f"{latest}\t{pct}")
')"
LATEST_REV="${TRAFFIC_CHECK%%$'\t'*}"
PCT_ON_LATEST="${TRAFFIC_CHECK##*$'\t'}"

if [ "$PCT_ON_LATEST" != "100" ]; then
  echo -e "${red}❌ TRAFFIC IS NOT ON THE NEW REVISION.${reset}"
  echo -e "${red}   ${LATEST_REV} built and deployed fine, but only ${PCT_ON_LATEST}% of traffic is${reset}"
  echo -e "${red}   routed to it. Traffic is likely still pinned to an older revision from a${reset}"
  echo -e "${red}   previous manual rollback. Real users are hitting OLD code right now.${reset}"
  echo ""
  echo -e "${yellow}   Fix it:${reset}"
  echo -e "${yellow}   gcloud run services update-traffic rag-engine --region=${REGION} --to-latest${reset}"
  exit 1
fi
echo -e "${green}✅ 100% traffic confirmed on ${LATEST_REV}${reset}"

echo ""
echo -e "${green}✅ rag-engine:${TAG} is live.${reset}"
echo "   URL: ${CLOUDRUN_URL}"
echo ""
echo "   ℹ️  If the server's RAG_API_URL in server/env-vars.yaml needs updating:"
echo "   RAG_WS_URL = ${CLOUDRUN_URL/https:/wss:}/ws/chat"
