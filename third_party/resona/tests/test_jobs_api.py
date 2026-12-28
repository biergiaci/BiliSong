"""Tests for SQLite JobManager, FastAPI REST/SSE/Batch endpoints, auth, and security boundaries."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import soundfile as sf
from fastapi.testclient import TestClient

from resona.server import create_app


def _make_wav(path: Path, dur: float = 14.0, sr: int = 11025, seed: int = 5) -> Path:
    rng = np.random.default_rng(seed)
    n = int(dur * sr)
    t = np.arange(n, dtype=np.float64) / sr
    sig = 0.4 * np.sin(2 * np.pi * (330.0 + 30.0 * np.sin(2 * np.pi * 0.6 * t)) * t) + 0.1 * rng.standard_normal(n)
    sf.write(path, sig.astype(np.float32), sr)
    return path


def test_web_ui_and_health(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "jobs.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
    )
    client = TestClient(app)

    r_html = client.get("/")
    assert r_html.status_code == 200
    assert "知音" in r_html.text
    assert "RESONA" in r_html.text
    assert "brand-wave-mark" in r_html.text
    assert "brand-gem" not in r_html.text
    assert 'id="brandMain"' in r_html.text
    assert 'id="heroLogoMain"' in r_html.text
    assert "langSelect" in r_html.text
    assert "themeToggleBtn" in r_html.text
    assert 'data-mode="identify"' in r_html.text
    assert 'data-mode="tracklist"' in r_html.text
    assert 'data-mode="verify"' not in r_html.text
    assert 'id="apiKeyBtn"' in r_html.text
    assert 'class="ghost-btn hidden" id="apiKeyBtn"' in r_html.text
    assert 'id="recordTabBtn"' in r_html.text
    assert 'id="recordMicBtn"' in r_html.text
    assert 'id="inputSourceSeg"' in r_html.text
    assert 'id="tabUploadBtn"' in r_html.text
    assert 'id="tabSystemBtn"' in r_html.text
    assert 'id="tabMicBtn"' in r_html.text
    assert 'id="uploadSubConfig"' in r_html.text
    assert 'id="settingsBtn"' in r_html.text
    assert 'id="settingsModal"' in r_html.text
    assert 'id="liveVizCanvas"' in r_html.text
    assert 'id="musicDock"' in r_html.text
    assert 'id="dockWaveCanvas"' in r_html.text
    assert 'id="dockRail"' not in r_html.text
    assert 'id="sidebarToggleBtn"' not in r_html.text
    assert 'id="optionsDrawer"' not in r_html.text
    assert 'id="optSide"' not in r_html.text
    assert 'id="scopeRangeBtn"' in r_html.text

    r_i18n = client.get("/static/i18n.js")
    assert r_i18n.status_code == 200
    for code in ("zh-CN", "zh-TW", "ja", "ko", "fr", "de", "es", "pt", "it", "ru", "vi", "id", "tr"):
        assert code in r_i18n.text

    r_cfg = client.get("/api/v1/config")
    assert r_cfg.status_code == 200
    langs = r_cfg.json()["supported_langs"]
    assert len(langs) == 15  # auto + 14 UI languages
    for code in ("auto", "en", "zh-CN", "ja", "fr", "de", "es", "pt", "it", "ru", "vi", "id", "tr"):
        assert code in langs

    r_manifest = client.get("/manifest.webmanifest")
    assert r_manifest.status_code == 200
    assert r_manifest.json()["short_name"] == "Resona"

    r_health = client.get("/api/v1/health")
    assert r_health.status_code == 200
    data = r_health.json()
    assert data["status"] == "ok"
    assert data["ffmpeg"] is True
    assert data["engines"]["ncm"] is True


def test_api_key_auth_and_remote_local_path_guard(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "jobs.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
        api_key="super-secret-token",
        allow_local_paths=False,
    )
    client = TestClient(app)

    # Missing key -> 401
    assert client.get("/api/v1/jobs").status_code == 401

    # Wrong key -> 401
    assert client.get("/api/v1/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401

    # Valid key -> 200
    headers = {"Authorization": "Bearer super-secret-token"}
    assert client.get("/api/v1/jobs", headers=headers).status_code == 200

    # Remote mode must reject local filesystem paths (403)
    res_local = client.post("/api/v1/identify", json={"target": "/etc/passwd"}, headers=headers)
    assert res_local.status_code == 403


def test_upload_and_sync_verify_job_end_to_end(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "jobs.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
        allow_local_paths=False,
    )
    client = TestClient(app)

    # Create full reference and 8s subclip starting at 3.0s
    sr = 11025
    full_path = _make_wav(tmp_path / "full.wav", dur=20.0, sr=sr, seed=88)
    full_sig, _ = sf.read(full_path, dtype="float32")
    clip_path = tmp_path / "clip.wav"
    sf.write(clip_path, full_sig[int(3.0 * sr) : int(11.0 * sr)], sr)

    # Upload both via /api/v1/upload (works even when allow_local_paths=False)
    up_q = client.post("/api/v1/upload", files={"file": ("clip.wav", clip_path.read_bytes(), "audio/wav")})
    up_c = client.post("/api/v1/upload", files={"file": ("full.wav", full_path.read_bytes(), "audio/wav")})
    assert up_q.status_code == 200 and up_c.status_code == 200
    tok_q = up_q.json()["token"]
    tok_c = up_c.json()["token"]

    # Run synchronous waveform verify job
    res = client.post(
        "/api/v1/verify",
        json={"query": tok_q, "candidate": tok_c, "title": "Unit Master", "wait": True},
    )
    assert res.status_code == 200
    job = res.json()
    assert job["status"] == "succeeded"
    assert job["verdict"] == "VERIFIED_MASTER"
    assert abs(job["result"]["best_start_seconds"] - 3.0) < 0.05
    assert job["result"]["best_abs_ncc"] > 0.95

    # Job persists in history list and can be deleted cleanly
    listed = client.get("/api/v1/jobs").json()["jobs"]
    assert any(j["id"] == job["id"] for j in listed)
    assert client.delete(f"/api/v1/jobs/{job['id']}").status_code == 200
    assert client.get(f"/api/v1/jobs/{job['id']}").status_code == 404


def test_batch_submission_creates_batch_and_summary(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "jobs.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
    )
    client = TestClient(app)

    # Submit batch of 2 jobs (pointing to non-existent files so they fail fast cleanly without hitting network)
    res = client.post(
        "/api/v1/batch",
        json={
            "items": [
                {"target": str(tmp_path / "missing1.mp3")},
                {"target": str(tmp_path / "missing2.mp3")},
            ]
        },
    )
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    batch_id = body["batch_id"]

    summary = client.get(f"/api/v1/batches/{batch_id}").json()
    assert summary["batch_id"] == batch_id
    assert summary["total"] == 2
    assert len(summary["jobs"]) == 2


def test_preview_returns_waveform_acoustic_analysis_and_track_security(tmp_path: Path) -> None:
    app = create_app(
        db_path=tmp_path / "jobs.db",
        uploads_dir=tmp_path / "uploads",
        exports_dir=tmp_path / "exports",
        allow_local_paths=False,
    )
    client = TestClient(app)

    wav = _make_wav(tmp_path / "sample.wav", dur=6.0, sr=11025, seed=19)
    up = client.post("/api/v1/upload", files={"file": ("sample.wav", wav.read_bytes(), "audio/wav")})
    assert up.status_code == 200
    tok = up.json()["token"]

    prev = client.post("/api/v1/preview", json={"target": tok, "duration": 10})
    assert prev.status_code == 200
    pdata = prev.json()
    assert pdata["audio_url"].startswith("/api/v1/previews/")
    assert pdata["rms_db"] is not None
    assert 0.0 <= pdata["speech_energy_ratio"] <= 1.0
    assert pdata["speech_level"] in ("low", "medium", "high")
    assert isinstance(pdata["silence_gaps"], list)
    wf = pdata["waveform"]
    assert wf["bins"] >= 64
    assert len(wf["pos"]) == wf["bins"]
    assert len(wf["neg"]) == wf["bins"]
    assert len(wf["rms"]) == wf["bins"]
    assert len(wf["speech"]) == wf["bins"]
    spec = wf["spec"]
    assert spec["rows"] == 48 and spec["cols"] == wf["bins"]
    import base64

    assert len(base64.b64decode(spec["data_b64"])) == spec["rows"] * spec["cols"]

    home_html = client.get("/").text
    assert 'data-viz-mode="spectrogram"' in home_html

    # Preview audio streams cleanly
    r_aud = client.get(pdata["audio_url"])
    assert r_aud.status_code == 200
    assert r_aud.headers["content-type"].startswith("audio/")

    # /api/v1/tracks/resolve must reject empty/local-path requests with 400
    bad = client.post("/api/v1/tracks/resolve", json={"url": "/etc/passwd"})
    assert bad.status_code == 400

    # Missing job track returns 404
    assert client.get("/api/v1/jobs/nonexistent123/track").status_code == 404

    # Upload with register=1 permanently archives an imported audio record in SQLite with waveform ready
    up_reg = client.post("/api/v1/upload?register=1", files={"file": ("demo.wav", wav.read_bytes(), "audio/wav")})
    assert up_reg.status_code == 200
    reg_job = up_reg.json()["job"]
    assert reg_job["kind"] == "imported"
    assert reg_job["status"] == "staged"
    assert reg_job["has_clip"] is True
    wf_reg = client.get(f"/api/v1/jobs/{reg_job['id']}/waveform?source=clip&bins=128")
    assert wf_reg.status_code == 200
    assert wf_reg.json()["bins"] == 128

    # Promoting staged upload into an identify job preserves original filename instead of random hex upload stem
    promoted = client.post(
        "/api/v1/identify",
        json={
            "target": up_reg.json()["token"],
            "source_job_id": reg_job["id"],
            "engines": [],
            "wait": True,
        },
    )
    assert promoted.status_code == 200
    pjob = promoted.json()
    assert pjob["source_title"] == "demo.wav"
    assert pjob["result"]["source"]["title"] == "demo.wav"
    assert client.get(f"/api/v1/jobs/{reg_job['id']}").status_code == 404
