# Reviewing Qwen output

Use Qwen3-ASR-1.7B for the original words, and ForcedAligner-0.6B for timing. Silero v6.2 runs on every complete 512-sample frame at 16 kHz. At about 60 seconds, select the last pause below 0.35 for at least 500 ms. Retain silence, all speech, and the final partial frame. Both decoders receive the complete time range. The official PyTorch backend may subdivide long inputs internally.

Check language, coverage and repeated text against the source. Zero-length, reversed, out-of-range and overlong alignment units cannot anchor words. Word text preserves ASR spelling and punctuation. A word or cue with `join_left` follows the previous token without a space. A cue marked `partial` has times for only part of its text. Review both `partial` and `window` cues against the recording before assigning a speaker. Short rechecks can fill gaps only on corroborated text and timing. Keep uncertain content marked. Do not infer silence from an empty decode alone. For ambiguous passages listen to the corresponding source range.

Use original-language timed tracks when they qualify. They still use Community-1 and CAM++ for unknown or multiple speakers. Neither the aligner nor voice similarity can establish a person's name.
