"""Long windows own the text. Short windows can only fill an unoccupied interval."""

from bisect import bisect_left
from collections import Counter
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from difflib import SequenceMatcher
from itertools import pairwise

from qwen_alignment import Recognition, Utterance, align, letters


@dataclass
class TranscriptionQuality:
    windows: int
    alignment_units: int
    zero_duration: int
    overlong: int
    invalid_range: int
    coarse_windows: int
    reviews: int
    accepted_reviews: int


@dataclass
class Transcription:
    model: str
    language: str
    quality: TranscriptionQuality
    utterances: list[Utterance]


# All audio slices use half-open sample ranges. Time conversion is only for published ranges.
Recognize = Callable[[int, int], Recognition]


class IncompleteDecode(ValueError):
    """The decoder reached its output limit without finishing this window."""


def primary_windows(
    start: int,
    end: int,
    recognize: Recognize,
    split: Callable[[int, int], int | None] | None,
    retry: Recognize | None,
    depth: int = 0,
) -> Iterator[tuple[int, int, Recognition]]:
    try:
        result = recognize(start, end)
    except IncompleteDecode:
        cut = split(start, end) if split and depth < 3 else None
        if cut is not None and start < cut < end:
            for left, right in ((start, cut), (cut, end)):
                yield from primary_windows(left, right, recognize, split, retry, depth + 1)
            return
        if retry is None:
            raise
        result = retry(start, end)
    yield start, end, result


def gaps(rows: list[Utterance], start: int, end: int) -> Iterator[tuple[int, int]]:
    cursor = start
    for row in rows:
        if row.start_ms - cursor >= 3000:
            yield cursor, row.start_ms
        cursor = row.end_ms
    if end - cursor >= 3000:
        yield cursor, end


def echoes_primary(key: str, primary: list[Utterance], begin: int) -> bool:
    # Rejected anchors can shift words across the neighboring sentence boundary.
    index = bisect_left(primary, begin, key=lambda row: row.start_ms)
    for rows in (primary[max(0, index - 2) : index], primary[index : index + 2]):
        context = "".join(letters(row.text) for row in rows).casefold()
        if key in context:
            return True
        common = SequenceMatcher(None, key, context, autojunk=False).find_longest_match().size
        if common >= 4 and common * 5 >= len(key) * 4:
            return True
    return False


def review(
    recognize: Recognize,
    start: int,
    end: int,
    language: str,
    quality: TranscriptionQuality,
    primary: list[Utterance],
    languages: Counter[str],
) -> Iterator[Utterance]:
    # Disjoint cores give each candidate one owner. A second view must independently
    # agree on the words, language and location before any insertion.
    n = max(2, round((end - start) / 5000))
    edges = [start + (end - start) * i // n for i in range(n + 1)]
    for left, right in pairwise(edges):
        quality.reviews += 1
        a, b = max(start, left - 500), min(end, right + 500)
        try:
            first = recognize(a * 16, b * 16)
        except IncompleteDecode:
            continue
        key = letters(first.text).casefold()
        if len(key) < 2 or first.language == "und" or language not in ("und", first.language):
            continue
        candidate = align(first, a, b)
        if candidate.coarse or candidate.invalid or candidate.overlong:
            continue
        try:
            second = recognize(left * 16, right * 16)
        except IncompleteDecode:
            continue
        if second.language != first.language or letters(second.text).casefold() != key:
            continue
        confirmed = align(second, left, right)
        if confirmed.coarse or confirmed.invalid or confirmed.overlong:
            continue
        begin = confirmed.utterances[0].start_ms
        finish = confirmed.utterances[-1].end_ms
        if begin >= candidate.utterances[-1].end_ms or finish <= candidate.utterances[0].start_ms:
            continue
        # An invalid time anchor may have shifted existing words to a gap's edges.
        # Withhold ambiguous additions only. Never remove repetitions from primary ASR.
        if echoes_primary(key, primary, begin):
            continue
        languages[first.language] += len(key)
        quality.accepted_reviews += 1
        for row in confirmed.utterances:
            row.source = "short_review"
            yield row


def transcribe(
    cuts: list[int],
    recognize: Recognize,
    *,
    split: Callable[[int, int], int | None] | None = None,
    retry: Recognize | None = None,
) -> Transcription:
    quality = TranscriptionQuality(
        windows=0,
        alignment_units=0,
        zero_duration=0,
        overlong=0,
        invalid_range=0,
        coarse_windows=0,
        reviews=0,
        accepted_reviews=0,
    )
    languages: Counter[str] = Counter()
    rows = []
    pending = []
    windows = (
        window
        for left, right in pairwise(cuts)
        for window in primary_windows(left, right, recognize, split, retry)
    )
    for a, b, result in windows:
        quality.windows += 1
        start, end = round(a / 16), round(b / 16)
        checked = align(result, start, end)
        quality.alignment_units += len(result.units)
        quality.zero_duration += checked.zero
        quality.overlong += checked.overlong
        quality.invalid_range += checked.invalid
        quality.coarse_windows += int(checked.coarse)
        if result.text and result.language != "und":
            languages[result.language] += len(letters(result.text))
        rows.extend(checked.utterances)
        for left, right in gaps(checked.utterances, start, end):
            pending.append((left, right, result.language if result.text else "und"))
    dominant = languages.most_common(1)[0][0] if languages else "und"
    additions = []
    for left, right, language in pending:
        additions.extend(
            review(
                recognize,
                left,
                right,
                dominant if language == "und" else language,
                quality,
                rows,
                languages,
            )
        )
    rows.extend(additions)
    if dominant == "und" and languages:
        dominant = languages.most_common(1)[0][0]
    rows.sort(key=lambda row: row.start_ms)
    return Transcription(
        model="Qwen3-ASR-1.7B", language=dominant, quality=quality, utterances=rows
    )
