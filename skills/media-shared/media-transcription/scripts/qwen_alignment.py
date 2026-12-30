"""Keep ASR spelling and punctuation. Use only reliable aligner units as time anchors."""

from dataclasses import dataclass
from typing import NamedTuple


@dataclass
class Utterance:
    start_ms: int
    end_ms: int
    text: str
    timing: str | None = None
    source: str | None = None
    words: list[dict] | None = None
    join_left: bool = False


@dataclass(frozen=True)
class Recognition:
    text: str
    language: str
    # Relative word/character ranges in milliseconds, before any validation.
    units: list[tuple[str, int, int]]


@dataclass
class Alignment:
    utterances: list[Utterance]
    zero: int = 0
    overlong: int = 0
    invalid: int = 0
    coarse: bool = False


class Anchor(NamedTuple):
    position: int
    start_ms: int
    end_ms: int
    letter_count: int


def letters(text: str) -> str:
    return "".join(c for c in text if c.isalnum())


def align(result: Recognition, start: int, end: int) -> Alignment:
    """Never assign interpolated character times or rewrite text using the aligner."""
    report = Alignment([])
    text = result.text.strip()
    if not text:
        return report
    positions = [i for i, c in enumerate(text) if c.isalnum()]
    anchors = []
    cursor = last = 0
    for word, left, right in result.units:
        index = cursor
        cursor += len(letters(word))
        if left < last or right < left or right > end - start:
            report.invalid += 1
        elif left == right:
            report.zero += 1
        elif right - left > 2000:
            report.overlong += 1
        elif index < cursor and index < len(positions):
            position = positions[index]
            # Keep opening punctuation after a space with the following word.
            while (
                position and not text[position - 1].isalnum() and not text[position - 1].isspace()
            ):
                position -= 1
            if position and not text[position - 1].isspace():
                position = positions[index]
            anchors.append(Anchor(position, start + left, start + right, cursor - index))
            last = right

    if not anchors or "".join(letters(w) for w, _, _ in result.units) != letters(text):
        report.coarse = True
        report.utterances.append(Utterance(start_ms=start, end_ms=end, text=text, timing="window"))
        return report

    offset, first = 0, anchors[0].start_ms
    words: list[dict] = []
    covered = 0
    for i, (position, left, right, count) in enumerate(anchors):
        final = i + 1 == len(anchors)
        stop = len(text) if final else anchors[i + 1].position
        # The aligner supplies times only. Slice the original text before splitting cues.
        begin = position if i else 0
        word = {"text": text[begin:stop].strip(), "from": left, "to": right}
        if begin and not text[begin - 1].isspace():
            word["join_left"] = True
        words.append(word)
        covered += count
        if not final:
            next_start = anchors[i + 1].start_ms
            boundary = any(c in "。！？!?；;.\n" for c in text[position:stop])  # noqa: RUF001
            if not boundary and next_start - right < 800 and right - first < 8000:
                continue
        phrase = text[offset:stop]
        # The full letter sequence matched above, but rejected units leave gaps.
        complete = covered == len(letters(phrase))
        report.utterances.append(
            Utterance(
                start_ms=first,
                end_ms=right,
                text=phrase,
                timing=None if complete else "partial",
                words=words if complete else None,
                join_left=not complete and words[0].get("join_left", False),
            )
        )
        covered = 0
        words = []
        if not final:
            offset, first = stop, anchors[i + 1].start_ms
    return report
