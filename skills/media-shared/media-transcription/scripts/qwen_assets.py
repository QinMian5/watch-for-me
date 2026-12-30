"""Install immutable local snapshots. Only setup may download files."""

import argparse
import hashlib
import shutil
import tempfile
import urllib.request
from pathlib import Path

VAD = "silero-v6.2.jit"
VAD_SHA = "e1122837f4154c511485fe0b9c64455f7b929c96fbb8d79fbdb336383ebd3720"
VAD_URL = (
    "https://raw.githubusercontent.com/snakers4/silero-vad/v6.2/src/silero_vad/data/silero_vad.jit"
)
CAM_SHA = "f682b514c05d947ee3fa91cd6ec6c5c7543479a128373fa29b1faedccd21fd11"
ASR = "ASR-1.7B"
ALIGNER = "ForcedAligner-0.6B"
# Each digest covers the concatenated SHA-256 digests in sorted file-name order.
SNAPSHOTS = {
    "mlx": {
        ASR: (
            "e1f6c266914abc5a46e8756e02580f834a6cf8a7",
            "a76dc2ca03aa98a9415252de6de9708c4d99e1201b6676a808ec4ba4ec50d5db",
        ),
        ALIGNER: (
            "53c8c0e46733eec430e4b53dd6471d0e5dee45f8",
            "1cf53b32f14261ec62e3320c11f1d868f74e53a556df749fe6c8250d1e47dac2",
        ),
    },
    "torch": {
        ASR: (
            "7278e1e70fe206f11671096ffdd38061171dd6e5",
            "68ca9ff6b20b8563f5e780247927cff8edd7a65bb985ed9e2faad3b2fce5e178",
        ),
        ALIGNER: (
            "c7cbfc2048c462b0d63a45797104fc9db3ad62b7",
            "30baf262ac358f97551296d9bcd50e60bb0e3b11a59d438956a389034b356321",
        ),
    },
}


def digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected persistent model file at {path}")
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def check_snapshot(folder: Path, checksum: str) -> None:
    h = hashlib.sha256()
    for path in sorted(folder.iterdir()):
        h.update(bytes.fromhex(digest(path)))
    if h.hexdigest() != checksum:
        raise ValueError(f"Unexpected Qwen snapshot at {folder}")


def models(root: Path, backend: str, *, install: bool = False) -> dict[str, Path]:
    vad = root / "silero" / VAD
    if install and not vad.exists():
        vad.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=vad.parent) as directory:
            staged = Path(directory) / VAD
            with urllib.request.urlopen(VAD_URL, timeout=90) as stream:
                staged.write_bytes(stream.read())
            if digest(staged) != VAD_SHA:
                raise ValueError("Invalid Silero download")
            staged.rename(vad)
    if digest(vad) != VAD_SHA:
        raise ValueError("Silero checksum mismatch")
    paths = {"vad": vad}
    for name, (revision, checksum) in SNAPSHOTS[backend].items():
        target = root / "qwen" / name / revision
        if target.resolve() != target:
            raise ValueError(f"Expected persistent model directory at {target}")
        if install and not target.exists():
            from huggingface_hub import snapshot_download

            repo = f"mlx-community/Qwen3-{name}-bf16" if backend == "mlx" else f"Qwen/Qwen3-{name}"
            target.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=target.parent) as directory:
                staged = Path(directory) / "files"
                snapshot_download(
                    repo,
                    revision=revision,
                    local_dir=staged,
                    allow_patterns=["*.json", "*.txt", "*.safetensors"],
                )
                metadata = staged / ".cache"
                if metadata.exists():
                    shutil.rmtree(metadata)
                check_snapshot(staged, checksum)
                staged.rename(target)
        else:
            check_snapshot(target, checksum)
        paths[name] = target
    return paths


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--backend", choices=SNAPSHOTS, required=True)
    parser.add_argument("--offline", action="store_true")
    args = parser.parse_args()
    print(models(args.root.resolve(), args.backend, install=not args.offline))


if __name__ == "__main__":
    main()
