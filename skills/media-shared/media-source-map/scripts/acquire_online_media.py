#!/usr/bin/env python3
"""Acquire one online source's metadata, a subtitle track, or a media format with yt-dlp.

A Platform Guide (or the generic online-video fragment) names the attempts and their order.
Stages: `title` (before the task workspace exists), `metadata`, `subtitle`, and `media`.
Each attempt is one yt-dlp run:

- `cookie`: with `--cookies-from-browser`, plain requests
- `anonymous`: no cookies, plain requests
- `anonymous-chunked`: no cookies, media fetched as HTTP Range requests of `--chunk-size`

The script runs the attempts in order until one succeeds. A missing browser profile, a cookie
store that cannot be read or decrypted, or zero extracted cookies makes a `cookie` attempt
`cookie_unavailable`, and the next attempt runs. A login requirement stops the run. A media
file counts only after ffprobe finds the streams its format declares, its duration matches the
metadata, and FFmpeg decodes every audio and video stream without error.

Each run is appended to `<work-dir>/acquisition.json` and printed as one JSON line. Records keep
the stage, format, attempt method, HTTP status, failure class, and timings. Cookie values, signed
media URLs, and yt-dlp's raw logs are never written.

Exit status: 0 on success, 1 when every attempt failed, 2 when a required tool is missing.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path

METHODS = ("cookie", "anonymous", "anonymous-chunked")
YT_DLP = ("uvx", "--from", "yt-dlp[default]", "yt-dlp", "--js-runtimes", "node")
STATIC_FFMPEG_PATHS = ("uvx", "--from", "static-ffmpeg", "static_ffmpeg_paths")
RECORD = "acquisition.json"
LOGIN_REQUIRED_STATUS = {"needs_auth", "premium_only", "subscriber_only"}

COOKIE_UNAVAILABLE = (
    re.compile(r"failed to load cookies", re.IGNORECASE),
    re.compile(r"could not find \S+ cookies database", re.IGNORECASE),
    re.compile(r"Extracted 0 cookies from", re.IGNORECASE),
    re.compile(r"Operation not permitted", re.IGNORECASE),
    re.compile(r"cannot decrypt v1\d cookies", re.IGNORECASE),
    re.compile(r"failed to read from keyring|could not find local state file", re.IGNORECASE),
)
LOGIN_REQUIRED = (
    re.compile(r"only available for registered users", re.IGNORECASE),
    re.compile(r"for premium members only", re.IGNORECASE),
    re.compile(r"Only preview format is available", re.IGNORECASE),
    re.compile(r"need to purchase", re.IGNORECASE),
    re.compile(r"Use --cookies-from-browser or --cookies for the authentication", re.IGNORECASE),
    re.compile(r"Use --cookies, --cookies-from-browser", re.IGNORECASE),
    re.compile(r"Sign in to confirm|members-only content", re.IGNORECASE),
)
PREVIEW_ONLY = re.compile(r"^WARNING: .*Only preview format is available.*$", re.MULTILINE)
HTTP_STATUS = re.compile(r"HTTP Error (\d{3})")
URL = re.compile(r"https?://\S+")
ERROR_LINE = re.compile(r"^ERROR: (.*)$", re.MULTILINE)


@dataclass
class Attempt:
    method: str
    outcome: str  # ok, cookie_unavailable, denied, login_required, invalid, error, timeout
    seconds: float
    http_status: int | None = None
    detail: str | None = None


@dataclass
class Run:
    stage: str
    url: str
    started_at: str
    outcome: str = "failed"
    failure: str | None = None
    format_id: str | None = None
    role: str | None = None
    language: str | None = None
    title: str | None = None
    path: str | None = None
    seconds: float = 0.0
    attempts: list[Attempt] = field(default_factory=list)
    checks: dict | None = None
    login_gate: str | None = None


class ToolMissing(Exception):
    pass


# ---------------------------------------------------------------- yt-dlp output


def scrub(text: str, limit: int = 300) -> str:
    """One line with URLs replaced, short enough for a record."""
    line = URL.sub("<url>", " ".join(text.split()))
    return line if len(line) <= limit else line[: limit - 1] + "…"


def classify(stderr: str, method: str) -> tuple[str, int | None, str | None]:
    """Map a failed yt-dlp run to an attempt outcome, HTTP status, and short detail."""
    errors = ERROR_LINE.findall(stderr)
    detail = scrub(errors[-1]) if errors else None
    if method == "cookie" and any(pattern.search(stderr) for pattern in COOKIE_UNAVAILABLE):
        return "cookie_unavailable", None, detail or "browser cookies could not be read"
    # Only errors and the preview warning count: yt-dlp also prints login hints for optional
    # premium formats while the free formats stay downloadable.
    login_text = "\n".join([*errors, *PREVIEW_ONLY.findall(stderr)])
    if any(pattern.search(login_text) for pattern in LOGIN_REQUIRED):
        return "login_required", None, detail
    statuses = HTTP_STATUS.findall("\n".join(errors) or stderr)
    if statuses:
        return "denied", int(statuses[-1]), detail
    return "error", None, detail


def cookies_unavailable(stderr: str) -> bool:
    return any(pattern.search(stderr) for pattern in COOKIE_UNAVAILABLE)


# ---------------------------------------------------------------- tools


def yt_dlp_command() -> list[str]:
    """The yt-dlp launcher; `WFM_YT_DLP` overrides it for tests and pinned installs."""
    override = os.environ.get("WFM_YT_DLP")
    return shlex.split(override) if override else list(YT_DLP)


def static_ffmpeg_paths() -> dict[str, str]:
    """Absolute FFmpeg and FFprobe paths from the cached static-ffmpeg build."""
    try:
        result = subprocess.run(
            STATIC_FFMPEG_PATHS, capture_output=True, text=True, timeout=600, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ToolMissing(f"static-ffmpeg could not be resolved: {exc}") from exc
    paths = dict(line.split("=", 1) for line in result.stdout.splitlines() if line.count("=") == 1)
    if result.returncode or not {"FFMPEG", "FFPROBE"} <= paths.keys():
        raise ToolMissing(f"static-ffmpeg could not be resolved: {scrub(result.stderr)}")
    for name in ("FFMPEG", "FFPROBE"):
        if not Path(paths[name]).is_file():
            raise ToolMissing(f"static-ffmpeg {name} is missing at {paths[name]}")
    return {"ffmpeg": paths["FFMPEG"], "ffprobe": paths["FFPROBE"]}


# ---------------------------------------------------------------- media checks


def expected_streams(info: dict | None, format_id: str, role: str) -> set[str]:
    """Streams the selected format declares; the role decides when metadata is silent."""
    wanted: set[str] = set()
    info = info or {}
    # Single-format extractors store the playable format at the top level.
    listed = info.get("formats") or ([info] if info.get("format_id") else [])
    formats = {fmt.get("format_id"): fmt for fmt in listed}
    for part in format_id.split("+"):
        fmt = formats.get(part)
        if fmt is None:
            continue
        if fmt.get("vcodec") not in (None, "none"):
            wanted.add("video")
        if fmt.get("acodec") not in (None, "none"):
            wanted.add("audio")
    return wanted or ({"video"} if role == "visual" else {"audio"})


def verify_media(
    path: Path, tools: dict[str, str], wanted: set[str], duration: float | None, timeout: float
) -> tuple[bool, dict]:
    """Probe streams and duration, then decode the audio and video streams completely.

    A probe or decode that outlasts the attempt budget fails verification like any other check.
    """
    try:
        return check_media(path, tools, wanted, duration, timeout)
    except subprocess.TimeoutExpired as exc:
        return False, {"verify_timeout": f"{Path(str(exc.cmd[0])).name} over {timeout:g} s"}


def check_media(
    path: Path, tools: dict[str, str], wanted: set[str], duration: float | None, timeout: float
) -> tuple[bool, dict]:
    probe = subprocess.run(
        [
            tools["ffprobe"],
            "-v",
            "error",
            "-show_format",
            "-show_streams",
            "-of",
            "json",
            str(path),
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    if probe.returncode:
        return False, {"probe": scrub(probe.stderr) or "ffprobe failed"}
    data = json.loads(probe.stdout or "{}")
    streams = data.get("streams") or []
    found = {
        stream.get("codec_type")
        for stream in streams
        if stream.get("codec_type") in ("audio", "video")
        and not (stream.get("disposition") or {}).get("attached_pic")
    }
    measured = float((data.get("format") or {}).get("duration") or 0) or None
    checks: dict = {"streams": sorted(found), "duration": measured}
    missing = wanted - found
    if missing:
        checks["missing_streams"] = sorted(missing)
        return False, checks
    if duration:
        checks["expected_duration"] = duration
        tolerance = max(1.0, duration * 0.005)
        if measured is None or abs(measured - duration) > tolerance:
            checks["duration_mismatch"] = True
            return False, checks
    decode = subprocess.run(
        [
            tools["ffmpeg"],
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-i",
            str(path),
            "-map",
            "0:v?",
            "-map",
            "0:a?",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )
    checks["decoded"] = decode.returncode == 0
    if decode.returncode:
        checks["decode_error"] = scrub(decode.stderr) or "decode failed"
        return False, checks
    return True, checks


# ---------------------------------------------------------------- attempts


def method_args(method: str, cookie_browser: str | None, chunk_size: str) -> list[str]:
    if method == "cookie":
        return ["--cookies-from-browser", cookie_browser or ""]
    if method == "anonymous-chunked":
        return ["--http-chunk-size", chunk_size]
    return []


def run_yt_dlp(args: list[str], timeout: float) -> tuple[int | None, str, str]:
    """Run yt-dlp in its own process group, so a timeout also stops the launcher's children."""
    process = subprocess.Popen(
        [*yt_dlp_command(), *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        _, stderr = process.communicate()
        return None, "", stderr
    return process.returncode, stdout, stderr


def common_args(options: argparse.Namespace) -> list[str]:
    return [
        "--ignore-config",
        "--no-cache-dir",
        "--no-playlist",
        "--verbose",
        "--no-progress",
        "--socket-timeout",
        str(options.socket_timeout),
        "--retries",
        str(options.retries),
        "--extractor-retries",
        "0",
    ]


def clear_outputs(work_dir: Path, stem: str) -> None:
    for leftover in work_dir.glob(f"{stem}.*"):
        if leftover.is_file():
            leftover.unlink()


def attempt_loop(
    options: argparse.Namespace,
    run: Run,
    stage_args: Callable[[str], list[str]],
    accept: Callable[[str], tuple[bool, str | None]],
) -> None:
    """Run each attempt; `stage_args` builds its yt-dlp arguments, `accept` judges success."""
    for method in options.attempts:
        begun = time.monotonic()
        if method == "cookie" and not options.cookie_browser:
            run.attempts.append(
                Attempt(method, "cookie_unavailable", 0.0, detail="no cookie browser configured")
            )
            continue
        args = [
            *common_args(options),
            *method_args(method, options.cookie_browser, options.chunk_size),
            *stage_args(method),
        ]
        code, stdout, stderr = run_yt_dlp(args, options.attempt_timeout)
        if code is None:
            run.attempts.append(
                Attempt(
                    method,
                    "timeout",
                    round(time.monotonic() - begun, 1),
                    detail=f"over {options.attempt_timeout:g} s",
                )
            )
            continue
        if code == 0:
            accepted, detail = accept(stdout)
            seconds = round(time.monotonic() - begun, 1)
            if accepted:
                note = None
                if method == "cookie" and cookies_unavailable(stderr):
                    note = "succeeded without browser cookies"
                run.attempts.append(Attempt(method, "ok", seconds, detail=note))
                run.outcome = "ok"
                return
            run.attempts.append(Attempt(method, "invalid", seconds, detail=detail))
            continue
        outcome, status, detail = classify(stderr, method)
        run.attempts.append(
            Attempt(method, outcome, round(time.monotonic() - begun, 1), status, detail)
        )
        if outcome == "login_required":
            return


def final_failure(run: Run) -> str:
    outcomes = [attempt.outcome for attempt in run.attempts]
    if "login_required" in outcomes or run.login_gate:
        return "login_required"
    if run.stage in ("title", "metadata"):
        return "metadata_failed"
    if run.stage == "subtitle":
        return "subtitle_failed"
    tried = [outcome for outcome in outcomes if outcome != "cookie_unavailable"]
    if tried and tried[-1] == "invalid":
        return "media_invalid"
    return "media_denied"


# ---------------------------------------------------------------- stages


def stage_title(options: argparse.Namespace, run: Run) -> None:
    def accept(stdout: str) -> tuple[bool, str | None]:
        title = stdout.strip().splitlines()[-1].strip() if stdout.strip() else ""
        if not title:
            return False, "yt-dlp printed no title"
        run.title = title
        return True, None

    attempt_loop(options, run, lambda _method: ["--print", "%(title)s", options.url], accept)


def stage_metadata(options: argparse.Namespace, run: Run) -> None:
    target = options.work_dir / "source.json"

    def accept(stdout: str) -> tuple[bool, str | None]:
        try:
            info = json.loads(stdout)
        except json.JSONDecodeError:
            return False, "metadata was not JSON"
        if not isinstance(info, dict) or not info.get("id"):
            return False, "metadata has no source ID"
        target.write_text(stdout, encoding="utf-8")
        run.path = str(target)
        return True, None

    attempt_loop(options, run, lambda _method: ["--dump-single-json", options.url], accept)


def stage_subtitle(options: argparse.Namespace, run: Run) -> None:
    flag = "--write-subs" if options.kind == "manual" else "--write-auto-subs"
    stem = "source"

    def args(_method: str) -> list[str]:
        clear_outputs(options.work_dir, f"{stem}.*.{options.language}")
        return [
            "--skip-download",
            flag,
            "--sub-langs",
            options.language,
            "--sub-format",
            "vtt/srt/best",
            "-o",
            str(options.work_dir / f"{stem}.%(id)s.%(ext)s"),
            options.url,
        ]

    def accept(_stdout: str) -> tuple[bool, str | None]:
        found = [
            path
            for path in options.work_dir.glob(f"{stem}.*.{options.language}.*")
            if path.is_file() and path.stat().st_size > 0
        ]
        if not found:
            return False, f"no non-empty {options.language} subtitle was written"
        run.path = str(found[0])
        return True, None

    attempt_loop(options, run, args, accept)


def stage_media(options: argparse.Namespace, run: Run, tools: dict[str, str]) -> None:
    info = None
    if options.source_json:
        info = json.loads(options.source_json.read_text(encoding="utf-8"))
    duration = options.duration or (info or {}).get("duration")
    wanted = expected_streams(info, options.format, options.role)
    stem = f"{options.role}.{options.format.replace('+', '-')}"
    if info and info.get("availability") in LOGIN_REQUIRED_STATUS:
        # The metadata says this source needs an account: anonymous requests cannot help.
        run.login_gate = f"availability is {info['availability']}"
        options.attempts = [method for method in options.attempts if method == "cookie"]

    def args(_method: str) -> list[str]:
        clear_outputs(options.work_dir, stem)
        return [
            "-f",
            options.format,
            "--no-continue",
            "--ffmpeg-location",
            str(Path(tools["ffmpeg"]).parent),
            "--print",
            "after_move:filepath",
            "-o",
            str(options.work_dir / f"{stem}.%(ext)s"),
            options.url,
        ]

    def accept(stdout: str) -> tuple[bool, str | None]:
        lines = [line.strip() for line in stdout.splitlines() if line.strip()]
        path = Path(lines[-1]) if lines else None
        if path is None or not path.is_file():
            return False, "yt-dlp reported no downloaded file"
        ok, checks = verify_media(path, tools, wanted, duration, options.attempt_timeout)
        run.checks = checks
        if ok:
            run.path = str(path)
            return True, None
        path.unlink(missing_ok=True)
        return False, scrub(json.dumps(checks, ensure_ascii=False))

    attempt_loop(options, run, args, accept)
    if run.outcome != "ok":
        clear_outputs(options.work_dir, stem)


# ---------------------------------------------------------------- record


def append_record(work_dir: Path | None, run: Run) -> None:
    if work_dir is None:
        return
    target = work_dir / RECORD
    record = {"runs": []}
    if target.is_file():
        try:
            record = json.loads(target.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            record = {"runs": []}
    record.setdefault("runs", []).append(compact(run))
    target.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def compact(run: Run) -> dict:
    data = asdict(run)
    data["attempts"] = [
        {key: value for key, value in attempt.items() if value is not None}
        for attempt in data["attempts"]
    ]
    return {key: value for key, value in data.items() if value is not None}


def parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    stages = parser.add_subparsers(dest="stage", required=True)

    def common(sub: argparse.ArgumentParser, work_dir: bool = True) -> None:
        sub.add_argument("url")
        sub.add_argument(
            "--work-dir",
            type=Path,
            required=work_dir,
            help="task workspace that receives outputs and acquisition.json",
        )
        sub.add_argument(
            "--attempts", required=True, help=f"comma-separated, in order: {', '.join(METHODS)}"
        )
        sub.add_argument("--cookie-browser", help="yt-dlp browser selector for cookie attempts")
        sub.add_argument("--socket-timeout", type=float, default=10.0)
        sub.add_argument("--retries", type=int, default=3)
        sub.add_argument("--chunk-size", default="128K")

    title = stages.add_parser("title", help="print the source title; --work-dir is optional")
    common(title, work_dir=False)
    title.add_argument("--attempt-timeout", type=float, default=120.0)

    metadata = stages.add_parser("metadata", help="write <work-dir>/source.json")
    common(metadata)
    metadata.add_argument("--attempt-timeout", type=float, default=120.0)

    subtitle = stages.add_parser("subtitle", help="download one subtitle language")
    common(subtitle)
    subtitle.add_argument("--language", required=True)
    subtitle.add_argument("--kind", choices=("manual", "automatic"), required=True)
    subtitle.add_argument("--attempt-timeout", type=float, default=120.0)

    media = stages.add_parser("media", help="download and verify one format")
    common(media)
    media.add_argument("--format", required=True, help="yt-dlp format ID")
    media.add_argument("--role", choices=("visual", "audio"), required=True)
    media.add_argument(
        "--source-json",
        type=Path,
        help="metadata from the metadata stage, for streams and duration",
    )
    media.add_argument("--duration", type=float, help="expected seconds when metadata lacks it")
    media.add_argument("--attempt-timeout", type=float, default=1800.0)

    options = parser.parse_args(argv)
    options.attempts = [item.strip() for item in options.attempts.split(",") if item.strip()]
    unknown = [item for item in options.attempts if item not in METHODS]
    if unknown or not options.attempts:
        parser.error(f"--attempts takes {', '.join(METHODS)}; got {options.attempts}")
    return options


def main(argv: list[str] | None = None) -> int:
    options = parse_args(argv)
    if options.work_dir is not None:
        options.work_dir = options.work_dir.resolve()
        options.work_dir.mkdir(parents=True, exist_ok=True)
    run = Run(
        stage=options.stage,
        url=options.url,
        started_at=datetime.now(UTC).isoformat(timespec="seconds"),
    )
    begun = time.monotonic()
    try:
        if shutil.which(yt_dlp_command()[0]) is None:
            raise ToolMissing(f"{yt_dlp_command()[0]} is not on PATH")
        if options.stage == "title":
            stage_title(options, run)
        elif options.stage == "metadata":
            stage_metadata(options, run)
        elif options.stage == "subtitle":
            run.language = options.language
            stage_subtitle(options, run)
        else:
            run.format_id, run.role = options.format, options.role
            stage_media(options, run, static_ffmpeg_paths())
    except ToolMissing as exc:
        run.failure = "tool_unavailable"
        run.attempts.append(Attempt("preflight", "error", 0.0, detail=scrub(str(exc))))
        run.seconds = round(time.monotonic() - begun, 1)
        append_record(options.work_dir, run)
        print(json.dumps(compact(run), ensure_ascii=False))
        return 2
    run.seconds = round(time.monotonic() - begun, 1)
    if run.outcome != "ok":
        run.failure = final_failure(run)
    append_record(options.work_dir, run)
    print(json.dumps(compact(run), ensure_ascii=False))
    return 0 if run.outcome == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
