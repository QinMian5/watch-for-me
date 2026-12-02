from __future__ import annotations

import importlib.util
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "skills/media-shared/media-source-map/scripts"
SPEC = importlib.util.spec_from_file_location(
    "acquire_online_media", SCRIPTS / "acquire_online_media.py"
)
assert SPEC is not None and SPEC.loader is not None
ACQUIRE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = ACQUIRE
SPEC.loader.exec_module(ACQUIRE)


@unittest.skipUnless(shutil.which("uvx"), "uvx supplies static-ffmpeg")
class ExtractFramesTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        self.tools = ACQUIRE.static_ffmpeg_paths()
        self.video = self.work / "visual.mp4"
        subprocess.run(
            [
                self.tools["ffmpeg"],
                "-v",
                "error",
                "-y",
                "-f",
                "lavfi",
                "-i",
                "testsrc=size=160x120:rate=10",
                "-t",
                "3",
                "-c:v",
                "libx264",
                "-pix_fmt",
                "yuv420p",
                str(self.video),
            ],
            check=True,
        )
        self.media_dir = self.work / "bundle"

    def run_script(self, frames: list[dict]) -> tuple[int, list[dict]]:
        structure = self.work / "structure.json"
        structure.write_text(json.dumps({"frames": frames}), encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "extract_frames.py"),
                str(self.video),
                str(structure),
                str(self.media_dir),
            ],
            capture_output=True,
            text=True,
            timeout=300,
            check=False,
        )
        rows = [json.loads(line) for line in result.stdout.splitlines() if line.strip()]
        return result.returncode, rows

    def test_frames_land_at_assembly_paths_as_webp(self) -> None:
        code, rows = self.run_script(
            [
                {"timestamp": "00:00:01", "related_blocks": ["S001"]},
                {"timestamp": "00:00:02.500", "related_blocks": ["S002"]},
            ]
        )

        self.assertEqual(code, 0, rows)
        self.assertEqual(
            [row["image_path"] for row in rows],
            ["assets/frames/00-00-01-000.webp", "assets/frames/00-00-02-500.webp"],
        )
        for row in rows:
            header = (self.media_dir / row["image_path"]).read_bytes()[:12]
            self.assertEqual((header[:4], header[8:12]), (b"RIFF", b"WEBP"))

    def test_time_past_the_end_fails_that_frame(self) -> None:
        code, rows = self.run_script(
            [
                {"timestamp": "00:00:01", "related_blocks": ["S001"]},
                {"timestamp": "00:01:00", "related_blocks": ["S002"]},
            ]
        )

        self.assertEqual(code, 1)
        self.assertNotIn("error", rows[0])
        self.assertIn("error", rows[1])
        self.assertFalse((self.media_dir / rows[1]["image_path"]).exists())

    def test_path_outside_media_dir_is_refused(self) -> None:
        code, rows = self.run_script(
            [
                {"timestamp": "00:00:01", "related_blocks": ["S001"], "image_path": "../x.webp"},
            ]
        )

        self.assertEqual(code, 1)
        self.assertEqual(rows[0]["error"], "image_path leaves MEDIA_DIR")
        self.assertFalse((self.work / "x.webp").exists())


if __name__ == "__main__":
    unittest.main()
