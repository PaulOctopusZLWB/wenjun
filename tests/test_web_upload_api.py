# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import io
import math
import shutil
import struct
import subprocess
import wave
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from personal_context_node.config import AppConfig
from personal_context_node.ingest import SUPPORTED_AUDIO_EXTENSIONS, scan_audio_files
from personal_context_node.storage.sqlite import connect, fetch_all
from personal_context_node.web.app import create_app


def _wav_bytes(duration_s: float = 0.5, sample_rate: int = 16_000) -> bytes:
    buf = io.BytesIO()
    n_frames = int(duration_s * sample_rate)
    frames = bytearray()
    for i in range(n_frames):
        val = int(4000 * math.sin(2.0 * math.pi * 220.0 * (i / sample_rate)))
        frames.extend(struct.pack("<h", val))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def test_supported_formats_endpoint_and_scan_extensions(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    with TestClient(create_app(config=cfg)) as client:
        resp = client.get("/api/ingest/supported-formats")
    assert resp.status_code == 200
    body = resp.json()
    for ext in (".wav", ".m4a", ".mp3", ".ogg", ".opus", ".flac", ".webm", ".mp4"):
        assert ext in body["extensions"]
        assert ext in SUPPORTED_AUDIO_EXTENSIONS

    src = tmp_path / "mixed"
    src.mkdir()
    for name in ("a.wav", "b.mp3", "c.flac", "d.mp4", "ignore.txt"):
        (src / name).write_bytes(b"stub")
    found = [p.name for p in scan_audio_files(source_dir=src).files]
    assert found == ["a.wav", "b.mp3", "c.flac", "d.mp4"]


def test_web_upload_wav_and_sanitizes_traversal_filename(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    wav_data = _wav_bytes()
    with TestClient(create_app(config=cfg)) as client:
        resp = client.post(
            "/api/ingest/upload",
            data={"auto_run": "false"},
            files=[("files", ("../../weekly_sync_20261217.wav", wav_data, "audio/wav"))],
        )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["status"] == "ok"
    assert payload["imported_files"] == 1
    assert payload["uploaded_files"] == ["weekly_sync_20261217.wav"]
    assert payload["rejected_files"] == []

    conn = connect(cfg.database_path)
    try:
        rows = fetch_all(conn, "select audio_file_id, local_raw_path, duration_ms from audio_files")
    finally:
        conn.close()
    assert len(rows) == 1
    assert Path(str(rows[0]["local_raw_path"])).is_file()
    assert int(rows[0]["duration_ms"]) >= 450


def test_web_upload_rejects_unsupported_and_empty_files(tmp_path: Path) -> None:
    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    with TestClient(create_app(config=cfg)) as client:
        resp = client.post(
            "/api/ingest/upload",
            data={"auto_run": "false"},
            files=[
                ("files", ("notes.txt", b"hello", "text/plain")),
                ("files", ("empty.wav", b"", "audio/wav")),
            ],
        )
    assert resp.status_code == 400
    detail = resp.json()["detail"]
    assert len(detail["rejected_files"]) == 2


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="system ffmpeg not available")
def test_web_upload_transcodes_mp3_to_normalized_wav(tmp_path: Path) -> None:
    src_wav = tmp_path / "seed.wav"
    src_mp3 = tmp_path / "meeting_brief.mp3"
    src_wav.write_bytes(_wav_bytes(0.6))
    subprocess.run(
        [shutil.which("ffmpeg"), "-y", "-loglevel", "error", "-i", str(src_wav), str(src_mp3)],
        check=True,
    )

    cfg = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    with TestClient(create_app(config=cfg)) as client:
        resp = client.post(
            "/api/ingest/upload",
            data={"auto_run": "false"},
            files=[("files", ("meeting_brief.mp3", src_mp3.read_bytes(), "audio/mpeg"))],
        )
    assert resp.status_code == 200, resp.text
    payload = resp.json()
    assert payload["imported_files"] == 1
    assert payload["uploaded_files"] == ["meeting_brief.mp3"]
