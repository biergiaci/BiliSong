"""CLI smoke tests for doctor, help, and path-redacted JSON serialization."""

from __future__ import annotations

import json

from resona.cli import main
from resona.models import ClipInfo, IdentificationReport, SourceInfo, Verdict


def test_cli_doctor_json(capsys) -> None:
    code = main(["doctor", "--json"])
    assert code == 0
    captured = capsys.readouterr()
    data = json.loads(captured.out)
    assert "checks" in data
    items = {c["item"]: c["ok"] for c in data["checks"]}
    assert items["ffmpeg"] is True
    assert items["engine:ncm"] is True
    assert items["engine:shazam"] is True


def test_report_redacts_local_paths_by_default() -> None:
    report = IdentificationReport(
        version="0.1.0",
        verdict=Verdict.UNIDENTIFIED,
        source=SourceInfo(input_raw="/Users/secret/private/video.mp4", kind="local_file"),
        clip=ClipInfo(
            start_seconds=0.0,
            end_seconds=30.0,
            duration_seconds=30.0,
            raw_wav="/Users/secret/tmp/full_audio.wav",
            listening_mp3="/Users/secret/tmp/full_audio.mp3",
        ),
        exported_clip="/Users/secret/exports/intro.mp3",
    )
    redacted = report.to_dict(include_paths=False)
    assert redacted["source"]["input_raw"] == "video.mp4"
    assert redacted["clip"]["raw_wav"] == "full_audio.wav"
    assert redacted["exported_clip"] == "intro.mp3"

    full = report.to_dict(include_paths=True)
    assert full["clip"]["raw_wav"] == "/Users/secret/tmp/full_audio.wav"
