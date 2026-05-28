#!/usr/bin/env bash
# Cloud Run rollback — shift 100% traffic to the revision running a
# specific Artifact Registry image tag. The panic button when a fresh
# deploy is misbehaving and you need to revert in seconds.
#
# Resolves: tag → digest → revision → traffic shift. Inspects + asks
# before changing anything.
#
# Usage:
#   bash scripts/rollback.sh <service> <tag>
#
# Examples:
#   bash scripts/rollback.sh rag-engine 1.0.12   # roll rag back to 1.0.12
#   bash scripts/rollback.sh server     1.0.20   # roll server back to 1.0.20
#
# Caveats:
#   - Pins traffic to a specific revision, disabling `latestRevision: true`.
#     The next CD `services replace` (push to `deployment` branch) will undo
#     the pin. To restore latest-revision flow after a rollback, run:
#       gcloud run services update-traffic <svc> --region=asia-south1 --to-latest
#   - If the rollback target image was never deployed (or the revision was
#     garbage-collected), this aborts with the list of recent revisions.

set -e
bold='\033[1m'; reset='\033[0m'; yellow='\033[33m'; green='\033[32m'; red='\033[31m'

SERVICE="${1:-}"
TAG="${2:-}"
PROJECT_ID="harehare-d441a"
REGION="asia-south1"
REPO="harehareaai"

if [ -z "$SERVICE" ] || [ -z "$TAG" ]; then
  echo -e "${red}Usage: bash scripts/rollback.sh <service> <tag>${reset}"
  echo "  e.g. bash scripts/rollback.sh rag-engine 1.0.12"
  echo "       bash scripts/rollback.sh server 1.0.20"
  exit 1
fi

IMAGE_REPO="${REGION}-docker.pkg.dev/${PROJECT_ID}/${REPO}/${SERVICE}"

echo -e "${bold}═══ Cloud Run rollback: ${SERVICE} → tag ${TAG} ═══${reset}"

# ─── 1. Resolve tag → digest ─────────────────────────────────────────────────
echo ""
echo -e "${bold}--- Step 1 · Resolve ${TAG} to a digest in Artifact Registry ---${reset}"
DIGEST=$(gcloud artifacts docker images describe "${IMAGE_REPO}:${TAG}" \
  --format="value(image_summary.digest)" 2>/dev/null || true)

if [ -z "$DIGEST" ]; then
  echo -e "${red}❌ No image found for ${IMAGE_REPO}:${TAG}${reset}"
  echo "   Available tags:"
  gcloud artifacts docker images list "${IMAGE_REPO}" --include-tags \
    --format="value(tags)" 2>/dev/null | tr ',' '\n' | grep -v '^$' | sort -V | tail -20 | sed 's/^/     /'
  exit 1
fi
echo "  Tag ${TAG} → digest ${DIGEST}"

# ─── 2. Find the Cloud Run revision running that digest ──────────────────────
echo ""
echo -e "${bold}--- Step 2 · Find Cloud Run revision running that digest ---${reset}"
REVISIONS=$(gcloud run revisions list --service="$SERVICE" --region="$REGION" --project="$PROJECT_ID" \
  --format="value(metadata.name,spec.containers[0].image)" 2>/dev/null)

TARGET_REV=""
while IFS=$'\t' read -r name image; do
  if echo "$image" | grep -qF "$DIGEST"; then
    TARGET_REV="$name"
    break
  fi
done <<< "$REVISIONS"

if [ -z "$TARGET_REV" ]; then
  echo -e "${red}❌ No Cloud Run revision is using digest ${DIGEST}.${reset}"
  echo "   The image exists in the registry but was never deployed to Cloud Run,"
  echo "   OR the revision has been garbage-collected."
  echo ""
  echo "   Recent revisions:"
  echo "$REVISIONS" | head -10 | awk -F'\t' '{printf "     %-25s %s\n", $1, $2}'
  exit 1
fi
echo -e "  ${green}✓${reset} Found revision: ${TARGET_REV}"

# ─── 3. Show current traffic + planned change ────────────────────────────────
echo ""
echo -e "${bold}--- Step 3 · Current traffic ---${reset}"
gcloud run services describe "$SERVICE" --region="$REGION" --project="$PROJECT_ID" \
  --format="yaml(status.traffic)"

echo ""
echo -e "${bold}--- Planned change ---${reset}"
echo -e "  Shift 100% of ${SERVICE} traffic to ${yellow}${TARGET_REV}${reset} (image tag ${TAG})"

# ─── 4. Confirm + apply ──────────────────────────────────────────────────────
echo ""
read -rp "Apply this rollback? [y/N] " ANS
if [[ "$ANS" != "y" && "$ANS" != "Y" ]]; then
  echo "Aborted. No changes made."
  exit 0
fi

gcloud run services update-traffic "$SERVICE" --region="$REGION" --project="$PROJECT_ID" \
  --to-revisions="${TARGET_REV}=100" --quiet >/dev/null

echo ""
echo -e "${green}✅ Done. ${SERVICE} traffic now 100% on ${TARGET_REV} (image ${TAG}).${reset}"
echo ""
URL=$(gcloud run services describe "$SERVICE" --region="$REGION" --project="$PROJECT_ID" --format="value(status.url)")
echo "   Test it: curl ${URL}/health"
echo ""
echo -e "${yellow}⚠️  Traffic is now PINNED to this revision (latestRevision: true is off).${reset}"
echo -e "${yellow}    To return to latest-revision flow once you've shipped a fix:${reset}"
echo -e "${yellow}      gcloud run services update-traffic ${SERVICE} --region=${REGION} --to-latest${reset}"
