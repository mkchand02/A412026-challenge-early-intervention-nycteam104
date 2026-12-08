#!/usr/bin/env bash
#
# First Milestones — Cloud Run deployment script (custom web UI + ADK agent)
#
# Usage:
#   bash scripts/deploy_cloud_run.sh
#
# Optional environment overrides:
#   GOOGLE_CLOUD_PROJECT   (defaults to active gcloud project)
#   A4I_SERVICE_NAME       (default: first-milestones)
#   A4I_REGION             (default: us-central1)
#   A4I_BACKEND            (default: bigquery; set to "local" for offline parquet mode)
#   A4I_STATE              (default: NY)
#   A4I_DATASET            (default: a4i_early_intervention)
#   A4I_MODEL              (default: gemini-2.5-flash)
#   A4I_BQ_MCP_ENABLED     (default: false; set to "true" if roles/mcp.toolUser is enabled)

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/.." && pwd)"

SERVICE_NAME="${A4I_SERVICE_NAME:-first-milestones}"
REGION="${A4I_REGION:-us-central1}"
BACKEND="${A4I_BACKEND:-bigquery}"
STATE="${A4I_STATE:-NY}"
DATASET="${A4I_DATASET:-a4i_early_intervention}"
MODEL="${A4I_MODEL:-gemini-2.5-flash}"
BQ_MCP_ENABLED="${A4I_BQ_MCP_ENABLED:-false}"

bold() { printf '\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
fail() { printf '\n\033[1mERROR:\033[0m %s\n\n' "$*" >&2; exit 1; }

bold "First Milestones — Cloud Run Deploy"
echo

command -v gcloud >/dev/null 2>&1 || fail "'gcloud' CLI not found. Install Google Cloud SDK or run from Cloud Shell."

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}"
if [[ -z "${PROJECT_ID}" || "${PROJECT_ID}" == "(unset)" ]]; then
  fail "No active GCP project configured. Run: gcloud config set project YOUR_PROJECT_ID"
fi

info "Project  : ${PROJECT_ID}"
info "Service  : ${SERVICE_NAME}"
info "Region   : ${REGION}"
info "Backend  : ${BACKEND}"
info "Model    : ${MODEL}"
info "State    : ${STATE}"
info "Dataset  : ${DATASET}"
echo

bold "1/4  Ensuring required Google Cloud APIs are enabled..."
if ! gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  aiplatform.googleapis.com \
  bigquery.googleapis.com \
  --project="${PROJECT_ID}" \
  --quiet 2>/dev/null; then
  info "Skipping API enablement (insufficient permissions or already enabled)."
fi
echo

bold "2/4  Checking runtime service account IAM roles..."
PROJECT_NUMBER="$(gcloud projects describe "${PROJECT_ID}" --format='value(projectNumber)' 2>/dev/null || true)"
DEFAULT_SA="${PROJECT_NUMBER:+${PROJECT_NUMBER}-compute@developer.gserviceaccount.com}"
EXISTING_SA="$(gcloud run services describe "${SERVICE_NAME}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='value(spec.template.spec.serviceAccountName)' 2>/dev/null || true)"
RUNTIME_SA="${EXISTING_SA:-${DEFAULT_SA}}"
info "Runtime service account: ${RUNTIME_SA:-default}"

if [[ -n "${RUNTIME_SA}" ]]; then
  ROLES=(
    roles/bigquery.user
    roles/bigquery.dataViewer
    roles/aiplatform.user
  )
  for role in "${ROLES[@]}"; do
    if gcloud projects add-iam-policy-binding "${PROJECT_ID}" \
      --member="serviceAccount:${RUNTIME_SA}" \
      --role="${role}" \
      --condition=None \
      --quiet >/dev/null 2>&1; then
      info "Ensured ${role}"
    else
      info "Skipping IAM bind for ${role} (restricted project or already configured)"
    fi
  done
fi
echo

bold "3/4  Building and deploying ${SERVICE_NAME} to Cloud Run (${REGION})..."
ENV_VARS="A4I_BACKEND=${BACKEND},A4I_STATE=${STATE},A4I_DATASET=${DATASET},A4I_LOCATION=US,A4I_MODEL=${MODEL},A4I_BQ_MCP_ENABLED=${BQ_MCP_ENABLED},GOOGLE_GENAI_USE_VERTEXAI=TRUE,GOOGLE_CLOUD_PROJECT=${PROJECT_ID},GOOGLE_CLOUD_LOCATION=${REGION}"

gcloud run deploy "${SERVICE_NAME}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --source="${REPO_ROOT}" \
  --allow-unauthenticated \
  --min-instances=0 \
  --memory=1Gi \
  --cpu=1 \
  --timeout=180 \
  --set-env-vars="${ENV_VARS}" \
  --quiet
echo

bold "4/4  Verifying live service..."
SERVICE_URL="$(gcloud run services describe "${SERVICE_NAME}" \
  --project="${PROJECT_ID}" \
  --region="${REGION}" \
  --format='value(status.url)')"

[[ -n "${SERVICE_URL}" ]] || fail "Deployment succeeded, but could not retrieve service URL."

if command -v curl >/dev/null 2>&1; then
  if HEALTH_RESP="$(curl -fsS --max-time 15 "${SERVICE_URL}/api/health" 2>/dev/null)"; then
    info "Health response: ${HEALTH_RESP}"
  else
    info "Health endpoint still warming up; check ${SERVICE_URL}/api/health shortly."
  fi
fi

echo
bold "Deployment complete!"
info "Live UI URL     : ${SERVICE_URL}"
info "Health Endpoint : ${SERVICE_URL}/api/health"
echo
