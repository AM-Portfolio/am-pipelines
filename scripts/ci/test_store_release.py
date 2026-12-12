"""Contract checks for store release requests; no store credentials required."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

CI_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(CI_DIR))
sys.path.insert(0, str(CI_DIR.parents[1] / ".github" / "workflows" / "ios"))

import _asc_max_version as asc_max  # noqa: E402
import _play_upload_bundle as play_upload  # noqa: E402
import appstore_submit as appstore  # noqa: E402
import testflight_wait_assign as testflight_wait  # noqa: E402


class PlayUploadTests(unittest.TestCase):
    def test_commit_omits_review_query_parameter(self) -> None:
        calls = []

        def request(method, url, token, data=None, content_type="application/json"):
            calls.append((method, url, data))
            if url.endswith("/edits"):
                return {"id": "edit-123"}
            if "/bundles?" in url:
                self.assertEqual(data, b"test-aab")
                return {"versionCode": 1411}
            return {}

        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "app-release.aab"
            bundle.write_bytes(b"test-aab")
            env = {
                "PACKAGE_NAME": "com.asrax.aminvestment",
                "TRACK": "internal",
                "EXPECTED_VERSION_CODE": "1411",
                "AAB_PATH": str(bundle),
            }
            with (
                patch.dict(os.environ, env),
                patch.object(play_upload, "_sa_json", return_value={}),
                patch.object(play_upload, "_access_token", return_value="token"),
                patch.object(play_upload, "_request", side_effect=request),
            ):
                play_upload.main()

        self.assertEqual([call[0] for call in calls], ["POST", "POST", "PUT", "POST"])
        commit_url = calls[-1][1]
        self.assertTrue(commit_url.endswith("/edits/edit-123:commit"))
        self.assertNotIn("?", commit_url)
        self.assertEqual(
            json.loads(calls[2][2]),
            {
                "track": "internal",
                "releases": [{"versionCodes": ["1411"], "status": "completed"}],
            },
        )

    def test_artifact_reuse_accepts_play_version_code(self) -> None:
        calls = []

        def request(method, url, token, data=None, content_type="application/json"):
            calls.append((method, url))
            if url.endswith("/edits"):
                return {"id": "edit-456"}
            if "/bundles?" in url:
                return {"versionCode": 2222}
            return {}

        with tempfile.TemporaryDirectory() as directory:
            bundle = Path(directory) / "app-release.aab"
            bundle.write_bytes(b"test-aab")
            env = {
                "PACKAGE_NAME": "com.asrax.aminvestment",
                "TRACK": "production",
                "EXPECTED_VERSION_CODE": "",
                "AAB_PATH": str(bundle),
            }
            with (
                patch.dict(os.environ, env),
                patch.object(play_upload, "_sa_json", return_value={}),
                patch.object(play_upload, "_access_token", return_value="token"),
                patch.object(play_upload, "_request", side_effect=request),
            ):
                play_upload.main()

        self.assertEqual(calls[-1][0], "POST")
        self.assertTrue(calls[-1][1].endswith("/edits/edit-456:commit"))
        self.assertNotIn("?", calls[-1][1])


class AppStoreSubmitTests(unittest.TestCase):
    def test_unresolved_submission_stops_before_attaching_build(self) -> None:
        calls = []

        def api(method, url, token, data=None):
            calls.append((method, url))
            if "/v1/apps?" in url:
                return 200, {"data": [{"id": "app-id"}]}
            if "/v1/builds?" in url:
                return 200, {
                    "data": [
                        {"id": "build-id", "attributes": {"processingState": "VALID"}}
                    ]
                }
            if "/appStoreVersions?" in url:
                return 200, {"data": [{"id": "version-id"}]}
            if "/reviewSubmissions?" in url:
                return 200, {
                    "data": [
                        {
                            "id": "rejected-id",
                            "attributes": {"state": "UNRESOLVED_ISSUES"},
                        }
                    ]
                }
            self.fail(f"Unexpected request: {method} {url}")

        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "AuthKey_TEST.p8"
            key.write_text("test", encoding="utf-8")
            env = {
                "APP_STORE_CONNECT_API_KEY_ID": "TEST",
                "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
                "BUNDLE_ID": "com.asrax.aminvestment",
                "VERSION_CODE": "1411",
                "VERSION_NAME": "2.0.2",
            }
            with (
                patch.dict(os.environ, env),
                patch.object(appstore, "p8_path_for_key", return_value=key),
                patch.object(appstore, "mint_jwt", return_value="token"),
                patch.object(appstore, "api", side_effect=api),
                contextlib.redirect_stderr(io.StringIO()),
            ):
                self.assertEqual(appstore.main(), 1)

        self.assertEqual([method for method, _ in calls], ["GET"] * 3)

    def test_ready_submission_attaches_and_submits_build(self) -> None:
        calls = []

        def api(method, url, token, data=None):
            calls.append((method, url))
            if "/v1/apps?" in url:
                return 200, {"data": [{"id": "app-id"}]}
            if "/v1/builds?" in url:
                return 200, {
                    "data": [
                        {"id": "build-id", "attributes": {"processingState": "VALID"}}
                    ]
                }
            if "/reviewSubmissions?" in url:
                return 200, {
                    "data": [
                        {"id": "draft-id", "attributes": {"state": "READY_FOR_REVIEW"}}
                    ]
                }
            if "/appStoreVersions?" in url:
                return 200, {"data": [{"id": "version-id"}]}
            if method == "PATCH" and "/relationships/build" in url:
                return 204, {}
            if method == "POST" and "/reviewSubmissionItems" in url:
                return 201, {"data": {"id": "item-id"}}
            if method == "PATCH" and "/reviewSubmissions/draft-id" in url:
                return 200, {"data": {"attributes": {"state": "WAITING_FOR_REVIEW"}}}
            if method == "GET" and "/appStoreVersions/version-id" in url:
                return 200, {
                    "data": {"attributes": {"appStoreState": "WAITING_FOR_REVIEW"}}
                }
            self.fail(f"Unexpected request: {method} {url}")

        with tempfile.TemporaryDirectory() as directory:
            key = Path(directory) / "AuthKey_TEST.p8"
            key.write_text("test", encoding="utf-8")
            env = {
                "APP_STORE_CONNECT_API_KEY_ID": "TEST",
                "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
                "BUNDLE_ID": "com.asrax.aminvestment",
                "VERSION_CODE": "1411",
                "VERSION_NAME": "2.0.2",
            }
            with (
                patch.dict(os.environ, env),
                patch.object(appstore, "p8_path_for_key", return_value=key),
                patch.object(appstore, "mint_jwt", return_value="token"),
                patch.object(appstore, "api", side_effect=api),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                self.assertEqual(appstore.main(), 0)

        self.assertEqual(
            [method for method, _ in calls],
            ["GET", "GET", "GET", "GET", "PATCH", "POST", "PATCH", "GET"],
        )


class AscNextBuildTests(unittest.TestCase):
    def _env(self, channel: str) -> dict[str, str]:
        return {
            "APP_STORE_CONNECT_API_KEY_ID": "TEST",
            "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
            "APP_STORE_CONNECT_API_KEY_BASE64": "dGVzdA==",
            "BUNDLE_ID": "com.asrax.aminvestment",
            "ASC_CHANNEL": channel,
        }

    def test_upload_channel_uses_highest_build_on_any_page_and_state(self) -> None:
        calls = []

        def api(method, url, token, data=None):
            calls.append(url)
            if "/v1/apps?" in url:
                return 200, {"data": [{"id": "app-id"}]}
            if "cursor=page2" in url:
                return 200, {
                    "data": [
                        {
                            "id": "processing",
                            "attributes": {
                                "version": "1426",
                                "processingState": "PROCESSING",
                            },
                            "relationships": {
                                "preReleaseVersion": {"data": {"id": "pr-2"}}
                            },
                        }
                    ],
                    "included": [
                        {
                            "type": "preReleaseVersions",
                            "id": "pr-2",
                            "attributes": {"version": "2.0.3"},
                        }
                    ],
                    "links": {},
                }
            if "/v1/builds?" in url:
                return 200, {
                    "data": [
                        {
                            "id": "ready",
                            "attributes": {
                                "version": "1400",
                                "processingState": "VALID",
                            },
                            "relationships": {
                                "preReleaseVersion": {"data": {"id": "pr-1"}}
                            },
                        }
                    ],
                    "included": [
                        {
                            "type": "preReleaseVersions",
                            "id": "pr-1",
                            "attributes": {"version": "2.0.2"},
                        }
                    ],
                    "links": {
                        "next": "https://api.appstoreconnect.apple.com/v1/builds?cursor=page2"
                    },
                }
            self.fail(f"Unexpected request: {method} {url}")

        stdout = io.StringIO()
        with (
            patch.dict(os.environ, self._env("upload"), clear=False),
            patch.object(asc_max, "mint_jwt", return_value="token"),
            patch.object(asc_max, "api", side_effect=api),
            contextlib.redirect_stdout(stdout),
        ):
            asc_max.main()

        output = stdout.getvalue()
        self.assertIn("ASC_MAX=1426", output)
        self.assertIn("ASC_NAME=2.0.3", output)
        self.assertIn("NEXT=1427", output)
        self.assertIn("ASC_SOURCE=upload", output)
        self.assertEqual(len([url for url in calls if "/v1/builds" in url]), 2)

    def test_upload_lookup_failure_exits(self) -> None:
        def api(method, url, token, data=None):
            if "/v1/apps?" in url:
                return 200, {"data": [{"id": "app-id"}]}
            return 503, {}

        stdout = io.StringIO()
        with (
            patch.dict(os.environ, self._env("upload"), clear=False),
            patch.object(asc_max, "mint_jwt", return_value="token"),
            patch.object(asc_max, "api", side_effect=api),
            contextlib.redirect_stdout(stdout),
        ):
            with self.assertRaises(SystemExit) as raised:
                asc_max.main()

        self.assertEqual(raised.exception.code, 1)
        self.assertIn("ASC_MAX=0", stdout.getvalue())

    def test_production_channel_still_pins_live_app_store_build(self) -> None:
        def api(method, url, token, data=None):
            if "/v1/apps?" in url:
                return 200, {"data": [{"id": "app-id"}]}
            if "/appStoreVersions?" in url:
                return 200, {
                    "data": [
                        {
                            "id": "version-id",
                            "attributes": {
                                "appStoreState": "READY_FOR_SALE",
                                "versionString": "2.0.2",
                            },
                        }
                    ]
                }
            if url.endswith("/appStoreVersions/version-id/build"):
                return 200, {"data": {"id": "store-build"}}
            if url.endswith("/v1/builds/store-build"):
                return 200, {"data": {"attributes": {"version": "1400"}}}
            if "/v1/builds?" in url:
                self.fail("production channel must not scan TestFlight builds")
            self.fail(f"Unexpected request: {method} {url}")

        stdout = io.StringIO()
        with (
            patch.dict(os.environ, self._env("production"), clear=False),
            patch.object(asc_max, "mint_jwt", return_value="token"),
            patch.object(asc_max, "api", side_effect=api),
            contextlib.redirect_stdout(stdout),
        ):
            asc_max.main()

        output = stdout.getvalue()
        self.assertIn("ASC_MAX=1400", output)
        self.assertIn("ASC_SOURCE=app_store", output)

    def test_duplicate_upload_does_not_assign_old_testflight_build(self) -> None:
        env = {
            "APP_STORE_CONNECT_API_KEY_ID": "TEST",
            "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
            "BUNDLE_ID": "com.asrax.aminvestment",
            "VERSION_CODE": "1426",
            "UPLOAD_STATUS": "already_on_asc",
        }
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, env, clear=False),
            patch.object(testflight_wait, "api") as api,
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(testflight_wait.main(), 1)

        api.assert_not_called()
        self.assertIn("did not upload a new IPA", stderr.getvalue())

    def _bash(self) -> str:
        found = shutil.which("bash")
        if found:
            return found
        git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
        if git_bash.is_file():
            return str(git_bash)
        self.skipTest("bash is required for the iOS upload scripts")

    def test_resolve_version_takes_next_number_after_uploaded_max(self) -> None:
        bash = self._bash()
        script = (
            CI_DIR.parents[1] / ".github" / "workflows" / "ios" / "resolve_version.sh"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "app"
            app.mkdir()
            (app / "pubspec.yaml").write_text("version: 2.0.3+414\n", encoding="utf-8")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            stub = bin_dir / "python3"
            stub.write_text(
                "#!/usr/bin/env bash\n"
                'echo "ASC_CHANNEL=${ASC_CHANNEL}"\n'
                "echo ASC_MAX=1426\n"
                "echo ASC_NAME=2.0.3\n",
                encoding="utf-8",
            )
            stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
            output = root / "github_output"
            summary = root / "summary"
            output.write_text("", encoding="utf-8")
            summary.write_text("", encoding="utf-8")
            env = os.environ.copy()
            env.update(
                {
                    "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(summary),
                    "GITHUB_SHA": "89440363abcdef",
                    "GITHUB_RUN_NUMBER": "712",
                    "VERSION_CODE_OFFSET": "712",
                    "BUNDLE_ID": "com.asrax.aminvestment",
                    "APP_STORE_CONNECT_API_KEY_ID": "TEST",
                    "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
                    "ASC_CHANNEL": "production",
                    "AM_ENV": "prod",
                }
            )
            result = subprocess.run(
                [bash, str(script)],
                cwd=app,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
            written = output.read_text(encoding="utf-8")
            self.assertIn("version_code=1427", written)
            self.assertIn("ASC_CHANNEL=upload", result.stdout)

    def test_resolve_version_stops_when_upload_lookup_fails(self) -> None:
        bash = self._bash()
        script = (
            CI_DIR.parents[1] / ".github" / "workflows" / "ios" / "resolve_version.sh"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            app = root / "app"
            app.mkdir()
            (app / "pubspec.yaml").write_text("version: 2.0.3+414\n", encoding="utf-8")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            stub = bin_dir / "python3"
            stub.write_text(
                "#!/usr/bin/env bash\necho ASC_MAX=0\necho ASC_NAME=\nexit 1\n",
                encoding="utf-8",
            )
            stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
            output = root / "github_output"
            summary = root / "summary"
            output.write_text("", encoding="utf-8")
            summary.write_text("", encoding="utf-8")
            env = os.environ.copy()
            env.update(
                {
                    "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(summary),
                    "GITHUB_SHA": "89440363abcdef",
                    "VERSION_CODE_OFFSET": "712",
                    "BUNDLE_ID": "com.asrax.aminvestment",
                    "APP_STORE_CONNECT_API_KEY_ID": "TEST",
                    "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
                    "ASC_CHANNEL": "production",
                }
            )
            result = subprocess.run(
                [bash, str(script)],
                cwd=app,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(output.read_text(encoding="utf-8"), "")
            self.assertIn(
                "Could not read the highest App Store Connect build number",
                result.stdout,
            )

    def test_testflight_duplicate_upload_fails(self) -> None:
        bash = self._bash()
        script = (
            CI_DIR.parents[1] / ".github" / "workflows" / "ios" / "altool_upload.sh"
        )
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            ipa_dir = root / "ios-out"
            ipa_dir.mkdir()
            (ipa_dir / "app.ipa").write_bytes(b"ipa")
            keys = root / "private_keys"
            keys.mkdir()
            (keys / "AuthKey_TEST.p8").write_text("test", encoding="utf-8")
            bin_dir = root / "bin"
            bin_dir.mkdir()
            xcrun = bin_dir / "xcrun"
            xcrun.write_text(
                "#!/usr/bin/env bash\n"
                "echo 'ERROR: The provided entity includes an attribute with a value that has already been used'\n"
                "exit 1\n",
                encoding="utf-8",
            )
            xcrun.chmod(xcrun.stat().st_mode | stat.S_IEXEC)
            output = root / "github_output"
            summary = root / "summary"
            output.write_text("", encoding="utf-8")
            summary.write_text("", encoding="utf-8")
            env = os.environ.copy()
            env.update(
                {
                    "PATH": str(bin_dir) + os.pathsep + env.get("PATH", ""),
                    "GITHUB_OUTPUT": str(output),
                    "GITHUB_STEP_SUMMARY": str(summary),
                    "IPA_DIR": str(ipa_dir),
                    "UPLOAD_MODE": "testflight",
                    "APP_STORE_CONNECT_API_KEY_ID": "TEST",
                    "APP_STORE_CONNECT_API_ISSUER_ID": "issuer",
                    "VERSION_NAME": "2.0.3",
                    "VERSION_CODE": "1426",
                    "HOME": str(root),
                }
            )
            result = subprocess.run(
                [bash, str(script)],
                cwd=root,
                env=env,
                check=False,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn(
                "upload_status=already_on_asc", output.read_text(encoding="utf-8")
            )
            self.assertIn("already on App Store Connect", result.stdout)


if __name__ == "__main__":
    unittest.main()
