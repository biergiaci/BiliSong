"""SQLite-backed persistent async job queue with controlled concurrency and SSE progress streaming."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import tempfile
import uuid
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, AsyncIterator

import httpx

from resona.cache import get_cache_root
from resona.media import download_candidate_audio, parse_range, parse_timecode
from resona.pipeline import run_pipeline
from resona.report import render_markdown_report
from resona.tracklist import build_tracklist
from resona.verify import verify_candidate


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class JobManager:
    """Manages persistent single & batch BGM identification jobs with bounded concurrency.

    WHY: External agents may submit 20+ URLs at once. Running all of them simultaneously
    triggers Shazam/Bilibili rate limits and exhausts memory. A bounded asyncio.Semaphore
    combined with SQLite persistence keeps batch execution reliable and resumable.
    """

    def __init__(
        self,
        db_path: Path | None = None,
        exports_dir: Path | None = None,
        max_concurrency: int = 2,
    ) -> None:
        root = get_cache_root()
        self.db_path = (db_path or (root / "jobs.db")).expanduser().resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.exports_dir = (exports_dir or (root / "exports")).expanduser().resolve()
        self.exports_dir.mkdir(parents=True, exist_ok=True)
        self.max_concurrency = max(1, int(max_concurrency))

        self._semaphore: asyncio.Semaphore | None = None
        self._tasks: dict[str, asyncio.Task[Any]] = {}
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any] | None]]] = {}
        self._source_states: dict[str, dict[str, dict[str, Any]]] = {}
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS jobs (
                    id TEXT PRIMARY KEY,
                    batch_id TEXT,
                    kind TEXT NOT NULL,
                    target TEXT NOT NULL,
                    params_json TEXT NOT NULL,
                    status TEXT NOT NULL,
                    verdict TEXT,
                    title TEXT,
                    artist TEXT,
                    source_title TEXT,
                    logs_json TEXT NOT NULL,
                    result_json TEXT,
                    markdown_report TEXT,
                    clip_path TEXT,
                    track_path TEXT,
                    error TEXT,
                    webhook_url TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                )
                """
            )
            # Safe schema migration for existing SQLite databases created prior to track playback support
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
            if "track_path" not in cols:
                conn.execute("ALTER TABLE jobs ADD COLUMN track_path TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_created ON jobs(created_at DESC)")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_jobs_batch ON jobs(batch_id)")
            # Mark interrupted running/queued jobs from previous process crash as failed
            conn.execute(
                """
                UPDATE jobs
                SET status = 'failed',
                    error = 'Service restarted before job completed',
                    updated_at = ?
                WHERE status IN ('queued', 'running')
                """,
                (_utc_now(),),
            )

    def _ensure_semaphore(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self.max_concurrency)
        return self._semaphore

    def _row_to_dict(self, row: sqlite3.Row, include_result: bool = True) -> dict[str, Any]:
        clip_path = row["clip_path"]
        track_path = row["track_path"] if "track_path" in row.keys() else None
        has_clip = bool(clip_path and Path(clip_path).is_file())
        has_track = bool(track_path and Path(track_path).is_file())
        data: dict[str, Any] = {
            "id": row["id"],
            "batch_id": row["batch_id"],
            "kind": row["kind"],
            "target": row["target"],
            "params": json.loads(row["params_json"]),
            "status": row["status"],
            "verdict": row["verdict"],
            "title": row["title"],
            "artist": row["artist"],
            "source_title": row["source_title"],
            "logs": json.loads(row["logs_json"]),
            "has_clip": has_clip,
            "has_track": has_track,
            "has_report": bool(row["markdown_report"]),
            "error": row["error"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_result:
            data["result"] = json.loads(row["result_json"]) if row["result_json"] else None
        return data

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return self._row_to_dict(row, include_result=True) if row else None

    def get_job_clip_path(self, job_id: str) -> Path | None:
        with self._connect() as conn:
            row = conn.execute("SELECT clip_path FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or not row["clip_path"]:
            return None
        p = Path(row["clip_path"])
        return p if p.is_file() else None

    def get_job_track_path(self, job_id: str) -> Path | None:
        with self._connect() as conn:
            row = conn.execute("SELECT track_path FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row or not row["track_path"]:
            return None
        p = Path(row["track_path"])
        return p if p.is_file() else None

    def set_job_track_path(self, job_id: str, track_path: Path) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET track_path = ?, updated_at = ? WHERE id = ?",
                (str(track_path), _utc_now(), job_id),
            )

    def attach_clip(
        self,
        job_id: str,
        clip_path: Path,
        source_title: str | None = None,
        clip_meta: dict[str, Any] | None = None,
    ) -> None:
        """Persist extracted input clip early (right after Stage 1) and broadcast `clip_ready` over SSE.

        WHY: Lets the Web UI immediately display the green input waveform and permanently archive the
        extracted audio in the Left Sidebar within ~2s, without waiting for downstream recognition.
        """
        with self._connect() as conn:
            if source_title:
                conn.execute(
                    "UPDATE jobs SET clip_path = ?, source_title = COALESCE(source_title, ?), updated_at = ? WHERE id = ?",
                    (str(clip_path), source_title, _utc_now(), job_id),
                )
            else:
                conn.execute(
                    "UPDATE jobs SET clip_path = ?, updated_at = ? WHERE id = ?",
                    (str(clip_path), _utc_now(), job_id),
                )
        self._broadcast(
            job_id,
            {
                "type": "clip_ready",
                "job_id": job_id,
                "source_title": source_title,
                "clip": clip_meta or {},
                "ts": _utc_now(),
            },
        )

    def register_imported_audio(
        self,
        *,
        filename: str,
        token: str,
        audio_path: Path,
        duration_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Persist an imported local audio/video file in SQLite so it stays archived in the Left Sidebar."""
        job_id = uuid.uuid4().hex[:12]
        now = _utc_now()
        result_payload = {
            "source": {"kind": "local_file", "title": filename},
            "clip": {
                "start_seconds": 0.0,
                "end_seconds": duration_seconds or 0.0,
                "duration_seconds": duration_seconds or 0.0,
            },
        }
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, batch_id, kind, target, params_json, status, verdict,
                    title, artist, source_title, logs_json, result_json,
                    clip_path, created_at, updated_at
                ) VALUES (?, NULL, 'imported', ?, '{}', 'staged', NULL,
                          NULL, NULL, ?, '[]', ?, ?, ?, ?)
                """,
                (
                    job_id,
                    token,
                    filename,
                    json.dumps(result_payload, ensure_ascii=False),
                    str(audio_path),
                    now,
                    now,
                ),
            )
        job = self.get_job(job_id)
        assert job is not None
        return job

    def remove_staged_record(self, job_id: str) -> bool:
        """Delete a staged `imported` DB row without removing its underlying uploaded media file."""
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM jobs WHERE id = ? AND kind = 'imported' AND status = 'staged'",
                (job_id,),
            )
            return cur.rowcount > 0

    def upsert_library_track(
        self,
        *,
        title: str,
        artist: str,
        source_url: str,
        track_path: Path,
        duration_seconds: float | None = None,
    ) -> dict[str, Any]:
        """Persist a resolved/played tracklist song into the Library so no phantom track exists outside the sidebar."""
        now = _utc_now()
        result_payload = {
            "verdict": "TRACK_SAVED",
            "winner": {
                "candidate_title": title,
                "candidate_artist": artist,
                "candidate_url": source_url,
                "candidate_duration_seconds": duration_seconds,
                "verdict": "TRACK_SAVED",
            },
        }
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT id FROM jobs WHERE kind = 'track' AND target = ? LIMIT 1",
                (source_url,),
            ).fetchone()
            if existing:
                job_id = str(existing["id"])
                conn.execute(
                    """
                    UPDATE jobs
                    SET title = ?, artist = ?, source_title = ?, track_path = ?,
                        result_json = ?, status = 'succeeded', verdict = 'TRACK_SAVED', updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        title,
                        artist,
                        title,
                        str(track_path),
                        json.dumps(result_payload, ensure_ascii=False),
                        now,
                        job_id,
                    ),
                )
            else:
                job_id = uuid.uuid4().hex[:12]
                conn.execute(
                    """
                    INSERT INTO jobs (
                        id, batch_id, kind, target, params_json, status, verdict,
                        title, artist, source_title, logs_json, result_json,
                        track_path, created_at, updated_at
                    ) VALUES (?, NULL, 'track', ?, '{}', 'succeeded', 'TRACK_SAVED',
                              ?, ?, ?, '[]', ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        source_url,
                        title,
                        artist,
                        title,
                        json.dumps(result_payload, ensure_ascii=False),
                        str(track_path),
                        now,
                        now,
                    ),
                )
        job = self.get_job(job_id)
        assert job is not None
        return job

    def get_job_markdown(self, job_id: str) -> str | None:
        with self._connect() as conn:
            row = conn.execute("SELECT markdown_report FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return str(row["markdown_report"]) if (row and row["markdown_report"]) else None

    def list_jobs(self, limit: int = 50, batch_id: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if batch_id:
                rows = conn.execute(
                    "SELECT * FROM jobs WHERE batch_id = ? ORDER BY created_at ASC LIMIT ?",
                    (batch_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?",
                    (limit,),
                ).fetchall()
        return [self._row_to_dict(r, include_result=False) for r in rows]

    def get_batch_summary(self, batch_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM jobs WHERE batch_id = ? ORDER BY created_at ASC",
                (batch_id,),
            ).fetchall()
        if not rows:
            return None
        items = [self._row_to_dict(r, include_result=True) for r in rows]
        counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0}
        for it in items:
            st = it["status"]
            if st in counts:
                counts[st] += 1
        overall = "completed" if (counts["queued"] == 0 and counts["running"] == 0) else "running"
        return {
            "batch_id": batch_id,
            "status": overall,
            "total": len(items),
            **counts,
            "jobs": items,
        }

    def delete_job(self, job_id: str) -> bool:
        clip_path = self.get_job_clip_path(job_id)
        track_path = self.get_job_track_path(job_id)
        with self._connect() as conn:
            cur = conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
            deleted = cur.rowcount > 0
        if deleted:
            if clip_path:
                clip_path.unlink(missing_ok=True)
                for wf in clip_path.parent.glob(f"{clip_path.stem}.wave*.json"):
                    wf.unlink(missing_ok=True)
            if track_path and track_path.parent == self.exports_dir:
                track_path.unlink(missing_ok=True)
                for wf in track_path.parent.glob(f"{track_path.stem}.wave*.json"):
                    wf.unlink(missing_ok=True)
        return deleted

    def queue_stats(self) -> dict[str, int]:
        with self._connect() as conn:
            rows = conn.execute("SELECT status, COUNT(*) as cnt FROM jobs GROUP BY status").fetchall()
        counts = {"queued": 0, "running": 0, "succeeded": 0, "failed": 0}
        for r in rows:
            if r["status"] in counts:
                counts[r["status"]] = int(r["cnt"])
        counts["max_concurrency"] = self.max_concurrency
        return counts

    def _broadcast(self, job_id: str, event: dict[str, Any] | None) -> None:
        for q in list(self._subscribers.get(job_id, [])):
            try:
                q.put_nowait(event)
            except asyncio.QueueFull:
                pass

    def broadcast_source_event(self, job_id: str, evt: dict[str, Any]) -> None:
        """Store latest per-source racing state for SSE replay and broadcast immediately."""
        payload = {"type": "source_state", "job_id": job_id, **evt, "ts": _utc_now()}
        sid = str(evt.get("source_id") or "")
        if sid:
            self._source_states.setdefault(job_id, {})[sid] = payload
        self._broadcast(job_id, payload)

    def _append_log(self, job_id: str, message: str) -> None:
        entry = {"ts": _utc_now(), "message": message}
        with self._connect() as conn:
            row = conn.execute("SELECT logs_json FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if not row:
                return
            logs = json.loads(row["logs_json"])
            logs.append(entry)
            conn.execute(
                "UPDATE jobs SET logs_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(logs, ensure_ascii=False), _utc_now(), job_id),
            )
        self._broadcast(job_id, {"type": "progress", **entry})

    def _update_status(self, job_id: str, status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status = ?, updated_at = ? WHERE id = ?",
                (status, _utc_now(), job_id),
            )
        self._broadcast(job_id, {"type": "status", "status": status, "ts": _utc_now()})

    def create_job(
        self,
        kind: str,
        target: str,
        params: dict[str, Any],
        *,
        batch_id: str | None = None,
        webhook_url: str | None = None,
        source_title: str | None = None,
    ) -> dict[str, Any]:
        job_id = uuid.uuid4().hex[:12]
        now = _utc_now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO jobs (
                    id, batch_id, kind, target, params_json, status,
                    source_title, logs_json, webhook_url, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, 'queued', ?, '[]', ?, ?, ?)
                """,
                (
                    job_id,
                    batch_id,
                    kind,
                    target,
                    json.dumps(params, ensure_ascii=False),
                    source_title,
                    webhook_url,
                    now,
                    now,
                ),
            )
        job = self.get_job(job_id)
        assert job is not None
        return job

    def enqueue(
        self,
        kind: str,
        target: str,
        params: dict[str, Any],
        *,
        batch_id: str | None = None,
        webhook_url: str | None = None,
        source_title: str | None = None,
    ) -> dict[str, Any]:
        """Persist a new job and schedule asynchronous execution."""
        job = self.create_job(
            kind,
            target,
            params,
            batch_id=batch_id,
            webhook_url=webhook_url,
            source_title=source_title,
        )
        job_id = job["id"]
        task = asyncio.create_task(self._execute_job(job_id))
        self._tasks[job_id] = task
        task.add_done_callback(lambda _t, jid=job_id: self._tasks.pop(jid, None))
        return job

    async def wait_for_job(self, job_id: str, timeout: float = 300.0) -> dict[str, Any] | None:
        task = self._tasks.get(job_id)
        if task is not None:
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
        return self.get_job(job_id)

    async def subscribe(self, job_id: str) -> AsyncIterator[dict[str, Any]]:
        """Yield past logs followed by live progress events until job finishes."""
        job = self.get_job(job_id)
        if job is None:
            return
        for entry in job["logs"]:
            yield {"type": "progress", **entry}
        for src_evt in list(self._source_states.get(job_id, {}).values()):
            yield src_evt
        if job["status"] in ("succeeded", "failed"):
            yield {"type": "done", "status": job["status"], "job": job}
            return

        q: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=256)
        self._subscribers.setdefault(job_id, []).append(q)
        try:
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item
                if item.get("type") == "done":
                    break
        finally:
            subs = self._subscribers.get(job_id)
            if subs and q in subs:
                subs.remove(q)

    async def _send_webhook(self, webhook_url: str, payload: dict[str, Any]) -> None:
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                await client.post(webhook_url, json=payload)
        except Exception:
            pass

    async def _execute_job(self, job_id: str) -> None:
        sem = self._ensure_semaphore()
        job = self.get_job(job_id)
        if not job:
            return
        kind = job["kind"]
        target = job["target"]
        params = job["params"]
        preset_source_title: str | None = job.get("source_title")
        webhook_url: str | None = None
        with self._connect() as conn:
            row = conn.execute("SELECT webhook_url FROM jobs WHERE id = ?", (job_id,)).fetchone()
            if row:
                webhook_url = row["webhook_url"]

        async with sem:
            self._update_status(job_id, "running")
            loop = asyncio.get_running_loop()

            def _progress(msg: str) -> None:
                # Thread-safe callback because pipeline runs blocking steps in asyncio.to_thread
                loop.call_soon_threadsafe(self._append_log, job_id, msg)

            def _clip_ready(source: Any, clip: Any, exported_clip_path: Path) -> None:
                title_val = preset_source_title or getattr(source, "title", None) or Path(target).name
                meta = {
                    "start_seconds": getattr(clip, "start_seconds", 0.0),
                    "end_seconds": getattr(clip, "end_seconds", 0.0),
                    "duration_seconds": getattr(clip, "duration_seconds", 0.0),
                    "rms_db": getattr(clip, "rms_db", None),
                    "speech_energy_ratio": getattr(clip, "speech_energy_ratio", None),
                    "sample_rate": getattr(clip, "sample_rate", 44100),
                    "channels": getattr(clip, "channels", 2),
                }
                loop.call_soon_threadsafe(self.attach_clip, job_id, exported_clip_path, title_val, meta)

            def _source_event(evt: dict[str, Any]) -> None:
                loop.call_soon_threadsafe(self.broadcast_source_event, job_id, evt)

            try:
                if kind == "identify":
                    start, end, dur = self._parse_timing_params(params)
                    clip_export = self.exports_dir / f"{job_id}.mp3"
                    track_export = self.exports_dir / f"{job_id}_track.mp3"
                    report = await run_pipeline(
                        target,
                        start=start,
                        end=end,
                        duration=dur,
                        auto_intro=bool(params.get("intro", False)),
                        engines=params.get("engines") if params.get("engines") is not None else None,
                        speed_scan=bool(params.get("speed_scan", True)),
                        use_hpss_fallback=bool(params.get("hpss", True)),
                        use_side_fallback=bool(params.get("side_fallback", True)),
                        force_side=bool(params.get("force_side", False)),
                        use_demucs=bool(params.get("demucs", False)),
                        mine_clues=bool(params.get("clues", True)),
                        auto_search_clues=bool(params.get("auto_search_clues", True)),
                        max_clue_candidates=int(params.get("max_clue_candidates", 5)),
                        use_cache=bool(params.get("use_cache", True)),
                        export_clip=clip_export,
                        export_track=track_export,
                        library_dirs=params.get("library_dirs"),
                        offline=bool(params.get("offline", False)),
                        on_progress=_progress,
                        on_clip_ready=_clip_ready,
                        on_source_event=_source_event,
                    )
                    # WHY: Preserve the human filename of uploaded audio instead of exposing the random 16-char hex upload stem.
                    if preset_source_title and report.source.kind == "local_file":
                        report.source.title = preset_source_title
                        report.source.input_raw = preset_source_title
                    result_dict = report.to_dict(include_paths=False)
                    # Snapshot per-source states so reopening historical jobs can show which source won
                    source_snapshot = self._source_states.get(job_id)
                    if source_snapshot:
                        result_dict["source_states"] = {
                            sid: {k: v for k, v in ev.items() if k not in ("type", "job_id")}
                            for sid, ev in source_snapshot.items()
                        }
                    md = render_markdown_report(report)
                    verdict = report.verdict.value
                    title = report.winner.candidate_title if report.winner else None
                    artist = report.winner.candidate_artist if report.winner else None
                    source_title = preset_source_title or report.source.title or Path(target).name
                    saved_clip = str(clip_export) if clip_export.is_file() else None
                    saved_track = str(track_export) if track_export.is_file() else None
                    self._finish_success(
                        job_id,
                        verdict,
                        title,
                        artist,
                        source_title,
                        result_dict,
                        md,
                        saved_clip,
                        saved_track,
                    )

                elif kind == "tracklist":
                    start, end, _ = self._parse_timing_params(params)
                    source, entries = await build_tracklist(
                        target,
                        start=start,
                        end=end,
                        step_seconds=float(params.get("step", 35.0)),
                        window_seconds=float(params.get("window", 12.0)),
                        max_segments=int(params.get("max_segments", 24)),
                        engines=params.get("engines") or ["shazam", "ncm"],
                        verify_matches=bool(params.get("verify", False)),
                        use_cache=bool(params.get("use_cache", True)),
                        on_progress=_progress,
                    )
                    if preset_source_title and source.kind == "local_file":
                        source.title = preset_source_title
                        source.input_raw = preset_source_title
                    result_dict = {
                        "source": asdict(source),
                        "entries": [asdict(e) for e in entries],
                    }
                    summary_title = f"检出 {len(entries)} 首曲目" if entries else "未检出曲目"
                    self._finish_success(
                        job_id,
                        "TRACKLIST_DONE",
                        summary_title,
                        source.uploader,
                        preset_source_title or source.title or Path(target).name,
                        result_dict,
                        None,
                        None,
                    )

                elif kind == "verify":
                    candidate_input = str(params["candidate"])
                    title_hint = str(params.get("title") or "")
                    artist_hint = str(params.get("artist") or "")
                    use_cache = bool(params.get("use_cache", True))
                    _progress("下载并准备待验证音频与候选原曲...")
                    with tempfile.TemporaryDirectory(prefix="resona_job_ver_") as td:
                        td_path = Path(td)
                        q_path = Path(target)
                        if not q_path.is_file():
                            q_path, _ = await asyncio.to_thread(
                                download_candidate_audio, target, td_path, "query_src", use_cache
                            )
                        c_path = Path(candidate_input)
                        c_url = None
                        if not c_path.is_file():
                            c_url = candidate_input
                            c_path, meta = await asyncio.to_thread(
                                download_candidate_audio, candidate_input, td_path, "cand_src", use_cache
                            )
                            title_hint = title_hint or str(meta.get("title") or "")
                            artist_hint = artist_hint or str(meta.get("uploader") or "")
                        _progress("执行双阶本地波形验真（120–5000 Hz 带通 NCC + 变速/Chroma）...")
                        vres = await asyncio.to_thread(
                            verify_candidate, q_path, c_path, title_hint, artist_hint, c_url
                        )
                    res_dict = asdict(vres)
                    res_dict["verdict"] = vres.verdict.value
                    self._finish_success(
                        job_id,
                        vres.verdict.value,
                        vres.candidate_title,
                        vres.candidate_artist,
                        Path(target).name,
                        res_dict,
                        None,
                        None,
                    )
                else:
                    raise ValueError(f"Unsupported job kind: {kind}")

            except Exception as exc:
                self._finish_failure(job_id, f"{type(exc).__name__}: {exc}")
            finally:
                self._source_states.pop(job_id, None)

        final_job = self.get_job(job_id)
        if final_job:
            self._broadcast(job_id, {"type": "done", "status": final_job["status"], "job": final_job})
            if webhook_url:
                await self._send_webhook(webhook_url, final_job)
        self._broadcast(job_id, None)

    @staticmethod
    def _parse_timing_params(params: dict[str, Any]) -> tuple[float | None, float | None, float | None]:
        start = parse_timecode(params["start"]) if params.get("start") not in (None, "") else None
        end = parse_timecode(params["end"]) if params.get("end") not in (None, "") else None
        dur = float(params["duration"]) if params.get("duration") not in (None, "") else None
        if params.get("time_range"):
            start, end = parse_range(str(params["time_range"]))
            dur = None
        return start, end, dur

    def _finish_success(
        self,
        job_id: str,
        verdict: str,
        title: str | None,
        artist: str | None,
        source_title: str | None,
        result_dict: dict[str, Any],
        markdown_report: str | None,
        clip_path: str | None,
        track_path: str | None = None,
    ) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE jobs
                SET status = 'succeeded', verdict = ?, title = ?, artist = ?, source_title = ?,
                    result_json = ?, markdown_report = ?, clip_path = ?, track_path = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    verdict,
                    title,
                    artist,
                    source_title,
                    json.dumps(result_dict, ensure_ascii=False),
                    markdown_report,
                    clip_path,
                    track_path,
                    _utc_now(),
                    job_id,
                ),
            )

    def _finish_failure(self, job_id: str, error_msg: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE jobs SET status = 'failed', error = ?, updated_at = ? WHERE id = ?",
                (error_msg, _utc_now(), job_id),
            )
