---
name: resona
description: >-
  Extract, separate, identify, and waveform-verify background music (BGM, intros, OSTs, or full-video tracklists)
  from Bilibili, YouTube, share text, or local video/audio files via the standalone `resona` CLI.
  Use whenever a user asks to identify a song in a video, clip an intro theme, generate a video BGM tracklist,
  or independently verify a candidate track against noisy or narrated audio.
---

# resona — Evidence-Verified Video BGM Identification

`resona` is a standalone CLI tool (`resona`) that handles deterministic downloading, clipping, offline local private reference library matching (`resona library`), multi-engine fingerprinting (Shazam + pure-Python NetEase + optional ACRCloud commercial/humming + optional AudD), zero-dependency center-vocal cancellation (`L-R`), community clue mining (Bilibili anthology danmaku/comments + YouTube music metadata), and local 2-stage waveform/Chroma verification.

## Standard Workflow

1. Run the unified pipeline in strict JSON mode (`stdout` contains only valid JSON):
   ```bash
   resona "<url_or_share_text_or_local_file>" --json
   ```
   - URLs containing `?t=` / `&t=` or `b23.tv` short links are expanded and time-aligned automatically.
   - Pass `--intro` to force silence-based intro detection, or `--range 0:00-0:45` for an explicit span.
   - Pass `--side` for narrated stereo clips (zero-dependency center vocal removal), or `--demucs` when `resona[speech]` is installed.
   - Pass `--export-clip <path.mp3>` when the user also wants the cleanly clipped audio file.
   - For full-video multi-song identification, use `resona tracklist "<target>" --verify --json`.

2. Act on the returned `verdict`:
   - `VERIFIED_MASTER` / `VERIFIED_MODIFIED`: Report `winner` directly with aligned original timestamps, playback URL, NCC vs background P99 metrics, and rejected false positives.
   - `MELODY_MATCH`: Clearly distinguish composition match from exact master (cover, live, remix, or extended arrangement).
   - `CLUES_FOUND` / `UNIDENTIFIED`: Use the returned `clues`, `suggested_queries`, and optionally extracted frames/audio listening to hypothesize additional candidate searches (e.g., bilingual game/film OST titles or extended versions), then validate every hypothesis objectively via:
     ```bash
     resona verify <extracted_wav> "<candidate_url_or_file>" --json
     ```

## Atomic Subcommands

- `resona doctor`: Check ffmpeg, yt-dlp, Shazam, pure-Python NetEase, side-channel removal, cache, and optional Demucs.
- `resona ingest <target> -o <dir> [--intro | --range START-END] --json`
- `resona separate <audio> -o <dir> --mode side|hpss|demucs`
- `resona match <audio> --engines shazam,ncm --speed-scan --json`
- `resona clues <bilibili_url> --json`
- `resona verify <query_wav> <candidate_path_or_url> --json`
- `resona tracklist <target> [--step 35 --verify] --json`
- `resona library add|remove|list|index|search [path] --json`
- `resona config [--lang ...] [--acrcloud-host ... --acrcloud-key ... --acrcloud-secret ...]`
- `resona cache info|clear`

## Guardrails

- Never present an unverified single-window fingerprint hit as confirmed.
- Keep local absolute paths redacted by default (`--include-paths` only for private local audits).
- Never bypass paywalls, login gates, or CAPTCHAs.
