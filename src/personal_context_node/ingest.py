# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import hashlib
import os
import re
import shutil
import sqlite3
import struct
import tempfile
import time
import wave
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from uuid import uuid4

from personal_context_node.audio_transcode import normalize_to_wav
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.file_import import FileImportPort, ImportedRawAudio, SourceAudioFile
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.tasks import enqueue_task_in_conn

# Audio and video container formats accepted by direct folder scan and Web upload.
# Non-WAV files are normalized to 16 kHz mono PCM WAV via system ffmpeg during ingest.
SUPPORTED_AUDIO_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".wav",
        ".wave",
        ".m4a",
        ".mp3",
        ".ogg",
        ".opus",
        ".flac",
        ".webm",
        ".mp4",
        ".mov",
        ".aac",
    }
)


def is_supported_audio_filename(filename: str) -> bool:
    return Path(filename).suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS


@dataclass(frozen=True)
class IngestScanResult:
    files: list[Path]


@dataclass(frozen=True)
class IngestImportResult:
    imported_files: int
    scanned_files: int = 0
    duplicate_files: int = 0
    new_files: int = 0


@dataclass(frozen=True)
class IngestProgressUpdate:
    phase: str
    scanned_files: int
    duplicate_files: int
    new_files: int
    imported_files: int
    done: int
    total: int
    current: str
    bytes_done: int
    bytes_total: int
    eta_seconds: int | None


@dataclass(frozen=True)
class WavMetadataRepairResult:
    scanned_files: int
    repaired_files: int
    skipped_files: int


@dataclass(frozen=True)
class FileSnapshot:
    size_bytes: int
    mtime_ns: int


def scan_audio_files(*, source_dir: Path) -> IngestScanResult:
    return IngestScanResult(files=_iter_audio_paths(source_dir=source_dir, recursive=False))


def scan_audio_files_recursive(*, source_dir: Path) -> IngestScanResult:
    return IngestScanResult(files=_iter_audio_paths(source_dir=source_dir, recursive=True))


def repair_bwf_metadata_in_source_dir(*, source_dir: Path, recursive: bool = False, dry_run: bool = False) -> WavMetadataRepairResult:
    scanned_files = 0
    repaired_files = 0
    skipped_files = 0
    for path in _iter_audio_paths(source_dir=source_dir, recursive=recursive):
        scanned_files += 1
        expected_recorded_at = _recorded_at_from_name_or_none(path)
        if expected_recorded_at is None:
            skipped_files += 1
            continue
        if _repair_wav_file_metadata(path, expected_recorded_at, dry_run=dry_run):
            repaired_files += 1
    return WavMetadataRepairResult(
        scanned_files=scanned_files,
        repaired_files=repaired_files,
        skipped_files=skipped_files,
    )


def import_audio_files(
    *,
    config: AppConfig,
    source_dir: Path,
    progress: "Callable[[IngestProgressUpdate], None] | None" = None,
) -> IngestImportResult:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        result = import_audio_files_in_conn(conn, config=config, source_dir=source_dir, progress=progress)
        conn.commit()
        return result
    finally:
        conn.close()


def import_audio_files_from_port(*, config: AppConfig, importer: FileImportPort) -> IngestImportResult:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        imported = import_audio_files_from_port_in_conn(conn, config=config, importer=importer)
        conn.commit()
        return IngestImportResult(imported_files=imported)
    finally:
        conn.close()


def import_audio_files_in_conn(
    conn: sqlite3.Connection,
    *,
    config: AppConfig,
    source_dir: Path,
    progress: "Callable[[IngestProgressUpdate], None] | None" = None,
) -> IngestImportResult:
    imported = 0
    scanned_files = scan_audio_files_recursive(source_dir=source_dir).files
    files = _unimported_audio_paths(
        scanned_files,
        imported_snapshots=imported_source_snapshots_in_conn(conn),
    )
    total = len(files)
    duplicate_files = len(scanned_files) - total
    planned_sizes = {path: path.stat().st_size for path in files}
    bytes_total = sum(planned_sizes.values())
    bytes_done = 0
    done = 0
    started = time.monotonic()

    def emit(current: str) -> None:
        if progress is None:
            return
        elapsed = time.monotonic() - started
        eta_seconds = None
        if done > 0 and done < total and elapsed > 0:
            eta_seconds = max(1, round((elapsed / done) * (total - done)))
        progress(
            IngestProgressUpdate(
                phase="importing" if done < total else "complete",
                scanned_files=len(scanned_files),
                duplicate_files=duplicate_files,
                new_files=total,
                imported_files=imported,
                done=done,
                total=total,
                current=current,
                bytes_done=bytes_done,
                bytes_total=bytes_total,
                eta_seconds=eta_seconds,
            )
        )

    if progress is not None:
        # Publish the scan decision before the first slow copy. Duplicate snapshots are
        # evidence in the batch manifest, but never inflate the import denominator.
        emit(files[0].name if files else "")
    for source_path in files:
        try:
            if not is_file_stable(source_path):
                continue
            source_stat = source_path.stat()
            # Re-check after the stability wait. This covers a source that changed after
            # the pre-filter and a concurrent importer that registered the same snapshot.
            if source_snapshot_exists_in_conn(
                conn,
                source_path=source_path,
                size_bytes=source_stat.st_size,
                mtime_ns=source_stat.st_mtime_ns,
            ):
                continue
            # A timestamped recorder filename is the start-time source of truth. For an
            # unnamed phone recording, mtime is normally the file completion time; use it only
            # as a provisional storage date until the normalized duration is known below.
            provisional_recorded_at = _recorded_at_from_name(path=source_path)
            recorded_date = provisional_recorded_at[:10]
            local_dir = config.raw_audio_dir / recorded_date
            local_dir.mkdir(parents=True, exist_ok=True)
            audio_file_id = f"aud_{uuid4().hex}"
            local_path = _raw_store_path(local_dir=local_dir, source_path=source_path, audio_file_id=audio_file_id)
            if source_path.suffix.lower() in {".wav", ".wave"}:
                shutil.copy2(source_path, local_path)
            else:
                local_path = normalize_to_wav(
                    source_path=source_path,
                    target_path=local_path,
                    timeout_seconds=config.command_timeout_seconds,
                )
            duration_ms = _duration_ms(local_path)
            recorded_at = _recorded_at_from_name(path=source_path, duration_ms=duration_ms)
            if recorded_at[:10] != recorded_date:
                corrected_dir = config.raw_audio_dir / recorded_at[:10]
                corrected_dir.mkdir(parents=True, exist_ok=True)
                corrected_path = _raw_store_path(
                    local_dir=corrected_dir,
                    source_path=source_path,
                    audio_file_id=audio_file_id,
                )
                local_path.replace(corrected_path)
                local_path = corrected_path
            _repair_wav_file_metadata(local_path, recorded_at)
            sha256 = _sha256(local_path)
            mark_raw_evidence_read_only(local_path)
            conn.execute(
                """
                insert into audio_files (
                  audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
                  local_raw_path, sha256, duration_ms, recorded_at, imported_at, status
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audio_file_id,
                    config.source_device,
                    str(source_path),
                    source_stat.st_size,
                    source_stat.st_mtime_ns,
                    str(local_path),
                    sha256,
                    duration_ms,
                    recorded_at,
                    datetime.now(timezone.utc).isoformat(),
                    "imported",
                ),
            )
            date_priority = (date.fromisoformat(recorded_at[:10]) - date(2000, 1, 1)).days
            import_task_type = "transcribe_diarize" if config.asr_mode == "diarize" else "vad"
            enqueue_task_in_conn(conn, task_type=import_task_type, target_type="audio_file", target_id=audio_file_id, priority=date_priority)
            imported += 1
        finally:
            done += 1
            bytes_done += planned_sizes.get(source_path, 0)
            emit(files[done].name if done < total else "")
    return IngestImportResult(
        imported_files=imported,
        scanned_files=len(scanned_files),
        duplicate_files=duplicate_files,
        new_files=total,
    )


def import_audio_files_from_port_in_conn(conn: sqlite3.Connection, *, config: AppConfig, importer: FileImportPort) -> int:
    imported = 0
    for device in importer.discover_devices():
        for source in importer.discover_audio_files(device):
            if _source_audio_exists(conn, source):
                continue
            stable_source = importer.wait_until_stable(source, stable_seconds=config.dji_mic_3.stable_seconds)
            raw_audio = importer.copy_to_raw_store(stable_source, config.raw_audio_dir)
            if _raw_audio_exists(conn, raw_audio):
                # The copy lost a post-copy dedup race (e.g. concurrent scheduled vs. manual
                # import): remove the just-written, untracked copy so it does not leak in the
                # raw store as an orphan that is never registered, archived, or cleaned up.
                raw_audio.local_raw_path.unlink(missing_ok=True)
                continue
            mark_raw_evidence_read_only(raw_audio.local_raw_path)
            audio_file_id = f"aud_{uuid4().hex}"
            conn.execute(
                """
                insert into audio_files (
                  audio_file_id, source_device, source_path, source_size_bytes, source_mtime_ns,
                  local_raw_path, sha256, duration_ms, recorded_at, imported_at, status
                ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    audio_file_id,
                    source.device.label,
                    str(source.source_path),
                    source.size_bytes,
                    source.mtime_ns,
                    str(raw_audio.local_raw_path),
                    raw_audio.sha256,
                    raw_audio.duration_ms,
                    raw_audio.recorded_at,
                    datetime.now(timezone.utc).isoformat(),
                    "imported",
                ),
            )
            date_priority = (date.fromisoformat(raw_audio.recorded_at[:10]) - date(2000, 1, 1)).days
            import_task_type = "transcribe_diarize" if config.asr_mode == "diarize" else "vad"
            enqueue_task_in_conn(conn, task_type=import_task_type, target_type="audio_file", target_id=audio_file_id, priority=date_priority)
            imported += 1
    return imported


def _source_audio_exists(conn: sqlite3.Connection, source: SourceAudioFile) -> bool:
    return source_snapshot_exists_in_conn(
        conn,
        source_path=source.source_path,
        size_bytes=source.size_bytes,
        mtime_ns=source.mtime_ns,
    )


def source_snapshot_exists_in_conn(
    conn: sqlite3.Connection,
    *,
    source_path: Path,
    size_bytes: int,
    mtime_ns: int,
) -> bool:
    existing = conn.execute(
        """
        select 1
        from audio_files
        where source_path = ?
          and source_size_bytes = ?
          and source_mtime_ns = ?
        """,
        (str(source_path), size_bytes, mtime_ns),
    ).fetchone()
    return existing is not None


def imported_source_snapshots_in_conn(conn: sqlite3.Connection) -> set[tuple[str, int, int]]:
    """Return the cheap source identities used to avoid re-reading imported audio."""
    rows = conn.execute(
        "select source_path, source_size_bytes, source_mtime_ns from audio_files"
    ).fetchall()
    return {
        (str(row["source_path"]), int(row["source_size_bytes"]), int(row["source_mtime_ns"]))
        for row in rows
    }


def _unimported_audio_paths(
    paths: list[Path],
    *,
    imported_snapshots: set[tuple[str, int, int]],
) -> list[Path]:
    pending: list[Path] = []
    for path in paths:
        try:
            stat = path.stat()
        except FileNotFoundError:
            # Removable media can change between directory enumeration and stat.
            continue
        snapshot = (str(path), stat.st_size, stat.st_mtime_ns)
        if snapshot not in imported_snapshots:
            pending.append(path)
    return pending


def _raw_audio_exists(conn: sqlite3.Connection, raw_audio: ImportedRawAudio) -> bool:
    source = raw_audio.source.source
    existing = conn.execute(
        """
        select 1
        from audio_files
        where source_path = ?
          and source_size_bytes = ?
          and source_mtime_ns = ?
          and sha256 = ?
        """,
        (str(source.source_path), source.size_bytes, source.mtime_ns, raw_audio.sha256),
    ).fetchone()
    return existing is not None


def _raw_store_path(*, local_dir: Path, source_path: Path, audio_file_id: str) -> Path:
    suffix = source_path.suffix.lower()
    target = local_dir / (source_path.with_suffix(".wav").name if suffix not in {".wav", ".wave"} else source_path.name)
    if not target.exists():
        return target
    return local_dir / f"{source_path.stem}_{audio_file_id}{'.wav' if suffix not in {'.wav', '.wave'} else source_path.suffix}"


def mark_raw_evidence_read_only(path: Path) -> None:
    path.chmod(path.stat().st_mode & ~0o222)


def is_file_stable(path: Path, *, settle_seconds: float = 0.1) -> bool:
    first = _file_snapshot(path)
    time.sleep(settle_seconds)
    return first == _file_snapshot(path)


def _file_snapshot(path: Path) -> FileSnapshot:
    stat = path.stat()
    return FileSnapshot(size_bytes=stat.st_size, mtime_ns=stat.st_mtime_ns)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return f"sha256:{digest.hexdigest()}"


def _duration_ms(path: Path) -> int:
    try:
        with wave.open(str(path), "rb") as wav:
            return round(wav.getnframes() / wav.getframerate() * 1000)
    except wave.Error:
        return _duration_ms_from_riff_chunks(path)


def _duration_ms_from_riff_chunks(path: Path) -> int:
    sample_rate: int | None = None
    block_align: int | None = None
    data_bytes = 0
    with path.open("rb") as source_file:
        if source_file.read(4) != b"RIFF":
            raise wave.Error("not a RIFF file")
        source_file.seek(8)
        if source_file.read(4) != b"WAVE":
            raise wave.Error("not a WAVE file")
        while True:
            header = source_file.read(8)
            if len(header) < 8:
                break
            chunk_id, chunk_size = struct.unpack("<4sI", header)
            chunk_data = source_file.read(chunk_size)
            if len(chunk_data) < chunk_size:
                raise wave.Error("truncated WAVE chunk")
            if chunk_size % 2 == 1:
                source_file.seek(1, os.SEEK_CUR)
            if chunk_id == b"fmt " and len(chunk_data) >= 16:
                _, _, sample_rate, _, block_align, _ = struct.unpack("<HHIIHH", chunk_data[:16])
            elif chunk_id == b"data":
                data_bytes += chunk_size
    if not sample_rate or not block_align:
        raise wave.Error("missing WAVE fmt chunk")
    frames = data_bytes / block_align
    return round(frames / sample_rate * 1000)


def _recorded_at_from_name(path: Path, *, duration_ms: int | None = None) -> str:
    parsed = _recorded_at_from_name_or_none(path=path)
    if parsed:
        return parsed
    # Phone/voice-recorder exports often have no timestamp in the filename. Their filesystem
    # mtime is the completed-file time, not the recording start. Once normalization gives us an
    # exact duration, subtract it; using "now" here shifted old recordings to every import run.
    completed_at = datetime.fromtimestamp(path.stat().st_mtime).astimezone()
    if duration_ms is not None:
        completed_at -= timedelta(milliseconds=max(0, duration_ms))
        return completed_at.isoformat(timespec="milliseconds")
    return completed_at.isoformat(timespec="seconds")


def _recorded_at_from_name_or_none(path: Path) -> str | None:
    match = re.search(r"_(\d{8})_(\d{6})_", path.name)
    if not match:
        return None
    raw_date = match.group(1)
    raw_time = match.group(2)
    year = int(raw_date[:4])
    month = int(raw_date[4:6])
    day = int(raw_date[6:8])

    # No date adaptation: the filename is the source of truth. Recordings with a wrong
    # device clock are corrected at the source (master filename), not remapped here.
    return f"{year:04d}-{month:02d}-{day:02d}T{raw_time[:2]}:{raw_time[2:4]}:{raw_time[4:6]}+08:00"


def _iter_audio_paths(*, source_dir: Path, recursive: bool) -> list[Path]:
    if not recursive:
        return sorted(
            path
            for path in source_dir.iterdir()
            if path.is_file()
            and path.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS
            and not path.name.startswith(".")
        )
    paths: list[Path] = []
    for root, dirs, files in os.walk(source_dir):
        # Prune hidden/system dirs (.Spotlight-V100, .Trashes, .fseventsd) BEFORE descending
        # so macOS removable volumes never raise PermissionError or ingest trash copies.
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        root_path = Path(root)
        for name in files:
            if name.startswith("."):
                continue
            path = root_path / name
            if path.suffix.lower() in SUPPORTED_AUDIO_EXTENSIONS:
                paths.append(path)
    return sorted(paths)


def _has_hidden_part(path: Path, source_dir: Path) -> bool:
    try:
        relative = path.relative_to(source_dir)
    except ValueError:
        relative = path
    return any(part.startswith(".") for part in relative.parts)


def _repair_wav_file_metadata(path: Path, recorded_at: str, *, dry_run: bool = False) -> bool:
    expected_date = recorded_at[:10]
    expected_time = recorded_at[11:19]
    chunks: list[tuple[bytes, bytes]] = []
    has_repair = False

    with path.open("rb") as source_file:
        if source_file.read(4) != b"RIFF":
            return False
        source_file.seek(8)
        if source_file.read(4) != b"WAVE":
            return False
        while True:
            header = source_file.read(8)
            if len(header) < 8:
                break
            chunk_id, chunk_size = struct.unpack("<4sI", header)
            chunk_data = source_file.read(chunk_size)
            if len(chunk_data) < chunk_size:
                return False
            if chunk_size % 2 == 1:
                source_file.seek(1, os.SEEK_CUR)

            rewritten_chunk, chunk_has_repair = _rewrite_chunk(
                chunk_id=chunk_id,
                chunk_data=chunk_data,
                expected_date=expected_date,
                expected_time=expected_time,
            )
            chunks.append((chunk_id, rewritten_chunk))
            has_repair = has_repair or chunk_has_repair

    if not has_repair or dry_run:
        return has_repair

    with tempfile.NamedTemporaryFile(delete=False, dir=path.parent, suffix=".tmp") as temp_file:
        temp_path = Path(temp_file.name)
        temp_file.write(b"RIFF")
        temp_file.write(b"\x00" * 4)
        temp_file.write(b"WAVE")
        wave_payload_size = 4
        for chunk_id, chunk_data in chunks:
            temp_file.write(chunk_id)
            temp_file.write(struct.pack("<I", len(chunk_data)))
            temp_file.write(chunk_data)
            wave_payload_size += 8 + len(chunk_data)
            if len(chunk_data) % 2 == 1:
                temp_file.write(b"\x00")
                wave_payload_size += 1
        temp_file.seek(4)
        temp_file.write(struct.pack("<I", wave_payload_size))
    os.replace(temp_path, path)
    return True


def _rewrite_chunk(
    *, chunk_id: bytes, chunk_data: bytes, expected_date: str, expected_time: str
) -> tuple[bytes, bool]:
    if chunk_id == b"bext":
        return _rewrite_bext_chunk(chunk_data, expected_date=expected_date, expected_time=expected_time)
    if chunk_id == b"iXML":
        return _rewrite_ixml_chunk(chunk_data, expected_date=expected_date)
    return chunk_data, False


def _rewrite_bext_chunk(chunk_data: bytes, *, expected_date: str, expected_time: str) -> tuple[bytes, bool]:
    if len(chunk_data) < 338:
        return chunk_data, False

    expected_date_bytes = expected_date.encode("ascii")
    expected_time_bytes = expected_time.encode("ascii")
    current_date_bytes = chunk_data[320:330]
    current_time_bytes = chunk_data[330:338]
    if current_date_bytes == expected_date_bytes and current_time_bytes == expected_time_bytes:
        return chunk_data, False

    rewritten = bytearray(chunk_data)
    rewritten[320:330] = expected_date_bytes
    rewritten[330:338] = expected_time_bytes
    return bytes(rewritten), True


def _rewrite_ixml_chunk(chunk_data: bytes, *, expected_date: str) -> tuple[bytes, bool]:
    trimmed_chunk = chunk_data.rstrip(b"\x00")
    if not trimmed_chunk:
        return chunk_data, False
    try:
        xml = trimmed_chunk.decode("utf-8")
    except UnicodeDecodeError:
        return chunk_data, False

    rewritten_xml, replaced = _replace_xml_tag(xml, "BWF_ORIGINATION_DATE", expected_date)
    if not replaced:
        return chunk_data, False

    rewritten_chunk = rewritten_xml.encode("utf-8") + chunk_data[len(trimmed_chunk) :]
    return rewritten_chunk, rewritten_chunk != chunk_data


def _replace_xml_tag(xml: str, tag: str, value: str) -> tuple[str, bool]:
    pattern = re.compile(rf"<{tag}>(.*?)</{tag}>", re.IGNORECASE)
    replacements = {"updated": False}

    def _replace(match: re.Match[str]) -> str:
        replacements["updated"] = True
        return f"<{tag}>{value}</{tag}>"

    rewritten = pattern.sub(_replace, xml)
    return rewritten, replacements["updated"]
