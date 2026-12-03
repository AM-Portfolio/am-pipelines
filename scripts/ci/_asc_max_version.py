#!/usr/bin/env python3
"""Print ASC_MAX CFBundleVersion for READY App Store / TestFlight builds.

Env:
  APP_STORE_CONNECT_API_KEY_ID, APP_STORE_CONNECT_API_ISSUER_ID
  APP_STORE_CONNECT_API_KEY_BASE64 (or KEY_PATH to .p8)
  BUNDLE_ID
  ASC_CHANNEL — production|internal (default production)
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


READY_PRODUCTION = {"READY_FOR_SALE", "READY_FOR_DISTRIBUTION"}
# TestFlight / beta builds that are processable
READY_INTERNAL = {"VALID", "READY_FOR_BETA_SUBMISSION", "READY_FOR_DISTRIBUTION"}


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
        return

    if not key_path:
        if not b64:
            print("ASC_MAX=0")
            print("ASC_NAME=")
            print("warn=missing_asc_key")
            return
        raw = base64.b64decode(b64)
        tmp = tempfile.NamedTemporaryFile(suffix=".p8", delete=False)
        tmp.write(raw)
        tmp.close()
        key_path = tmp.name

    token = mint_jwt(key_id, issuer, Path(key_path))
    q = f"filter[bundleId]={bundle}&limit=1"
    code, apps = api(
        "GET", f"https://api.appstoreconnect.apple.com/v1/apps?{q}", token
    )
    if code != 200 or not apps.get("data"):
        print("ASC_MAX=0")
        print("ASC_NAME=")
        print(f"warn=app_lookup_{code}")
        return
    app_id = apps["data"][0]["id"]

    # (CFBundleVersion, marketing versionString when known)
    candidates: list[tuple[int, str]] = []
    if channel == "internal":
        url = (
            f"https://api.appstoreconnect.apple.com/v1/builds"
            f"?filter[app]={app_id}&sort=-uploadedDate&limit=50"
            f"&include=preReleaseVersion"
        )
        code, builds = api("GET", url, token)
        # Map included preReleaseVersion id -> version string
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
                ((b.get("relationships") or {}).get("preReleaseVersion") or {})
                .get("data")
                or {}
            ).get("id")
            mkt = pr_names.get(pr_id or "", "")
            candidates.append((n, mkt))
    else:
        url = (
            f"https://api.appstoreconnect.apple.com/v1/apps/{app_id}/appStoreVersions"
            f"?filter[appStoreState]=READY_FOR_SALE,READY_FOR_DISTRIBUTION&limit=20"
        )
        code, versions = api("GET", url, token)
        for v in (versions.get("data") or []) if code == 200 else []:
            vattrs = v.get("attributes") or {}
            state = (vattrs.get("appStoreState") or "").upper()
            if state not in READY_PRODUCTION:
                continue
            mkt = (vattrs.get("versionString") or "").strip()
            vid = v["id"]
            bcode, brel = api(
                "GET",
                f"https://api.appstoreconnect.apple.com/v1/appStoreVersions/{vid}/build",
                token,
            )
            if bcode != 200:
                continue
            data = brel.get("data")
            if not data:
                continue
            bid = data.get("id")
            if not bid:
                continue
            c2, build = api(
                "GET",
                f"https://api.appstoreconnect.apple.com/v1/builds/{bid}",
                token,
            )
            if c2 != 200:
                continue
            try:
                n = int(
                    (build.get("data") or {})
                    .get("attributes", {})
                    .get("version")
                    or 0
                )
            except Exception:
                continue
            candidates.append((n, mkt))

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


if __name__ == "__main__":
    main()
