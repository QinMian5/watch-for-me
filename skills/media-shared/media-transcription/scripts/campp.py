"""Review within-media speaker groups using only solo speech. Never export vectors."""

from collections import Counter
from collections.abc import Callable
from itertools import combinations
from math import isfinite, sqrt
from pathlib import Path

from qwen_assets import CAM_SHA, digest

RATE = 16000
MAX_BYTES = 60 * RATE * 2
Vector = list[float]


def solo_samples(turns: list[dict], pcm: bytes) -> dict[str, bytearray]:
    """Use the union of spans with exactly one distinct active speaker."""
    events = sorted(
        (round(turn[key] * RATE), delta, turn["speaker"])
        for turn in turns
        for key, delta in (("start", 1), ("end", -1))
    )
    active: Counter[str] = Counter()
    solo: dict[str, bytearray] = {}
    last = 0
    for position, delta, speaker in events:
        if position > last and len(active) == 1:
            samples = solo.setdefault(next(iter(active)), bytearray())
            left = 2 * last
            samples.extend(pcm[left : min(2 * position, left + MAX_BYTES - len(samples))])
        active[speaker] += delta
        if not active[speaker]:
            del active[speaker]
        last = position
    return solo


def cosine(a: Vector, b: Vector) -> float:
    return sum(x * y for x, y in zip(a, b, strict=True))


def review(result: dict, pcm: bytes, embedding: Callable[[bytes], Vector | None]) -> dict:
    solo = solo_samples(result["turns"], pcm)
    flags = {}
    vectors = {}
    for name in result["speakers"]:
        audio = bytes(solo.get(name, b""))
        if len(audio) < 3 * RATE * 2:
            flags[name] = "too_short" if audio else "overlap_only"
            continue
        middle = (len(audio) // 4) * 2
        full, left, right = (embedding(part) for part in (audio, audio[:middle], audio[middle:]))
        if not full or not left or not right:
            flags[name] = "unusable"
        elif cosine(left, right) < 0.55:
            flags[name] = "unstable"
        else:
            vectors[name] = full
    for a, b in combinations(vectors, 2):
        if cosine(vectors[a], vectors[b]) >= 0.75:
            flags[a] = flags[b] = "similar_groups"
    return {"model": "CAM++", "sha256": CAM_SHA, "review": flags}


def check_groups(path: Path, result: dict, pcm: bytes) -> dict:
    if digest(path) != CAM_SHA:
        raise ValueError("Unexpected CAM++ weights")
    import numpy as np
    import sherpa_onnx

    extractor = sherpa_onnx.SpeakerEmbeddingExtractor(
        sherpa_onnx.SpeakerEmbeddingExtractorConfig(str(path), 4, False, "cpu")
    )

    def embedding(data: bytes) -> Vector | None:
        stream = extractor.create_stream()
        stream.accept_waveform(
            sample_rate=RATE, waveform=np.frombuffer(data, dtype="<i2").astype(np.float32) / 32768
        )
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        v = list(map(float, extractor.compute(stream)))
        norm = sqrt(sum(x * x for x in v))
        if len(v) != 192 or norm <= 0 or not isfinite(norm):
            return None
        return [x / norm for x in v]

    return review(result, pcm, embedding)
