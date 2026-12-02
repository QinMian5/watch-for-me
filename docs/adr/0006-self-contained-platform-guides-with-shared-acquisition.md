---
status: accepted
---

# Give each Source Platform a self-contained guide and share one acquisition script

Online acquisition used one generic fragment for every site, and its only advice after a failed download was to try another format. On Bilibili, about half of the batch tasks hit HTTP 403/567 on media requests. Each agent then rediscovered the same workaround, Range requests in small chunks, and wrote its own download script. Platform knowledge had nowhere to live, and acquisition was never verified the same way twice.

`media-source-map` now routes an online source along a `source_platform` axis. When a Source Platform has a Platform Guide, the agent reads only that guide. The guide covers title, metadata, timed text, and media acquisition from start to finish. When no guide matches, the generic `online-video` fragment applies. The guide declares which attempts to make and in what order. A shared `acquire_online_media.py` runs those attempts, verifies each result (required streams, duration against metadata, full decode), and writes a structured attempt record without cookies or signed URLs. Frame extraction gets its own shared script for the same reason: agents had been choosing an FFmpeg build that could not encode WebP.

## Considered options

- **Layer a platform guide over the generic fragment.** This avoids repeating the common steps. The agent would then need two acquisition documents and would have to work out which steps the guide overrides, which is the kind of cross-reading that already produced inconsistent runs. Self-contained guides accept the duplication in exchange for one document per route.
- **Guidance only, no script.** This keeps the skill text-only, but every run would keep writing its own downloader and its own idea of "downloaded". The failure record would differ each time, so a reviewer could not tell from it whether to retry, supply the media, or investigate the worker.
- **Per-platform attempt lists as YAML data.** This was deferred, because Bilibili is the only platform with a guide so far.

## Consequences

A fix to a common step, such as subtitle selection, must be applied to every Platform Guide as well as the generic fragment. When Watch for Me runs out of attempts, it stops and hands back the attempt record. Supplying local media, re-dispatching, or fixing a login belongs to the caller.
