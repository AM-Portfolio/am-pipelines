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
        print("warn=missing_asc_credentials_or_bundle")
        return

    if not key_path:
        if not b64:
            print("ASC_MAX=0")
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
        print(f"warn=app_lookup_{code}")
        return
    app_id = apps["data"][0]["id"]

    nums: list[int] = []
    if channel == "internal":
        url = (
            f"https://api.appstoreconnect.apple.com/v1/builds"
            f"?filter[app]={app_id}&sort=-uploadedDate&limit=50"
        )
        code, builds = api("GET", url, token)
        for b in (builds.get("data") or []) if code == 200 else []:
            attrs = b.get("attributes") or {}
            state = (attrs.get("processingState") or "").upper()
            if state not in READY_INTERNAL and state != "VALID":
                continue
            try:
                nums.append(int(attrs.get("version") or 0))
            except Exception:
                continue
    else:
        url = (
            f"https://api.appstoreconnect.apple.com/v1/apps/{app_id}/appStoreVersions"
            f"?filter[appStoreState]=READY_FOR_SALE,READY_FOR_DISTRIBUTION&limit=20"
        )
        code, versions = api("GET", url, token)
        for v in (versions.get("data") or []) if code == 200 else []:
            state = ((v.get("attributes") or {}).get("appStoreState") or "").upper()
            if state not in READY_PRODUCTION:
                continue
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
            # included or follow build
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
                nums.append(int((build.get("data") or {}).get("attributes", {}).get("version") or 0))
            except Exception:
                continue

    asc_max = max(nums) if nums else 0
    print(f"ASC_MAX={asc_max}")
    print(f"NEXT={asc_max + 1}")


if __name__ == "__main__":
    main()
