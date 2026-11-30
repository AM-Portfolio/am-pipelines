#!/usr/bin/env bash
# Dispatch am-gitops set-image-tag.yml with retry on GitHub API rate-limit (403/429).
# Contabo Approve / am deploy pin path — shared by argo-pin-then-sync and argo-pin-and-wait.
#
# Usage: gh-dispatch-set-image-tag.sh <service> <env> <tag>
# Env: GH_TOKEN (required). Optional: SET_IMAGE_TAG_DISPATCH_ATTEMPTS (default 5).
set -euo pipefail

SVC="${1:?usage: gh-dispatch-set-image-tag.sh <service> <env> <tag>}"
ENV="${2:?}"
TAG="${3:?}"
MAX_ATTEMPTS="${SET_IMAGE_TAG_DISPATCH_ATTEMPTS:-5}"
REPO="${SET_IMAGE_TAG_REPO:-AM-Portfolio/am-gitops}"

if [[ -z "${GH_TOKEN:-}${GITHUB_TOKEN:-}" ]]; then
  echo "::error::GH_TOKEN required to dispatch set-image-tag"
  exit 1
fi
export GH_TOKEN="${GH_TOKEN:-$GITHUB_TOKEN}"

attempt=1
while (( attempt <= MAX_ATTEMPTS )); do
  out=""
  ec=0
  set +e
  out=$(gh workflow run set-image-tag.yml -R "$REPO" \
    -f "service=${SVC}" -f "env=${ENV}" -f "tag=${TAG}" 2>&1)
  ec=$?
  set -e
  if (( ec == 0 )); then
    if [[ -n "$out" ]]; then
      echo "$out"
    fi
    echo "Dispatched set-image-tag service=${SVC} env=${ENV} tag=${TAG} (attempt ${attempt})"
    exit 0
  fi
  if echo "$out" | grep -qiE 'rate limit|API rate limit exceeded|HTTP 403|HTTP 429|secondary rate limit'; then
    if (( attempt >= MAX_ATTEMPTS )); then
      echo "::error::set-image-tag dispatch failed after ${MAX_ATTEMPTS} rate-limit retries"
      echo "$out"
      exit 1
    fi
    sleep_s=$((30 * attempt))
    echo "::warning::set-image-tag dispatch rate-limited (attempt ${attempt}/${MAX_ATTEMPTS}) — sleep ${sleep_s}s"
    echo "$out"
    sleep "$sleep_s"
    attempt=$((attempt + 1))
    continue
  fi
  echo "::error::set-image-tag dispatch failed"
  echo "$out"
  exit 1
done

echo "::error::set-image-tag dispatch failed after ${MAX_ATTEMPTS} attempts"
exit 1
