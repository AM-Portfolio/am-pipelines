#!/usr/bin/env python3
"""Print ASC_MAX CFBundleVersion for READY App Store / TestFlight builds.

Env:
  APP_STORE_CONNECT_API_KEY_ID, APP_STORE_CONNECT_API_ISSUER_ID
  APP_STORE_CONNECT_API_KEY_BASE64 (or KEY_PATH to .p8)
  BUNDLE_ID
  ASC_CHANNEL — production|internal|upload (default production)
    upload: highest CFBundleVersion already on App Store Connect, including
    TestFlight builds. Use this when choosing the next upload number.
"""

from __future__ import annotations

import base64
import os
import sys
import tempfile
from pathlib import Path

# Allow import when run from scripts/ci
_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_ROOT / ".github" / "workflows" / "ios"))

from asc_client import api, mint_jwt  # noqa: E402


# Live / customer-facing App Store version states.
READY_PRODUCTION = {"READY_FOR_SALE", "READY_FOR_DISTRIBUTION"}
# Submitted / about-to-release — still a real production build pin.
PENDING_PRODUCTION = {
    "PENDING_APPLE_RELEASE",
    "PENDING_DEVELOPER_RELEASE",
    "PROCESSING_FOR_APP_STORE",
    "PREORDER_READY_FOR_SALE",
}
# TestFlight / beta builds that are processable
READY_INTERNAL = {"VALID", "READY_FOR_BETA_SUBMISSION", "READY_FOR_DISTRIBUTION"}


def _paged_builds(token: str, app_id: str) -> tuple[int, list[dict], list[dict]]:
    """Return every build page. A failed page is an error, not an empty list."""
    url = (
        f"https://api.appstoreconnect.apple.com/v1/builds"
        f"?filter[app]={app_id}&sort=-uploadedDate&limit=200"
        f"&include=preReleaseVersion"
    )
    rows: list[dict] = []
    included: list[dict] = []
    seen = 0
    while url:
        seen += 1
        if seen > 20:
            return 500, [], []
        code, builds = api("GET", url, token)
        if code != 200:
            return code, [], []
        rows.extend(builds.get("data") or [])
        included.extend(builds.get("included") or [])
        url = ((builds.get("links") or {}).get("next") or "").strip()
    return 200, rows, included


def _collect_uploaded_versions(token: str, app_id: str) -> list[tuple[int, str]] | None:
    """Every CFBundleVersion already accepted by App Store Connect.

    Apple rejects a reused build number even when that build is still processing
    or was later marked invalid, so this list is not limited to READY builds.
    """
    code, rows, included = _paged_builds(token, app_id)
    if code != 200:
        print(f"warn=builds_lookup_{code}")
        return None
    pr_names: dict[str, str] = {}
    for inc in included:
        if (inc.get("type") or "") != "preReleaseVersions":
            continue
        pr_names[inc.get("id", "")] = (
            (inc.get("attributes") or {}).get("version") or ""
        ).strip()
    candidates: list[tuple[int, str]] = []
    for build in rows:
        attrs = build.get("attributes") or {}
        try:
            n = int(attrs.get("version") or 0)
        except Exception:
            continue
        if n <= 0:
            continue
        pr_id = (
            ((build.get("relationships") or {}).get("preReleaseVersion") or {}).get(
                "data"
            )
            or {}
        ).get("id")
        candidates.append((n, pr_names.get(pr_id or "", "")))
    return candidates


def _collect_testflight(token: str, app_id: str) -> list[tuple[int, str]]:
    url = (
        f"https://api.appstoreconnect.apple.com/v1/builds"
        f"?filter[app]={app_id}&sort=-uploadedDate&limit=50"
        f"&include=preReleaseVersion"
    )
    code, builds = api("GET", url, token)
    candidates: list[tuple[int, str]] = []
    pr_names: dict[str, str] = {}
    for inc in builds.get("included") or [] if code == 200 else []:
        if (inc.get("type") or "") != "preReleaseVersions":
            continue
        pr_names[inc.get("id", "")] = (
            (inc.get("attributes") or {}).get("version") or ""
        ).strip()
    for b in (builds.get("data") or []) if code == 200 else []:
        attrs = b.get("attributes") or {}
        state = (attrs.get("processingState") or "").upper()
        if state not in READY_INTERNAL and state != "VALID":
            continue
        try:
            n = int(attrs.get("version") or 0)
        except Exception:
            continue
        pr_id = (
            ((b.get("relationships") or {}).get("preReleaseVersion") or {}).get("data")
            or {}
        ).get("id")
        mkt = pr_names.get(pr_id or "", "")
        candidates.append((n, mkt))
    return candidates


def _build_for_version(token: str, version_id: str) -> tuple[int, str] | None:
    bcode, brel = api(
        "GET",
        f"https://api.appstoreconnect.apple.com/v1/appStoreVersions/{version_id}/build",
        token,
    )
    if bcode != 200:
        return None
    data = brel.get("data")
    if not data:
        return None
    bid = data.get("id")
    if not bid:
        return None
    c2, build = api(
        "GET",
        f"https://api.appstoreconnect.apple.com/v1/builds/{bid}",
        token,
    )
    if c2 != 200:
        return None
    try:
        n = int((build.get("data") or {}).get("attributes", {}).get("version") or 0)
    except Exception:
        return None
    if n <= 0:
        return None
    return n, ""


def _collect_app_store(
    token: str, app_id: str
) -> tuple[list[tuple[int, str, str]], list[str]]:
    """Return (candidates as build, marketing, state), and all states seen."""
    url = (
        f"https://api.appstoreconnect.apple.com/v1/apps/{app_id}/appStoreVersions"
        f"?limit=50"
    )
    code, versions = api("GET", url, token)
    states_seen: list[str] = []
    preferred: list[tuple[int, str, str]] = []
    pending: list[tuple[int, str, str]] = []
    any_with_build: list[tuple[int, str, str]] = []
    if code != 200:
        print(f"warn=app_store_versions_{code}")
        return [], []
    for v in versions.get("data") or []:
        vattrs = v.get("attributes") or {}
        state = (vattrs.get("appStoreState") or "").upper()
        if state:
            states_seen.append(state)
        mkt = (vattrs.get("versionString") or "").strip()
        got = _build_for_version(token, v["id"])
        if not got:
            continue
        n, _ = got
        row = (n, mkt, state)
        any_with_build.append(row)
        if state in READY_PRODUCTION:
            preferred.append(row)
        elif state in PENDING_PRODUCTION:
            pending.append(row)
    if preferred:
        return preferred, states_seen
    if pending:
        return pending, states_seen
    return any_with_build, states_seen


def main() -> None:
    key_id = os.environ.get("APP_STORE_CONNECT_API_KEY_ID", "").strip()
    issuer = os.environ.get("APP_STORE_CONNECT_API_ISSUER_ID", "").strip()
    bundle = os.environ.get("BUNDLE_ID", "").strip()
    channel = (os.environ.get("ASC_CHANNEL") or "production").strip().lower()
    b64 = os.environ.get("APP_STORE_CONNECT_API_KEY_BASE64", "").strip()
    key_path = os.environ.get("KEY_PATH", "").strip()

    if not key_id or not issuer or not bundle:
        print("ASC_MAX=0")
        print("ASC_NAME=")
        print("warn=missing_asc_credentials_or_bundle")
        if channel == "upload":
            raise SystemExit(1)
        return

    if not key_path:
        if not b64:
            print("ASC_MAX=0")
            print("ASC_NAME=")
            print("warn=missing_asc_key")
            if channel == "upload":
                raise SystemExit(1)
            return
        raw = base64.b64decode(b64)
        tmp = tempfile.NamedTemporaryFile(suffix=".p8", delete=False)
        tmp.write(raw)
        tmp.close()
        key_path = tmp.name

    token = mint_jwt(key_id, issuer, Path(key_path))
    q = f"filter[bundleId]={bundle}&limit=1"
    code, apps = api("GET", f"https://api.appstoreconnect.apple.com/v1/apps?{q}", token)
    if code != 200 or not apps.get("data"):
        print("ASC_MAX=0")
        print("ASC_NAME=")
        print(f"warn=app_lookup_{code}")
        if channel == "upload":
            raise SystemExit(1)
        return
    app_id = apps["data"][0]["id"]

    candidates: list[tuple[int, str]] = []
    source = "app_store"
    if channel == "upload":
        uploaded = _collect_uploaded_versions(token, app_id)
        if uploaded is None:
            print("ASC_MAX=0")
            print("ASC_NAME=")
            raise SystemExit(1)
        candidates = uploaded
        source = "upload"
    elif channel == "internal":
        candidates = _collect_testflight(token, app_id)
        source = "testflight"
    else:
        rows, states = _collect_app_store(token, app_id)
        if rows:
            # Prefer READY, else PENDING, else any-with-build (already ordered).
            ready = [r for r in rows if r[2] in READY_PRODUCTION]
            pending = [r for r in rows if r[2] in PENDING_PRODUCTION]
            pool = ready or pending or rows
            if not ready and pending:
                print("warn=using_pending_app_store_state")
            elif not ready and not pending and rows:
                print(
                    "warn=using_non_ready_app_store_version;"
                    f"states={','.join(sorted(set(states)))}"
                )
            candidates = [(n, mkt) for n, mkt, _ in pool]
        if not candidates:
            # App not on App Store yet — fall back to TestFlight so prod sync
            # can still pin a real CFBundleVersion (operator can override via
            # source=explicit).
            tf = _collect_testflight(token, app_id)
            if tf:
                print(
                    "warn=fallback_testflight_no_ready_app_store;"
                    f"states={','.join(sorted(set(states))) or 'none'}"
                )
                candidates = tf
                source = "testflight_fallback"
            else:
                print(
                    "warn=no_app_store_or_testflight_builds;"
                    f"states={','.join(sorted(set(states))) or 'none'}"
                )

    if not candidates:
        print("ASC_MAX=0")
        print("ASC_NAME=")
        print("NEXT=1")
        return

    asc_max, asc_name = max(candidates, key=lambda x: x[0])
    if not asc_name:
        for code_n, name in candidates:
            if code_n == asc_max and name:
                asc_name = name
                break
    print(f"ASC_MAX={asc_max}")
    print(f"ASC_NAME={asc_name}")
    print(f"NEXT={asc_max + 1}")
    print(f"ASC_SOURCE={source}")


if __name__ == "__main__":
    main()
