import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "skills/media-shared/media-transcription/scripts"
sys.path.insert(0, str(SCRIPTS))
qwen = importlib.import_module("transcribe_qwen")
windows = importlib.import_module("qwen_windows")
normalize = importlib.import_module("normalize_timed_text").normalize
align = importlib.import_module("align_speakers").align
campp = importlib.import_module("campp")


class QwenTests(unittest.TestCase):
    def test_pause_retains_all_samples_including_partial_tail(self) -> None:
        samples = 60 * 16000 + 15
        scores = [0.9] * (samples // 512)
        scores[-16:] = [0.01] * 16
        cuts = windows.boundaries(scores, samples)
        self.assertEqual(cuts, [0, (len(scores) - 8) * 512, samples])

    def test_normalization_keeps_text_units_and_original_offsets(self) -> None:
        def recognize(a: int, b: int) -> qwen.Recognition:
            return qwen.Recognition("Hello!", "en", [("Hello", 20, 800)])

        t = qwen.transcribe([0, 16000, 32000], recognize)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "asr.json"
            path.write_text(json.dumps({"transcription": qwen.to_cues(t)}))
            rows = normalize(path)["transcription"]
        self.assertEqual(rows[1]["text"], "Hello!")
        self.assertEqual(rows[1]["words"], [{"text": "Hello", "from": 1020, "to": 1800}])

    def test_unaligned_text_does_not_claim_the_entire_turn(self) -> None:
        t = qwen.transcribe(
            [0, 16000], lambda a, b: qwen.Recognition("Hello", "en", [("Hello", 0, 0)])
        )
        result = align({"transcription": qwen.to_cues(t)}, self.speakers())
        self.assertIsNone(result["segments"][0]["speaker"])
        self.assertTrue(result["segments"][0]["coarse_timing"])

    def speakers(self) -> dict:
        return {
            "duration_seconds": 8,
            "speakers": ["A", "B"],
            "turns": [
                {"start": 0, "end": 4, "speaker": "A"},
                {"start": 3, "end": 8, "speaker": "B"},
            ],
            "exclusive_turns": [],
            "audio_sha256": "hash",
        }

    def test_solo_samples_and_conflicting_groups_trigger_review(self) -> None:
        result = self.speakers()
        pcm = b"aa" * 48000 + b"xx" * 16000 + b"bb" * 64000
        samples = campp.solo_samples(result["turns"], pcm)
        self.assertEqual(samples, {"A": b"aa" * 48000, "B": b"bb" * 64000})
        result["campp"] = campp.review(result, pcm, lambda data: [1.0, 0.0])
        self.assertEqual(result["campp"]["review"], {"A": "similar_groups", "B": "similar_groups"})
        t = {"transcription": [{"offsets": {"from": 0, "to": 1000}, "text": "Hi"}]}
        self.assertTrue(align(t, result)["segments"][0]["needs_review"])

    def test_short_and_unstable_groups_are_local_review_reasons(self) -> None:
        result = self.speakers()
        result["turns"][0]["end"] = 2
        vectors = iter([[1.0, 0.0], [1.0, 0.0], [0.0, 1.0]])
        flags = campp.review(result, bytes(16000 * 2 * 8), lambda data: next(vectors))
        self.assertEqual(flags["review"], {"A": "too_short", "B": "unstable"})
