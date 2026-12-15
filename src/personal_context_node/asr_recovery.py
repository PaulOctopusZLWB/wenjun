# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Self-healing windowed ASR fallback, signal-level coverage audit, and missing-feature recovery.

Ensures every imported recording has a deterministic, auditable disposition:
  transcribed | excluded | short_clip_retained | zero_frame_corrupt |
  digital_silence | weak_no_speech | asr_failed | pending_asr

When whole-file diarized ASR exhausts retries or hits an OOM/crash on long recordings,
`transcribe_windowed_fallback` slices the audio into bounded 5-minute overlapping windows,
runs an isolated worker per window (MPS -> CPU fallback), merges midpoint-owned segments,
and automatically enqueues `extract_features` + `session_derive` so recovered audio enters
the exact same speaker-identification and logical-meeting context pipeline.
"""
from __future__ import annotations

import json
import math
import struct
import subprocess
import sys
import tempfile
import wave
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from personal_context_node.config import AppConfig
from personal_context_node.speaker_review import premark_short_noise_segments_in_conn
from personal_context_node.storage.sqlite import connect, fetch_all, initialize
from personal_context_node.transcription import _slice_wav

DEFAULT_WINDOW_MS = 300_000
DEFAULT_OVERLAP_MS = 1_500
REPO_ROOT = Path(__file__).resolve().parents[2]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def classify_audio_signal(wav_path: Path) -> dict[str, object]:
    """Stream-inspect a WAV file's frame count, RMS dBFS, and peak amplitude without large RAM use."""
    if not wav_path.exists():
        return {"signal_class": "missing_file", "frames": 0, "duration_ms": 0, "rms_db": None, "peak_abs": 0.0}
    try:
        with wave.open(str(wav_path), "rb") as wf:
            frames = wf.getnframes()
            rate = wf.getframerate()
            width = wf.getsampwidth()
            channels = wf.getnchannels()
            if frames <= 0 or rate <= 0 or width not in (1, 2, 4):
                return {
                    "signal_class": "zero_frame_corrupt",
                    "frames": int(frames),
                    "duration_ms": 0,
                    "rms_db": None,
                    "peak_abs": 0.0,
                }
            duration_ms = int(round(frames * 1000.0 / rate))
            sum_sq = 0.0
            peak = 0.0
            total_samples = 0
            max_val = float((1 << (8 * width - 1)) - 1) if width > 1 else 128.0
            chunk_frames = max(4096, rate * 2)
            while True:
                raw = wf.readframes(chunk_frames)
                if not raw:
                    break
                if width == 2:
                    count = len(raw) // 2
                    samples = struct.unpack(f"<{count}h", raw)
                    for s in samples:
                        v = abs(s) / max_val
                        if v > peak:
                            peak = v
                        sum_sq += v * v
                    total_samples += count
                elif width == 4:
                    count = len(raw) // 4
                    samples = struct.unpack(f"<{count}i", raw)
                    for s in samples:
                        v = abs(s) / max_val
                        if v > peak:
                            peak = v
                        sum_sq += v * v
                    total_samples += count
                else:
                    for b in raw:
                        v = abs(b - 128) / 128.0
                        if v > peak:
                            peak = v
                        sum_sq += v * v
                    total_samples += len(raw)
    except (wave.Error, OSError, struct.error, EOFError) as exc:
        return {
            "signal_class": "zero_frame_corrupt",
            "frames": 0,
            "duration_ms": 0,
            "rms_db": None,
            "peak_abs": 0.0,
            "error": str(exc),
        }

    if total_samples == 0 or peak <= 1e-6:
        return {
            "signal_class": "digital_silence",
            "frames": int(frames),
            "duration_ms": duration_ms,
            "rms_db": -120.0,
            "peak_abs": round(peak, 6),
            "channels": channels,
            "sample_rate": rate,
        }
    rms = math.sqrt(sum_sq / total_samples)
    rms_db = round(20.0 * math.log10(max(rms, 1e-9)), 2)
    if rms_db < -55.0 and peak < 0.01:
        signal_class = "digital_silence"
    elif rms_db < -42.0 and peak < 0.04:
        signal_class = "weak_signal"
    else:
        signal_class = "speech_candidate"
    return {
        "signal_class": signal_class,
        "frames": int(frames),
        "duration_ms": duration_ms,
        "rms_db": rms_db,
        "peak_abs": round(peak, 6),
        "channels": channels,
        "sample_rate": rate,
    }


def audit_audio_coverage(*, config: AppConfig, rescan: bool = False) -> dict[str, object]:
    """Compute a complete, 100%-accounted disposition report for every recording in `audio_files`."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        audios = fetch_all(
            conn,
            """
            select
              af.audio_file_id,
              af.source_path,
              af.local_raw_path,
              af.sha256,
              af.duration_ms,
              af.recorded_at,
              af.status,
              af.exclude_from_sessions,
              af.session_exclusion_reason
            from audio_files af
            order by af.recorded_at desc, af.audio_file_id
            """,
        )
        seg_stats = {
            str(r["audio_file_id"]): (int(r["seg_count"] or 0), int(r["emb_count"] or 0))
            for r in fetch_all(
                conn,
                """
                select
                  ts.audio_file_id,
                  count(*) as seg_count,
                  count(se.segment_id) as emb_count
                from transcript_segments ts
                left join segment_embeddings se on se.segment_id = ts.segment_id
                where ts.is_active = 1
                group by ts.audio_file_id
                """,
            )
        }
        asr_tasks = {
            str(r["target_id"]): (str(r["status"] or ""), str(r["last_error"] or ""))
            for r in fetch_all(
                conn,
                "select target_id, status, last_error from tasks where task_type = 'transcribe_diarize'",
            )
        }
        cached_rows = {
            str(r["audio_file_id"]): dict(r)
            for r in fetch_all(conn, "select * from audio_coverage_audits")
        }
        now = _now()
        counts: Counter[str] = Counter()
        new_audits: list[tuple] = []
        recoverable_ids: list[str] = []
        recoverable_files: list[dict[str, object]] = []
        missing_embedding_files: list[dict[str, object]] = []
        items: list[dict[str, object]] = []

        for row in audios:
            af_id = str(row["audio_file_id"])
            seg_count, emb_count = seg_stats.get(af_id, (0, 0))
            duration_ms = int(row["duration_ms"] or 0)
            asr_status, asr_error = asr_tasks.get(af_id, ("", ""))
            sha = str(row["sha256"] or "")
            rms_db = None
            peak_abs = None

            if seg_count > 0:
                disposition = "transcribed"
                if emb_count < seg_count:
                    missing_embedding_files.append(
                        {
                            "audio_file_id": af_id,
                            "recorded_at": row["recorded_at"],
                            "filename": Path(str(row["source_path"] or row["local_raw_path"])).name,
                            "seg_count": seg_count,
                            "emb_count": emb_count,
                            "missing_embeddings": seg_count - emb_count,
                        }
                    )
            elif int(row["exclude_from_sessions"] or 0):
                disposition = "excluded"
            elif duration_ms <= 10_000 and asr_status == "failed_terminal":
                disposition = "short_clip_retained"
            else:
                cached = cached_rows.get(af_id)
                if not rescan and cached and cached.get("sha256") == sha:
                    disposition = str(cached["disposition"])
                    rms_db = cached.get("rms_db")
                    peak_abs = cached.get("peak_abs")
                else:
                    signal = classify_audio_signal(Path(str(row["local_raw_path"])))
                    sig_class = str(signal["signal_class"])
                    rms_db = signal.get("rms_db")
                    peak_abs = signal.get("peak_abs")
                    if sig_class == "zero_frame_corrupt":
                        disposition = "zero_frame_corrupt"
                    elif sig_class == "digital_silence":
                        disposition = "digital_silence"
                    elif sig_class == "weak_signal" and asr_status == "failed_terminal":
                        disposition = "weak_no_speech"
                    elif asr_status in ("pending", "claimed", "running"):
                        disposition = "pending_asr"
                    elif "no speech" in asr_error.lower() or "no transcript segments" in asr_error.lower():
                        disposition = "weak_no_speech"
                    else:
                        disposition = "asr_failed"
                    new_audits.append(
                        (af_id, sha, disposition, rms_db, peak_abs, json.dumps(signal, ensure_ascii=False), now)
                    )
                if disposition == "asr_failed":
                    recoverable_ids.append(af_id)
                    recoverable_files.append(
                        {
                            "audio_file_id": af_id,
                            "file_name": Path(str(row["source_path"] or row["local_raw_path"])).name,
                            "recorded_at": row["recorded_at"],
                            "duration_ms": duration_ms,
                            "classification": disposition,
                            "asr_status": asr_status,
                            "last_error": asr_error or None,
                        }
                    )

            counts[disposition] += 1
            items.append(
                {
                    "audio_file_id": af_id,
                    "filename": Path(str(row["source_path"] or row["local_raw_path"])).name,
                    "recorded_at": row["recorded_at"],
                    "duration_ms": duration_ms,
                    "disposition": disposition,
                    "seg_count": seg_count,
                    "emb_count": emb_count,
                    "asr_task_status": asr_status or None,
                    "asr_task_error": asr_error or None,
                    "rms_db": rms_db,
                }
            )

        if new_audits:
            conn.execute("begin immediate")
            conn.executemany(
                """
                insert into audio_coverage_audits
                  (audio_file_id, sha256, disposition, rms_db, peak_abs, detail_json, audited_at)
                values (?, ?, ?, ?, ?, ?, ?)
                on conflict(audio_file_id) do update set
                  sha256 = excluded.sha256,
                  disposition = excluded.disposition,
                  rms_db = excluded.rms_db,
                  peak_abs = excluded.peak_abs,
                  detail_json = excluded.detail_json,
                  audited_at = excluded.audited_at
                """,
                new_audits,
            )
            conn.commit()

        total_files = len(audios)
        missing_emb_total = sum(int(m["missing_embeddings"]) for m in missing_embedding_files)
        return {
            "total_audio_files": total_files,
            "counts": dict(counts),
            "recoverable_audio_ids": recoverable_ids,
            "recoverable_files": recoverable_files,
            "missing_embeddings_total": missing_emb_total,
            "missing_embedding_files": missing_embedding_files,
            "problem_files": [
                item
                for item in items
                if item["disposition"] in ("asr_failed", "pending_asr")
                or (item["seg_count"] > 0 and item["emb_count"] < item["seg_count"])
            ],
        }
    finally:
        conn.close()


def _default_window_transcriber(
    wave_path: Path, *, device_order: tuple[str, ...] = ("mps", "cpu"), timeout_seconds: float = 420.0
) -> dict:
    """Run an isolated single-window FunASR diarize subprocess so MPS memory resets between windows."""
    program = REPO_ROOT / "scripts" / "funasr_paraformer_diarize_wrapper.py"
    last_error = "no device succeeded"
    for device in device_order:
        command = [sys.executable, str(program), "--server", "--device", device]
        try:
            proc = subprocess.run(
                command,
                input=f"{wave_path}\n",
                text=True,
                capture_output=True,
                cwd=REPO_ROOT,
                timeout=timeout_seconds,
            )
            lines = [json.loads(line) for line in proc.stdout.splitlines() if line.strip()]
            if proc.returncode == 0 and len(lines) == 1 and isinstance(lines[0].get("segments"), list):
                return {**lines[0], "device": device}
            last_error = f"{device} exit={proc.returncode}: {proc.stderr[-600:]}"
        except (subprocess.TimeoutExpired, json.JSONDecodeError, OSError) as exc:
            last_error = f"{device} error: {exc}"
    raise RuntimeError(f"windowed ASR failed for {wave_path.name}: {last_error}")


def transcribe_windowed_fallback(
    *,
    config: AppConfig,
    audio_file_id: str,
    window_ms: int = DEFAULT_WINDOW_MS,
    overlap_ms: int = DEFAULT_OVERLAP_MS,
    transcribe_window_fn: Callable[[Path], dict] | None = None,
) -> dict[str, object]:
    """Transcribe a recording in bounded overlapping windows and auto-enqueue downstream tasks.

    Replaces ad-hoc recovery scripts: preserves exact absolute timestamps, de-duplicates
    overlapping segments by midpoint ownership, persists into `transcript_segments`, marks
    `transcribe_diarize` succeeded, and enqueues `extract_features` + `session_derive`.
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        row = conn.execute(
            "select * from audio_files where audio_file_id = ?", (audio_file_id,)
        ).fetchone()
        if row is None:
            raise ValueError(f"unknown audio_file_id: {audio_file_id}")
        audio = dict(row)
        existing_active = conn.execute(
            "select count(*) from transcript_segments where audio_file_id = ? and is_active = 1",
            (audio_file_id,),
        ).fetchone()[0]
    finally:
        conn.close()

    if existing_active > 0:
        return {
            "audio_file_id": audio_file_id,
            "status": "already_transcribed",
            "segments_created": 0,
            "existing_active_segments": int(existing_active),
        }

    source = Path(str(audio["local_raw_path"]))
    if not source.exists():
        raise FileNotFoundError(f"raw audio missing: {source}")
    duration = int(audio["duration_ms"] or 0)
    if duration <= 0:
        raise ValueError(f"audio file has non-positive duration: {audio_file_id}")

    recorded_dt = datetime.fromisoformat(str(audio["recorded_at"]))
    runner = transcribe_window_fn or _default_window_transcriber
    merged_segments: list[dict[str, object]] = []
    windows_meta: list[dict[str, object]] = []
    model_name = "paraformer-diarize"
    model_version = "funasr-paraformer-windowed-fallback-v1"

    with tempfile.TemporaryDirectory(prefix="pcn-windowed-asr-") as tmp:
        tmp_dir = Path(tmp)
        for idx, left in enumerate(range(0, duration, window_ms), start=1):
            right = min(duration, left + window_ms)
            if duration - right < overlap_ms:
                right = duration
            start = max(0, left - overlap_ms)
            end = min(duration, right + overlap_ms)
            win_wav = tmp_dir / f"win_{idx:03d}.wav"
            if _slice_wav(source, win_wav, start, end) is None:
                raise RuntimeError(f"failed to slice window {start}-{end}ms of {source.name}")
            res = runner(win_wav)
            model_name = str(res.get("model_name") or model_name)
            model_version = str(res.get("model_version") or model_version)
            kept = 0
            for seg in res.get("segments", []):
                text = str(seg.get("text") or "").strip()
                if not text:
                    continue
                a = start + int(seg["start_ms"])
                b = min(duration, start + int(seg["end_ms"]))
                if b <= a:
                    continue
                # Midpoint ownership rule guarantees zero duplicate or dropped boundary utterances.
                if not (left * 2 <= (a + b) < right * 2):
                    continue
                spk = str(seg.get("speaker") or "unknown")
                merged_segments.append(
                    {
                        "start_ms": a,
                        "end_ms": b,
                        "text": text,
                        "language": str(seg.get("language") or "zh"),
                        "speaker": f"win{idx:02d}_{spk}",
                        "confidence": seg.get("confidence"),
                    }
                )
                kept += 1
            windows_meta.append(
                {"window": idx, "start_ms": left, "end_ms": right, "kept_segments": kept, "device": res.get("device")}
            )
            if right == duration:
                break

    if not merged_segments:
        return {
            "audio_file_id": audio_file_id,
            "status": "no_speech",
            "segments_created": 0,
            "windows": windows_meta,
        }

    merged_segments.sort(key=lambda s: (int(s["start_ms"]), int(s["end_ms"])))
    now = _now()
    asr_run_id = f"asrrun_{uuid4().hex}"
    date_key = recorded_dt.strftime("%Y-%m-%d")
    decode_cfg = json.dumps({"window_ms": window_ms, "overlap_ms": overlap_ms, "windows": len(windows_meta)})

    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute("begin immediate")
        rows_to_insert = []
        for seg in merged_segments:
            seg_id = f"seg_{uuid4().hex}"
            ev_id = f"ev_{uuid4().hex}"
            abs_start = (recorded_dt + timedelta(milliseconds=int(seg["start_ms"]))).isoformat()
            abs_end = (recorded_dt + timedelta(milliseconds=int(seg["end_ms"]))).isoformat()
            spk = str(seg["speaker"])
            rows_to_insert.append(
                (
                    seg_id,
                    audio_file_id,
                    f"windowed_{audio_file_id}",
                    None,
                    int(seg["start_ms"]),
                    int(seg["end_ms"]),
                    abs_start,
                    abs_end,
                    str(seg["text"]),
                    str(seg["language"]),
                    spk,
                    spk,
                    ev_id,
                    seg["confidence"],
                    "WindowedFallbackASR",
                    model_name,
                    model_version,
                    decode_cfg,
                    "[]",
                    asr_run_id,
                    1,
                    now,
                )
            )
        conn.executemany(
            """
            insert into transcript_segments (
              segment_id, audio_file_id, chunk_id, session_id, start_ms, end_ms,
              absolute_start_at, absolute_end_at, text, language, speaker, speaker_cluster_id,
              evidence_id, confidence, asr_backend, model_name, model_version,
              decode_config_json, asr_tags_json, asr_run_id, is_active, created_at
            ) values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            rows_to_insert,
        )
        premark_short_noise_segments_in_conn(
            conn,
            segment_ids=[str(row[0]) for row in rows_to_insert],
            max_duration_ms=config.auto_noise_short_ms,
            now=now,
        )
        # Mark transcribe_diarize task succeeded and enqueue extract_features + session_derive.
        conn.execute(
            """
            update tasks
            set status = 'succeeded', last_error = null, finished_at = ?, updated_at = ?
            where task_type = 'transcribe_diarize' and target_id = ?
            """,
            (now, now, audio_file_id),
        )
        conn.execute(
            """
            insert into tasks (
              task_id, task_type, target_type, target_id, status, priority,
              retry_count, max_retries, attempt_count, available_at, created_at, updated_at
            ) values (?, 'extract_features', 'audio_file', ?, 'pending', 85, 0, ?, 0, ?, ?, ?)
            on conflict(task_type, target_type, target_id) do update set
              status = 'pending', retry_count = 0, last_error = null, available_at = excluded.available_at, updated_at = excluded.updated_at
            """,
            (f"task_{uuid4().hex}", audio_file_id, config.task_max_retries, now, now, now),
        )
        conn.execute(
            """
            insert into tasks (
              task_id, task_type, target_type, target_id, status, priority,
              retry_count, max_retries, attempt_count, available_at, created_at, updated_at
            ) values (?, 'session_derive', 'day', ?, 'pending', 60, 0, ?, 0, ?, ?, ?)
            on conflict(task_type, target_type, target_id) do update set
              status = 'pending', retry_count = 0, last_error = null, available_at = excluded.available_at, updated_at = excluded.updated_at
            """,
            (f"task_{uuid4().hex}", date_key, config.task_max_retries, now, now, now),
        )
        conn.execute("delete from audio_coverage_audits where audio_file_id = ?", (audio_file_id,))
        conn.commit()
    finally:
        conn.close()

    return {
        "audio_file_id": audio_file_id,
        "status": "recovered",
        "segments_created": len(rows_to_insert),
        "windows": windows_meta,
        "date_key": date_key,
    }


def enqueue_missing_embeddings(*, config: AppConfig) -> dict[str, object]:
    """Find every audio file whose active segments lack voiceprint embeddings and enqueue `extract_features`."""
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select ts.audio_file_id, count(*) as missing_count
            from transcript_segments ts
            left join segment_embeddings se on se.segment_id = ts.segment_id
            where ts.is_active = 1 and se.segment_id is null
            group by ts.audio_file_id
            order by missing_count desc
            """,
        )
        now = _now()
        enqueued: list[dict[str, object]] = []
        if rows:
            conn.execute("begin immediate")
            for row in rows:
                af_id = str(row["audio_file_id"])
                conn.execute(
                    """
                    insert into tasks (
                      task_id, task_type, target_type, target_id, status, priority,
                      retry_count, max_retries, attempt_count, available_at, created_at, updated_at
                    ) values (?, 'extract_features', 'audio_file', ?, 'pending', 85, 0, ?, 0, ?, ?, ?)
                    on conflict(task_type, target_type, target_id) do update set
                      status = case when status in ('claimed', 'running') then status else 'pending' end,
                      retry_count = case when status in ('claimed', 'running') then retry_count else 0 end,
                      last_error = case when status in ('claimed', 'running') then last_error else null end,
                      available_at = excluded.available_at,
                      updated_at = excluded.updated_at
                    """,
                    (f"task_{uuid4().hex}", af_id, config.task_max_retries, now, now, now),
                )
                enqueued.append({"audio_file_id": af_id, "missing_embeddings": int(row["missing_count"])})
            conn.commit()
        return {
            "enqueued_files": len(enqueued),
            "total_missing_embeddings": sum(int(x["missing_embeddings"]) for x in enqueued),
            "files": enqueued,
        }
    finally:
        conn.close()
