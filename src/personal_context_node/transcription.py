# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
import os
import re
import sqlite3
import struct
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from personal_context_node.audio_preprocessing import _read_wav_metadata
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.errors import TerminalPortError
from personal_context_node.core.ports.asr import ASRPort
from personal_context_node.speaker_review import premark_short_noise_segments_in_conn
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


@dataclass(frozen=True)
class TranscriptionResult:
    chunks_transcribed: int
    segments_created: int


def transcribe_pending_chunks(*, config: AppConfig, asr: ASRPort, chunk_id: str | None = None) -> TranscriptionResult:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        _ensure_transcript_columns(conn)
        where_clause = "where ac.status = 'pending_asr'"
        params: tuple[object, ...] = ()
        if chunk_id is not None:
            where_clause += " and ac.chunk_id = ?"
            params = (chunk_id,)
        chunks = fetch_all(
            conn,
            f"""
            select ac.chunk_id, ac.audio_file_id, ac.source_start_ms, ac.source_end_ms, ac.local_chunk_path, af.recorded_at
            from audio_chunks ac
            join audio_files af on af.audio_file_id = ac.audio_file_id
            {where_clause}
            order by ac.source_start_ms
            """,
            params,
        )
        segments_created = 0
        created_segment_ids: list[str] = []
        for chunk in chunks:
            audio_file_id = str(chunk["audio_file_id"])
            # Retire THIS chunk's prior segments plus any of the file's active segments
            # not backed by a real audio_chunk (e.g. mock-milestone placeholders).
            # Per-chunk scoping is required: deactivating the whole file on every
            # per-chunk ASR task would drop all but the last chunk of a multi-chunk
            # recording (§36.2.5). Chunk boundaries are stable (preprocess is one-time
            # per file), so sibling chunks keep their latest-run segments.
            conn.execute(
                """
                update transcript_segments set is_active = 0
                where is_active = 1
                  and audio_file_id = ?
                  and (
                    chunk_id = ?
                    or chunk_id not in (select chunk_id from audio_chunks where audio_file_id = ?)
                  )
                """,
                (audio_file_id, chunk["chunk_id"], audio_file_id),
            )
            asr_run_id = f"asrrun_{uuid4().hex}"
            # local_chunk_path is already the full work path (work_audio_dir/...), as
            # written by VAD; use it directly (consistent with local_raw_path). Re-
            # prefixing config.data_dir would double a relative data_dir (the §32 default).
            chunk_path = Path(str(chunk["local_chunk_path"]))
            asr_result = asr.transcribe(chunk_path)
            decode_config_json = json.dumps(asr_result.decode_config, ensure_ascii=False, sort_keys=True)
            for segment in asr_result.segments:
                absolute_start_ms = chunk["source_start_ms"] + segment.start_ms
                absolute_end_ms = min(chunk["source_start_ms"] + segment.end_ms, chunk["source_end_ms"])
                absolute_start_at = _absolute_time(str(chunk["recorded_at"]), int(absolute_start_ms))
                absolute_end_at = _absolute_time(str(chunk["recorded_at"]), int(absolute_end_ms))
                speaker_cluster_id = "self"
                segment_id = f"seg_{uuid4().hex}"
                conn.execute(
                    """
                    insert into transcript_segments (
                      segment_id, audio_file_id, chunk_id, start_ms, end_ms,
                      absolute_start_at, absolute_end_at, text,
                      language, speaker, speaker_cluster_id, evidence_id, confidence, asr_backend,
                      model_name, model_version, decode_config_json, asr_tags_json,
                      asr_run_id, is_active, created_at
                    ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        segment_id,
                        chunk["audio_file_id"],
                        chunk["chunk_id"],
                        absolute_start_ms,
                        absolute_end_ms,
                        absolute_start_at,
                        absolute_end_at,
                        segment.text,
                        segment.language,
                        speaker_cluster_id,
                        speaker_cluster_id,
                        f"ev_seg_{uuid4().hex}",
                        segment.confidence,
                        asr_result.backend,
                        asr_result.model_name,
                        asr_result.model_version,
                        decode_config_json,
                        json.dumps(segment.tags, ensure_ascii=False, sort_keys=True),
                        asr_run_id,
                        1,
                        datetime.now(timezone.utc).isoformat(),
                    ),
                )
                created_segment_ids.append(segment_id)
                segments_created += 1
            conn.execute("update audio_chunks set status = 'transcribed' where chunk_id = ?", (chunk["chunk_id"],))
        premark_short_noise_segments_in_conn(
            conn,
            segment_ids=created_segment_ids,
            max_duration_ms=config.auto_noise_short_ms,
            now=datetime.now(timezone.utc).isoformat(),
        )
        conn.commit()
        return TranscriptionResult(chunks_transcribed=len(chunks), segments_created=segments_created)
    finally:
        conn.close()


def transcribe_audio_file_diarized(*, config: AppConfig, asr: ASRPort, audio_file_id: str) -> TranscriptionResult:
    """Per-file diarized ASR sibling of transcribe_pending_chunks (§ whole-file diarization).

    Runs ONCE per audio_file. ASR segments already carry ABSOLUTE source-file
    start_ms/end_ms and a `.speaker` diarization cluster label ("spk_01", … or "self").
    """
    conn = connect(config.database_path)
    try:
        initialize(conn)
        _ensure_transcript_columns(conn)
        rows = fetch_all(
            conn,
            "select audio_file_id, local_raw_path, recorded_at, duration_ms from audio_files where audio_file_id = ?",
            (audio_file_id,),
        )
        if not rows:
            return TranscriptionResult(chunks_transcribed=0, segments_created=0)
        audio = rows[0]
        if int(audio["duration_ms"] or 0) <= 0:
            raise TerminalPortError(f"empty audio file has no frames: {audio_file_id}")
        recorded_at = str(audio["recorded_at"])
        # Whole-file scope: this runs once per file (segments are already in absolute
        # source-file time), so retire ALL of this file's active segments before reinsert
        # — re-run safe (deactivate-then-reinsert), no per-chunk scoping needed.
        conn.execute(
            "update transcript_segments set is_active = 0 where is_active = 1 and audio_file_id = ?",
            (audio_file_id,),
        )
        asr_run_id = f"asrrun_{uuid4().hex}"
        # local_raw_path is the already-rooted raw path (mirrors transcribe_pending_chunks'
        # local_chunk_path handling — do NOT re-prefix config.data_dir).
        asr_result = asr.transcribe(Path(str(audio["local_raw_path"])))
        if not asr_result.segments:
            raise TerminalPortError(f"ASR produced no transcript segments for audio file: {audio_file_id}")
        decode_config_json = json.dumps(asr_result.decode_config, ensure_ascii=False, sort_keys=True)
        now = datetime.now(timezone.utc).isoformat()
        segments_created = 0
        created_segment_ids: list[str] = []
        clusters_upserted: set[str] = set()
        for segment in asr_result.segments:
            absolute_start_ms = int(segment.start_ms)
            absolute_start_at = _absolute_time(recorded_at, absolute_start_ms)
            absolute_end_at = _absolute_time(recorded_at, int(segment.end_ms))
            # The diarized path has no per-VAD audio_chunk, so synthesize a chunk_id
            # (transcript_segments.chunk_id is NOT NULL). It MUST be per-segment and
            # deterministic from the segment's absolute start ms: distinct so that an
            # internal silence gap splitting one file into multiple sessions gives each
            # session a DISTINCT first-chunk_id (the session-id reuse anchor in
            # sessions.py keys on first_chunk_id — a single file-wide chunk_id collapses
            # that anchor and mints fresh ses_* ids on every re-run); and deterministic
            # (the diarizer is deterministic → same audio → same start_ms → same
            # chunk_id) so the anchor matches across ASR re-runs. NOT a uuid.
            chunk_id = f"diar_{audio_file_id}_{absolute_start_ms:09d}"
            # speaker and speaker_cluster_id MUST stay equal: the review path joins on
            # `speaker`, the attribution view on `speaker_cluster_id`. Do NOT diverge them.
            speaker_cluster_id = segment.speaker
            if "boundary-v2" in (asr_result.model_version or "") and segment.speaker != "self":
                speaker_cluster_id = f"spk_{audio_file_id}_{segment.speaker}"
            segment_id = f"seg_{uuid4().hex}"
            conn.execute(
                """
                insert into transcript_segments (
                  segment_id, audio_file_id, chunk_id, start_ms, end_ms,
                  absolute_start_at, absolute_end_at, text,
                  language, speaker, speaker_cluster_id, evidence_id, confidence, asr_backend,
                  model_name, model_version, decode_config_json, asr_tags_json,
                  asr_run_id, is_active, created_at
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    segment_id,
                    audio_file_id,
                    chunk_id,
                    segment.start_ms,
                    segment.end_ms,
                    absolute_start_at,
                    absolute_end_at,
                    segment.text,
                    segment.language,
                    speaker_cluster_id,
                    speaker_cluster_id,
                    f"ev_seg_{uuid4().hex}",
                    segment.confidence,
                    asr_result.backend,
                    asr_result.model_name,
                    asr_result.model_version,
                    decode_config_json,
                    json.dumps([*segment.tags, f"local_speaker:{segment.speaker}"], ensure_ascii=False, sort_keys=True),
                    asr_run_id,
                    1,
                    now,
                ),
            )
            created_segment_ids.append(segment_id)
            segments_created += 1
            # Upsert a speaker_clusters row for each DISTINCT non-"self" label. "self"
            # gets NO cluster row (preserves the single-owner default; lazy-cluster
            # behavior covers self), mirroring _upsert_speaker_cluster's insert shape.
            if speaker_cluster_id != "self" and speaker_cluster_id not in clusters_upserted:
                conn.execute(
                    """
                    insert into speaker_clusters (speaker_cluster_id, label, source_type, source_ref, created_at)
                    values (?, ?, ?, ?, ?)
                    on conflict(speaker_cluster_id) do nothing
                    """,
                    (speaker_cluster_id, speaker_cluster_id, "diarization", audio_file_id, now),
                )
                clusters_upserted.add(speaker_cluster_id)
        premark_short_noise_segments_in_conn(
            conn,
            segment_ids=created_segment_ids,
            max_duration_ms=config.auto_noise_short_ms,
            now=now,
        )
        conn.commit()
        return TranscriptionResult(chunks_transcribed=1, segments_created=segments_created)
    finally:
        conn.close()


def _ensure_transcript_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("pragma table_info(transcript_segments)").fetchall()}
    migrations = {
        "chunk_id": "alter table transcript_segments add column chunk_id text",
        "absolute_start_at": "alter table transcript_segments add column absolute_start_at text",
        "absolute_end_at": "alter table transcript_segments add column absolute_end_at text",
        "speaker_cluster_id": "alter table transcript_segments add column speaker_cluster_id text",
        "confidence": "alter table transcript_segments add column confidence real",
        "asr_backend": "alter table transcript_segments add column asr_backend text not null default 'mock_first_milestone'",
        "model_name": "alter table transcript_segments add column model_name text not null default 'mock'",
        "model_version": "alter table transcript_segments add column model_version text not null default 'mock'",
        "decode_config_json": "alter table transcript_segments add column decode_config_json text",
        "asr_tags_json": "alter table transcript_segments add column asr_tags_json text not null default '[]'",
        "asr_run_id": "alter table transcript_segments add column asr_run_id text",
        "is_active": "alter table transcript_segments add column is_active integer not null default 1",
        "created_at": "alter table transcript_segments add column created_at text not null default ''",
    }
    for column, sql in migrations.items():
        if column not in existing:
            conn.execute(sql)
    conn.execute(
        """
        update transcript_segments
        set speaker_cluster_id = speaker
        where (speaker_cluster_id is null or speaker_cluster_id = '') and speaker is not null
        """
    )
    conn.execute("create index if not exists idx_segments_session_time on transcript_segments(session_id, absolute_start_at)")
    conn.execute("create index if not exists idx_segments_audio_time on transcript_segments(audio_file_id, start_ms, end_ms)")
    conn.execute("create index if not exists idx_segments_cluster on transcript_segments(speaker_cluster_id)")
    conn.commit()


def _absolute_time(recorded_at: str, offset_ms: int) -> str:
    return (datetime.fromisoformat(recorded_at) + timedelta(milliseconds=offset_ms)).isoformat()


# Segment ids are minted as "seg_<hex>" (see _segment_id / diarized inserts). The cache
# filename below is derived from the URL-supplied segment_id, so we only ever materialize a
# slice for an id matching this safe pattern — defense-in-depth against path traversal even
# though the DB has already confirmed an active segment with this exact id.
_SAFE_SEGMENT_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def _is_safe_segment_id(segment_id: str) -> bool:
    return bool(_SAFE_SEGMENT_ID.fullmatch(segment_id)) and os.sep not in segment_id and ".." not in segment_id


def _write_wav_header(out, *, audio_format: int, channels: int, sample_rate: int, bits_per_sample: int, data_size: int) -> None:
    """Write a canonical 44-byte RIFF/WAVE header with a 16-byte fmt chunk, preserving the
    source's audio_format (1=PCM incl. 24-bit, 3=IEEE float) so the browser decodes it as-is."""
    block_align = channels * bits_per_sample // 8
    byte_rate = sample_rate * block_align
    out.write(b"RIFF")
    out.write(struct.pack("<I", 36 + data_size))
    out.write(b"WAVE")
    out.write(b"fmt ")
    out.write(struct.pack("<IHHIIHH", 16, audio_format, channels, sample_rate, byte_rate, block_align, bits_per_sample))
    out.write(b"data")
    out.write(struct.pack("<I", data_size))


def _slice_wav(source: Path, dest: Path, start_ms: int, end_ms: int) -> Path | None:
    """Slice [start_ms, end_ms] out of an uncompressed WAV into a new standalone WAV at ``dest``.

    Works for every WAV the rest of the pipeline ingests — PCM (including 24-bit) AND IEEE-float
    (audio_format 3) — by copying the source fmt verbatim and slicing raw frame bytes. (stdlib
    ``wave`` can't even *open* a float WAV: ``unknown format: 3``; this dataset has one such
    source.) Reads ONLY the requested byte range via seek (never the whole, possibly hundreds-of-
    MB, source into memory). Writes to a temp path then os.replace()s into place so a concurrent
    reader never observes a half-written file (atomic). Returns None on a zero-length window or any
    parse/IO error (missing/compressed/corrupt source) so the caller yields a graceful 404 instead
    of a 500 or an undecodable empty WAV (which would also poison the cache permanently).
    """
    try:
        meta = _read_wav_metadata(source)
        channels = int(meta["channels"])
        sample_rate = int(meta["sample_rate"])
        bits = int(meta["bits_per_sample"])
        audio_format = int(meta["audio_format"])
        data_offset = int(meta["data_offset"])
        data_size = int(meta["data_size"])
        block_align = channels * bits // 8
        if block_align <= 0 or sample_rate <= 0:
            return None
        total_frames = data_size // block_align
        start_frame = max(0, min(start_ms * sample_rate // 1000, total_frames))
        end_frame = max(start_frame, min(end_ms * sample_rate // 1000, total_frames))
        if end_frame <= start_frame:
            return None  # zero-length window -> graceful 404, never an undecodable empty WAV
        with source.open("rb") as handle:
            handle.seek(data_offset + start_frame * block_align)
            frames = handle.read((end_frame - start_frame) * block_align)
        frames = frames[: (len(frames) // block_align) * block_align]  # whole frames only
        if not frames:
            return None
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(f"{dest.name}.{uuid4().hex}.tmp")
        try:
            with tmp.open("wb") as out:
                _write_wav_header(
                    out, audio_format=audio_format, channels=channels,
                    sample_rate=sample_rate, bits_per_sample=bits, data_size=len(frames),
                )
                out.write(frames)
            os.replace(tmp, dest)
        finally:
            tmp.unlink(missing_ok=True)
    except (ValueError, struct.error, OSError):
        return None
    return dest


def segment_audio_path(*, config: AppConfig, segment_id: str) -> Path | None:
    # Reject unsafe ids up front: segment_id arrives from the URL and is later used to build the
    # slice cache filename, so this guards path traversal independent of the DB lookup below.
    if not _is_safe_segment_id(segment_id):
        return None
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = fetch_all(
            conn,
            """
            select ac.local_chunk_path
            from transcript_segments ts
            join audio_chunks ac on ac.chunk_id = ts.chunk_id
            where ts.segment_id = ? and ts.is_active = 1
            """,
            (segment_id,),
        )
        if rows and rows[0]["local_chunk_path"]:
            # local_chunk_path is stored as the already-rooted work path (work_audio_dir/...),
            # exactly as transcribe_pending_chunks reads it — do NOT re-prefix config.data_dir
            # (that would double a relative data_dir; see the §32 note in transcribe_pending_chunks).
            chunk_path = Path(str(rows[0]["local_chunk_path"]))
            if chunk_path.exists():
                return chunk_path

        # Diarize mode is whole-file and writes NO audio_chunks rows; its segments carry a
        # synthetic chunk_id with no matching chunk. Fall back to slicing the source raw wav
        # over the segment's absolute [start_ms, end_ms] window.
        fallback = fetch_all(
            conn,
            """
            select ts.start_ms, ts.end_ms, af.local_raw_path
            from transcript_segments ts
            join audio_files af on af.audio_file_id = ts.audio_file_id
            where ts.segment_id = ? and ts.is_active = 1
            """,
            (segment_id,),
        )
    finally:
        conn.close()

    if not fallback or not fallback[0]["local_raw_path"]:
        return None
    source = Path(str(fallback[0]["local_raw_path"]))
    if not source.exists():
        return None
    cache_path = config.data_dir / "audio" / "segments" / f"{segment_id}.wav"
    if cache_path.exists():
        return cache_path  # idempotent reuse — no re-slice
    return _slice_wav(source, cache_path, int(fallback[0]["start_ms"]), int(fallback[0]["end_ms"]))


_BULK_SQL_CHUNK = 500  # keep IN-clause bind-var counts well under SQLite's per-statement limit


def bulk_segment_audio_info(*, config: AppConfig, segment_ids: list[str]) -> dict[str, tuple[Path, int]]:
    """Resolve ``segment_id -> (audio_path, duration_ms)`` for MANY segments at once.

    The batched sibling of ``segment_audio_path``: one connection and a fixed number of chunked
    queries instead of a fresh connection + two queries per segment (which dominates orchestration
    cost on a multi-thousand-segment extraction pass). Same resolution semantics — a chunk's
    ``local_chunk_path`` wins when it exists on disk; diarize-mode segments (no audio_chunks row)
    fall back to the idempotent per-segment slice cache, slicing the source raw wav on a miss via
    ``_slice_wav``. ``duration_ms`` comes straight off ``end_ms - start_ms`` (no file probing).

    Unsafe ids and segments with no resolvable audio are simply absent from the result — callers
    treat a missing key exactly like ``segment_audio_path`` returning ``None``.

    ``duration_ms`` is the ACTUAL audio duration read from the resolved file's WAV header (a
    44-byte read), falling back to ``end_ms - start_ms`` when the header is unparseable. The
    distinction matters for chunk-backed segments — they resolve to the whole chunk file, whose
    length is what the embed model actually sees — and the duration feeds the zero-padding
    batch-bucketing (see speaker_embeddings._fbank_frame_key), which needs exact frame counts.
    """
    safe_ids = [sid for sid in segment_ids if _is_safe_segment_id(sid)]
    if not safe_ids:
        return {}
    rows: list = []
    conn = connect(config.database_path)
    try:
        initialize(conn)
        for start in range(0, len(safe_ids), _BULK_SQL_CHUNK):
            chunk = safe_ids[start : start + _BULK_SQL_CHUNK]
            placeholders = ", ".join("?" for _ in chunk)
            rows.extend(
                fetch_all(
                    conn,
                    f"""
                    select
                      ts.segment_id,
                      ts.start_ms,
                      ts.end_ms,
                      ac.local_chunk_path,
                      af.local_raw_path
                    from transcript_segments ts
                    left join audio_chunks ac on ac.chunk_id = ts.chunk_id
                    left join audio_files af on af.audio_file_id = ts.audio_file_id
                    where ts.is_active = 1 and ts.segment_id in ({placeholders})
                    """,
                    tuple(chunk),
                )
            )
    finally:
        conn.close()

    result: dict[str, tuple[Path, int]] = {}
    for row in rows:
        segment_id = str(row["segment_id"])
        start_ms = int(row["start_ms"])
        end_ms = int(row["end_ms"])
        window_ms = max(0, end_ms - start_ms)
        if row["local_chunk_path"]:
            chunk_path = Path(str(row["local_chunk_path"]))
            if chunk_path.exists():
                result[segment_id] = (chunk_path, _wav_duration_ms(chunk_path, fallback_ms=window_ms))
                continue
        if not row["local_raw_path"]:
            continue
        source = Path(str(row["local_raw_path"]))
        if not source.exists():
            continue
        cache_path = config.data_dir / "audio" / "segments" / f"{segment_id}.wav"
        if not cache_path.exists():
            sliced = _slice_wav(source, cache_path, start_ms, end_ms)
            if sliced is None:
                continue
        result[segment_id] = (cache_path, _wav_duration_ms(cache_path, fallback_ms=window_ms))
    return result


def _wav_duration_ms(path: Path, *, fallback_ms: int) -> int:
    """Actual audio length in ms from a WAV header (44-byte read); ``fallback_ms`` on any error."""
    try:
        meta = _read_wav_metadata(path)
        block_align = int(meta["channels"]) * int(meta["bits_per_sample"]) // 8
        sample_rate = int(meta["sample_rate"])
        if block_align <= 0 or sample_rate <= 0:
            return fallback_ms
        return int(meta["data_size"]) // block_align * 1000 // sample_rate
    except (ValueError, KeyError, OSError, struct.error):
        return fallback_ms


DEFAULT_SEGMENT_CACHE_MAX_BYTES = 2 * 1024 * 1024 * 1024  # 2 GiB LRU cap


def prune_segment_audio_cache(
    *,
    config: AppConfig,
    max_bytes: int = DEFAULT_SEGMENT_CACHE_MAX_BYTES,
) -> dict[str, int]:
    """Enforce an LRU byte budget on the derived `data/audio/segments/*.wav` playback/feature cache.

    Never touches raw source recordings (`data/audio/raw/` or `inbox/`); deleted slices are
    rebuilt on demand from `audio_files.local_raw_path` whenever replayed.
    """
    cache_dir = config.data_dir / "audio" / "segments"
    if not cache_dir.exists() or max_bytes < 0:
        return {"files_before": 0, "files_deleted": 0, "bytes_before": 0, "bytes_freed": 0}
    entries: list[tuple[float, int, Path]] = []
    total_bytes = 0
    for entry in os.scandir(cache_dir):
        if not entry.is_file() or not entry.name.endswith(".wav"):
            continue
        try:
            st = entry.stat()
        except OSError:
            continue
        ts = max(st.st_atime, st.st_mtime)
        entries.append((ts, st.st_size, Path(entry.path)))
        total_bytes += st.st_size
    if total_bytes <= max_bytes:
        return {"files_before": len(entries), "files_deleted": 0, "bytes_before": total_bytes, "bytes_freed": 0}
    # Evict oldest-used files until under budget (with 10% headroom to avoid thrashing).
    target = int(max_bytes * 0.9)
    entries.sort(key=lambda item: item[0])
    freed = 0
    deleted = 0
    for _, size, path in entries:
        if total_bytes - freed <= target:
            break
        try:
            path.unlink()
            freed += size
            deleted += 1
        except OSError:
            continue
    return {
        "files_before": len(entries),
        "files_deleted": deleted,
        "bytes_before": total_bytes,
        "bytes_freed": freed,
    }
