#!/usr/bin/env python3
"""Extract the frames listed in structure.json from a video as WebP files under MEDIA_DIR.

Paths follow the assembly script: `image_path` when given, otherwise
`assets/frames/HH-MM-SS-mmm.webp`. The static-ffmpeg build is checked for a WebP encoder first,
so a system FFmpeg without one never gets used. Each written frame is probed back as a decodable
image. One JSON line per frame is printed.

Exit status: 0 when every frame was written, 1 when any frame failed, 2 when FFmpeg cannot encode
WebP or the structure is unusable.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

sys.path.insert(0, str(Path(__file__).resolve().parent))

from acquire_online_media import ToolMissing, static_ffmpeg_paths
from assemble_source_map import AssemblyError, FramePlan, build_frames
from validate_source_map import timestamp_milliseconds

FRAMES = TypeAdapter(list[FramePlan])


def webp_ready(ffmpeg: str) -> bool:
    result = subprocess.run(
        [ffmpeg, "-hide_banner", "-encoders"], capture_output=True, text=True, check=False
    )
    return result.returncode == 0 and " libwebp " in result.stdout


def extract(tools: dict[str, str], video: Path, seconds: float, target: Path) -> str | None:
    """Write one frame; return an error message, or None when the frame probes as an image."""
    target.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(
        [
            tools["ffmpeg"],
            "-nostdin",
            "-v",
            "error",
            "-y",
            "-ss",
            f"{seconds:.3f}",
            "-i",
            str(video),
            "-frames:v",
            "1",
            "-c:v",
            "libwebp",
            "-quality",
            "90",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode or not target.is_file() or target.stat().st_size == 0:
        target.unlink(missing_ok=True)
        return " ".join(result.stderr.split())[:300] or "no frame at this time"
    probe = subprocess.run(
        [
            tools["ffprobe"],
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-show_entries",
            "stream=width,height",
            "-of",
            "json",
            str(target),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    streams = json.loads(probe.stdout or "{}").get("streams") or []
    if probe.returncode or not streams or not streams[0].get("width"):
        target.unlink(missing_ok=True)
        return "written frame is not a decodable image"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("video", type=Path, help="the acquired or local visual input")
    parser.add_argument("structure", type=Path, help="structure.json listing frames")
    parser.add_argument("media_dir", type=Path, help="MEDIA_DIR that frame paths are relative to")
    args = parser.parse_args(argv)

    try:
        raw = json.loads(args.structure.read_text(encoding="utf-8"))
        frames = build_frames(FRAMES.validate_python(raw.get("frames") or []))
    except (OSError, json.JSONDecodeError, ValidationError, AssemblyError) as exc:
        print(f"structure frames could not be read: {exc}", file=sys.stderr)
        return 2
    try:
        tools = static_ffmpeg_paths()
    except ToolMissing as exc:
        print(str(exc), file=sys.stderr)
        return 2
    if not webp_ready(tools["ffmpeg"]):
        print(f"FFmpeg at {tools['ffmpeg']} has no libwebp encoder", file=sys.stderr)
        return 2

    root = args.media_dir.resolve()
    failed = 0
    for frame in frames:
        target = (root / frame["image_path"]).resolve()
        if not target.is_relative_to(root):
            error = "image_path leaves MEDIA_DIR"
        else:
            seconds = timestamp_milliseconds(frame["timestamp"]) / 1000
            error = extract(tools, args.video, seconds, target)
        failed += error is not None
        row = {
            "id": frame["id"],
            "timestamp": frame["timestamp"],
            "image_path": frame["image_path"],
        }
        print(json.dumps({**row, "error": error} if error else row, ensure_ascii=False))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
