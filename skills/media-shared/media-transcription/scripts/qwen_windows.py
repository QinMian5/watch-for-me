"""Select shared sample boundaries. Silero never decides which audio ASR hears."""

from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from numpy import ndarray

RATE = 16000
FRAME = 512
MIN_PAUSE = RATE // 2


def probabilities(vad: Path, audio: "ndarray") -> Iterator[float]:
    """Carry Silero state across complete frames, with one fresh model per timeline."""
    import torch

    torch.set_num_threads(1)
    model = torch.jit.load(str(vad), map_location="cpu").eval()
    samples = torch.from_numpy(audio)
    with torch.inference_mode():
        for start in range(0, len(audio) - FRAME + 1, FRAME):
            yield float(model(samples[start : start + FRAME], RATE).item())


def boundaries(scores: Iterable[float], samples: int) -> list[int]:
    """Replay five-second observation steps and close the real final tail exactly once."""
    cuts = [0]
    latest = None
    quiet = 0
    source = iter(scores)
    scanned = 0
    step = 5 * RATE
    for tick in range(step, samples + step, step):
        received = min(samples, tick)
        while scanned + FRAME <= received:
            score = next(source, None)
            if score is None or not 0 <= score <= 1:
                raise ValueError("Invalid Silero frame")
            scanned += FRAME
            if score >= 0.35:
                quiet = scanned
            elif scanned - quiet >= MIN_PAUSE:
                latest = (quiet, scanned)
        if received - cuts[-1] >= 60 * RATE and latest:
            left, right = latest
            cuts.append((left + right) // 2)
            quiet = max(quiet, cuts[-1])
            latest = None
    if next(source, None) is not None:
        raise ValueError("Unexpected Silero frame")
    return [*cuts, samples]


def retry_pause(scores: list[float], start: int, end: int) -> int | None:
    """Pick the nearest internal pause; keep at least three seconds on each side."""
    quiet = None
    best = None
    middle = (start + end) // 2
    for index in range((start + FRAME - 1) // FRAME, end // FRAME):
        if scores[index] >= 0.35:
            quiet = None
            continue
        if quiet is None:
            quiet = index * FRAME
        right = (index + 1) * FRAME
        if right - quiet >= MIN_PAUSE:
            low = max(start + 3 * RATE, quiet + MIN_PAUSE // 2)
            high = min(end - 3 * RATE, right - MIN_PAUSE // 2)
            if low <= high:
                candidate = min(high, max(low, middle))
                if best is None or abs(candidate - middle) < abs(best - middle):
                    best = candidate
    return best
