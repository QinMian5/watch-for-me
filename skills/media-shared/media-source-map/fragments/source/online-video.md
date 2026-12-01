# Source: online video

The user provided one online video URL that `yt-dlp` can inspect, and no Platform Guide matched its Source Platform. This fragment covers the whole acquisition; a matched Platform Guide replaces it.

- Preserve the original URL as the source identity and keep downloads in the task-owned workspace.
- Set `COOKIE_BROWSER` from the resolved `cookie_browser` configuration. Cookie data remains in the selected browser profile.
- Every request goes through the shared acquisition script. It runs `yt-dlp` with its `default` extra and Node.js as the JavaScript runtime, tries the attempts listed in `--attempts` in order, verifies downloaded media, and appends each run to `$WORK_DIR/acquisition.json`. Each run also prints one JSON line with `outcome`, `failure`, `path`, and one entry per attempt. Never write a downloader of your own.

```bash
ACQUIRE="$SOURCE_MAP_ROOT/scripts/acquire_online_media.py"
```

- Read the source title before resolving the task paths. The `title` field of the printed line holds it:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" title "$URL" \
  --attempts cookie --cookie-browser "$COOKIE_BROWSER"
```

- Save the full metadata in `WORK_DIR` and read its summary:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" metadata "$URL" --work-dir "$WORK_DIR" \
  --attempts cookie --cookie-browser "$COOKIE_BROWSER"
uv run --no-project -- python "$SOURCE_MAP_ROOT/scripts/summarize_online_source.py" "$WORK_DIR/source.json"
```

- The summary gives title, stable extractor ID, duration, license, chapters, original-language subtitle candidates, and original-audio and video formats, with manual subtitles and automatic captions kept distinct. It leaves out URLs, translated tracks, dubbed audio, and storyboards, and counts what it left out. When the source language is unknown, it keeps every candidate. `source.json` keeps the full inventory until task cleanup; query a specific field from it when the summary is not enough, and never print the whole file.
- When common source preparation selects a subtitle, download its exact language tag; `--kind` is `manual` for a platform subtitle and `automatic` for an automatic caption. The printed `path` is the subtitle file:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" subtitle "$URL" --work-dir "$WORK_DIR" \
  --language "$LANGUAGE_TAG" --kind manual --attempts cookie --cookie-browser "$COOKIE_BROWSER"
```

- Materialize the selected visual format by ID, and the selected audio format when separate audio is required. The script accepts a file only when ffprobe finds the streams the format declares, the duration matches the metadata within max(1 s, 0.5%), and FFmpeg decodes it completely. The printed `path` is the verified file:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" media "$URL" --work-dir "$WORK_DIR" \
  --format "$VIDEO_FORMAT_ID" --role visual --source-json "$WORK_DIR/source.json" \
  --attempts cookie --cookie-browser "$COOKIE_BROWSER"
uv run --no-project --python 3.12 -- python "$ACQUIRE" media "$URL" --work-dir "$WORK_DIR" \
  --format "$AUDIO_FORMAT_ID" --role audio --source-json "$WORK_DIR/source.json" \
  --attempts cookie --cookie-browser "$COOKIE_BROWSER"
```

## When a run fails

The printed `failure` decides the next step:

- `media_denied` or `media_invalid`: choose another suitable format from the summary and run `media` again with it. The record keeps both runs. When no suitable format is left, stop.
- `subtitle_failed`: continue without that track; common source preparation falls back to ASR.
- `metadata_failed`, `login_required`, or `tool_unavailable`: stop.

To stop, report the failure class and the last printed run line, then end acquisition. Supplying local media, fixing a login, and retrying later belong to the caller.
