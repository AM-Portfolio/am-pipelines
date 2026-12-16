#!/usr/bin/env python3
"""PUT latest mobile update policy to user-platform (monotonic bot write).

Env:
  POLICY_API_BASES — comma-separated bases (e.g. https://am.asrax.in)
  SERVICE_TOKEN — default bearer for PUT (fallback)
  SERVICE_TOKEN_PROD / SERVICE_TOKEN_PREPROD / SERVICE_TOKEN_DEV —
      optional per-env tokens (Vault SERVICE_TOKEN differs by env)
  PLATFORM — android|ios
  CHANNEL — production|internal
  VERSION_NAME, VERSION_CODE
  STORE_URL — required non-empty
  DRY_RUN — 1/true to skip write
  CF_ACCESS_CLIENT_ID / CF_ACCESS_CLIENT_SECRET — optional Cloudflare Access
  PUT_RETRIES — default 3
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request


def _truthy(v: str | None) -> bool:
    return (v or "").strip().lower() in {"1", "true", "yes", "y"}


def _token_for_base(base: str, default: str) -> str:
    """Pick Vault-matching token for this API host."""
    host = base.lower()
    prod = (os.environ.get("SERVICE_TOKEN_PROD") or "").strip()
    preprod = (os.environ.get("SERVICE_TOKEN_PREPROD") or "").strip()
    dig = (os.environ.get("SERVICE_TOKEN_DEV") or "").strip()
    if "am-preprod." in host or "preprod" in host:
        return preprod or default
    if "am-dev." in host or host.endswith("//localhost") or ":8" in host:
        return dig or default
    if "am.asrax.in" in host:
        return prod or default
    return default


def main() -> int:
    bases = [
        b.strip().rstrip("/")
        for b in (os.environ.get("POLICY_API_BASES") or "").split(",")
        if b.strip()
    ]
    default_token = (os.environ.get("SERVICE_TOKEN") or "").strip()
    platform = (os.environ.get("PLATFORM") or "").strip()
    channel = (os.environ.get("CHANNEL") or "").strip()
    version_name = (os.environ.get("VERSION_NAME") or "").strip()
    version_code = (os.environ.get("VERSION_CODE") or "").strip()
    store_url = (os.environ.get("STORE_URL") or "").strip()
    dry_run = _truthy(os.environ.get("DRY_RUN"))
    retries = int(os.environ.get("PUT_RETRIES") or "3")

    if not bases:
        print("::error::POLICY_API_BASES required", file=sys.stderr)
        return 2
    if not platform or not channel:
        print("::error::PLATFORM and CHANNEL required", file=sys.stderr)
        return 2
    if not version_name or not version_code.isdigit():
        print("::error::VERSION_NAME and numeric VERSION_CODE required", file=sys.stderr)
        return 2
    if not store_url:
        print("::error::STORE_URL required", file=sys.stderr)
        return 2
    if not dry_run:
        has_any = default_token or any(
            (os.environ.get(k) or "").strip()
            for k in (
                "SERVICE_TOKEN_PROD",
                "SERVICE_TOKEN_PREPROD",
                "SERVICE_TOKEN_DEV",
            )
        )
        if not has_any:
            print(
                "::error::SERVICE_TOKEN (or per-env SERVICE_TOKEN_*) required "
                "unless DRY_RUN",
                file=sys.stderr,
            )
            return 2

    body = {
        "platform": platform,
        "channel": channel,
        "latest_version": version_name,
        "latest_build": int(version_code),
        "store_url": store_url,
    }
    payload = json.dumps(body).encode()
    print(f"payload={json.dumps(body)}")

    if dry_run:
        print(f"DRY_RUN=1 would PUT to: {bases}")
        return 0

    cf_id = (os.environ.get("CF_ACCESS_CLIENT_ID") or "").strip()
    cf_secret = (os.environ.get("CF_ACCESS_CLIENT_SECRET") or "").strip()

    succeeded = 0
    failed = 0
    for base in bases:
        token = _token_for_base(base, default_token)
        if not token:
            print(
                f"::error::No SERVICE_TOKEN for base {base}",
                file=sys.stderr,
            )
            failed += 1
            continue
        url = f"{base}/v1/user-platform/mobile/update-policy/latest"
        last_err = ""
        last_code = 0
        ok = False
        for attempt in range(1, retries + 1):
            headers = {
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
                "Accept": "application/json",
                # Cloudflare Bot Fight Mode bans the default urllib user-agent
                # (Error 1010). Identify as our sync bot instead.
                "User-Agent": "am-pipelines-mobile-update-sync/1.0 (+https://github.com/AM-Portfolio/am-pipelines)",
            }
            if cf_id and cf_secret:
                headers["CF-Access-Client-Id"] = cf_id
                headers["CF-Access-Client-Secret"] = cf_secret
            req = urllib.request.Request(
                url, data=payload, method="PUT", headers=headers
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    raw = resp.read().decode()
                    print(f"PUT {url} -> {resp.status} {raw[:500]}")
                    ok = True
                    break
            except urllib.error.HTTPError as e:
                last_code = e.code
                last_err = e.read().decode()
                # Endpoint not deployed yet on this env — skip without retry storm.
                if e.code == 404:
                    print(
                        f"::warning::PUT {url} -> 404 (route missing; skipping base)"
                    )
                    break
                print(
                    f"::warning::PUT {url} attempt {attempt}/{retries} -> {e.code}: {last_err[:300]}"
                )
            except Exception as e:  # noqa: BLE001
                last_err = str(e)
                print(
                    f"::warning::PUT {url} attempt {attempt}/{retries} failed: {last_err}"
                )
            time.sleep(min(2 ** attempt, 20))
        if ok:
            succeeded += 1
        elif last_code == 404:
            print(f"::notice::Skipped undeployed base {base}")
        else:
            print(f"::error::PUT failed for {url}: {last_err}", file=sys.stderr)
            failed += 1

    if succeeded == 0:
        print("::error::No POLICY_API_BASES accepted the PUT", file=sys.stderr)
        return 1
    if failed:
        print(
            f"::warning::Partial success: {succeeded} ok, {failed} failed",
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
