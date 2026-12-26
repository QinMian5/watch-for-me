"""Keep ASR spelling and punctuation. Use only reliable aligner units as time anchors."""

from dataclasses import dataclass


@dataclass
class Utterance:
    start_ms: int
    end_ms: int
    text: str
    timing: str | None = None
    source: str | None = None
    words: list[dict] | None = None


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
    units: list[dict] = []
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
            anchors.append((positions[index], start + left, start + right))
            units.append({"text": word, "from": start + left, "to": start + right})
            last = right

    if not anchors or "".join(letters(w) for w, _, _ in result.units) != letters(text):
        report.coarse = True
        report.utterances.append(Utterance(start_ms=start, end_ms=end, text=text, timing="window"))
        return report

    offset, first = 0, anchors[0][1]
    unit_start = 0
    for i, (position, _, right) in enumerate(anchors):
        final = i + 1 == len(anchors)
        stop = len(text) if final else anchors[i + 1][0]
        if not final:
            next_start = anchors[i + 1][1]
            boundary = any(c in "。！？!?；;.\n" for c in text[position:stop])  # noqa: RUF001
            if not boundary and next_start - right < 800 and right - first < 8000:
                continue
        words = units[unit_start : i + 1]
        if "".join(letters(w["text"]) for w in words) != letters(text[offset:stop]):
            words = None
        report.utterances.append(
            Utterance(start_ms=first, end_ms=right, text=text[offset:stop], words=words)
        )
        unit_start = i + 1
        if not final:
            offset, first = stop, anchors[i + 1][1]
    return report
