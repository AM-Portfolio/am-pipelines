#!/usr/bin/env bash
# Resolve marketing version + CFBundleVersion: dense max(pubspec+offset, ASC)+1.
# Cwd: Flutter app. Env: VERSION_CODE_OFFSET, BUNDLE_ID, AM_ENV, optional ASC_* for max.
# RUN_NUMBER is metadata only (not added into the store build).
set -euo pipefail
RAW=$(grep -E '^version:' pubspec.yaml | head -n1 | sed -E 's/^version:[[:space:]]*//')
RAW=${RAW//$'\r'/}
NAME=${RAW%%+*}
BUILD=${RAW##*+}
if [ "$NAME" = "$RAW" ] || [ -z "$BUILD" ] || ! [[ "$BUILD" =~ ^[0-9]+$ ]]; then
  BUILD=0
fi
if [ -z "$NAME" ]; then NAME="0.0.0"; fi
RUN_NUMBER="${RUN_NUMBER:-${GITHUB_RUN_NUMBER:-0}}"
VERSION_CODE_OFFSET="${VERSION_CODE_OFFSET:-0}"
FLOOR=$(( BUILD + VERSION_CODE_OFFSET ))

ASC_MAX=0
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PIPELINES_ROOT="$(cd "$SCRIPT_DIR/../../.." && pwd)"
if [ -n "${APP_STORE_CONNECT_API_KEY_ID:-}" ] && [ -n "${APP_STORE_CONNECT_API_ISSUER_ID:-}" ] && [ -n "${BUNDLE_ID:-}" ]; then
  # Next CFBundleVersion must be higher than every build already on ASC,
  # including TestFlight. The production channel only sees the live App Store build.
  if ! ASC_CHANNEL=upload python3 "$PIPELINES_ROOT/scripts/ci/_asc_max_version.py" | tee /tmp/asc_max.txt; then
    echo "::error::Could not read the highest App Store Connect build number"
    exit 1
  fi
  ASC_MAX=$(awk -F= '/^ASC_MAX=/{print $2}' /tmp/asc_max.txt | tail -1)
  if ! [[ "${ASC_MAX}" =~ ^[0-9]+$ ]]; then
    echo "::error::App Store Connect build lookup returned no numeric ASC_MAX"
    exit 1
  fi
fi

if [ "$FLOOR" -ge "$ASC_MAX" ]; then
  CODE=$(( FLOOR + 1 ))
else
  CODE=$(( ASC_MAX + 1 ))
fi

echo "version_name=$NAME" >> "$GITHUB_OUTPUT"
echo "version_code=$CODE" >> "$GITHUB_OUTPUT"
SHORT_SHA="${GITHUB_SHA:0:7}"
TS_UTC="$(date -u +'%Y-%m-%dT%H:%M:%SZ')"
{
  echo "## iOS build version"
  echo ""
  echo "| Field | Value |"
  echo "| --- | --- |"
  echo "| Marketing version | \`${NAME}\` |"
  echo "| Build number (CFBundleVersion) | \`${CODE}\` |"
  echo "| pubspec | \`${RAW}\` |"
  echo "| ASC max (uploaded) | \`${ASC_MAX}\` |"
  echo "| Run number (metadata) | \`${RUN_NUMBER}\` |"
  echo "| Build number offset | \`${VERSION_CODE_OFFSET}\` |"
  echo "| SHA | \`${SHORT_SHA}\` |"
  echo "| Bundle ID | \`${BUNDLE_ID:-}\` |"
  echo "| AM_ENV | \`${AM_ENV:-}\` |"
  echo "| Resolved at (UTC) | \`${TS_UTC}\` |"
} >> "$GITHUB_STEP_SUMMARY"
echo "::notice::iOS version ${NAME} (${CODE}) asc_max=${ASC_MAX} run=${RUN_NUMBER} offset=${VERSION_CODE_OFFSET} sha=${SHORT_SHA} env=${AM_ENV:-} @ ${TS_UTC}"
