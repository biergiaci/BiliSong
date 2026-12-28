# Changelog

All notable changes to **知音 · Resona (`resona`)** are documented in this file.

## [0.3.0] - 2026-11-29

### Added
- **Homepage Live Multi-Source Racing Rail & Unlimited Local Libraries (`#sourceRail` + `POST /api/v1/library/pick-folder`)**:
  - Lists all music catalogs directly on the homepage (`Shazam`, `NetEase`, `AudD`, `ACRCloud`, `Community`, each user local library pill with track count, inline `↻` re-scan & `✕` remove, plus `+ Add Local Library` launching native macOS Finder / desktop picker or an inline path bar to add unlimited offline folders).
  - True concurrent per-source racing in `run_pipeline()` with early-window waveform verification, live SSE `source_state` updates (`searching → verifying → hit / miss / skipped`), first-verified-win cancellation, green-popping winning source pill, and automatic bottom-dock playback right from the matched green beat.
- **Offline Local Private Reference Library (`resona library` & offline matching)**:
  - Pure-local incremental STFT-Chroma SQLite indexer (`~/.cache/resona/local_library.db`) supporting arbitrary local OST, BGM, or royalty-free folders across 14 audio/video formats via bundled `ffmpeg` (with cross-folder non-destructive indexing lock for concurrent folder racing).
  - Two-stage offline matcher (fast vectorized Chroma prefilter → exact 120–5000 Hz bandpass sliding NCC waveform verification), `--offline` / `--library-dir` CLI flags, MCP tool `index_local_music_library`, direct local-master playback in the bottom player dock, and Web UI management via the homepage rail & Settings modal (blocked with `403` in remote mode).
- **Optional ACRCloud Engine (`acrcloud`)**:
  - Pure-Python HMAC-SHA1 REST client (`src/resona/providers/acrcloud.py`) supporting both commercial `metadata.music` (including direct YouTube video extraction) and `metadata.humming` melody matches.
  - Configurable via env vars (`ACRCLOUD_HOST`, `ACRCLOUD_ACCESS_KEY`, `ACRCLOUD_ACCESS_SECRET`), `resona config --acrcloud-*`, or the Web UI Settings sheet (write-only secrets; never echoed over HTTP) and auto-enabled whenever configured.
- **Iceberg Minimalist macOS Web Client & Mini Music Player (`resona ui`)**:
  - Glacier Light & Obsidian Dark dual themes with system preference sync, permanently pinned frosted Context Sidebar (zero phantom audio — every imported, recorded, processing, and played track persists cleanly in SQLite), and PWA manifest.
  - **3-Way Input Source Segmented Control** (`Upload File | System Audio | Microphone`): subordinate `Find a Song / Full Tracklist` and `Full / Time Range` options appear strictly under `Upload File`; `System Audio` (`getDisplayMedia`) and `Microphone` (`getUserMedia`) provide zero-clutter one-click live recording with real-time 60fps canvas visualization and automatic full-clip single-song identification.
  - **Dual-Layer Pro Waveforms, 2D Log-Mel Spectrograms & Unified Player Dock**:
    - Server-side `compute_pro_waveform()` + disk-cached `/api/v1/jobs/{id}/waveform` endpoint computing asymmetric peaks, RMS core, speech-band ratios, and compact 48-band base64 `uint8` 2D Log-Mel spectrograms (`45 Hz–7.8 kHz`).
    - Synchronized `[ Waveform | Spectrum ]` segmented switch on both the top input card and bottom dock with hardware-accelerated offscreen bitmap rendering and Light/Dark emerald-green & sapphire-blue studio color ramps.
    - Fixed **green** whole-clip input waveform/spectrogram card automatically generated & archived on upload or Stage 1 extraction (`clip_ready` SSE event).
    - Full-width edge-to-edge bottom music dock with **blue** full-track waveform/spectrogram where the verified matched section is rendered directly in **green**, live 60fps progress playhead, click-to-seek, and drag-to-draw custom A–B segment looping.
  - **14-Language Localization & Script-Adaptive Typography Logo**:
    - Full 175-key localization across `en`, `zh-CN`, `zh-TW`, `ja`, `ko`, `fr`, `de`, `es`, `pt`, `it`, `ru`, `vi`, `id`, `tr`, with browser auto-detection and persistent preference via `resona config --lang` and `GET/PUT /api/v1/config`.
    - Synchronized top-left & hero vector typography Logo adapting automatically by script: 4 regional CJK Song/Mincho/Myungjo typefaces (`Songti SC`, `Songti TC`, `Hiragino Mincho ProN`, `AppleMyungjo`) for `知音 · RESONA`, minimalist editorial serif `Resona` for Latin locales, and `Резона · RESONA` for Cyrillic.
- **HTTP REST / SSE Batch Queue Server (`resona serve`)**:
  - SQLite-backed persistent job store (`~/.cache/resona/jobs.db`) with bounded concurrency (`--concurrency`) and optional webhooks.
  - Endpoints: `/api/v1/identify`, `/api/v1/batch`, `/api/v1/batches/{batch_id}`, `/api/v1/tracklist`, `/api/v1/verify`, `/api/v1/upload`, `/api/v1/preview`, `/api/v1/tracks/resolve`, `/api/v1/library`, `/api/v1/library/pick-folder`, `/api/v1/library/index`, `/api/v1/library/remove`, `/api/v1/jobs/{id}/events` (SSE), `/clip`, `/track`, `/waveform`, `/report.md`, `/health`, `/config`, and `/docs` (OpenAPI).
  - Security guardrails: loopback default (`127.0.0.1`), constant-time `--api-key` auth, and automatic local filesystem path blocking in remote mode.
- **Native MCP Server (`resona mcp`)**:
  - Compatible with both `mcp 2.x` (`MCPServer`) and `mcp 1.x` (`FastMCP`), exposing 7 structured tools (`identify_bgm`, `batch_identify_bgm`, `tracklist_bgm`, `verify_bgm_candidate`, `mine_bilibili_music_clues`, `index_local_music_library`, `check_resona_environment`).
- Multilingual READMEs (`README.md`, `README.zh-CN.md`, `README.ja.md`) with Light/Dark adaptive SVG banners, 2×2 2K screenshots, and compliance notice.

### Fixed
- Eliminated temporary candidate WAV slug collisions across multi-source URLs in `_verify_fingerprint_candidates` and added automatic transient download retries for `yt-dlp`.
- Preserved original uploaded filenames (`source_title`) across `upload:<id>` staging and promotion into `identify` / `tracklist` jobs instead of exposing random hex upload stems.

## [0.2.0] - 2026-11-29

### Added
- Automatic URL `?t=` / `&t=` / `#t=` timestamp detection, `?p=N` multi-part retention, and `b23.tv` short-link expansion.
- Zero-dependency center vocal cancellation (`L−R` stereo side-channel) with mono-source safety guard and speech-ratio auto-routing.
- Local content-addressed disk cache (`~/.cache/resona/`) with `resona cache info|clear` and `--no-cache`.
- Three-tier candidate audio lookup for verification (`Apple Music preview → YouTube → Bilibili bilisearch`).
- YouTube official music attribution/chapter/description clues and Bilibili pinned/top comment clues.
- Full-video tracklist generator (`resona tracklist`) with silence-aligned segmentation and adjacent-hit merging.
- Acoustic benchmark regression tests and GitHub Actions CI matrix (Python 3.10–3.12).

### Fixed
- Injected bundled `imageio-ffmpeg` standard-name shim directory into `PATH` so `yt-dlp`'s `FFmpegFD.available()` enables fast partial-range downloads.

## [0.1.0] - 2026-11-29

### Added
- Initial release built on the evidence-first verification philosophy of `Snoop2023/video-background-music-identification-skill` (MIT).
- Standalone CLI with zero-friction shortcut (`resona "<url_or_file>"`), silence-based intro clipping, bundled `imageio-ffmpeg` fallback, Shazam + pure-Python NetEase audio fingerprint providers, speed-variant scanning, Bilibili anthology (`ugc_season`) cross-episode danmaku clue mining, two-stage bandpass NCC + Chroma verification, Rich & Markdown reports, and portable `skills/resona/SKILL.md`.
