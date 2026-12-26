# Local Qwen transcription

Bind `ASR_PYTHON` to `asr.executable`, `MODEL_ROOT` to `asr.model_root` and `DEVICE` to `asr.device`. Resolve and validate them using the configuration contract. Run both MLX and PyTorch through this adapter:

```bash
"$ASR_PYTHON" "$TRANSCRIPTION_ROOT/scripts/transcribe_qwen.py" "$PREPARED_AUDIO" \
  --root "$MODEL_ROOT" --device "$DEVICE" --output "$WORK_DIR/transcript.json"
```

Compare the reported backend, device, model and compute type to the configuration. Use the actual `asr` object for the source map. Keep the original transcript and quality counters in the task directory through review. Run normalization on its JSON output. Inference reads local verified assets in offline mode. On missing files or a failed profile check, use setup before retrying.
