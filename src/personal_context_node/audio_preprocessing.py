# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from __future__ import annotations

import json
import os
import struct
import wave
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from personal_context_node.atomic_write import write_text_atomic
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.vad import SpeechRange, VADPort, VADResult
from personal_context_node.storage.sqlite import connect, fetch_all, initialize


@dataclass(frozen=True)
class PreprocessResult:
    audio_files_processed: int
    speech_ranges_created: int
    audio_chunks_created: int


def preprocess_imported_audio(
    *,
    config: AppConfig,
    vad: VADPort,
    max_chunk_ms: int = 30_000,
    chunk_overlap_ms: int = 0,
    audio_file_id: str | None = None,
) -> PreprocessResult:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        where_clause = "where audio_file_id not in (select distinct audio_file_id from audio_chunks)"
        params: tuple[object, ...] = ()
        if audio_file_id is not None:
            where_clause += " and audio_file_id = ?"
            params = (audio_file_id,)
        files = fetch_all(
            conn,
            f"""
            select audio_file_id, local_raw_path, recorded_at
            from audio_files
            {where_clause}
            order by imported_at
            """,
            params,
        )
        ranges_created = 0
        chunks_created = 0
        for audio_file in files:
            local_raw_path = Path(audio_file["local_raw_path"])
            vad_result = vad.detect(local_raw_path)
            _write_vad_audit(
                config=config,
                audio_file_id=str(audio_file["audio_file_id"]),
                source_path=local_raw_path,
                recorded_day=str(audio_file["recorded_at"])[:10],
                vad_result=vad_result,
            )
            for speech_range in vad_result.ranges:
                ranges_created += 1
                for chunk_range in _split_range(speech_range, max_chunk_ms=max_chunk_ms, chunk_overlap_ms=chunk_overlap_ms):
                    created_at = datetime.now(timezone.utc).isoformat()
                    absolute_start_at = _absolute_time(str(audio_file["recorded_at"]), chunk_range.start_ms)
                    absolute_end_at = _absolute_time(str(audio_file["recorded_at"]), chunk_range.end_ms)
                    chunk_path = _write_chunk(
                        config=config,
                        source_path=local_raw_path,
                        recorded_day=audio_file["recorded_at"][:10],
                        start_ms=chunk_range.start_ms,
                        end_ms=chunk_range.end_ms,
                    )
                    conn.execute(
                        """
                        insert into audio_chunks (
                          chunk_id, audio_file_id, local_work_path,
                          start_ms, end_ms, absolute_start_at, absolute_end_at,
                          vad_backend, vad_config_json, created_at,
                          source_start_ms, source_end_ms, local_chunk_path, status
                        ) values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            f"chk_{uuid4().hex}",
                            audio_file["audio_file_id"],
                            str(chunk_path),
                            chunk_range.start_ms,
                            chunk_range.end_ms,
                            absolute_start_at,
                            absolute_end_at,
                            vad_result.backend,
                            json.dumps(vad_result.config, ensure_ascii=False, sort_keys=True),
                            created_at,
                            chunk_range.start_ms,
                            chunk_range.end_ms,
                            str(chunk_path),
                            "pending_asr",
                        ),
                    )
                    chunks_created += 1
        conn.commit()
        return PreprocessResult(
            audio_files_processed=len(files),
            speech_ranges_created=ranges_created,
            audio_chunks_created=chunks_created,
        )
    finally:
        conn.close()


def _split_range(speech_range: SpeechRange, *, max_chunk_ms: int, chunk_overlap_ms: int = 0) -> list[SpeechRange]:
    if chunk_overlap_ms < 0:
        raise ValueError("chunk_overlap_ms must be non-negative")
    if chunk_overlap_ms >= max_chunk_ms:
        raise ValueError("chunk_overlap_ms must be smaller than max_chunk_ms")
    chunks: list[SpeechRange] = []
    cursor = speech_range.start_ms
    while cursor < speech_range.end_ms:
        end_ms = min(cursor + max_chunk_ms, speech_range.end_ms)
        chunks.append(SpeechRange(start_ms=cursor, end_ms=end_ms))
        if end_ms == speech_range.end_ms:
            break
        cursor = end_ms - chunk_overlap_ms
    return chunks


def _write_chunk(*, config: AppConfig, source_path: Path, recorded_day: str, start_ms: int, end_ms: int) -> Path:
    if config.audio.target_sample_format != "s16":
        raise ValueError(f"unsupported target sample format: {config.audio.target_sample_format}")
    chunk_dir = config.work_audio_dir / recorded_day
    chunk_dir.mkdir(parents=True, exist_ok=True)
    chunk_path = chunk_dir / f"{source_path.stem}_{start_ms:09d}_{end_ms:09d}.wav"
    try:
        with wave.open(str(source_path), "rb") as source:
            sample_rate = source.getframerate()
            channels = source.getnchannels()
            sample_width = source.getsampwidth()
            start_frame = int(start_ms * sample_rate / 1000)
            frame_count = int((end_ms - start_ms) * sample_rate / 1000)
            source.setpos(start_frame)
            frames = source.readframes(frame_count)
            frames = _convert_pcm_frames_blocked(
                frames,
                source_sample_rate=sample_rate,
                source_channels=channels,
                source_sample_width=sample_width,
                target_sample_rate=config.audio.target_sample_rate_hz,
                target_channels=config.audio.target_channels,
                target_sample_width=2,
            )
    except wave.Error as exc:
        frames = _convert_ieee_float_wav_chunk(
            source_path=source_path,
            start_ms=start_ms,
            end_ms=end_ms,
            target_sample_rate=config.audio.target_sample_rate_hz,
            target_channels=config.audio.target_channels,
            error=exc,
        )
    # Write via a temp file + atomic rename so a crash or a concurrent reader never sees
    # a partial/0-byte work chunk (§36.1.6).
    tmp_path = chunk_path.with_name(chunk_path.name + ".tmp")
    with wave.open(str(tmp_path), "wb") as target:
        target.setnchannels(config.audio.target_channels)
        target.setsampwidth(2)
        target.setframerate(config.audio.target_sample_rate_hz)
        target.writeframes(frames)
    os.replace(tmp_path, chunk_path)
    return chunk_path


def _write_vad_audit(*, config: AppConfig, audio_file_id: str, source_path: Path, recorded_day: str, vad_result: VADResult) -> Path:
    audit_dir = config.work_audio_dir / recorded_day
    audit_dir.mkdir(parents=True, exist_ok=True)
    audit_path = audit_dir / f"{source_path.stem}.vad.json"
    payload = {
        "audio_file_id": audio_file_id,
        "source_path": str(source_path),
        "backend": vad_result.backend,
        "backend_version": vad_result.backend_version,
        "config": vad_result.config,
        "warnings": vad_result.warnings,
        "ranges": [{"start_ms": speech_range.start_ms, "end_ms": speech_range.end_ms} for speech_range in vad_result.ranges],
    }
    write_text_atomic(audit_path, json.dumps(payload, ensure_ascii=False, sort_keys=True) + "\n")
    return audit_path


def _convert_pcm_frames(
    frames: bytes,
    *,
    source_sample_rate: int,
    source_channels: int,
    source_sample_width: int,
    target_sample_rate: int,
    target_channels: int,
    target_sample_width: int,
) -> bytes:
    if target_sample_width != 2:
        raise ValueError(f"unsupported target sample width: {target_sample_width}")
    if source_channels not in (1, 2) or target_channels not in (1, 2):
        raise ValueError(f"unsupported channel conversion: {source_channels} -> {target_channels}")

    source_frames = _decode_pcm_frames(frames, sample_width=source_sample_width, channels=source_channels)
    return _convert_decoded_frames(
        source_frames,
        source_sample_rate=source_sample_rate,
        target_sample_rate=target_sample_rate,
        target_channels=target_channels,
        target_sample_width=target_sample_width,
    )


def _convert_pcm_frames_blocked(
    frames: bytes,
    *,
    source_sample_rate: int,
    source_channels: int,
    source_sample_width: int,
    target_sample_rate: int,
    target_channels: int,
    target_sample_width: int,
    block_frames: int = 16000,
) -> bytes:
    # Convert in bounded blocks so a long chunk never materializes its full decoded frame
    # list at once, while computing the nearest-neighbor source index from the GLOBAL target
    # index so the output is bit-identical to a whole-buffer conversion at any sample rate
    # (no per-block resampling phase reset).
    if target_sample_width != 2:
        raise ValueError(f"unsupported target sample width: {target_sample_width}")
    if source_channels not in (1, 2) or target_channels not in (1, 2):
        raise ValueError(f"unsupported channel conversion: {source_channels} -> {target_channels}")
    source_frame_width = source_sample_width * source_channels
    total_source_frames = len(frames) // source_frame_width
    if total_source_frames == 0:
        return b""
    target_total = max(1, round(total_source_frames * target_sample_rate / source_sample_rate))
    block = max(1, block_frames)
    converted = bytearray()
    target_index = 0
    for source_start in range(0, total_source_frames, block):
        source_end = min(total_source_frames, source_start + block)
        decoded = _decode_pcm_frames(
            frames[source_start * source_frame_width : source_end * source_frame_width],
            sample_width=source_sample_width,
            channels=source_channels,
        )
        # Emit every target frame whose global nearest source frame falls in this block.
        while target_index < target_total:
            source_index = min(total_source_frames - 1, int(target_index * source_sample_rate / target_sample_rate))
            if source_index >= source_end:
                break
            for sample in _mix_frame(decoded[source_index - source_start], target_channels):
                converted.extend(_to_s16(sample))
            target_index += 1
    return bytes(converted)


def _convert_decoded_frames(
    source_frames: list[list[int]],
    *,
    source_sample_rate: int,
    target_sample_rate: int,
    target_channels: int,
    target_sample_width: int,
) -> bytes:
    if target_sample_width != 2:
        raise ValueError(f"unsupported target sample width: {target_sample_width}")
    if target_channels not in (1, 2):
        raise ValueError(f"unsupported target channels: {target_channels}")
    if not source_frames:
        return b""
    target_frame_count = max(1, round(len(source_frames) * target_sample_rate / source_sample_rate))
    converted = bytearray()
    for target_index in range(target_frame_count):
        source_index = min(len(source_frames) - 1, int(target_index * source_sample_rate / target_sample_rate))
        for sample in _mix_frame(source_frames[source_index], target_channels):
            converted.extend(_to_s16(sample))
    return bytes(converted)


def _mix_frame(samples: list[int], target_channels: int) -> list[int]:
    if target_channels == 1:
        return [round(sum(samples) / len(samples))]
    if len(samples) == 1:
        return [samples[0], samples[0]]
    return samples[:2]


def _convert_ieee_float_wav_chunk(
    *,
    source_path: Path,
    start_ms: int,
    end_ms: int,
    target_sample_rate: int,
    target_channels: int,
    error: wave.Error,
) -> bytes:
    if "unknown format: 3" not in str(error):
        raise error
    metadata = _read_wav_metadata(source_path)
    if metadata["audio_format"] != 3:
        raise error
    if metadata["bits_per_sample"] != 32:
        raise ValueError(f"unsupported IEEE float WAV bit depth: {metadata['bits_per_sample']}")
    channels = metadata["channels"]
    if channels not in (1, 2) or target_channels not in (1, 2):
        raise ValueError(f"unsupported channel conversion: {channels} -> {target_channels}")
    sample_rate = metadata["sample_rate"]
    bytes_per_frame = channels * 4
    start_frame = int(start_ms * sample_rate / 1000)
    frame_count = int((end_ms - start_ms) * sample_rate / 1000)
    data_offset = int(metadata["data_offset"])
    data_size = int(metadata["data_size"])
    start_byte = min(data_size, start_frame * bytes_per_frame)
    end_byte = min(data_size, (start_frame + frame_count) * bytes_per_frame)
    with source_path.open("rb") as handle:
        handle.seek(data_offset + start_byte)
        segment = handle.read(max(0, end_byte - start_byte))
    decoded = _decode_ieee_float_frames(segment, channels=channels)
    return _convert_decoded_frames(
        decoded,
        source_sample_rate=sample_rate,
        target_sample_rate=target_sample_rate,
        target_channels=target_channels,
        target_sample_width=2,
    )


def _read_wav_metadata(path: Path) -> dict[str, object]:
    # Parse only the RIFF/chunk headers (and the small fmt chunk), seeking past chunk
    # bodies, so the audio payload is never read into memory — even though this runs once
    # per chunk. Recording the data offset/size lets the conversion path seek the exact
    # frame range it needs.
    fmt: dict[str, object] | None = None
    data_offset: int | None = None
    data_size = 0
    with path.open("rb") as handle:
        header = handle.read(12)
        if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
            raise ValueError("unsupported WAV container")
        while True:
            chunk_header = handle.read(8)
            if len(chunk_header) < 8:
                break
            chunk_id = chunk_header[:4]
            chunk_size = struct.unpack("<I", chunk_header[4:8])[0]
            chunk_start = handle.tell()
            padding = chunk_size % 2
            if chunk_id == b"fmt ":
                chunk_data = handle.read(chunk_size)
                if len(chunk_data) < 16:
                    raise ValueError("invalid WAV fmt chunk")
                audio_format, channels, sample_rate, _byte_rate, _block_align, bits_per_sample = struct.unpack_from(
                    "<HHIIHH",
                    chunk_data,
                )
                fmt = {
                    "audio_format": audio_format,
                    "channels": channels,
                    "sample_rate": sample_rate,
                    "bits_per_sample": bits_per_sample,
                }
                handle.seek(padding, 1)
            elif chunk_id == b"data":
                data_offset = chunk_start
                data_size = chunk_size
                handle.seek(chunk_size + padding, 1)
            else:
                handle.seek(chunk_size + padding, 1)
    if fmt is None or data_offset is None or data_size <= 0:
        raise ValueError("invalid WAV file")
    fmt["data_offset"] = data_offset
    fmt["data_size"] = data_size
    return fmt


def _decode_ieee_float_frames(frames: bytes, *, channels: int) -> list[list[int]]:
    frame_width = channels * 4
    decoded: list[list[int]] = []
    for frame_start in range(0, len(frames) - frame_width + 1, frame_width):
        samples: list[int] = []
        for channel in range(channels):
            sample_start = frame_start + channel * 4
            value = struct.unpack_from("<f", frames, sample_start)[0]
            clipped = max(-1.0, min(1.0, value))
            samples.append(round(clipped * (2**15 - 1)))
        decoded.append(samples)
    return decoded


def _decode_pcm_frames(frames: bytes, *, sample_width: int, channels: int) -> list[list[int]]:
    frame_width = sample_width * channels
    decoded: list[list[int]] = []
    for frame_start in range(0, len(frames) - frame_width + 1, frame_width):
        samples: list[int] = []
        for channel in range(channels):
            sample_start = frame_start + channel * sample_width
            raw = frames[sample_start : sample_start + sample_width]
            sample = int.from_bytes(raw, byteorder="little", signed=True)
            if sample_width > 2:
                sample >>= (sample_width - 2) * 8
            elif sample_width < 2:
                sample <<= (2 - sample_width) * 8
            samples.append(sample)
        decoded.append(samples)
    return decoded


def _to_s16(sample: int) -> bytes:
    clipped = max(-(2**15), min(2**15 - 1, sample))
    return clipped.to_bytes(2, byteorder="little", signed=True)


def _absolute_time(recorded_at: str, offset_ms: int) -> str:
    return (datetime.fromisoformat(recorded_at) + timedelta(milliseconds=offset_ms)).isoformat()
