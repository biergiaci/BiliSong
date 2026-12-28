<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/banner-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/banner-light.svg" />
    <img src="assets/banner-light.svg" alt="知音 · Resona" width="100%" />
  </picture>
</p>

<br/>

<h2 align="center">Hear it. Find it. Play it.</h2>

<p align="center">
  Catch a melody in any video, clip, or browser tab — find the real song and play it right from that moment.<br/>
  Works even over voices, speed edits, and your own local music folders.
</p>

<p align="center">
  <sub>
    <a href="LICENSE">MIT License</a> &nbsp;·&nbsp;
    Free &amp; Open Source &nbsp;·&nbsp;
    14 Languages &nbsp;·&nbsp;
    <a href="https://github.com/HerrFaustus/resona/actions/workflows/ci.yml">CI Passing</a>
  </sub>
</p>

<p align="center">
  <b>English</b> &nbsp;·&nbsp;
  <a href="README.zh-CN.md">简体中文</a> &nbsp;·&nbsp;
  <a href="README.ja.md">日本語</a>
  &nbsp;&nbsp;&nbsp;|&nbsp;&nbsp;&nbsp;
  <a href="#ready-in-three-lines">Quick Start</a> &nbsp;·&nbsp;
  <a href="#made-for-every-melody-that-catches-your-ear">Why Resona</a> &nbsp;·&nbsp;
  <a href="#designed-to-stay-quiet">The App</a> &nbsp;·&nbsp;
  <a href="#under-the-hood">Under the Hood</a>
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-spectrum.png" alt="知音 · Resona — Find the melody and play it right from the matched moment" width="98%" />
  <br/>
  <sub>
    Paste a link, drop a clip, or listen live. The moment a song is found, the full track loads right at the matching passage — switch between waveform and spectrum, or drag to loop your favorite bars.
  </sub>
</p>

<br/>

---

<br/>

<h2 align="center" id="ready-in-three-lines">Ready in three lines.</h2>

<p align="center">
  Runs privately on your computer. No accounts, no API keys, no extra setup.
</p>

```bash
git clone https://github.com/HerrFaustus/resona.git && cd resona
pip install -e ".[all]"
resona ui
```

<p align="center">
  <sub>
    Opens at <code>http://127.0.0.1:8765</code> &nbsp;·&nbsp; Requires Python 3.10+
  </sub>
</p>

<br/>

---

<br/>

<h2 align="center" id="made-for-every-melody-that-catches-your-ear">Made for every melody that catches your ear.</h2>

<p align="center">
  Ordinary song finders give up the moment someone talks over the music — or hand you the wrong track.<br/>
  Resona searches everywhere at once and only speaks up when it's genuinely the same song.
</p>

<br/>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/bento-en-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="assets/bento-en-light.svg" />
    <img src="assets/bento-en-light.svg" alt="Resona Highlights — Search Everywhere, Right Song & Exact Moment, Your Own Folders, Real Videos" width="100%" />
  </picture>
</p>

<br/>

---

<br/>

<h2 align="center" id="designed-to-stay-quiet">Designed to stay quiet.</h2>

<p align="center">
  A calm, native-feeling player in Light and Dark themes — localized across 14 languages<br/>
  so nothing stands between you and the music you're looking for.
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-light.png" alt="Resona Light Theme — Search bar, live sources, and + Add Local Library" width="94%" />
  <br/>
  <sub><b>Your music sources, one tap away</b> — Toggle any source on or off, or click <code>+ Add Local Library</code> to keep adding your own music and OST folders.</sub>
</p>

<br/>

<p align="center">
  <img src="assets/screenshot-record.png" alt="Resona Live System Audio & Microphone Capture" width="48%" />&nbsp;<img src="assets/screenshot-settings.png" alt="Resona Optional Settings" width="48%" />
  <br/>
  <sub><b>Listen to what's playing right now</b> (System Audio or Mic) &nbsp;&nbsp;·&nbsp;&nbsp; <b>Optional humming &amp; commercial catalog boost</b></sub>
</p>

<br/>

- **Starts right on the part you loved.** The instant your song is found, the full track opens in the bottom player and starts playing right at the highlighted green passage.
- **Drag to loop your favorite bars.** The waveform *is* the player — click anywhere to jump, switch between waveform and colorful frequency view, or **drag across any section to loop it on repeat** (`Esc` or click outside to play the full song).
- **Drop anything you heard it in.** Paste a Bilibili or YouTube link (even messy mobile share text), drag in an audio/video file, paste multiple links at once, or record live from a browser tab or speaker.
- **Find every track in a long video.** Switch to *Tracklist* to map out all the background songs across an entire video.
- **Never lose a song you found.** Every clip, recording, and matched song stays neatly saved in your left sidebar.

<br/>

---

<br/>

<h2 align="center" id="under-the-hood">Under the hood.</h2>

<p align="center">
  Curious how Resona listens past voiceovers, avoids false matches, or plugs into your CLI, API, and AI agents?<br/>
  Everything engineering lives quietly below.
</p>

<br/>

<details>
<summary><b>How It Works &amp; Supported Sources</b> &nbsp;—&nbsp; Parallel racing, local acoustic verification &amp; honest limits</summary>

<br/>

Search runs across cloud catalogs, community clues, and your own local folders concurrently over SSE; final verification runs **100% locally** on your machine.

| Layer | Source | Runs Where | Best For |
|---|---|---|---|
| **Your Local Libraries** | Unlimited folders via `+ Add Local Library` / `resona library add` | **100% Local** | Game OST albums, owned stock packs, private archives |
| **Built-In Engines** | **Shazam**, **NetEase** *(pure Python — no Node.js/Go/WASM)*, **AudD** | Cloud | Global pop &amp; film scores + Chinese, Japanese, ACG, Touhou &amp; game OSTs |
| **Extended Catalog** | **ACRCloud** *(optional personal keys)* | Cloud | Broader commercial/stock music + **humming recognition** |
| **Community Clues** | **YouTube credits/chapters** &amp; **Bilibili comments/danmaku** | Cloud | Uncatalogued game rips, fan remixes, and extended edits |
| **Local Acoustic Referee** | **120–5000 Hz Bandpass Sliding NCC + 12-bin Chroma** | **100% Local** | Rejects false positives and pins down exact timestamps, speed shifts, or covers |

**Audio preprocessing &amp; verification details:**
- Bundled `ffmpeg` via `imageio-ffmpeg` (no system binary install needed).
- Automatic stereo `L−R` center-vocal cancellation and HPSS harmonic separation for voiceover-heavy clips, plus `0.90×–1.15×` speed-variant scanning.
- Local libraries are incrementally indexed into SQLite (`local_library.db`) using 5 fps STFT Chroma (`float16`), then verified with exact bandpass NCC.
- Synchronized 1D dual-layer waveforms (peak + RMS) and 48-band `45 Hz–7.8 kHz` 2D Log-Mel spectrograms rendered at 60 fps.

**Four structured verdicts:**
- **`VERIFIED_MASTER`** — Confirmed original master (millisecond waveform alignment).
- **`VERIFIED_MODIFIED`** — Sped-up or pitched original (reports recovered speed factor, e.g. `1.10×`).
- **`MELODY_MATCH`** — Cover, live performance, or remix (different waveform, strong melody alignment).
- **`CLUES_FOUND` / `UNIDENTIFIED`** — Not confirmed; surfaces community leads and rejected false hits without guessing.

> **Honest limits:** Unlisted stock/royalty-free music absent from both your local folders and comments (adding ACRCloud or your local folder helps greatly), private unreleased rips with zero mentions, humming without ACRCloud enabled, and DRM/paywalled/login-gated streams remain outside scope.

</details>

<details>
<summary><b>Supported Inputs</b> &nbsp;—&nbsp; Links, mobile share text, 14 media formats &amp; auto-batch</summary>

- **Links**: Bilibili (`BV...`, `b23.tv` short links, `?p=N`, `?t=125`), YouTube (`youtube.com/watch`, `youtu.be`, `&t=`), and direct audio URLs.
- **Mobile Share Snippets**: Paste raw share text copied from Bilibili/YouTube apps — URLs and `BV` IDs are extracted automatically.
- **Local Files (14 formats)**: `.mp3`, `.wav`, `.flac`, `.m4a`, `.aac`, `.ogg`, `.opus`, `.wma`, `.aiff`, `.aif`, `.webm`, `.mp4`, `.mkv`, `.mov`.
- **Auto-Batch**: Paste multiple links (one per line) into the Web search bar to launch a bounded-concurrency batch queue.
- **Live Capture**: Browser tab/system audio (`Chrome` / `Brave` / `Edge`) and speaker capture via microphone.

</details>

<details>
<summary><b>CLI Reference</b> &nbsp;—&nbsp; 14 subcommands</summary>

```bash
# Quick identify (honors ?t= timestamps, expands short links, or slices a custom range)
resona "https://www.bilibili.com/video/BV1n14y1H7ao/"
resona "https://www.bilibili.com/video/BV1n14y1H7ao/?t=125" --duration 30
resona "https://www.bilibili.com/video/BV1n14y1H7ao/" --range 0:00-0:44.5 --export-clip ./intro.mp3 --report ./report.md
resona ./clip.mp4 --json                        # Pure JSON stdout (local paths redacted by default)

# Full-video timestamped tracklist
resona tracklist "https://www.bilibili.com/video/BV1n14y1H7ao/" --step 45 --verify

# Offline local private reference library
resona library add ~/Music/OST                  # Incremental Chroma index
resona library list                             # Configured folders & track counts
resona library index                            # Re-scan only new or changed files
resona library search ./clip.wav                # 100% offline search + millisecond waveform proof
resona library remove ~/Music/OST               # Remove folder & prune index
resona ./clip.mp4 --offline --library-dir ~/Music/OST

# Config, servers & diagnostics
resona config --lang en --theme auto
resona config --acrcloud-host identify-ap-southeast-1.acrcloud.com \
              --acrcloud-key YOUR_KEY --acrcloud-secret YOUR_SECRET
resona ui                                       # Local Web App + API (127.0.0.1:8765)
resona serve --host 0.0.0.0 --port 8765 --api-key "secret"  # Remote-safe headless API
resona mcp                                      # Native MCP server (stdio)
resona doctor                                   # Environment & engine health check
resona cache info && resona cache clear         # Inspect or clear ~/.cache/resona

# Power-user atomic steps
resona ingest "<url>" -o ./out --intro
resona separate ./audio.wav -o ./out --mode side|hpss|demucs
resona match ./audio.wav --engines shazam,ncm,acrcloud --speed-scan
resona clues "https://www.bilibili.com/video/BV1n14y1H7ao/"
resona verify ./clip.wav "https://www.youtube.com/watch?v=..."
```

Optional neural vocal separation for mono speech-heavy audio: `pip install -e ".[speech]"` (adds Demucs via `--demucs`).

</details>

<details>
<summary><b>HTTP / SSE API &amp; Native MCP Server</b> &nbsp;—&nbsp; OpenAPI docs, 7 MCP tools &amp; Agent Skill</summary>

Start the headless server (`http://127.0.0.1:8765/docs` serves interactive OpenAPI docs):

```bash
resona serve --host 127.0.0.1 --port 8765 --concurrency 2
```

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/v1/identify` | `POST` | Queue single search (`wait=true` for sync scripts; supports `engines`, `clues`, `library_dirs`, `offline`, `time_range`) |
| `/api/v1/batch` · `/batches/{id}` | `POST/GET` | Submit up to 100 targets with SQLite persistence, bounded concurrency &amp; optional webhook |
| `/api/v1/tracklist` · `/verify` | `POST` | Generate full tracklists or waveform-verify any two audio clips directly |
| `/api/v1/upload?register=1` | `POST` | Upload local media (up to 512 MB) and archive immediately in the sidebar |
| `/api/v1/jobs/{id}/events` | `GET` | SSE live stream (`source_state` per-source racing, early `clip_ready` waveform, progress &amp; `done`) |
| `/api/v1/jobs/{id}/waveform` | `GET` | Disk-cached 1D waveform &amp; 2D Log-Mel spectrogram JSON (`source=track\|clip`, `bins=64..720`) |
| `/api/v1/jobs/{id}/track` · `/clip` · `/report.md` | `GET` | Stream or download original MP3, input clip MP3, or Markdown report |
| `/api/v1/library` · `/pick-folder` · `/index` · `/remove` | `GET/POST` | Manage offline local folders &amp; native folder picker (returns `403` in remote mode) |
| `/api/v1/config` · `/health` | `GET/PUT` | Language, theme, write-only ACRCloud keys &amp; diagnostics |

**Native MCP Server (`resona mcp`)** — drop into Claude Desktop, Cursor, Antigravity, or Codex:

```json
{
  "mcpServers": {
    "resona": {
      "command": "resona",
      "args": ["mcp"]
    }
  }
}
```

Exposes **7 structured tools**: `identify_bgm`, `batch_identify_bgm`, `tracklist_bgm`, `verify_bgm_candidate`, `mine_bilibili_music_clues`, `index_local_music_library`, and `check_resona_environment`.  
A portable Agent Skill is bundled at [`skills/resona/SKILL.md`](skills/resona/SKILL.md).

</details>

<details>
<summary><b>FAQ &amp; Privacy</b> &nbsp;—&nbsp; Browser capture, autoplay, storage &amp; security guardrails</summary>

- **Why doesn't System Audio capture work in Safari?**  
  Safari does not expose tab/system audio in `getDisplayMedia`. Use **Chrome, Brave, or Edge** and check *"Share audio"* in the picker.
- **Why didn't the matched song start playing out loud automatically?**  
  Resona cues the track right at the matched green timestamp and starts playback. If a browser's autoplay policy blocks audio after a longer search, the Play button pulses gently so one click starts right on the beat.
- **Where are config, history, and caches stored?**  
  Preferences live in `~/.config/resona/config.json`. Cached downloads, SQLite history (`jobs.db`), and local library fingerprints (`local_library.db`) live in `~/.cache/resona/`.
- **Are ACRCloud keys and local paths protected?**  
  Yes. `GET /api/v1/config` and `resona config --json` **never echo secrets back**. In remote server mode (`--host 0.0.0.0`), local disk paths, library endpoints, and the folder picker are blocked with `403`, and `--api-key` uses constant-time comparison.
- **Can microphone mode recognize humming?**  
  Built-in free engines match recorded music only (hold the mic near a speaker). To identify humming, click the dashed **ACRCloud** pill on the homepage and enter your own ACRCloud keys with humming enabled.

</details>

<br/>

---

<p align="center">
  <sub>
    Built for personal music discovery and archival attribution. Ships no copyrighted recordings or proprietary binaries.<br/>
    Inspired by <a href="https://github.com/Snoop2023/video-background-music-identification-skill">video-background-music-identification-skill</a> (<a href="THIRD_PARTY_NOTICES.txt">Notices</a>) &nbsp;·&nbsp;
    <a href="LICENSE">MIT License</a> &nbsp;·&nbsp;
    <a href="CHANGELOG.md">Changelog</a>
  </sub>
</p>
