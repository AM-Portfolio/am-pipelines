#!/usr/bin/env python3
"""Print PLAY_MAX versionCode for a Play package.

Uses PLAY_STORE_SERVICE_ACCOUNT_JSON or GCLOUD_SERVICE_ACCOUNT_CREDENTIALS
(raw or base64-wrapped Play API service-account JSON).

Env:
  PACKAGE_NAME — default com.asrax.aminvestment
  PLAY_CHANNEL / ASC_CHANNEL — optional ``internal``|``production``.
    When set, only that Play track is considered (sync).
    When unset, max across all tracks + bundles (dense CI floor).
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request

PACKAGE = os.environ.get("PACKAGE_NAME", "com.asrax.aminvestment")

# Play track names for policy sync (Android Publisher API).
_CHANNEL_TRACK = {
    "internal": "internal",
    "production": "production",
}

# Releases that are live or rolling out (skip draft/halted).
_ACTIVE_STATUS = {"completed", "inProgress"}


def main() -> None:
    try:
        import jwt  # PyJWT
    except ImportError:
        subprocess.check_call(
            [sys.executable, "-m", "pip", "install", "PyJWT", "cryptography", "-q"]
        )
        import jwt

    raw = (
        os.environ.get("PLAY_STORE_SERVICE_ACCOUNT_JSON")
        or os.environ.get("GCLOUD_SERVICE_ACCOUNT_CREDENTIALS")
        or ""
    ).strip()
    if not raw:
        print("PLAY_MAX=0")
        print("PLAY_NAME=")
        print("NEXT=1")
        print("warn=no_play_credentials")
        return

    channel = (
        os.environ.get("PLAY_CHANNEL")
        or os.environ.get("ASC_CHANNEL")
        or ""
    ).strip().lower()
    track_filter = _CHANNEL_TRACK.get(channel)

    try:
        sa = json.loads(raw)
    except json.JSONDecodeError:
        sa = json.loads(base64.b64decode(raw).decode("utf-8"))

    now = int(__import__("time").time())
    assertion = jwt.encode(
        {
            "iss": sa["client_email"],
            "scope": "https://www.googleapis.com/auth/androidpublisher",
            "aud": "https://oauth2.googleapis.com/token",
            "iat": now,
            "exp": now + 3500,
        },
        sa["private_key"],
        algorithm="RS256",
    )
    if isinstance(assertion, bytes):
        assertion = assertion.decode()

    token_body = urllib.parse.urlencode(
        {
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }
    ).encode()
    tok_req = urllib.request.Request(
        "https://oauth2.googleapis.com/token",
        data=token_body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    with urllib.request.urlopen(tok_req) as resp:
        access = json.load(resp)["access_token"]

    def api(method: str, path: str, data: bytes | None = None):
        url = f"https://androidpublisher.googleapis.com/androidpublisher/v3{path}"
        req = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {access}",
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
        )
        try:
            with urllib.request.urlopen(req) as r:
                body = r.read().decode()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as e:
            err = e.read().decode()
            raise SystemExit(f"Play API {method} {path} -> {e.code}: {err}") from e

    edit = api("POST", f"/applications/{PACKAGE}/edits", data=b"{}")
    edit_id = edit["id"]
    print(f"edit_id={edit_id}")
    if track_filter:
        print(f"play_channel={channel}")
        print(f"play_track={track_filter}")

    # (versionCode, marketing_name)
    candidates: list[tuple[int, str]] = []
    try:
        tracks = api("GET", f"/applications/{PACKAGE}/edits/{edit_id}/tracks")
        for track in tracks.get("tracks") or []:
            tname = track.get("track")
            if track_filter and tname != track_filter:
                continue
            for rel in track.get("releases") or []:
                status = (rel.get("status") or "").strip()
                # When filtering for sync, only active rollouts; CI floor keeps all.
                if track_filter and status and status not in _ACTIVE_STATUS:
                    continue
                name = (rel.get("name") or "").strip()
                for vc in rel.get("versionCodes") or []:
                    try:
                        n = int(vc)
                    except Exception:
                        continue
                    candidates.append((n, name))
                    print(
                        json.dumps(
                            {
                                "track": tname,
                                "status": status,
                                "versionCode": n,
                                "name": name,
                            }
                        )
                    )

        # Bundles inflate the dense CI floor only (no track). Skip when syncing a channel.
        if not track_filter:
            bundles = api("GET", f"/applications/{PACKAGE}/edits/{edit_id}/bundles")
            for b in bundles.get("bundles") or []:
                try:
                    n = int(b.get("versionCode"))
                except Exception:
                    continue
                candidates.append((n, ""))
                print(json.dumps({"bundle": n, "sha1": b.get("sha1")}))
    finally:
        try:
            api("DELETE", f"/applications/{PACKAGE}/edits/{edit_id}")
        except SystemExit:
            pass

    if not candidates:
        print("PLAY_MAX=0")
        print("PLAY_NAME=")
        print("NEXT=1")
        if track_filter:
            print(f"warn=no_releases_on_track_{track_filter}")
        return

    play_max, play_name = max(candidates, key=lambda x: x[0])
    # Prefer marketing name from the winning release; else leave empty for caller.
    if not play_name:
        # If another entry shares the max code and has a name, use it.
        for code, name in candidates:
            if code == play_max and name:
                play_name = name
                break

    print(f"PLAY_MAX={play_max}")
    print(f"PLAY_NAME={play_name}")
    print(f"NEXT={play_max + 1}")


if __name__ == "__main__":
    main()
