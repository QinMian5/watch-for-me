"""Transcribe a complete 16 kHz PCM timeline with local Qwen3-ASR and ForcedAligner."""

import argparse
import os
from collections.abc import Callable
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from numpy import ndarray

from diarize import read_pcm, write_json
from qwen_alignment import Recognition
from qwen_assets import ALIGNER, ASR, SNAPSHOTS, models
from qwen_transcription import IncompleteDecode, Recognize, Transcription, transcribe
from qwen_windows import RATE, boundaries, probabilities, retry_pause


def units(items: list) -> list[tuple[str, int, int]]:
    return [(u.text, round(u.start_time * 1000), round(u.end_time * 1000)) for u in items]


def mlx_decoder(
    paths: dict[str, Path], audio: "ndarray"
) -> Callable[[int, int, float], Recognition]:
    import mlx.core as mx
    from mlx_audio.stt.models.qwen3_asr.qwen3_asr import _LANGUAGE_CODES
    from mlx_audio.stt.utils import load_model

    codes = {name: code for code, name in _LANGUAGE_CODES.items()}
    mx.set_cache_limit(512 * 1024**2)
    asr = load_model(str(paths[ASR]))
    aligner = load_model(str(paths[ALIGNER]))

    def recognize(a: int, b: int, penalty: float = 1.05) -> Recognition:
        samples = audio[a:b]
        if len(samples) > 1200 * RATE:
            raise ValueError("No reliable pause within Qwen input limit")
        result = asr.generate(
            samples,
            language=None,
            temperature=0.0,
            repetition_penalty=penalty,
            max_tokens=4096,
            verbose=False,
        )
        if result.generation_tokens >= 4096:
            raise IncompleteDecode("Qwen decoding limit reached")
        if len(result.segments) != 1:
            raise ValueError("Incomplete Qwen decoding")
        text = result.text.strip()
        language = result.segments[0]["language"]
        times = []
        if any(c.isalnum() for c in text):
            try:
                aligned = aligner.generate(samples, text=text, language=language or "und")
            except ImportError as error:
                cause = error.__context__
                if not isinstance(cause, ModuleNotFoundError) or cause.name not in (
                    "nagisa",
                    "soynlp",
                ):
                    raise
            else:
                times = units(aligned.items)
        return Recognition(text, codes.get(language, "und"), times)

    return recognize


def torch_decoder(paths: dict[str, Path], audio: "ndarray", device: str) -> Recognize:
    import torch
    from qwen_asr import Qwen3ASRModel

    if device == "cpu":
        torch.set_num_threads(min(8, os.cpu_count() or 1))

    if device == "cuda" and not torch.cuda.is_available():
        raise ValueError("Configured CUDA device is unavailable")
    options = {"device_map": device, "dtype": torch.float16 if device == "cuda" else torch.float32}
    model = Qwen3ASRModel.from_pretrained(
        str(paths[ASR]),
        forced_aligner=str(paths[ALIGNER]),
        forced_aligner_kwargs=options,
        max_inference_batch_size=1,
        max_new_tokens=4096,
        **options,
    )
    codes = {
        "Chinese": "zh",
        "English": "en",
        "Cantonese": "yue",
        "Arabic": "ar",
        "German": "de",
        "French": "fr",
        "Spanish": "es",
        "Portuguese": "pt",
        "Indonesian": "id",
        "Italian": "it",
        "Korean": "ko",
        "Russian": "ru",
        "Thai": "th",
        "Vietnamese": "vi",
        "Japanese": "ja",
        "Turkish": "tr",
        "Hindi": "hi",
        "Malay": "ms",
        "Dutch": "nl",
        "Swedish": "sv",
        "Danish": "da",
        "Finnish": "fi",
        "Polish": "pl",
        "Czech": "cs",
        "Filipino": "fil",
        "Persian": "fa",
        "Greek": "el",
        "Romanian": "ro",
        "Hungarian": "hu",
        "Macedonian": "mk",
    }

    def recognize(a: int, b: int) -> Recognition:
        result = model.transcribe(audio=(audio[a:b], RATE), language=None, return_time_stamps=True)[
            0
        ]
        times = units(result.time_stamps.items) if result.time_stamps else []
        return Recognition(result.text.strip(), codes.get(result.language, "und"), times)

    return recognize


def to_cues(transcript: Transcription) -> list[dict]:
    rows = []
    for u in transcript.utterances:
        row = {"text": u.text, "offsets": {"from": u.start_ms, "to": u.end_ms}}
        if u.words:
            row["words"] = u.words
        if u.join_left:
            row["join_left"] = True
        if u.timing:
            row["timing"] = u.timing
        if u.source:
            row["source"] = u.source
        rows.append(row)
    return rows


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--device", choices=["metal", "cuda", "cpu"], required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    os.environ.update(HF_HUB_OFFLINE="1", HF_HUB_DISABLE_TELEMETRY="1", TRANSFORMERS_OFFLINE="1")
    import numpy as np

    backend = "mlx" if args.device == "metal" else "torch"
    paths = models(args.root.resolve(), backend)
    pcm, frames = read_pcm(args.audio)
    audio = np.frombuffer(pcm, dtype="<i2").astype(np.float32) / 32768
    scores = list(probabilities(paths["vad"], audio))
    cuts = boundaries(scores, frames)
    if backend == "mlx":
        decode = mlx_decoder(paths, audio)
        transcript = transcribe(
            cuts,
            lambda a, b: decode(a, b, 1.05),
            split=lambda a, b: retry_pause(scores, a, b),
            retry=lambda a, b: decode(a, b, 1.2),
        )
    else:
        transcript = transcribe(cuts, torch_decoder(paths, audio, args.device))
    metadata = {
        "backend": "qwen3-" + backend,
        "model": transcript.model,
        "device": args.device,
        "compute_type": {"metal": "bfloat16", "cuda": "float16", "cpu": "float32"}[args.device],
        "detected_language": transcript.language,
        "parameters": {
            "revisions": {name: rev for name, (rev, _) in SNAPSHOTS[backend].items()},
            "vad": "silero-v6.2",
            "aligner": "Qwen3-ForcedAligner-0.6B",
            "max_new_tokens": 4096,
        },
    }
    write_json(
        args.output,
        {
            "asr": metadata,
            "quality": asdict(transcript.quality),
            "transcription": to_cues(transcript),
        },
    )


if __name__ == "__main__":
    main()
