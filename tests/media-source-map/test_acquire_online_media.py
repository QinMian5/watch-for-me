"""Drive acquire_online_media.py against a local HTTP server that behaves like a refusing CDN.

The server publishes an HTML page whose `<video>` points at a generated MP4, so yt-dlp's generic
extractor sees one format. Each test switches how the media path answers: plain GETs refused
with Range requests allowed, every request refused, a truncated file, or a missing page.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar

SCRIPT_PATH = (
    Path(__file__).resolve().parents[2]
    / "skills/media-shared/media-source-map/scripts/acquire_online_media.py"
)
SPEC = importlib.util.spec_from_file_location("acquire_online_media", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)

PAGE = (
    b"<html><head><title>Sample talk</title></head><body>"
    b'<video src="/media.mp4" type="video/mp4"></video></body></html>'
)


class CdnHandler(BaseHTTPRequestHandler):
    mode: ClassVar[str] = "range-only"
    media: ClassVar[bytes] = b""
    log: ClassVar[list[tuple[str, str | None]]] = []

    def log_message(self, format: str, *args: object) -> None:
        pass

    def do_GET(self) -> None:
        rng = self.headers.get("Range")
        CdnHandler.log.append((self.path, rng))
        if self.path.startswith("/watch"):
            if self.mode == "no-page":
                self.send_error(404)
                return
            self.reply(200, PAGE, "text/html")
            return
        if self.mode == "stall":
            time.sleep(20)
            return
        if self.mode == "refuse-all" or (rng is None and self.mode != "open"):
            self.send_response(567)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        data = self.media
        if rng is None:
            self.reply(200, data, "video/mp4")
            return
        first, _, last = rng.removeprefix("bytes=").partition("-")
        start, end = int(first), min(int(last) if last else len(data) - 1, len(data) - 1)
        self.send_response(206)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
        self.send_header("Content-Length", str(end - start + 1))
        self.end_headers()
        self.wfile.write(data[start : end + 1])

    def reply(self, status: int, body: bytes, kind: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@unittest.skipUnless(shutil.which("uvx"), "uvx supplies yt-dlp and static-ffmpeg")
class AcquisitionTests(unittest.TestCase):
    sample: ClassVar[bytes]
    server: ClassVar[ThreadingHTTPServer]

    @classmethod
    def setUpClass(cls) -> None:
        tools = MODULE.static_ffmpeg_paths()
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "sample.mp4"
            subprocess.run(
                [
                    tools["ffmpeg"],
                    "-v",
                    "error",
                    "-y",
                    "-f",
                    "lavfi",
                    "-i",
                    "testsrc=size=160x120:rate=10",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=frequency=440",
                    "-t",
                    "3",
                    "-c:v",
                    "libx264",
                    "-pix_fmt",
                    "yuv420p",
                    "-c:a",
                    "aac",
                    "-movflags",
                    "+faststart",
                    str(target),
                ],
                check=True,
            )
            cls.sample = target.read_bytes()
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), CdnHandler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        CdnHandler.mode = "range-only"
        CdnHandler.media = self.sample
        CdnHandler.log = []
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/watch"

    def acquire(self, *args: str) -> tuple[int, dict]:
        result = subprocess.run(
            [sys.executable, str(SCRIPT_PATH), *args, "--work-dir", str(self.work)],
            capture_output=True,
            text=True,
            timeout=600,
            check=False,
        )
        self.assertTrue(result.stdout.strip(), result.stderr)
        return result.returncode, json.loads(result.stdout.strip().splitlines()[-1])

    def metadata(self) -> Path:
        code, run = self.acquire("metadata", self.url, "--attempts", "anonymous")
        self.assertEqual(code, 0, run)
        return Path(run["path"])

    def media(self, attempts: str, *extra: str) -> tuple[int, dict]:
        source = self.metadata()
        return self.acquire(
            "media",
            self.url,
            "--attempts",
            attempts,
            "--format",
            "0",
            "--role",
            "visual",
            "--source-json",
            str(source),
            "--duration",
            "3",
            "--cookie-browser",
            f"chrome:{self.work / 'no-profile'}",
            *extra,
        )

    def outcomes(self, run: dict) -> list[tuple[str, str]]:
        return [(attempt["method"], attempt["outcome"]) for attempt in run["attempts"]]

    def test_refused_plain_get_recovers_with_range_requests(self) -> None:
        code, run = self.media("cookie,anonymous,anonymous-chunked")

        self.assertEqual(code, 0, run)
        self.assertEqual(
            self.outcomes(run),
            [
                ("cookie", "cookie_unavailable"),
                ("anonymous", "denied"),
                ("anonymous-chunked", "ok"),
            ],
        )
        self.assertEqual(run["attempts"][1]["http_status"], 567)
        self.assertEqual(run["checks"]["streams"], ["audio", "video"])
        self.assertTrue(run["checks"]["decoded"])
        self.assertTrue(Path(run["path"]).is_file())
        self.assertTrue(any(path == "/media.mp4" and rng for path, rng in CdnHandler.log))

    def test_unavailable_cookies_move_straight_to_the_next_attempt(self) -> None:
        code, run = self.media("cookie,anonymous-chunked")

        self.assertEqual(code, 0, run)
        self.assertEqual(
            self.outcomes(run), [("cookie", "cookie_unavailable"), ("anonymous-chunked", "ok")]
        )

    def test_exhausted_attempts_report_media_denied(self) -> None:
        CdnHandler.mode = "refuse-all"
        code, run = self.media("anonymous,anonymous-chunked")

        self.assertEqual(code, 1)
        self.assertEqual(run["failure"], "media_denied")
        self.assertEqual([attempt.get("http_status") for attempt in run["attempts"]], [567, 567])
        self.assertEqual(list(self.work.glob("visual.*")), [])

    def test_attempt_over_its_time_budget_is_stopped(self) -> None:
        CdnHandler.mode = "stall"
        begun = time.monotonic()
        code, run = self.media("anonymous-chunked", "--attempt-timeout", "4")

        self.assertEqual(code, 1)
        self.assertEqual(self.outcomes(run), [("anonymous-chunked", "timeout")])
        self.assertEqual(run["failure"], "media_denied")
        self.assertLess(time.monotonic() - begun, 18)
        self.assertEqual(list(self.work.glob("visual.*")), [])

    def test_partial_file_fails_verification(self) -> None:
        CdnHandler.media = self.sample[:20000]
        CdnHandler.mode = "open"
        code, run = self.media("anonymous")

        self.assertEqual(code, 1)
        self.assertEqual(run["failure"], "media_invalid")
        self.assertEqual(self.outcomes(run), [("anonymous", "invalid")])
        self.assertFalse(run["checks"]["decoded"])
        self.assertEqual(list(self.work.glob("visual.*")), [])

    def test_duration_mismatch_fails_verification(self) -> None:
        CdnHandler.mode = "open"
        source = self.metadata()
        code, run = self.acquire(
            "media",
            self.url,
            "--attempts",
            "anonymous",
            "--format",
            "0",
            "--role",
            "visual",
            "--source-json",
            str(source),
            "--duration",
            "60",
        )

        self.assertEqual(code, 1)
        self.assertEqual(run["failure"], "media_invalid")
        self.assertTrue(run["checks"]["duration_mismatch"])

    def test_login_required_metadata_stops_without_anonymous_requests(self) -> None:
        source = self.metadata()
        info = json.loads(source.read_text(encoding="utf-8"))
        info["availability"] = "premium_only"
        source.write_text(json.dumps(info), encoding="utf-8")
        CdnHandler.log = []
        code, run = self.acquire(
            "media",
            self.url,
            "--attempts",
            "cookie,anonymous-chunked",
            "--format",
            "0",
            "--role",
            "visual",
            "--source-json",
            str(source),
            "--cookie-browser",
            f"chrome:{self.work / 'no-profile'}",
        )

        self.assertEqual(code, 1)
        self.assertEqual(run["failure"], "login_required")
        self.assertEqual(self.outcomes(run), [("cookie", "cookie_unavailable")])
        self.assertFalse(any(path == "/media.mp4" for path, _ in CdnHandler.log))

    def test_missing_page_reports_metadata_failed(self) -> None:
        CdnHandler.mode = "no-page"
        code, run = self.acquire("metadata", self.url, "--attempts", "anonymous")

        self.assertEqual(code, 1)
        self.assertEqual(run["failure"], "metadata_failed")
        self.assertEqual(run["attempts"][0]["http_status"], 404)
        self.assertFalse((self.work / "source.json").exists())

    def test_record_accumulates_runs_without_media_urls(self) -> None:
        self.media("anonymous-chunked")
        record = json.loads((self.work / "acquisition.json").read_text(encoding="utf-8"))

        self.assertEqual([run["stage"] for run in record["runs"]], ["metadata", "media"])
        self.assertNotIn("media.mp4", json.dumps(record))


class VerifyTests(unittest.TestCase):
    def test_slow_probe_fails_verification_instead_of_raising(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            slow = Path(temporary) / "slow-probe"
            slow.write_text("#!/bin/sh\nsleep 5\n", encoding="utf-8")
            slow.chmod(0o755)
            media = Path(temporary) / "visual.mp4"
            media.write_bytes(b"x")

            ok, checks = MODULE.verify_media(
                media, {"ffprobe": str(slow), "ffmpeg": str(slow)}, {"video"}, None, 0.5
            )

        self.assertFalse(ok)
        self.assertEqual(checks, {"verify_timeout": "slow-probe over 0.5 s"})


class ExpectedStreamsTests(unittest.TestCase):
    def test_listed_format_declares_its_streams(self) -> None:
        info = {"formats": [{"format_id": "30032", "vcodec": "avc1", "acodec": "none"}]}

        self.assertEqual(MODULE.expected_streams(info, "30032", "audio"), {"video"})

    def test_top_level_single_format_declares_its_streams(self) -> None:
        info = {"format_id": "mp4", "vcodec": "avc1", "acodec": "mp4a.40.2"}

        self.assertEqual(MODULE.expected_streams(info, "mp4", "visual"), {"video", "audio"})

    def test_role_decides_when_metadata_is_silent(self) -> None:
        self.assertEqual(MODULE.expected_streams(None, "0", "visual"), {"video"})


class ClassifyTests(unittest.TestCase):
    def test_login_messages_stop_the_run(self) -> None:
        for message in (
            "ERROR: [BiliBili] BV1x: This video is for premium members only. Use --cookies",
            "ERROR: [BiliBili] BV1x: This video is only available for registered users. Use "
            "--cookies-from-browser or --cookies for the authentication.",
            "WARNING: Only preview format is available, you have to become a premium member",
        ):
            with self.subTest(message=message):
                self.assertEqual(MODULE.classify(message, "anonymous-chunked")[0], "login_required")

    def test_premium_format_hint_does_not_hide_a_cdn_refusal(self) -> None:
        stderr = (
            "[BiliBili] Format(s) 1080P 高码率 are missing; you have to become a premium member "
            "to download them. Use --cookies-from-browser or --cookies for the authentication.\n"
            "ERROR: unable to download video data: HTTP Error 403: Forbidden"
        )

        self.assertEqual(MODULE.classify(stderr, "anonymous")[:2], ("denied", 403))

    def test_cookie_store_failures_mean_no_cookies(self) -> None:
        for message in (
            "Extracting cookies from chrome\nExtracted 0 cookies from chrome (12 could not be "
            "decrypted)",
            "ERROR: failed to load cookies",
            "ERROR: [Errno 1] Operation not permitted: '/Users/x/Library/Cookies.db'",
        ):
            with self.subTest(message=message):
                self.assertEqual(MODULE.classify(message, "cookie")[0], "cookie_unavailable")

    def test_cdn_refusal_keeps_its_status_and_drops_signed_urls(self) -> None:
        outcome, status, detail = MODULE.classify(
            "ERROR: unable to download video data: HTTP Error 567: <none> "
            "https://upos-sz.bilivideo.com/x.m4s?deadline=1&upsig=SECRET",
            "cookie",
        )

        self.assertEqual((outcome, status), ("denied", 567))
        self.assertNotIn("SECRET", detail or "")


if __name__ == "__main__":
    unittest.main()
