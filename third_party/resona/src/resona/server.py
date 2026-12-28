"""FastAPI HTTP REST + SSE server and macOS minimalist Web UI host for `resona`."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import mimetypes
import re
import shutil
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import Depends, FastAPI, File, Header, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from resona import __version__
from resona.audio import compute_pro_waveform, demucs_available, inspect_audio_health
from resona.cache import cache_stats, get_cache_root
from resona.config import (
    SUPPORTED_LANGS,
    get_local_library_dirs,
    load_config,
    redact_config_for_api,
    save_config,
)
from resona.jobs import JobManager
from resona.library import get_library_stats, index_local_library, prune_library_directory
from resona.media import (
    classify_target,
    detect_silence_gaps,
    ensure_playable_track,
    get_audio_metadata,
    ingest_media,
    parse_range,
    parse_timecode,
    resolve_ffmpeg,
    search_bilibili_candidates,
    search_youtube_candidates,
    transcode_to_stereo_mp3,
)
from resona.providers import build_providers

_STATIC_DIR = Path(__file__).resolve().parent / "static"
_UPLOAD_TOKEN_PREFIX = "upload:"
_SAFE_ID_RE = re.compile(r"^[a-f0-9]{8,32}$")


def _pick_local_folder_native() -> tuple[str, str | None]:
    """Open an OS-native folder chooser on the local desktop host.

    Returns (status, resolved_path) where status is 'picked' | 'cancelled' | 'unsupported'.
    """
    try:
        if sys.platform == "darwin":
            if not shutil.which("osascript"):
                return "unsupported", None
            proc = subprocess.run(
                ["osascript", "-e", 'POSIX path of (choose folder with prompt "Select a music folder for Resona")'],
                capture_output=True,
                text=True,
                timeout=120.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                p = Path(proc.stdout.strip()).expanduser().resolve()
                return ("picked", str(p)) if p.is_dir() else ("cancelled", None)
            err = (proc.stderr or "").lower()
            if "-128" in err or "cancel" in err:
                return "cancelled", None
            return "unsupported", None

        if sys.platform.startswith("linux"):
            if shutil.which("zenity"):
                proc = subprocess.run(
                    ["zenity", "--file-selection", "--directory", "--title=Select a music folder for Resona"],
                    capture_output=True,
                    text=True,
                    timeout=120.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    p = Path(proc.stdout.strip()).expanduser().resolve()
                    return ("picked", str(p)) if p.is_dir() else ("cancelled", None)
                return ("cancelled", None) if proc.returncode == 1 else ("unsupported", None)
            if shutil.which("kdialog"):
                proc = subprocess.run(
                    ["kdialog", "--getexistingdirectory"],
                    capture_output=True,
                    text=True,
                    timeout=120.0,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    p = Path(proc.stdout.strip()).expanduser().resolve()
                    return ("picked", str(p)) if p.is_dir() else ("cancelled", None)
                return ("cancelled", None) if proc.returncode == 1 else ("unsupported", None)
            return "unsupported", None

        if sys.platform == "win32" and shutil.which("powershell"):
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms; "
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog; "
                "$f.Description = 'Select a music folder for Resona'; "
                "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.SelectedPath }"
            )
            proc = subprocess.run(
                ["powershell", "-NoProfile", "-Command", ps],
                capture_output=True,
                text=True,
                timeout=120.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                p = Path(proc.stdout.strip()).expanduser().resolve()
                return ("picked", str(p)) if p.is_dir() else ("cancelled", None)
            return "cancelled", None
    except Exception:
        return "unsupported", None
    return "unsupported", None


class IdentifyRequest(BaseModel):
    target: str = Field(..., description="Bilibili/YouTube URL, share text, BV ID, upload:<id>, or local path")
    intro: bool = False
    time_range: str | None = Field(default=None, description="Optional START-END range like '0:00-0:44.5'")
    start: str | float | None = None
    end: str | float | None = None
    duration: float | None = None
    engines: list[str] | None = None
    speed_scan: bool = True
    hpss: bool = True
    side_fallback: bool = True
    force_side: bool = False
    demucs: bool = False
    clues: bool = True
    auto_search_clues: bool = True
    max_clue_candidates: int = Field(default=5, ge=1, le=15)
    library_dirs: list[str] | None = None
    offline: bool = False
    use_cache: bool = True
    wait: bool = Field(default=False, description="If true, wait synchronously until job finishes (for simple scripts)")
    webhook_url: str | None = None
    source_job_id: str | None = Field(default=None, description="Optional staged imported job ID replaced by this run")


class BatchRequest(BaseModel):
    items: list[IdentifyRequest] = Field(..., min_length=1, max_length=100)
    webhook_url: str | None = None


class TracklistRequest(BaseModel):
    target: str
    time_range: str | None = None
    start: str | float | None = None
    end: str | float | None = None
    step: float = Field(default=35.0, ge=5.0, le=300.0)
    window: float = Field(default=12.0, ge=4.0, le=30.0)
    max_segments: int = Field(default=24, ge=1, le=80)
    engines: list[str] = Field(default_factory=lambda: ["shazam", "ncm"])
    verify: bool = False
    use_cache: bool = True
    wait: bool = False
    webhook_url: str | None = None
    source_job_id: str | None = Field(default=None, description="Optional staged imported job ID replaced by this run")


class VerifyRequest(BaseModel):
    query: str = Field(..., description="Extracted clip (upload:<id>, local path, or audio URL)")
    candidate: str = Field(..., description="Candidate master recording (URL, upload:<id>, or local path)")
    title: str = ""
    artist: str = ""
    use_cache: bool = True
    wait: bool = False


class PreviewRequest(BaseModel):
    target: str
    start: str | float | None = None
    duration: float | None = Field(default=95.0, ge=5.0, le=240.0)
    use_cache: bool = True


class ConfigUpdateRequest(BaseModel):
    lang: str | None = None
    theme: str | None = None
    acrcloud_host: str | None = None
    acrcloud_access_key: str | None = None
    acrcloud_access_secret: str | None = None
    clear_acrcloud: bool = False
    local_library_dirs: list[str] | None = None


class LibraryIndexRequest(BaseModel):
    dir_path: str | None = None


class LibraryRemoveDirRequest(BaseModel):
    dir_path: str


class TrackResolveRequest(BaseModel):
    url: str | None = None
    title: str | None = None
    artist: str | None = None
    use_cache: bool = True


def create_app(
    *,
    db_path: Path | None = None,
    uploads_dir: Path | None = None,
    exports_dir: Path | None = None,
    max_concurrency: int = 2,
    api_key: str | None = None,
    allow_local_paths: bool = True,
) -> FastAPI:
    """Create the FastAPI application hosting both the Web UI and batch Agent REST/SSE API."""
    root = get_cache_root()
    managed_uploads = (uploads_dir or (root / "uploads")).expanduser().resolve()
    managed_uploads.mkdir(parents=True, exist_ok=True)
    managed_previews = (root / "previews").expanduser().resolve()
    managed_previews.mkdir(parents=True, exist_ok=True)
    managed_tracks = (root / "playable_tracks").expanduser().resolve()
    managed_tracks.mkdir(parents=True, exist_ok=True)

    manager = JobManager(
        db_path=db_path,
        exports_dir=exports_dir,
        max_concurrency=max_concurrency,
    )

    app = FastAPI(
        title="resona API & Local Client",
        version=__version__,
        description=(
            "Waveform-verified audio & video BGM identification service. "
            "Supports interactive macOS-style Web UI and batch REST/SSE calls for external agents."
        ),
    )
    app.state.job_manager = manager
    app.state.uploads_dir = managed_uploads
    app.state.previews_dir = managed_previews

    def _check_auth(
        authorization: str | None = Header(default=None),
        x_api_key: str | None = Header(default=None, alias="X-API-Key"),
        api_key_query: str | None = Query(default=None, alias="api_key"),
    ) -> None:
        if not api_key:
            return
        supplied = x_api_key or api_key_query
        if not supplied and authorization and authorization.lower().startswith("bearer "):
            supplied = authorization[7:].strip()
        if not supplied or not hmac.compare_digest(supplied, api_key):
            raise HTTPException(status_code=401, detail="Invalid or missing API key")

    def _resolve_managed_target(raw_target: str) -> str:
        """Resolve `upload:<id>` tokens and enforce local-path boundary when exposed remotely.

        WHY: When bound to 0.0.0.0 for remote agents, accepting arbitrary server filesystem paths
        would allow reading/probing host files. Remote deployments must pass URLs or upload files.
        DO NOT weaken this check when allow_local_paths is False.
        """
        cleaned = raw_target.strip()
        if cleaned.startswith(_UPLOAD_TOKEN_PREFIX):
            fid = cleaned[len(_UPLOAD_TOKEN_PREFIX) :].strip()
            if not _SAFE_ID_RE.match(fid):
                raise HTTPException(status_code=400, detail="Invalid upload file token")
            matches = [
                p
                for p in sorted(managed_uploads.glob(f"{fid}.*"))
                if p.suffix.lower() not in (".name", ".json")
            ]
            if not matches:
                raise HTTPException(status_code=404, detail=f"Uploaded file not found: {fid}")
            return str(matches[0])

        if not allow_local_paths:
            # Allow HTTP(S) URLs, share text containing URLs, or bare Bilibili BV IDs only
            looks_remote = ("http://" in cleaned.lower()) or ("https://" in cleaned.lower()) or bool(
                re.search(r"\bBV[0-9A-Za-z]{10}\b", cleaned)
            )
            if not looks_remote:
                raise HTTPException(
                    status_code=403,
                    detail="Local server filesystem paths are disabled in remote mode; pass a URL or upload via /api/v1/upload.",
                )
        return cleaned

    def _resolve_upload_display_name(raw_target: str, source_job_id: str | None = None) -> str | None:
        if source_job_id:
            staged = manager.get_job(source_job_id)
            if staged and staged.get("source_title"):
                return str(staged["source_title"])
        cleaned = raw_target.strip()
        if cleaned.startswith(_UPLOAD_TOKEN_PREFIX):
            fid = cleaned[len(_UPLOAD_TOKEN_PREFIX) :].strip()
            if _SAFE_ID_RE.match(fid):
                sidecar = managed_uploads / f"{fid}.name"
                if sidecar.is_file():
                    try:
                        name = sidecar.read_text(encoding="utf-8").strip()
                        if name:
                            return name
                    except Exception:
                        pass
        return None

    # --- Public Web UI & PWA Static Assets ---
    if _STATIC_DIR.is_dir():
        app.mount("/static", StaticFiles(directory=str(_STATIC_DIR)), name="static")

    @app.get("/", include_in_schema=False)
    def serve_index() -> FileResponse:
        return FileResponse(_STATIC_DIR / "index.html")

    @app.get("/manifest.webmanifest", include_in_schema=False)
    def serve_manifest() -> FileResponse:
        return FileResponse(
            _STATIC_DIR / "manifest.webmanifest",
            media_type="application/manifest+json",
        )

    # --- Health & Diagnostics ---
    @app.get("/api/v1/health")
    def health() -> dict[str, Any]:
        ffmpeg_ok = True
        try:
            resolve_ffmpeg()
        except Exception:
            ffmpeg_ok = False
        engines = {p.name: p.is_available()[0] for p in build_providers(["shazam", "ncm", "acrcloud", "audd"])}
        safe_cfg = redact_config_for_api(load_config())
        if not allow_local_paths:
            safe_cfg["local_library_dirs"] = []
        loc_stats = (
            get_library_stats(safe_cfg["local_library_dirs"], sample_limit=0)
            if allow_local_paths
            else {"configured_dirs": [], "total_tracks": 0, "counts_by_dir": {}, "recent_tracks": []}
        )
        return {
            "status": "ok",
            "version": __version__,
            "auth_required": bool(api_key),
            "allow_local_paths": allow_local_paths,
            "ffmpeg": ffmpeg_ok,
            "engines": engines,
            "demucs": demucs_available(),
            "queue": manager.queue_stats(),
            "cache": cache_stats(),
            "local_library": loc_stats,
            "config": safe_cfg,
            "supported_langs": list(SUPPORTED_LANGS),
        }

    @app.get("/api/v1/config")
    def get_ui_config() -> dict[str, Any]:
        safe_cfg = redact_config_for_api(load_config())
        if not allow_local_paths:
            safe_cfg["local_library_dirs"] = []
        loc_stats = (
            get_library_stats(safe_cfg["local_library_dirs"], sample_limit=12)
            if allow_local_paths
            else {"configured_dirs": [], "total_tracks": 0, "counts_by_dir": {}, "recent_tracks": []}
        )
        return {
            "config": safe_cfg,
            "allow_local_paths": allow_local_paths,
            "local_library": loc_stats,
            "supported_langs": list(SUPPORTED_LANGS),
        }

    @app.put("/api/v1/config", dependencies=[Depends(_check_auth)])
    def update_ui_config(req: ConfigUpdateRequest) -> dict[str, Any]:
        if req.local_library_dirs is not None and not allow_local_paths:
            raise HTTPException(status_code=403, detail="Local library folders are disabled in remote mode")
        updates: dict[str, Any] = {}
        if req.lang is not None:
            updates["lang"] = req.lang
        if req.theme is not None:
            updates["theme"] = req.theme
        if req.local_library_dirs is not None:
            updates["local_library_dirs"] = req.local_library_dirs
        if req.clear_acrcloud:
            updates["clear_acrcloud"] = True
        else:
            acr: dict[str, str] = {}
            if req.acrcloud_host is not None and req.acrcloud_host.strip():
                acr["host"] = req.acrcloud_host.strip()
            if req.acrcloud_access_key is not None and req.acrcloud_access_key.strip():
                acr["access_key"] = req.acrcloud_access_key.strip()
            if req.acrcloud_access_secret is not None and req.acrcloud_access_secret.strip():
                acr["access_secret"] = req.acrcloud_access_secret.strip()
            if acr:
                updates["acrcloud"] = acr
        try:
            updated = save_config(updates)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        safe_cfg = redact_config_for_api(updated)
        if not allow_local_paths:
            safe_cfg["local_library_dirs"] = []
        return {"config": safe_cfg}

    # --- Local Private Reference Library Management ---
    @app.get("/api/v1/library", dependencies=[Depends(_check_auth)])
    def get_local_library() -> dict[str, Any]:
        if not allow_local_paths:
            raise HTTPException(status_code=403, detail="Local library is disabled in remote mode")
        return {"library": get_library_stats(get_local_library_dirs())}

    @app.post("/api/v1/library/pick-folder", dependencies=[Depends(_check_auth)])
    async def pick_library_folder_endpoint() -> dict[str, Any]:
        """Launch native OS folder dialog on localhost to register a local music source in one click."""
        if not allow_local_paths:
            raise HTTPException(status_code=403, detail="Local folder picker is disabled in remote mode")
        status, picked = await asyncio.to_thread(_pick_local_folder_native)
        if status == "unsupported":
            return {"unsupported": True, "cancelled": False, "dir_path": None}
        if status != "picked" or not picked:
            return {"unsupported": False, "cancelled": True, "dir_path": None}
        dirs = get_local_library_dirs()
        already = picked in dirs
        if not already:
            dirs.append(picked)
            save_config({"local_library_dirs": dirs})
        return {
            "unsupported": False,
            "cancelled": False,
            "dir_path": picked,
            "already_configured": already,
            "library": get_library_stats(dirs),
        }

    @app.post("/api/v1/library/index", dependencies=[Depends(_check_auth)])
    async def index_library_endpoint(req: LibraryIndexRequest) -> dict[str, Any]:
        if not allow_local_paths:
            raise HTTPException(status_code=403, detail="Local library indexing is disabled in remote mode")
        dirs = get_local_library_dirs()
        if req.dir_path and req.dir_path.strip():
            candidate_dir = Path(req.dir_path.strip()).expanduser().resolve()
            if not candidate_dir.is_dir():
                raise HTTPException(status_code=400, detail=f"Folder does not exist: {req.dir_path}")
            dstr = str(candidate_dir)
            if dstr not in dirs:
                dirs.append(dstr)
                save_config({"local_library_dirs": dirs})
        summary = await asyncio.to_thread(index_local_library, dirs)
        return {"indexed": summary, "library": get_library_stats(dirs)}

    @app.post("/api/v1/library/remove", dependencies=[Depends(_check_auth)])
    async def remove_library_dir_endpoint(req: LibraryRemoveDirRequest) -> dict[str, Any]:
        if not allow_local_paths:
            raise HTTPException(status_code=403, detail="Local library is disabled in remote mode")
        target_str = str(Path(req.dir_path.strip()).expanduser().resolve())
        dirs = [d for d in get_local_library_dirs() if d != target_str]
        save_config({"local_library_dirs": dirs})
        removed = await asyncio.to_thread(prune_library_directory, target_str)
        return {"removed_tracks": removed, "library": get_library_stats(dirs)}

    # --- Upload & Waveform Preview ---
    @app.post("/api/v1/upload", dependencies=[Depends(_check_auth)])
    async def upload_media(file: UploadFile = File(...), register: bool = Query(default=False)) -> dict[str, Any]:
        orig_name = file.filename or "audio.bin"
        ext = Path(orig_name).suffix.lower()
        if not ext or len(ext) > 8 or not re.match(r"^\.[a-z0-9]+$", ext):
            ext = ".bin"
        fid = uuid.uuid4().hex[:16]
        dest = managed_uploads / f"{fid}{ext}"
        total = 0
        with dest.open("wb") as out:
            while True:
                chunk = await file.read(1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > 512 * 1024 * 1024:
                    out.close()
                    dest.unlink(missing_ok=True)
                    raise HTTPException(status_code=413, detail="Upload exceeds 512 MB limit")
                out.write(chunk)
        token = f"{_UPLOAD_TOKEN_PREFIX}{fid}"
        try:
            (managed_uploads / f"{fid}.name").write_text(orig_name, encoding="utf-8")
        except Exception:
            pass
        resp: dict[str, Any] = {
            "file_id": fid,
            "token": token,
            "filename": orig_name,
            "size_bytes": total,
        }
        if register:
            try:
                dur, _, _ = await asyncio.to_thread(get_audio_metadata, dest)
            except Exception:
                dur = None
            resp["job"] = manager.register_imported_audio(
                filename=orig_name,
                token=token,
                audio_path=dest,
                duration_seconds=dur,
            )
        return resp

    @app.post("/api/v1/preview", dependencies=[Depends(_check_auth)])
    async def build_preview(req: PreviewRequest) -> dict[str, Any]:
        """Extract a lightweight MP3 audio span plus waveform health analysis for the Web UI."""
        resolved = _resolve_managed_target(req.target)
        pid = uuid.uuid4().hex[:16]
        work_dir = managed_previews / pid
        start_val = parse_timecode(req.start) if req.start not in (None, "") else None
        try:
            source, clip = await asyncio.to_thread(
                ingest_media,
                resolved,
                work_dir,
                start=start_val,
                duration=req.duration,
                auto_intro=False,
                use_cache=req.use_cache,
            )
            health = await asyncio.to_thread(inspect_audio_health, Path(clip.raw_wav))
            gaps = await asyncio.to_thread(
                detect_silence_gaps,
                Path(clip.raw_wav),
                -35.0,
                0.45,
                0.0,
                clip.duration_seconds,
            )
            waveform = await asyncio.to_thread(compute_pro_waveform, Path(clip.raw_wav), 360)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Preview extraction failed: {exc}") from exc

        speech_ratio = float(health.get("speech_energy_ratio") or 0.0)
        speech_level = "high" if speech_ratio >= 0.55 else ("medium" if speech_ratio >= 0.35 else "low")
        return {
            "preview_id": pid,
            "audio_url": f"/api/v1/previews/{pid}/audio",
            "title": source.title or Path(resolved).name,
            "uploader": source.uploader,
            "source_duration_seconds": source.duration_seconds,
            "preview_start_seconds": clip.start_seconds,
            "preview_duration_seconds": clip.duration_seconds,
            "url_timestamp_seconds": source.url_timestamp_seconds,
            "sample_rate": clip.sample_rate,
            "channels": clip.channels,
            "rms_db": health.get("rms_db"),
            "peak_db": waveform.get("peak_db"),
            "speech_energy_ratio": speech_ratio,
            "speech_level": speech_level,
            "silence_gaps": [[round(g[0], 2), round(g[1], 2)] for g in gaps[:12]],
            "waveform": waveform,
        }

    @app.get("/api/v1/previews/{preview_id}/audio", dependencies=[Depends(_check_auth)])
    def stream_preview(preview_id: str) -> FileResponse:
        if not _SAFE_ID_RE.match(preview_id):
            raise HTTPException(status_code=400, detail="Invalid preview id")
        mp3 = managed_previews / preview_id / "full_audio.mp3"
        if not mp3.is_file():
            raise HTTPException(status_code=404, detail="Preview audio not found")
        return FileResponse(mp3, media_type="audio/mpeg")

    # --- Core Identification, Batch, Tracklist & Verify Endpoints ---
    @app.post("/api/v1/identify", dependencies=[Depends(_check_auth)])
    async def submit_identify(req: IdentifyRequest) -> dict[str, Any]:
        resolved = _resolve_managed_target(req.target)
        # Validate timing early for clean 400 error responses
        try:
            if req.time_range:
                parse_range(req.time_range)
            if req.start not in (None, ""):
                parse_timecode(req.start)
            if req.end not in (None, ""):
                parse_timecode(req.end)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

        if req.library_dirs and not allow_local_paths:
            raise HTTPException(status_code=403, detail="Local library directories are disabled in remote mode")

        params = req.model_dump(exclude={"target", "wait", "webhook_url", "source_job_id"})
        if not allow_local_paths:
            params["library_dirs"] = []
        display_name = _resolve_upload_display_name(req.target, req.source_job_id)
        if req.source_job_id:
            manager.remove_staged_record(req.source_job_id)
        job = manager.enqueue(
            "identify",
            resolved,
            params,
            webhook_url=req.webhook_url,
            source_title=display_name,
        )
        if req.wait:
            done = await manager.wait_for_job(job["id"])
            return done or job
        return job

    @app.post("/api/v1/batch", dependencies=[Depends(_check_auth)])
    async def submit_batch(req: BatchRequest) -> dict[str, Any]:
        batch_id = uuid.uuid4().hex[:12]
        jobs: list[dict[str, Any]] = []
        for item in req.items:
            resolved = _resolve_managed_target(item.target)
            display_name = _resolve_upload_display_name(item.target, item.source_job_id)
            params = item.model_dump(exclude={"target", "wait", "webhook_url", "source_job_id"})
            job = manager.enqueue(
                "identify",
                resolved,
                params,
                batch_id=batch_id,
                webhook_url=item.webhook_url or req.webhook_url,
                source_title=display_name,
            )
            jobs.append(job)
        return {
            "batch_id": batch_id,
            "total": len(jobs),
            "job_ids": [j["id"] for j in jobs],
            "status_url": f"/api/v1/batches/{batch_id}",
        }

    @app.get("/api/v1/batches/{batch_id}", dependencies=[Depends(_check_auth)])
    def get_batch(batch_id: str) -> dict[str, Any]:
        summary = manager.get_batch_summary(batch_id)
        if summary is None:
            raise HTTPException(status_code=404, detail="Batch not found")
        return summary

    @app.post("/api/v1/tracklist", dependencies=[Depends(_check_auth)])
    async def submit_tracklist(req: TracklistRequest) -> dict[str, Any]:
        resolved = _resolve_managed_target(req.target)
        display_name = _resolve_upload_display_name(req.target, req.source_job_id)
        params = req.model_dump(exclude={"target", "wait", "webhook_url", "source_job_id"})
        if req.source_job_id:
            manager.remove_staged_record(req.source_job_id)
        job = manager.enqueue(
            "tracklist",
            resolved,
            params,
            webhook_url=req.webhook_url,
            source_title=display_name,
        )
        if req.wait:
            done = await manager.wait_for_job(job["id"])
            return done or job
        return job

    @app.post("/api/v1/verify", dependencies=[Depends(_check_auth)])
    async def submit_verify(req: VerifyRequest) -> dict[str, Any]:
        resolved_q = _resolve_managed_target(req.query)
        resolved_c = _resolve_managed_target(req.candidate)
        params = {
            "candidate": resolved_c,
            "title": req.title,
            "artist": req.artist,
            "use_cache": req.use_cache,
        }
        job = manager.enqueue("verify", resolved_q, params)
        if req.wait:
            done = await manager.wait_for_job(job["id"])
            return done or job
        return job

    # --- Job Querying, SSE Streaming, Clip & Report Exports ---
    @app.get("/api/v1/jobs", dependencies=[Depends(_check_auth)])
    def list_jobs(limit: int = Query(default=40, ge=1, le=200), batch_id: str | None = None) -> dict[str, Any]:
        return {"jobs": manager.list_jobs(limit=limit, batch_id=batch_id)}

    @app.get("/api/v1/jobs/{job_id}", dependencies=[Depends(_check_auth)])
    def get_job(job_id: str) -> dict[str, Any]:
        job = manager.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")
        return job

    @app.delete("/api/v1/jobs/{job_id}", dependencies=[Depends(_check_auth)])
    def delete_job(job_id: str) -> dict[str, Any]:
        ok = manager.delete_job(job_id)
        if not ok:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"deleted": True, "id": job_id}

    @app.get("/api/v1/jobs/{job_id}/events", dependencies=[Depends(_check_auth)])
    async def job_events(job_id: str) -> StreamingResponse:
        if manager.get_job(job_id) is None:
            raise HTTPException(status_code=404, detail="Job not found")

        async def _stream():
            async for event in manager.subscribe(job_id):
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @app.get("/api/v1/jobs/{job_id}/clip", dependencies=[Depends(_check_auth)])
    def get_job_clip(job_id: str, download: bool = False) -> FileResponse:
        clip_path = manager.get_job_clip_path(job_id)
        if not clip_path:
            raise HTTPException(status_code=404, detail="Exported audio clip not found for this job")
        mime, _ = mimetypes.guess_type(str(clip_path))
        media_type = mime or "audio/mpeg"
        ext = clip_path.suffix or ".mp3"
        headers = (
            {"Content-Disposition": f'attachment; filename="resona_{job_id}{ext}"'}
            if download
            else {}
        )
        return FileResponse(clip_path, media_type=media_type, headers=headers)

    async def _ensure_job_track_file(job_id: str) -> tuple[dict[str, Any], Path]:
        job = manager.get_job(job_id)
        if job is None:
            raise HTTPException(status_code=404, detail="Job not found")

        track_path = manager.get_job_track_path(job_id)
        if not track_path:
            res = job.get("result") or {}
            winner = res.get("winner") or (res if job.get("kind") == "verify" else None)
            cand_url: str | None = None
            local_cand_path: Path | None = None
            if isinstance(winner, dict):
                raw_url = str(winner.get("candidate_url") or "").strip()
                if raw_url.startswith(("http://", "https://")):
                    cand_url = raw_url
                elif raw_url and allow_local_paths and Path(raw_url).is_file():
                    local_cand_path = Path(raw_url)
            if not cand_url and not local_cand_path:
                for fp in res.get("fingerprint_candidates") or []:
                    pv = str(fp.get("preview_url") or "").strip()
                    if pv.startswith(("http://", "https://")):
                        cand_url = pv
                        break
            if not cand_url and not local_cand_path and (job.get("title") or job.get("artist")):
                query = f"{job.get('title') or ''} {job.get('artist') or ''}".strip()
                hits = await asyncio.to_thread(search_youtube_candidates, query, 1)
                if not hits:
                    hits = await asyncio.to_thread(search_bilibili_candidates, query, 1)
                if hits:
                    cand_url = hits[0]["url"]

            if not cand_url and not local_cand_path:
                raise HTTPException(status_code=404, detail="Playable original track unavailable for this job")

            dest = manager.exports_dir / f"{job_id}_track.mp3"
            try:
                if local_cand_path is not None:
                    await asyncio.to_thread(transcode_to_stereo_mp3, local_cand_path, dest)
                else:
                    assert cand_url is not None
                    await asyncio.to_thread(ensure_playable_track, cand_url, dest, True)
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Failed to prepare playable track: {exc}") from exc
            manager.set_job_track_path(job_id, dest)
            track_path = dest
        return job, track_path

    @app.get("/api/v1/jobs/{job_id}/track", dependencies=[Depends(_check_auth)])
    async def get_job_track(job_id: str, download: bool = False) -> FileResponse:
        """Stream (and lazily cache) the verified full original song as stereo MP3 for in-app playback."""
        job, track_path = await _ensure_job_track_file(job_id)
        safe_title = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(job.get("title") or f"resona_{job_id}")).strip() or job_id
        headers = (
            {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(safe_title + '.mp3')}"}
            if download
            else {}
        )
        return FileResponse(track_path, media_type="audio/mpeg", headers=headers)

    @app.get("/api/v1/jobs/{job_id}/waveform", dependencies=[Depends(_check_auth)])
    async def get_job_waveform(
        job_id: str,
        source: str = Query(default="track", pattern="^(track|clip)$"),
        bins: int = Query(default=360, ge=64, le=720),
    ) -> dict[str, Any]:
        """Return cached dual-layer pro-audio waveform (pos/neg peaks + RMS + vocal band) for track or clip."""
        if source == "clip":
            audio_path = manager.get_job_clip_path(job_id)
            if not audio_path:
                raise HTTPException(status_code=404, detail="Audio clip not found for this job")
        else:
            _, audio_path = await _ensure_job_track_file(job_id)

        wave_cache = audio_path.with_suffix(f".wave{bins}.json")
        if wave_cache.is_file():
            try:
                cached = json.loads(wave_cache.read_text(encoding="utf-8"))
                # WHY: Upgrade older cached 1D waveform files transparently once 2D spectrogram data is available.
                if isinstance(cached, dict) and "spec" in cached:
                    return cached
            except Exception:
                pass

        data = await asyncio.to_thread(compute_pro_waveform, audio_path, bins)
        try:
            wave_cache.write_text(json.dumps(data), encoding="utf-8")
        except Exception:
            pass
        return data

    @app.post("/api/v1/tracks/resolve", dependencies=[Depends(_check_auth)])
    async def resolve_playable_track(req: TrackResolveRequest) -> dict[str, Any]:
        """Resolve a remote track URL or title/artist (e.g. from Tracklist) and register it in the Library."""
        raw_url = (req.url or "").strip()
        # WHY: Only accept HTTP(S) URLs or search text here so remote callers cannot probe local files.
        target_url = raw_url if raw_url.startswith(("http://", "https://")) else ""
        if not target_url or "music.163.com" in target_url or "shazam.com" in target_url:
            query = f"{(req.title or '').strip()} {(req.artist or '').strip()}".strip()
            if not query and not target_url:
                raise HTTPException(status_code=400, detail="Provide a valid HTTP(S) URL or track title")
            if query:
                hits = await asyncio.to_thread(search_youtube_candidates, query, 1)
                if not hits:
                    hits = await asyncio.to_thread(search_bilibili_candidates, query, 1)
                if hits:
                    target_url = hits[0]["url"]

        if not target_url:
            raise HTTPException(status_code=404, detail="Could not locate a playable audio stream for this track")

        tid = hashlib.sha256(target_url.encode("utf-8")).hexdigest()[:16]
        dest = managed_tracks / f"{tid}.mp3"
        if not dest.is_file():
            try:
                _, meta = await asyncio.to_thread(ensure_playable_track, target_url, dest, req.use_cache)
                dur = meta.get("duration")
            except Exception as exc:
                raise HTTPException(status_code=502, detail=f"Track resolution failed: {exc}") from exc
        else:
            dur, _, _ = await asyncio.to_thread(get_audio_metadata, dest)

        lib_job = manager.upsert_library_track(
            title=(req.title or "").strip() or "Track",
            artist=(req.artist or "").strip(),
            source_url=target_url,
            track_path=dest,
            duration_seconds=dur,
        )
        return {
            "job": lib_job,
            "track_id": tid,
            "audio_url": f"/api/v1/jobs/{lib_job['id']}/track",
            "source_url": target_url,
            "duration_seconds": dur,
        }

    @app.get("/api/v1/tracks/{track_id}/audio", dependencies=[Depends(_check_auth)])
    def stream_resolved_track(track_id: str) -> FileResponse:
        if not _SAFE_ID_RE.match(track_id):
            raise HTTPException(status_code=400, detail="Invalid track id")
        mp3 = managed_tracks / f"{track_id}.mp3"
        if not mp3.is_file():
            raise HTTPException(status_code=404, detail="Track audio not found")
        return FileResponse(mp3, media_type="audio/mpeg")

    @app.get("/api/v1/jobs/{job_id}/report.md", dependencies=[Depends(_check_auth)])
    def get_job_report_md(job_id: str) -> PlainTextResponse:
        md = manager.get_job_markdown(job_id)
        if md is None:
            raise HTTPException(status_code=404, detail="Markdown report not available for this job")
        return PlainTextResponse(
            md,
            media_type="text/markdown; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="resona_{job_id}_report.md"'},
        )

    return app
