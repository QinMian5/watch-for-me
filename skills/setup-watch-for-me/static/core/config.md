# Watch for Me configuration contract

The shared [configuration contract](../../../media-shared/media-source-map/core/configuration.md) defines the locations, precedence, schema, path resolution, and validation that every Watch for Me skill uses. Read it before drafting, then write that schema with resolved values to the selected location.

## Writing the configuration

Repository scope requires an actual repository root. Repository configuration is machine-local because it records platform, browser, device, and backend choices, so setup adds it to the local Git exclude file; the shared `.gitignore` and Git index continue to describe project artifacts. Preserve an explicitly requested absolute output path.

Setup chooses each value as follows:

- `schema_version` is integer `3`.
- `target_language` is the language tag the user confirms.
- `output_root` is the confirmed absolute or relative path.
- `cookie_browser` is a confirmed `yt-dlp` browser selector, or null for local-only use.
- Use the verified `qwen3-mlx` or `qwen3-torch` profile from the ASR fragment. Preserve existing language, output and browser settings on upgrade. Use full paths to the Python executable and persistent model root.
- Set `diarization.campp` to the verified local CAM++ file alongside the Community-1 settings. Keep the diarization block null while speaker setup is incomplete. Never put tokens or voiceprints in configuration.
