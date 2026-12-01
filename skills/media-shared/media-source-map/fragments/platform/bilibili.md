# Platform Guide: Bilibili

The user provided one Bilibili video URL: `bilibili.com/video/BV…` (including `www.` and `m.`) or a `b23.tv` short link. This guide covers the whole acquisition and replaces the generic online-video fragment.

- Preserve the original URL as the source identity. The stable source ID is the BV ID that the metadata reports, also for a `b23.tv` link. Keep downloads in the task-owned workspace.
- Set `COOKIE_BROWSER` from the resolved `cookie_browser` configuration. Cookie data remains in the selected browser profile.
- Every request goes through the shared acquisition script. It runs `yt-dlp` with its `default` extra and Node.js as the JavaScript runtime, tries the attempts listed in `--attempts` in order, verifies downloaded media, and appends each run to `$WORK_DIR/acquisition.json`. Each run also prints one JSON line with `outcome`, `failure`, `path`, and one entry per attempt. Never write a downloader of your own, and never retry by hand with other flags.

```bash
ACQUIRE="$SOURCE_MAP_ROOT/scripts/acquire_online_media.py"
```

## Attempt order on Bilibili

Every request starts with the browser's cookies. When the cookies cannot be read, the script moves to the next attempt without asking. This covers a missing profile, a Chrome Safe Storage key that a background process cannot decrypt, zero extracted cookies, and `EPERM` on the cookie database. Background workers commonly hit one of these.

- Title, metadata, and subtitles: `--attempts cookie,anonymous`.
- Media: `--attempts cookie,anonymous-chunked`. Bilibili's CDN often answers a whole-file GET with HTTP 403 or 567 while it serves the same URL as small Range requests (HTTP 206). `anonymous-chunked` drops the cookies and fetches 128 KiB Range requests. It is the only fallback; when it fails too, stop.

## Steps

- Read the source title before resolving the task paths. The `title` field of the printed line holds it:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" title "$URL" \
  --attempts cookie,anonymous --cookie-browser "$COOKIE_BROWSER"
```

- Save the full metadata in `WORK_DIR` and read its summary:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" metadata "$URL" --work-dir "$WORK_DIR" \
  --attempts cookie,anonymous --cookie-browser "$COOKIE_BROWSER"
uv run --no-project -- python "$SOURCE_MAP_ROOT/scripts/summarize_online_source.py" "$WORK_DIR/source.json"
```

- The summary gives title, BV ID, duration, availability, chapters, subtitle candidates, and video and audio formats without URLs. Bilibili seldom states a source language, so the summary keeps every subtitle candidate. `source.json` keeps the full inventory until task cleanup; query a specific field from it when the summary is not enough, and never print the whole file.
- Subtitle candidates: `danmaku` holds viewer comments, never speech; do not select it. Platform CC subtitles are `manual` and are often listed only when cookies work; `ai-…` tracks are Bilibili's speech recognition: yt-dlp lists them with the manual subtitles, so download them with `--kind manual`, but record their provenance as `platform-auto`. Apply common source preparation to the rest. Download a selected track by its exact tag:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" subtitle "$URL" --work-dir "$WORK_DIR" \
  --language "$LANGUAGE_TAG" --kind manual --attempts cookie,anonymous --cookie-browser "$COOKIE_BROWSER"
```

- Formats: Bilibili serves separate video-only and audio-only formats. For the visual input, pick a video-only format whose resolution keeps on-screen text readable. At that resolution, prefer `avc1` over `hvc1` or `av01`. A summary that lacks the higher resolutions without cookies is normal; work with what is listed. For audio, pick the highest-bitrate audio-only `m4a`.
- Materialize both by ID. The script accepts a file only when ffprobe finds the streams the format declares, the duration matches the metadata within max(1 s, 0.5%), and FFmpeg decodes it completely. The printed `path` is the verified file:

```bash
uv run --no-project --python 3.12 -- python "$ACQUIRE" media "$URL" --work-dir "$WORK_DIR" \
  --format "$VIDEO_FORMAT_ID" --role visual --source-json "$WORK_DIR/source.json" \
  --attempts cookie,anonymous-chunked --cookie-browser "$COOKIE_BROWSER"
uv run --no-project --python 3.12 -- python "$ACQUIRE" media "$URL" --work-dir "$WORK_DIR" \
  --format "$AUDIO_FORMAT_ID" --role audio --source-json "$WORK_DIR/source.json" \
  --attempts cookie,anonymous-chunked --cookie-browser "$COOKIE_BROWSER"
```

## When a run fails

The printed `failure` decides the next step:

- `subtitle_failed`: continue without that track; common source preparation falls back to ASR.
- `media_invalid`: the download finished but missed a stream, came out short, or failed to decode. For example, a preview-only source yields a short file. Stop.
- `media_denied`: every attempt was refused or failed. Stop. Trying other formats does not help, because they share the CDN.
- `login_required`: the metadata or an error says the video needs an account (premium, paid, or preview only), and the cookies did not provide one. Anonymous requests cannot help. Stop.
- `metadata_failed` or `tool_unavailable`: stop.

To stop, report the failure class and the last printed run line, then end acquisition. The record holds the BV ID, format, attempt methods, HTTP statuses, and timings, and none of the cookies or signed media URLs. Supplying local media, fixing a login, and retrying later belong to the caller.
