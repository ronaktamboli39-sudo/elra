#!/usr/bin/env bash
# Creates the viewer-only service account. Run as a project admin.
set -euo pipefail
PROJECT=${1:?usage: setup.sh PROJECT_ID}
EMAIL=rca-viewer@$PROJECT.iam.gserviceaccount.com
ME=$(gcloud config get-value account)
gcloud services enable bigquery.googleapis.com logging.googleapis.com \
  monitoring.googleapis.com iamcredentials.googleapis.com --project "$PROJECT"
if ! gcloud iam service-accounts describe "$EMAIL" --project "$PROJECT" >/dev/null 2>&1; then
  gcloud iam service-accounts create rca-viewer --project "$PROJECT"
  sleep 20
fi
for role in bigquery.dataViewer bigquery.jobUser bigquery.resourceViewer logging.viewer monitoring.viewer; do
  gcloud projects add-iam-policy-binding "$PROJECT" --member="serviceAccount:$EMAIL" \
    --role="roles/$role" --condition=None >/dev/null
done
gcloud iam service-accounts add-iam-policy-binding "$EMAIL" --project "$PROJECT" \
  --member="user:$ME" --role=roles/iam.serviceAccountTokenCreator
echo "Viewer account ready: $EMAIL"
