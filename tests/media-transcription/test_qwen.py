import importlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPTS = Path(__file__).resolve().parents[2] / "skills/media-shared/media-transcription/scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS.parents[1] / "media-source-map/scripts"))
blocks = importlib.import_module("build_blocks")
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
        rows = self.normalized(t)["transcription"]
        self.assertEqual(rows[1]["text"], "Hello!")
        self.assertEqual(rows[1]["words"], [{"text": "Hello!", "from": 1020, "to": 1800}])

    def normalized(self, t: qwen.Transcription) -> dict:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "asr.json"
            path.write_text(json.dumps({"transcription": qwen.to_cues(t)}))
            return normalize(path)

    def test_asr_text_survives_word_timing_and_block_assembly(self) -> None:
        cases = [
            ("Hello, world!", ["Hello", "world"], ["Hello,", "world!"]),
            ("“Don't re-enter!”", ["Dont", "re", "enter"], ["“Don't", "re-", "enter!”"]),
            ("你好，世界！", list("你好世界"), ["你", "好，", "世", "界！"]),  # noqa: RUF001
        ]
        for text, labels, expected in cases:
            with self.subTest(text):
                units = [(w, i * 100, i * 100 + 90) for i, w in enumerate(labels)]
                result = qwen.Recognition(text, "en", units)
                t = qwen.transcribe([0, 16000], lambda a, b, r=result: r)
                cues = self.normalized(t)["transcription"]
                tokens = blocks.tokenize(cues)
                self.assertEqual([token.text for token in tokens], expected)
                plan = blocks.draft(cues, tokens, None)
                self.assertEqual(blocks.assemble(plan, cues, tokens)[0]["original_text"], text)
                self.assertIn(text, blocks.preview(plan, cues, tokens))

    def test_draft_recognizes_sentence_end_in_original_text(self) -> None:
        labels = ["word"] * 65
        text = " ".join(labels) + ". Next"
        units = [(word, i * 50, i * 50 + 40) for i, word in enumerate([*labels, "Next"])]
        result = qwen.Recognition(text, "en", units)
        cues = self.normalized(qwen.transcribe([0, 64000], lambda a, b: result))["transcription"]
        tokens = blocks.tokenize(cues)
        plan = blocks.draft(cues, tokens, None)
        self.assertEqual(plan["blocks"][1]["reason"], "sentence")
        self.assertEqual(plan["blocks"][1]["start"], cues[1]["id"])

    def test_partial_cue_keeps_original_spacing_and_cannot_inherit_a_speaker(self) -> None:
        text = "你好。世界！再见。"  # noqa: RUF001
        units = [
            (w, i * 100, i * 100 + (0 if w == "界" else 90)) for i, w in enumerate("你好世界再见")
        ]
        result = qwen.Recognition(text, "zh", units)
        normalized = self.normalized(qwen.transcribe([0, 16000], lambda a, b: result))
        cues = normalized["transcription"]
        tokens = blocks.tokenize(cues)
        manual = {"blocks": [{"start": cues[0]["id"]}]}
        self.assertEqual(blocks.assemble(manual, cues, tokens)[0]["original_text"], text)
        speakers = self.speakers()
        speakers["speakers"][0] = speakers["turns"][0]["speaker"] = "SPK001"
        plan = blocks.draft(cues, tokens, align(normalized, speakers))
        rows = blocks.assemble(plan, cues, tokens)
        self.assertEqual([r["speaker"] for r in rows], ["SPK001", None, "SPK001"])
        self.assertEqual("".join(r["original_text"] for r in rows), text)

    def test_partial_anchors_require_review_only_on_affected_cues(self) -> None:
        for bad in [(0, 0), (0, 2100), (400, 300), (0, 9000)]:
            with self.subTest(bad):
                result = qwen.Recognition(
                    "Alice. Bob. Carol.",
                    "en",
                    [("Alice", *bad), ("Bob", 5000, 5500), ("Carol", 5700, 6000)],
                )
                t = qwen.transcribe(
                    [0, 128000],
                    lambda a, b, r=result: (
                        r if a == 0 and b == 128000 else qwen.Recognition("", "und", [])
                    ),
                )
                cues = self.normalized(t)
                uncertain, certain = align(cues, self.speakers())["segments"]
                self.assertEqual(uncertain["text"], "Alice. Bob.")
                self.assertIsNone(uncertain["speaker"])
                self.assertTrue(uncertain["needs_review"])
                self.assertTrue(uncertain["coarse_timing"])
                self.assertEqual(certain["speaker"], "B")
                self.assertFalse(certain["needs_review"])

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
