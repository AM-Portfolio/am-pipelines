#!/usr/bin/env bash
# Verify that both the am-gitops pin and live Argo CD Application image match INPUT_IMAGE_TAG.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=argo-api-lib.sh
source "${SCRIPT_DIR}/argo-api-lib.sh"

SVC="${INPUT_SERVICE_NAME:?INPUT_SERVICE_NAME required}"
ENV="${INPUT_ENVIRONMENT:?INPUT_ENVIRONMENT required}"
TAG="${INPUT_IMAGE_TAG:?INPUT_IMAGE_TAG required}"

APP="$(argo_app_name "$SVC" "$ENV")"
argo_select_env "$ENV"

PIN_RAW=$(gh api "repos/AM-Portfolio/am-gitops/contents/${ENV}/image-tags/${SVC}.yaml" \
  -H "Accept: application/vnd.github.raw" 2>/dev/null || true)
PIN_TAG="$(echo "$PIN_RAW" | sed -n 's/.*tag:[[:space:]]*"\([^"]*\)".*/\1/p' | head -1)"
if [[ "$PIN_TAG" != "$TAG" ]]; then
  echo "::error::GitOps pin mismatch for ${ENV}/image-tags/${SVC}.yaml: expected=${TAG}, actual=${PIN_TAG:-none}"
  exit 1
fi

APP_JSON="$(argo_api GET "/api/v1/applications/${APP}")"
LIVE_CHECK=$(python3 - "$APP_JSON" "$TAG" <<'PY'
import json, sys
app = json.loads(sys.argv[1])
tag = sys.argv[2]
st = app.get("status") or {}
health = (st.get("health") or {}).get("status") or ""
sync = (st.get("sync") or {}).get("status") or ""
images = (st.get("summary") or {}).get("images") or []
matched = [img for img in images if str(img).endswith(f":{tag}")]
print(f"health={health} sync={sync} matched={len(matched)} images={','.join(images)}")
sys.exit(0 if matched and health == "Healthy" else 1)
PY
) || {
  echo "::error::Live Argo verification failed for ${APP} (expected tag=${TAG}): ${LIVE_CHECK:-unknown}"
  exit 1
}

echo "::notice::Verified ${APP}: pin=${PIN_TAG}, ${LIVE_CHECK}"
