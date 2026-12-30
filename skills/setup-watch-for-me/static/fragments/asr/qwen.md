# Prepare Qwen3-ASR, ForcedAligner and Silero

Use Python 3.12. Set `DATA` to `${XDG_DATA_HOME:-$HOME/.local/share}` on Unix or `%LOCALAPPDATA%` on Windows. Use `$DATA/audio-models` as `MODEL_ROOT`, shared with Audio Core. Pin each snapshot by revision and verify the file hashes with the bundled installer. Never use a Hub cache path in configuration.

## Platform

Create a dedicated environment at `$DATA/watch-for-me/qwen/runtime`. Use its absolute Python path for `ASR_PYTHON`, including `Scripts/python.exe` on Windows or `bin/python` on Unix. Reuse an existing compatible environment. Never clear an existing environment to change profiles.

- **Apple Silicon** requires native arm64 Python. Verify with `platform.machine()` before installation. Use `BACKEND=mlx`, `DEVICE=metal`, `compute_type: bfloat16`. Install `mlx-audio==0.6.10`, `mlx==0.32.5`, `transformers==5.27.1`, `numpy==2.5.3` and `torch==2.15.0`. Japanese or Korean alignment also needs `nagisa` or `soynlp`.
- **Linux and Windows x86-64** use the official `qwen-asr==0.0.6` package with PyTorch 2.8 or newer. Install the appropriate CPU or CUDA build of torch and matching torchaudio first. Use `BACKEND=torch` and either `DEVICE=cuda` with `float16` or `DEVICE=cpu` with `float32`. Verify CUDA with the actual Python executable. Report device errors before trying another profile.
- **Intel Mac** lacks native macOS wheels for the required PyTorch. Run this same CPU route inside a local x86-64 Linux VM with sufficient RAM. Install uv, the three sibling skills, both Python environments and the configuration inside the guest. Share only the selected files and output directory with the guest. Run all model commands there using guest paths. Report a missing Linux environment as a setup requirement.

Example for Apple Silicon, after verifying the interpreter architecture:

```bash
uv venv --python cpython-3.12-macos-aarch64-none "$DATA/watch-for-me/qwen/runtime"
ASR_PYTHON="$DATA/watch-for-me/qwen/runtime/bin/python"
uv pip install --python "$ASR_PYTHON" 'mlx-audio==0.6.10' 'mlx==0.32.5' 'transformers==5.27.1' 'numpy==2.5.3' 'torch==2.15.0' nagisa soynlp
```

Example for Windows or Linux after preparing PyTorch:

```bash
uv pip install --python "$ASR_PYTHON" 'qwen-asr==0.0.6'
```

## Verification

Choose an authorized local speech sample with at least three seconds of clear single-speaker speech and prepare it as 16 kHz mono PCM16 WAV in a task-owned temporary directory. Bind that file to `CHECK_AUDIO`. Keep the input available for speaker verification.

```bash
SCRIPTS="$MEDIA_SHARED_ROOT/media-transcription/scripts"
"$ASR_PYTHON" "$SCRIPTS/qwen_assets.py" --root "$MODEL_ROOT" --backend "$BACKEND"
"$ASR_PYTHON" "$SCRIPTS/qwen_assets.py" --root "$MODEL_ROOT" --backend "$BACKEND" --offline
"$ASR_PYTHON" "$SCRIPTS/transcribe_qwen.py" "$CHECK_AUDIO" --root "$MODEL_ROOT" --device "$DEVICE" --output "$SETUP_STAGE/transcript.json"
```

The first command downloads missing snapshots. For a fully provisioned machine start with the offline check. Inspect the JSON for the requested device, nonempty text, positive alignment unit count and ordered ranges in the recording. Save `asr.backend` as `qwen3-mlx` or `qwen3-torch`, executable, model root, device and compute type per the configuration contract. Use the exact names `Qwen3-ASR-1.7B` and `Qwen3-ForcedAligner-0.6B`. Do not publish a working profile on failure.
