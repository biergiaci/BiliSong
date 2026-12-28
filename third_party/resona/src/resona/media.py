"""Media ingestion, URL extraction, ffmpeg auto-fallback, and silence-based intro clipping."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

import soundfile as sf

from resona.cache import get_cached_file, put_cached_file
from resona.models import ClipInfo, SourceInfo

_URL_RE = re.compile(r"https?://[^\s\"'<>\]\)]+", re.IGNORECASE)
_BVID_RE = re.compile(r"\b(BV[0-9A-Za-z]{10})\b")
_HMS_TS_RE = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+(?:\.\d+)?)s?)?$", re.IGNORECASE)
_SILENCE_START_RE = re.compile(r"silence_start:\s*([0-9.]+)")
_SILENCE_END_RE = re.compile(r"silence_end:\s*([0-9.]+)\s*\|\s*silence_duration:\s*([0-9.]+)")


def resolve_ffmpeg() -> str:
    """Resolve an executable ffmpeg binary, falling back to imageio-ffmpeg if system ffmpeg is absent.

    WHY: Many users on fresh macOS/Windows/Linux setups do not have system ffmpeg in PATH.
    DO NOT hardcode "ffmpeg" in subprocess calls; always go through this helper for zero-setup QoL.
    """
    system_ffmpeg = shutil.which("ffmpeg")
    if system_ffmpeg:
        return system_ffmpeg
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception as exc:
        raise RuntimeError(
            "No ffmpeg binary found. Install ffmpeg or reinstall `imageio-ffmpeg`."
        ) from exc


def resolve_ffmpeg_location_for_ytdlp() -> str:
    """Return a directory containing a standard `ffmpeg` executable name for yt-dlp.

    WHY: imageio-ffmpeg ships platform-suffixed filenames (e.g. `ffmpeg-macos-aarch64-v9.0`).
    yt-dlp's Python API rejects non-standard basenames when validating `download_ranges` partial
    downloads, causing a fallback to downloading the entire 20+ minute video.
    DO NOT pass the raw suffixed binary path directly to yt-dlp's `ffmpeg_location`.
    """
    ffmpeg_path = Path(resolve_ffmpeg())
    if ffmpeg_path.stem.lower() == "ffmpeg":
        return str(ffmpeg_path.parent)

    exe_name = "ffmpeg.exe" if ffmpeg_path.suffix.lower() == ".exe" else "ffmpeg"
    shim_dir = Path.home() / ".cache" / "resona" / "bin"
    try:
        shim_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        import tempfile

        shim_dir = Path(tempfile.gettempdir()) / "resona_bin"
        shim_dir.mkdir(parents=True, exist_ok=True)

    # WHY: yt-dlp's FFmpegFD.available() classmethod checks PATH directly (ignoring params['ffmpeg_location'])
    # when deciding whether `download_ranges` partial downloads are allowed. Prepending shim_dir to PATH
    # BEFORE any early return guarantees partial downloads work across cold process restarts too.
    # DO NOT move this PATH injection after the existing-symlink fast path.
    shim_str = str(shim_dir)
    current_path = os.environ.get("PATH", "")
    if shim_str not in current_path.split(os.pathsep):
        os.environ["PATH"] = f"{shim_str}{os.pathsep}{current_path}" if current_path else shim_str

    shim_link = shim_dir / exe_name
    if shim_link.is_symlink() or shim_link.exists():
        try:
            if shim_link.resolve() == ffmpeg_path.resolve():
                return shim_str
        except OSError:
            pass
        shim_link.unlink(missing_ok=True)
    try:
        shim_link.symlink_to(ffmpeg_path)
    except OSError:
        shutil.copy2(ffmpeg_path, shim_link)
    return shim_str


def resolve_ffprobe() -> str | None:
    """Return system ffprobe path if installed, otherwise None (callers fall back gracefully)."""
    return shutil.which("ffprobe")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_timecode(value: str | float | int) -> float:
    """Parse seconds or mm:ss / hh:mm:ss timecode into float seconds."""
    if isinstance(value, (int, float)):
        if value < 0:
            raise ValueError("Timecode cannot be negative")
        return float(value)
    text = str(value).strip()
    if not text:
        raise ValueError("Empty timecode")
    if ":" not in text:
        sec = float(text)
        if sec < 0:
            raise ValueError("Timecode cannot be negative")
        return sec
    parts = [float(p) for p in text.split(":")]
    if len(parts) == 2:
        total = parts[0] * 60.0 + parts[1]
    elif len(parts) == 3:
        total = parts[0] * 3600.0 + parts[1] * 60.0 + parts[2]
    else:
        raise ValueError(f"Invalid timecode format: {value!r}")
    if total < 0:
        raise ValueError("Timecode cannot be negative")
    return total


def parse_range(range_spec: str) -> tuple[float, float]:
    """Parse 'start-end' range string like '0:00-0:44.5' into (start_sec, end_sec)."""
    if "-" not in range_spec:
        raise ValueError(f"Range must be START-END (e.g. 0:00-0:45), got {range_spec!r}")
    left, right = range_spec.split("-", 1)
    start = parse_timecode(left)
    end = parse_timecode(right)
    if end <= start:
        raise ValueError(f"Range end ({end}s) must be greater than start ({start}s)")
    return start, end


def parse_url_timestamp(url: str) -> float | None:
    """Extract start timestamp from URL query/fragment (?t=123, &t=1m25s, #t=45, ?start=60)."""
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    raw_val: str | None = None
    for key in ("t", "start", "time_continue"):
        vals = qs.get(key)
        if vals and vals[0].strip():
            raw_val = vals[0].strip()
            break
    if raw_val is None and parsed.fragment:
        frag_qs = parse_qs(parsed.fragment)
        if frag_qs.get("t"):
            raw_val = frag_qs["t"][0].strip()
        elif parsed.fragment.lower().startswith("t="):
            raw_val = parsed.fragment[2:].strip()
    if not raw_val:
        return None
    if ":" in raw_val:
        try:
            return parse_timecode(raw_val)
        except ValueError:
            return None
    m = _HMS_TS_RE.match(raw_val)
    if m and any(m.groups()):
        h = float(m.group(1) or 0.0)
        mins = float(m.group(2) or 0.0)
        secs = float(m.group(3) or 0.0)
        return h * 3600.0 + mins * 60.0 + secs
    return None


def parse_url_page(url: str) -> int | None:
    """Extract Bilibili multi-part page index (?p=N)."""
    qs = parse_qs(urlparse(url).query)
    vals = qs.get("p")
    if vals and vals[0].isdigit():
        p = int(vals[0])
        return p if p >= 1 else None
    return None


def expand_short_url(url: str, timeout: float = 8.0) -> str:
    """Expand short links (e.g., b23.tv) via HTTP redirect so BV ID and ?t=/?p= params are visible."""
    lower = url.lower()
    if not any(host in lower for host in ("b23.tv/", "bili2233.cn/", "t.co/")):
        return url
    try:
        import httpx

        with httpx.Client(timeout=timeout, follow_redirects=True) as client:
            resp = client.head(
                url,
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)"},
            )
            final = str(resp.url)
            if final.startswith("http"):
                return final
    except Exception:
        pass
    return url


def classify_target(raw_input: str, expand_short: bool = True) -> SourceInfo:
    """Detect whether raw user input is a local file, direct URL, or pasted share text with URL."""
    cleaned = raw_input.strip()
    candidate_path = Path(cleaned).expanduser()
    if candidate_path.is_file():
        return SourceInfo(
            input_raw=str(candidate_path.resolve()),
            kind="local_file",
            title=candidate_path.stem,
        )

    url_match = _URL_RE.search(cleaned)
    if url_match:
        url = url_match.group(0).rstrip(".,;!?，。；！？")
        orig_ts = parse_url_timestamp(url)
        orig_page = parse_url_page(url)
        if expand_short:
            url = expand_short_url(url)
        ts = parse_url_timestamp(url)
        if ts is None:
            ts = orig_ts
        page = parse_url_page(url) or orig_page

        lower = url.lower()
        bvid_match = _BVID_RE.search(url)
        if "bilibili.com" in lower or "b23.tv" in lower or bvid_match:
            return SourceInfo(
                input_raw=raw_input,
                kind="bilibili",
                resolved_url=url,
                source_id=bvid_match.group(1) if bvid_match else None,
                url_timestamp_seconds=ts,
                page_number=page,
            )
        if "youtube.com" in lower or "youtu.be" in lower:
            return SourceInfo(
                input_raw=raw_input,
                kind="youtube",
                resolved_url=url,
                url_timestamp_seconds=ts,
            )
        return SourceInfo(
            input_raw=raw_input,
            kind="url",
            resolved_url=url,
            url_timestamp_seconds=ts,
        )

    bvid_only = _BVID_RE.search(cleaned)
    if bvid_only:
        bvid = bvid_only.group(1)
        return SourceInfo(
            input_raw=raw_input,
            kind="bilibili",
            resolved_url=f"https://www.bilibili.com/video/{bvid}/",
            source_id=bvid,
        )

    raise FileNotFoundError(
        f"Target is neither an existing local file nor a valid URL / Bilibili BV ID: {raw_input!r}"
    )


def detect_silence_gaps(
    audio_path: Path,
    noise_db: float = -38.0,
    min_duration: float = 0.35,
    scan_start: float = 0.0,
    scan_duration: float | None = None,
) -> list[tuple[float, float, float]]:
    """Run ffmpeg silencedetect and return list of (start, end, duration) in source timeline seconds."""
    ffmpeg = resolve_ffmpeg()
    cmd = [ffmpeg, "-hide_banner", "-nostats"]
    if scan_start > 0:
        cmd += ["-ss", f"{scan_start:.3f}"]
    cmd += ["-i", str(audio_path)]
    if scan_duration is not None:
        cmd += ["-t", f"{scan_duration:.3f}"]
    cmd += ["-af", f"silencedetect=noise={noise_db}dB:d={min_duration}", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)

    gaps: list[tuple[float, float, float]] = []
    cur_start: float | None = None
    for line in proc.stderr.splitlines():
        ms = _SILENCE_START_RE.search(line)
        if ms:
            cur_start = scan_start + float(ms.group(1))
            continue
        me = _SILENCE_END_RE.search(line)
        if me:
            end = scan_start + float(me.group(1))
            dur = float(me.group(2))
            start = cur_start if cur_start is not None else max(scan_start, end - dur)
            gaps.append((start, end, dur))
            cur_start = None
    return gaps


def detect_intro_end(
    audio_path: Path,
    total_duration: float,
    min_intro: float = 12.0,
    max_intro: float = 95.0,
) -> tuple[float, bool]:
    """Automatically detect where a video's intro theme ends using silence gaps.

    WHY: Most Bilibili/YouTube videos have a 0.4s-2.5s breathing pause between the intro
    music fade-out and the narrator's first sentence. Capturing just into the start of that
    silence preserves the tail decay without letting speech bleed into fingerprinting.
    """
    scan_limit = min(total_duration, max_intro)
    # Try strict silence first, then relax slightly for louder noise floors.
    for noise_db, min_dur in ((-40.0, 0.45), (-35.0, 0.35), (-30.0, 0.30)):
        gaps = detect_silence_gaps(
            audio_path,
            noise_db=noise_db,
            min_duration=min_dur,
            scan_start=0.0,
            scan_duration=scan_limit,
        )
        valid = [g for g in gaps if min_intro <= g[0] <= max_intro and g[2] >= min_dur]
        if valid:
            # Prefer a clear pause (>=0.8s) if present; otherwise take the first valid boundary.
            strong = [g for g in valid if g[2] >= 0.8]
            chosen = strong[0] if strong else valid[0]
            # Keep 0.35s tail margin inside the silence gap so fade-out isn't clipped abruptly.
            end_sec = min(total_duration, chosen[0] + min(0.4, chosen[2] * 0.5))
            return round(end_sec, 3), True

    # Fallback when no clear pause exists (e.g. continuous talk-over or pure music video)
    fallback = min(total_duration, 45.0)
    return round(fallback, 3), False


def get_audio_metadata(audio_path: Path) -> tuple[float, int, int]:
    """Return (duration_seconds, sample_rate, channels) without requiring ffprobe."""
    try:
        info = sf.info(str(audio_path))
        return float(info.duration), int(info.samplerate), int(info.channels)
    except Exception:
        pass
    ffprobe = resolve_ffprobe()
    if ffprobe:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_format", "-show_streams", "-of", "json", str(audio_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        data = json.loads(proc.stdout)
        dur = float((data.get("format") or {}).get("duration") or 0.0)
        sr, ch = 44100, 2
        for s in data.get("streams") or []:
            if s.get("codec_type") == "audio":
                sr = int(s.get("sample_rate") or 44100)
                ch = int(s.get("channels") or 2)
                break
        return dur, sr, ch
    # Last resort: parse ffmpeg -i stderr
    ffmpeg = resolve_ffmpeg()
    proc = subprocess.run([ffmpeg, "-hide_banner", "-i", str(audio_path)], capture_output=True, text=True)
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", proc.stderr)
    dur = (
        int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
        if m
        else 0.0
    )
    return dur, 44100, 2


def extract_audio_clip(
    source_media: Path,
    out_dir: Path,
    start: float = 0.0,
    duration: float | None = None,
) -> tuple[Path, Path]:
    """Extract standardized lossless WAV (44.1 kHz stereo) + listening MP3 from media."""
    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg = resolve_ffmpeg()
    wav_path = out_dir / "full_audio.wav"
    mp3_path = out_dir / "full_audio.mp3"

    base_args: list[str] = [ffmpeg, "-y", "-v", "error"]
    if start > 0:
        base_args += ["-ss", f"{start:.3f}"]
    base_args += ["-i", str(source_media)]
    if duration is not None:
        base_args += ["-t", f"{duration:.3f}"]

    subprocess.run(
        [*base_args, "-vn", "-c:a", "pcm_s16le", "-ar", "44100", "-ac", "2", str(wav_path)],
        check=True,
    )
    subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", str(wav_path), "-c:a", "libmp3lame", "-q:a", "0", str(mp3_path)],
        check=True,
    )
    return wav_path, mp3_path


class _SilentYdlLogger:
    """Suppress yt-dlp stdout/stderr chatter so --json and Rich UI stay completely clean."""

    def debug(self, msg: str) -> None:
        pass

    def warning(self, msg: str) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


def _fetch_remote_audio(
    url: str,
    out_dir: Path,
    section_start: float | None = None,
    section_end: float | None = None,
    use_cache: bool = True,
) -> tuple[Path, dict[str, Any]]:
    """Download best audio (optionally range-limited) via yt-dlp Python API with local disk cache."""
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    ffmpeg_loc = resolve_ffmpeg_location_for_ytdlp()
    cache_key = f"{url}|{section_start}|{section_end}"

    if use_cache:
        cached_audio = get_cached_file("remote_audio", cache_key, suffix=".m4a") or get_cached_file(
            "remote_audio", cache_key, suffix=".webm"
        ) or get_cached_file("remote_audio", cache_key, suffix=".mp3")
        cached_meta = get_cached_file("remote_meta", cache_key, suffix=".json")
        if cached_audio and cached_meta:
            try:
                info = json.loads(cached_meta.read_text(encoding="utf-8"))
                local_copy = out_dir / f"downloaded{cached_audio.suffix}"
                shutil.copy2(cached_audio, local_copy)
                return local_copy, info
            except Exception:
                pass

    out_tmpl = str(out_dir / "downloaded.%(ext)s")

    ydl_opts: dict[str, Any] = {
        "format": "bestaudio/best",
        "outtmpl": out_tmpl,
        "ffmpeg_location": ffmpeg_loc,
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentYdlLogger(),
        "noplaylist": True,
    }

    # WHY: Downloading only the requested 0-95s section of a 20-minute Bilibili video
    # cuts wait time from ~2.5 minutes (CDN throttled) down to ~8 seconds.
    if section_start is not None and section_end is not None and section_end > section_start:
        ydl_opts["download_ranges"] = yt_dlp.utils.download_range_func(
            None, [(float(section_start), float(section_end))]
        )
        ydl_opts["force_keyframes_at_cuts"] = False

    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            downloaded = Path(ydl.prepare_filename(info))
    except Exception:
        # Fallback without download_ranges if a host/container does not support partial range cuts.
        if "download_ranges" not in ydl_opts:
            raise
        ydl_opts.pop("download_ranges", None)
        ydl_opts.pop("force_keyframes_at_cuts", None)
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            info = ydl.extract_info(url, download=True)
            downloaded = Path(ydl.prepare_filename(info))

    if not downloaded.exists():
        matches = sorted(out_dir.glob("downloaded.*"))
        if not matches:
            raise FileNotFoundError(f"yt-dlp finished but output audio not found in {out_dir}")
        downloaded = matches[0]

    if use_cache:
        try:
            put_cached_file("remote_audio", cache_key, downloaded)
            slim_meta = {
                "id": info.get("id"),
                "title": info.get("title"),
                "uploader": info.get("uploader"),
                "uploader_id": info.get("uploader_id"),
                "upload_date": info.get("upload_date"),
                "duration": info.get("duration"),
                "description": info.get("description"),
                "tags": info.get("tags"),
                "webpage_url": info.get("webpage_url"),
                "track": info.get("track"),
                "artist": info.get("artist"),
                "creator": info.get("creator"),
                "album": info.get("album"),
                "chapters": info.get("chapters"),
            }
            meta_tmp = out_dir / "_meta_cache.json"
            meta_tmp.write_text(json.dumps(slim_meta, ensure_ascii=False), encoding="utf-8")
            put_cached_file("remote_meta", cache_key, meta_tmp, suffix=".json")
            meta_tmp.unlink(missing_ok=True)
        except Exception:
            pass

    return downloaded, info


def ingest_media(
    raw_input: str,
    work_dir: Path,
    start: float | None = None,
    end: float | None = None,
    duration: float | None = None,
    auto_intro: bool = False,
    use_cache: bool = True,
) -> tuple[SourceInfo, ClipInfo]:
    """Ingest a URL, share text, or local media file and produce clean extracted WAV + MP3 clips."""
    work_dir.mkdir(parents=True, exist_ok=True)
    source = classify_target(raw_input)

    if end is not None and duration is not None:
        raise ValueError("Specify either --end/--range or --duration, not both.")

    # QoL: Honour ?t= embedded in URL whenever caller did not pass explicit --start/--end/--intro
    # (even if caller passed --duration, e.g. `resona "https://...&t=2m27s" --duration 25`).
    used_url_ts = False
    if (
        start is None
        and end is None
        and not auto_intro
        and source.url_timestamp_seconds is not None
        and source.url_timestamp_seconds > 0
    ):
        req_start = float(source.url_timestamp_seconds)
        req_dur: float | None = float(duration) if duration is not None else 45.0
        used_url_ts = True
    else:
        req_start = float(start) if start is not None else 0.0
        req_dur = None
        if end is not None:
            if end <= req_start:
                raise ValueError(f"End ({end}s) must be greater than start ({req_start}s)")
            req_dur = end - req_start
        elif duration is not None:
            req_dur = float(duration)

    if source.kind == "local_file":
        media_path = Path(source.input_raw)
        total_dur, _, _ = get_audio_metadata(media_path)
        source.duration_seconds = total_dur
        downloaded_offset = 0.0
    else:
        assert source.resolved_url is not None
        # Decide partial download window to avoid downloading entire long videos unnecessarily
        dl_start: float | None = None
        dl_end: float | None = None
        if req_dur is not None:
            dl_start = req_start
            dl_end = req_start + req_dur + 3.0
        elif auto_intro or (start is None and end is None and duration is None):
            # Pull first 100s for intro detection / default smart opening analysis
            dl_start = 0.0
            dl_end = 100.0
        media_path, info = _fetch_remote_audio(
            source.resolved_url, work_dir, dl_start, dl_end, use_cache=use_cache
        )
        downloaded_offset = dl_start if dl_start is not None else 0.0

        source.source_id = info.get("id") or source.source_id
        source.title = info.get("title")
        source.uploader = info.get("uploader")
        source.uploader_id = str(info.get("uploader_id")) if info.get("uploader_id") else None
        source.upload_date = info.get("upload_date")
        source.duration_seconds = float(info.get("duration")) if info.get("duration") else None
        source.description = info.get("description")
        source.tags = list(info.get("tags") or [])
        source.raw_music_meta = {
            k: info.get(k)
            for k in ("track", "artist", "creator", "album", "chapters", "description")
            if info.get(k)
        }
        if info.get("webpage_url"):
            source.resolved_url = info["webpage_url"]

        # Verify actual downloaded audio length; if download_ranges fell back to full file, offset is 0
        dl_dur, _, _ = get_audio_metadata(media_path)
        if dl_start and source.duration_seconds and abs(dl_dur - source.duration_seconds) < 5.0:
            downloaded_offset = 0.0

    # Convert downloaded/local span to clean WAV first if we need silence detection
    local_dur, _, _ = get_audio_metadata(media_path)
    rel_start = max(0.0, req_start - downloaded_offset)
    auto_detected = False

    if req_dur is None and (auto_intro or (start is None and end is None and duration is None)):
        # Auto-detect intro boundary when caller asks for --intro or passes no explicit range on long media
        if local_dur > 15.0:
            detected_end, auto_detected = detect_intro_end(media_path, local_dur)
            rel_start = 0.0
            req_start = downloaded_offset
            req_dur = detected_end
        else:
            req_dur = local_dur
    elif req_dur is None:
        req_dur = min(max(0.0, local_dur - rel_start), 90.0)

    wav_path, mp3_path = extract_audio_clip(media_path, work_dir, start=rel_start, duration=req_dur)
    clip_dur, sr, ch = get_audio_metadata(wav_path)

    clip = ClipInfo(
        start_seconds=round(req_start, 3),
        end_seconds=round(req_start + clip_dur, 3),
        duration_seconds=round(clip_dur, 3),
        auto_intro_detected=auto_detected,
        used_url_timestamp=used_url_ts,
        sample_rate=sr,
        channels=ch,
        sha256=sha256_file(wav_path),
        raw_wav=str(wav_path),
        listening_mp3=str(mp3_path),
    )

    manifest = {
        "source": {
            "kind": source.kind,
            "source_id": source.source_id,
            "title": source.title,
            "uploader": source.uploader,
            "upload_date": source.upload_date,
            "duration_seconds": source.duration_seconds,
            "resolved_url": source.resolved_url,
        },
        "clip": {
            "start_seconds": clip.start_seconds,
            "end_seconds": clip.end_seconds,
            "duration_seconds": clip.duration_seconds,
            "auto_intro_detected": clip.auto_intro_detected,
            "sha256": clip.sha256,
        },
    }
    (work_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return source, clip


def search_youtube_candidates(query: str, max_results: int = 5) -> list[dict[str, Any]]:
    """Search YouTube via yt-dlp flat extraction and return lightweight candidate metadata."""
    import yt_dlp

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentYdlLogger(),
        "extract_flat": True,
        "skip_download": True,
    }
    with yt_dlp.YoutubeDL(ydl_opts) as ydl:
        res = ydl.extract_info(f"ytsearch{max_results}:{query}", download=False)
    entries = res.get("entries") or [] if isinstance(res, dict) else []
    out: list[dict[str, Any]] = []
    for e in entries:
        if not e or not e.get("id"):
            continue
        dur = e.get("duration")
        # Skip overly long 1-hour+ mixes/compilations for candidate verification QoL
        if dur and float(dur) > 900:
            continue
        out.append(
            {
                "id": e["id"],
                "title": e.get("title") or "",
                "uploader": e.get("uploader") or e.get("channel") or "",
                "duration": float(dur) if dur else None,
                "url": e.get("url")
                if str(e.get("url", "")).startswith("http")
                else f"https://www.youtube.com/watch?v={e['id']}",
            }
        )
    return out


def search_bilibili_candidates(query: str, max_results: int = 3) -> list[dict[str, Any]]:
    """Fallback candidate search on Bilibili (via yt-dlp bilisearch) for Chinese/domestic OSTs."""
    import yt_dlp

    ydl_opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentYdlLogger(),
        "extract_flat": True,
        "skip_download": True,
    }
    try:
        with yt_dlp.YoutubeDL(ydl_opts) as ydl:
            res = ydl.extract_info(f"bilisearch{max_results}:{query}", download=False)
    except Exception:
        return []
    entries = res.get("entries") or [] if isinstance(res, dict) else []
    out: list[dict[str, Any]] = []
    for e in entries:
        if not e or not e.get("id"):
            continue
        eid = str(e["id"])
        url = e.get("url")
        if not url or not str(url).startswith("http"):
            url = f"https://www.bilibili.com/video/av{eid}/" if eid.isdigit() else f"https://www.bilibili.com/video/{eid}/"
        out.append(
            {
                "id": f"bili_{eid}",
                "title": e.get("title") or query,
                "uploader": e.get("uploader") or "Bilibili",
                "duration": float(e["duration"]) if e.get("duration") else None,
                "url": str(url),
            }
        )
    return out


def transcode_to_stereo_mp3(source_path: Path, out_mp3: Path) -> Path:
    """Convert any local audio/video file into a crisp 44.1 kHz stereo 192 kbps MP3 for playback."""
    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    ffmpeg_path = resolve_ffmpeg()
    subprocess.run(
        [
            ffmpeg_path,
            "-y",
            "-v",
            "error",
            "-i",
            str(source_path),
            "-vn",
            "-ar",
            "44100",
            "-ac",
            "2",
            "-b:a",
            "192k",
            str(out_mp3),
        ],
        check=True,
    )
    return out_mp3


def ensure_playable_track(
    url: str,
    out_mp3: Path,
    use_cache: bool = True,
) -> tuple[Path, dict[str, Any]]:
    """Fetch (or read from cache) a stereo 192 kbps MP3 suitable for in-app music playback."""
    import httpx
    import yt_dlp

    out_mp3.parent.mkdir(parents=True, exist_ok=True)
    if use_cache:
        cached = get_cached_file("tracks_mp3", url, suffix=".mp3")
        if cached:
            if cached.resolve() != out_mp3.resolve():
                shutil.copy2(cached, out_mp3)
            dur, _, _ = get_audio_metadata(out_mp3)
            return out_mp3, {"duration": dur, "url": url, "cached": True}

    with tempfile.TemporaryDirectory(prefix="resona_play_") as td:
        td_path = Path(td)
        if re.search(r"\.(m4a|mp3|wav|ogg|aac)(\?|$)", url, re.IGNORECASE):
            raw_file = td_path / "track.raw"
            with httpx.Client(timeout=25.0, follow_redirects=True) as client:
                resp = client.get(url)
                resp.raise_for_status()
                raw_file.write_bytes(resp.content)
            transcode_to_stereo_mp3(raw_file, out_mp3)
            meta: dict[str, Any] = {"url": url}
        else:
            raw_tmpl = str(td_path / "track.%(ext)s")
            ydl_opts = {
                "format": "bestaudio/best",
                "outtmpl": raw_tmpl,
                "ffmpeg_location": resolve_ffmpeg_location_for_ytdlp(),
                "quiet": True,
                "no_warnings": True,
                "noprogress": True,
                "logger": _SilentYdlLogger(),
                "noplaylist": True,
                "retries": 3,
                "fragment_retries": 3,
                "extractor_retries": 2,
                "socket_timeout": 20,
            }
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                dl_path = Path(ydl.prepare_filename(info))
            if not dl_path.exists():
                matches = list(td_path.glob("track.*"))
                if not matches:
                    raise FileNotFoundError(f"Failed to download playable track for {url}")
                dl_path = matches[0]
            transcode_to_stereo_mp3(dl_path, out_mp3)
            meta = {
                "title": info.get("title"),
                "uploader": info.get("uploader"),
                "url": info.get("webpage_url") or url,
            }

    if use_cache:
        try:
            put_cached_file("tracks_mp3", url, out_mp3, suffix=".mp3")
        except Exception:
            pass
    dur, _, _ = get_audio_metadata(out_mp3)
    meta["duration"] = dur
    return out_mp3, meta


def download_candidate_audio(
    url: str,
    out_dir: Path,
    slug: str,
    use_cache: bool = True,
    keep_original: bool = False,
) -> tuple[Path, dict[str, Any]]:
    """Download a candidate recording (direct audio URL or YouTube/Bilibili URL) as WAV for verification."""
    import httpx
    import yt_dlp

    out_dir.mkdir(parents=True, exist_ok=True)
    safe_slug = re.sub(r"[^a-zA-Z0-9_-]+", "_", slug)[:48] or "candidate"
    target_wav = out_dir / f"{safe_slug}.wav"
    if target_wav.exists():
        dur, _, _ = get_audio_metadata(target_wav)
        return target_wav, {"duration": dur, "url": url}

    if use_cache:
        cached = get_cached_file("candidates", url, suffix=".wav")
        if cached:
            shutil.copy2(cached, target_wav)
            dur, _, _ = get_audio_metadata(target_wav)
            return target_wav, {"duration": dur, "url": url}

    ffmpeg_path = resolve_ffmpeg()

    # Fast path for direct Apple Music / preview audio links
    if re.search(r"\.(m4a|mp3|wav|ogg|aac)(\?|$)", url, re.IGNORECASE):
        raw_file = out_dir / f"{safe_slug}.raw"
        with httpx.Client(timeout=20.0, follow_redirects=True) as client:
            resp = client.get(url)
            resp.raise_for_status()
            raw_file.write_bytes(resp.content)
        subprocess.run(
            [ffmpeg_path, "-y", "-v", "error", "-i", str(raw_file), "-vn", "-ar", "22050", "-ac", "1", str(target_wav)],
            check=True,
        )
        raw_kept = str(raw_file) if keep_original else None
        if not keep_original:
            raw_file.unlink(missing_ok=True)
        if use_cache:
            try:
                put_cached_file("candidates", url, target_wav, suffix=".wav")
            except Exception:
                pass
        dur, _, _ = get_audio_metadata(target_wav)
        return target_wav, {"duration": dur, "url": url, "raw_audio_path": raw_kept}

    raw_tmpl = str(out_dir / f"{safe_slug}.%(ext)s")
    ydl_opts = {
        "format": "bestaudio/best",
        "outtmpl": raw_tmpl,
        "ffmpeg_location": resolve_ffmpeg_location_for_ytdlp(),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "logger": _SilentYdlLogger(),
        "noplaylist": True,
        "retries": 3,
        "fragment_retries": 3,
        "extractor_retries": 2,
        "socket_timeout": 20,
    }
    # WHY: YouTube CDN occasionally returns a transient 403/connection error on the first fetch;
    # one fresh extractor retry avoids falsely dropping the true original master recording.
    last_exc: Exception | None = None
    info: dict[str, Any] = {}
    dl_path = out_dir / f"{safe_slug}.raw"
    for attempt in range(2):
        try:
            with yt_dlp.YoutubeDL(ydl_opts) as ydl:
                info = ydl.extract_info(url, download=True)
                dl_path = Path(ydl.prepare_filename(info))
            last_exc = None
            break
        except Exception as exc:
            last_exc = exc
            for partial in out_dir.glob(f"{safe_slug}.*"):
                if partial.suffix != ".wav":
                    partial.unlink(missing_ok=True)
            if attempt == 1:
                raise
    if last_exc is not None:
        raise last_exc
    if not dl_path.exists():
        matches = [p for p in out_dir.glob(f"{safe_slug}.*") if p.suffix != ".wav"]
        if not matches:
            raise FileNotFoundError(f"Failed to download candidate audio for {url}")
        dl_path = matches[0]
    subprocess.run(
        [ffmpeg_path, "-y", "-v", "error", "-i", str(dl_path), "-vn", "-ar", "22050", "-ac", "1", str(target_wav)],
        check=True,
    )
    raw_kept = str(dl_path) if (keep_original and dl_path != target_wav) else None
    if not keep_original and dl_path != target_wav:
        dl_path.unlink(missing_ok=True)
    if use_cache:
        try:
            put_cached_file("candidates", url, target_wav, suffix=".wav")
        except Exception:
            pass
    dur, _, _ = get_audio_metadata(target_wav)
    return target_wav, {
        "title": info.get("title"),
        "uploader": info.get("uploader"),
        "duration": dur,
        "url": info.get("webpage_url") or url,
        "raw_audio_path": raw_kept,
    }
