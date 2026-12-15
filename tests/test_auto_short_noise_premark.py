# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Tests for automatic <500ms short-segment noise pre-marking on recording initialization."""
from __future__ import annotations

import math
import wave
from pathlib import Path

import numpy as np
import pytest

from personal_context_node.adapters.vad.energy import EnergyVadAdapter
from personal_context_node.asr_recovery import transcribe_windowed_fallback
from personal_context_node.audio_preprocessing import preprocess_imported_audio
from personal_context_node.config import AppConfig
from personal_context_node.core.ports.asr import ASRResult, ASRSegment
from personal_context_node.pipeline import run_first_milestone
from personal_context_node.sessions import derive_sessions_for_day
from personal_context_node.speaker_embeddings import (
    auto_attribute_enrolled,
    clear_projection_cache,
    clear_segment_person_attributions,
    cluster_voiceprints,
    label_segments_as_person,
    preview_neighbor_corrections,
    put_embeddings_bulk,
    recluster_by_anchors,
)
from personal_context_node.speaker_identify import identify_session_speakers
from personal_context_node.speaker_review import upsert_segment_person_override
from personal_context_node.storage.sqlite import connect, fetch_all, initialize
from personal_context_node.transcription import transcribe_audio_file_diarized, transcribe_pending_chunks


class _StaticASR:
    model_name = "static-asr"
    model_version = "test"

    def __init__(self, segments: list[ASRSegment]) -> None:
        self._segments = segments

    def transcribe(self, audio_path: Path) -> ASRResult:
        return ASRResult(
            segments=list(self._segments),
            backend=self.__class__.__name__,
            model_name=self.model_name,
            model_version=self.model_version,
            language="zh",
        )


def _write_wav(path: Path, seconds: float = 2.0, sample_rate: int = 16_000) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        frames = bytearray()
        for idx in range(int(seconds * sample_rate)):
            sample = int(8_000 * math.sin(2 * math.pi * 440 * idx / sample_rate))
            frames.extend(sample.to_bytes(2, byteorder="little", signed=True))
        wav.writeframes(bytes(frames))


def _seed_audio(
    config: AppConfig,
    *,
    audio_file_id: str = "aud_short",
    raw_path: Path | None = None,
    recorded_at: str = "2026-12-08T10:00:00+08:00",
    duration_ms: int = 60_000,
) -> None:
    conn = connect(config.database_path)
    try:
        initialize(conn)
        conn.execute(
            """
            insert into audio_files (
              audio_file_id, source_device, source_path, local_raw_path, sha256,
              duration_ms, recorded_at, imported_at, status
            ) values (?, 'DJI Mic 3', ?, ?, ?, ?, ?, ?, 'imported')
            """,
            (
                audio_file_id,
                f"/source/{audio_file_id}.wav",
                str(raw_path or f"/raw/{audio_file_id}.wav"),
                f"sha:{audio_file_id}",
                duration_ms,
                recorded_at,
                recorded_at,
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _unit_axis(index: int, *, noise: float = 0.0, dim: int = 192) -> list[float]:
    vec = np.zeros(dim, dtype=np.float64)
    vec[index] = 1.0
    for offset in (1, 2, 3):
        vec[(index + offset) % dim] += noise * (offset / 3.0)
    return vec.tolist()


def test_config_loads_and_validates_auto_noise_short_ms(tmp_path: Path) -> None:
    cfg_path = tmp_path / "local.toml"
    cfg_path.write_text("[speakers]\nauto_noise_short_ms = 600\n", encoding="utf-8")
    cfg = AppConfig.from_toml(cfg_path)
    assert cfg.auto_noise_short_ms == 600

    cfg_zero = tmp_path / "zero.toml"
    cfg_zero.write_text("[speakers]\nauto_noise_short_ms = 0\n", encoding="utf-8")
    assert AppConfig.from_toml(cfg_zero).auto_noise_short_ms == 0

    with pytest.raises(ValueError, match="auto_noise_short_ms"):
        AppConfig(auto_noise_short_ms=-1)


def test_diarized_transcription_premarks_only_sub_500ms_and_reuses_non_speaker(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_audio(config, audio_file_id="aud_1")

    # Pre-seed an existing non_speaker bucket to verify reuse (no duplicate category created).
    conn = connect(config.database_path)
    try:
        conn.execute(
            "insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) "
            "values ('per_existing_noise', '噪音/多人', 'non_speaker', 0, '2026-06-01T00:00:00+00:00', '2026-06-01T00:00:00+00:00')"
        )
        conn.commit()
    finally:
        conn.close()

    asr = _StaticASR(
        [
            ASRSegment(text="嗯，", start_ms=0, end_ms=240, language="zh", speaker="spk_01"),
            ASRSegment(text="对吧？", start_ms=1000, end_ms=1499, language="zh", speaker="spk_01"),
            ASRSegment(text="边界五百毫秒", start_ms=2000, end_ms=2500, language="zh", speaker="spk_01"),
            ASRSegment(text="这是一句正常的完整发言。", start_ms=3000, end_ms=5200, language="zh", speaker="spk_02"),
        ]
    )
    transcribe_audio_file_diarized(config=config, asr=asr, audio_file_id="aud_1")

    conn = connect(config.database_path)
    try:
        rows = fetch_all(
            conn,
            """
            select ts.text, (ts.end_ms - ts.start_ms) as dur, o.person_id, o.person_label, o.source
            from transcript_segments ts
            left join segment_person_overrides o on o.segment_id = ts.segment_id
            where ts.audio_file_id = 'aud_1' and ts.is_active = 1
            order by ts.start_ms
            """,
        )
        non_speakers = fetch_all(conn, "select person_id, display_name from persons where person_type = 'non_speaker'")
    finally:
        conn.close()

    assert len(non_speakers) == 1
    assert non_speakers[0]["person_id"] == "per_existing_noise"
    assert [(r["dur"], r["person_id"], r["person_label"], r["source"]) for r in rows] == [
        (240, "per_existing_noise", "噪音/多人", "auto_short"),
        (499, "per_existing_noise", "噪音/多人", "auto_short"),
        (500, None, None, None),
        (2200, None, None, None),
    ]

    # Session derivation must never pick non_speaker ("噪音/多人") as primary_person_id.
    derive_sessions_for_day(config=config, day="2026-12-08")
    conn = connect(config.database_path)
    try:
        ses = conn.execute("select primary_person_id from sessions").fetchone()
        assert ses is not None and ses["primary_person_id"] is None
    finally:
        conn.close()


def test_diarized_transcription_skips_noise_creation_when_no_short_or_disabled(tmp_path: Path) -> None:
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    _seed_audio(config, audio_file_id="aud_long")
    asr = _StaticASR([ASRSegment(text="正常发言", start_ms=0, end_ms=1200, language="zh", speaker="spk_01")])
    transcribe_audio_file_diarized(config=config, asr=asr, audio_file_id="aud_long")

    conn = connect(config.database_path)
    try:
        assert fetch_all(conn, "select * from persons where person_type = 'non_speaker'") == []
        assert fetch_all(conn, "select * from segment_person_overrides") == []
    finally:
        conn.close()

    # Explicitly disabling auto_noise_short_ms = 0 leaves <500ms unattributed.
    disabled_cfg = config.model_copy(update={"auto_noise_short_ms": 0})
    _seed_audio(disabled_cfg, audio_file_id="aud_disabled")
    asr_short = _StaticASR([ASRSegment(text="嗯", start_ms=0, end_ms=200, language="zh", speaker="spk_01")])
    transcribe_audio_file_diarized(config=disabled_cfg, asr=asr_short, audio_file_id="aud_disabled")

    conn = connect(disabled_cfg.database_path)
    try:
        assert fetch_all(conn, "select * from segment_person_overrides") == []
    finally:
        conn.close()


def test_chunked_and_windowed_fallback_transcription_premark_sub_500ms(tmp_path: Path) -> None:
    # 1. Chunked transcription path
    source = tmp_path / "source"
    _write_wav(source / "TX02_MIC001_20261208_100000_orig.wav", seconds=1.2)
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault")
    run_first_milestone(config=config, source_dir=source, confirm_first_candidate=False)
    preprocess_imported_audio(
        config=config,
        vad=EnergyVadAdapter(frame_ms=50, threshold=0.05, merge_gap_ms=100, min_speech_ms=150),
        max_chunk_ms=1000,
    )
    chunk_asr = _StaticASR(
        [
            ASRSegment(text="啊", start_ms=0, end_ms=250, language="zh"),
            ASRSegment(text="正常语句", start_ms=250, end_ms=900, language="zh"),
        ]
    )
    transcribe_pending_chunks(config=config, asr=chunk_asr)

    conn = connect(config.database_path)
    try:
        rows = fetch_all(
            conn,
            """
            select (ts.end_ms - ts.start_ms) as dur, o.person_label, o.source
            from transcript_segments ts
            left join segment_person_overrides o on o.segment_id = ts.segment_id
            where ts.is_active = 1
            order by ts.start_ms
            """,
        )
    finally:
        conn.close()
    assert any(r["dur"] < 500 and r["person_label"] == "噪音/多人" and r["source"] == "auto_short" for r in rows)
    assert any(r["dur"] >= 500 and r["person_label"] is None for r in rows)

    # 2. Windowed fallback recovery path
    cfg2 = AppConfig(data_dir=tmp_path / "data2", obsidian_vault=tmp_path / "vault2")
    raw_wav = cfg2.data_dir / "audio" / "raw" / "win.wav"
    _write_wav(raw_wav, seconds=3.0)
    _seed_audio(cfg2, audio_file_id="aud_win", raw_path=raw_wav, duration_ms=3000)

    def _fake_win(_wav: Path) -> dict:
        return {
            "model_name": "paraformer-diarize",
            "model_version": "test-win",
            "device": "cpu",
            "segments": [
                {"text": "嗯", "start_ms": 100, "end_ms": 420, "speaker": "spk_0"},
                {"text": "这是一段恢复出来的正常对话", "start_ms": 500, "end_ms": 2200, "speaker": "spk_0"},
            ],
        }

    rec = transcribe_windowed_fallback(config=cfg2, audio_file_id="aud_win", transcribe_window_fn=_fake_win)
    assert rec["status"] == "recovered"
    conn = connect(cfg2.database_path)
    try:
        rows = fetch_all(
            conn,
            """
            select (ts.end_ms - ts.start_ms) as dur, o.person_label, o.source
            from transcript_segments ts
            left join segment_person_overrides o on o.segment_id = ts.segment_id
            where ts.audio_file_id = 'aud_win' and ts.is_active = 1
            order by ts.start_ms
            """,
        )
    finally:
        conn.close()
    assert [(r["dur"], r["person_label"], r["source"]) for r in rows] == [
        (320, "噪音/多人", "auto_short"),
        (1700, None, None),
    ]


def test_auto_short_survives_clustering_identify_recluster_and_neighbor_correction_but_allows_manual_override(
    tmp_path: Path,
) -> None:
    clear_projection_cache()
    config = AppConfig(data_dir=tmp_path / "data", obsidian_vault=tmp_path / "vault", identify_min_cluster_size=6)

    # Seed historical enrolled speaker Alice (axis 0) and Bob (axis 10)
    _seed_audio(config, audio_file_id="aud_hist", recorded_at="2026-12-07T09:00:00+08:00")
    hist_segs = [
        ASRSegment(text=f"历史发言 {i}", start_ms=i * 2000, end_ms=i * 2000 + 1500, language="zh", speaker="spk_01")
        for i in range(12)
    ]
    transcribe_audio_file_diarized(config=config, asr=_StaticASR(hist_segs), audio_file_id="aud_hist")
    derive_sessions_for_day(config=config, day="2026-12-07")

    conn = connect(config.database_path)
    try:
        conn.execute(
            "insert into persons (person_id, display_name, person_type, is_self, created_at, updated_at) "
            "values ('per_alice', 'Alice', 'contact', 0, '2026-12-07T00:00:00+00:00', '2026-12-07T00:00:00+00:00'), "
            "('per_bob', 'Bob', 'contact', 0, '2026-12-07T00:00:00+00:00', '2026-12-07T00:00:00+00:00')"
        )
        hist_ids = [
            str(r["segment_id"])
            for r in fetch_all(conn, "select segment_id from transcript_segments where audio_file_id = 'aud_hist' order by start_ms")
        ]
        conn.commit()
    finally:
        conn.close()

    put_embeddings_bulk(
        config=config,
        items=[(sid, _unit_axis(0 if i < 6 else 10, noise=0.02 + 0.002 * i)) for i, sid in enumerate(hist_ids)],
    )
    label_segments_as_person(config=config, person_id="per_alice", segment_ids=hist_ids[:6])
    label_segments_as_person(config=config, person_id="per_bob", segment_ids=hist_ids[6:])

    # New recording on 2026-12-08 with 10 long Alice segments + 10 long Bob segments + 4 short <500ms blips
    # whose embeddings happen to sit right on top of Alice's voiceprint!
    _seed_audio(config, audio_file_id="aud_new", recorded_at="2026-12-08T10:00:00+08:00")
    new_segs: list[ASRSegment] = []
    for i in range(10):
        new_segs.append(
            ASRSegment(text=f"Alice 正常长句 {i}", start_ms=i * 3000, end_ms=i * 3000 + 2000, language="zh", speaker="spk_01")
        )
    for i in range(10):
        base = 40_000 + i * 3000
        new_segs.append(
            ASRSegment(text=f"Bob 正常长句 {i}", start_ms=base, end_ms=base + 2000, language="zh", speaker="spk_02")
        )
    for i in range(4):
        base = 80_000 + i * 1000
        new_segs.append(
            ASRSegment(text="嗯，", start_ms=base, end_ms=base + 260, language="zh", speaker="spk_01")
        )
    transcribe_audio_file_diarized(config=config, asr=_StaticASR(new_segs), audio_file_id="aud_new")
    derive_sessions_for_day(config=config, day="2026-12-08")

    conn = connect(config.database_path)
    try:
        new_rows = fetch_all(
            conn,
            "select segment_id, session_id, (end_ms - start_ms) as dur, speaker_cluster_id "
            "from transcript_segments where audio_file_id = 'aud_new' and is_active = 1 order by start_ms",
        )
        noise_id = str(conn.execute("select person_id from persons where person_type = 'non_speaker'").fetchone()["person_id"])
    finally:
        conn.close()

    session_id = str(new_rows[0]["session_id"])
    alice_ids = [str(r["segment_id"]) for r in new_rows[:10]]
    bob_ids = [str(r["segment_id"]) for r in new_rows[10:20]]
    short_ids = [str(r["segment_id"]) for r in new_rows[20:]]
    assert len(short_ids) == 4

    # Give short_ids identical embeddings to Alice (axis 0) — the hardest possible test for protection!
    put_embeddings_bulk(
        config=config,
        items=(
            [(sid, _unit_axis(0, noise=0.015 + 0.001 * i)) for i, sid in enumerate(alice_ids)]
            + [(sid, _unit_axis(10, noise=0.015 + 0.001 * i)) for i, sid in enumerate(bob_ids)]
            + [(sid, _unit_axis(0, noise=0.01)) for sid in short_ids]
        ),
    )

    # 1. Full identify pass (cluster -> cluster_first auto_attribute -> propagate)
    identify_session_speakers(config=config, session_id=session_id)

    # 2. Direct segment-kNN auto_attribute (cluster_first=False)
    auto_attribute_enrolled(config=config, session_id=session_id, threshold=0.5, cluster_first=False)

    # 3. Direct cluster_voiceprints: pre-marked non_speaker short segments stay out of vp_* clusters
    cluster_voiceprints(config=config, scope_session_id=session_id, min_cluster_size=6)

    # 4. Anchor reclustering without explicitly anchoring the short segments
    recluster_by_anchors(config=config, anchors={alice_ids[0]: "per_alice", bob_ids[0]: "per_bob"}, threshold=0.5, scope_session_id=session_id)

    # 5. Neighbor correction preview: short auto_short segments sitting inside Alice's cluster are neither corrected nor conflict-flagged
    preview = preview_neighbor_corrections(config=config, session_ids=[session_id], k=10, min_neighbours=5, majority_ratio=0.6)
    corrected_ids = {c["segment_id"] for c in preview["corrections"]}
    conflict_ids = {c["segment_id"] for c in preview["protected_conflicts"]}
    assert not (corrected_ids & set(short_ids))
    assert not (conflict_ids & set(short_ids))

    # 6. Direct upsert_segment_person_override(source='voiceprint') must NOT overwrite auto_short
    conn = connect(config.database_path)
    try:
        upsert_segment_person_override(
            conn, segment_id=short_ids[0], person_id="per_alice", person_label="Alice", now="2026-12-08T11:00:00+00:00", source="voiceprint"
        )
        conn.commit()
        overrides = {
            str(r["segment_id"]): (str(r["person_id"]), str(r["source"]))
            for r in fetch_all(conn, "select segment_id, person_id, source from segment_person_overrides")
        }
        cluster_rows = {
            str(r["segment_id"]): str(r["speaker_cluster_id"] or "")
            for r in fetch_all(conn, "select segment_id, speaker_cluster_id from transcript_segments where audio_file_id = 'aud_new'")
        }
    finally:
        conn.close()

    for sid in short_ids:
        assert overrides[sid] == (noise_id, "auto_short")
        assert not cluster_rows[sid].startswith("vp_")
    for sid in alice_ids:
        assert overrides[sid][0] == "per_alice"
    for sid in bob_ids:
        assert overrides[sid][0] == "per_bob"

    # 7. Manual user relabeling cleanly overrides auto_short and persists across re-identification!
    label_segments_as_person(config=config, person_id="per_alice", segment_ids=[short_ids[0]])
    # Clearing an auto_short segment cleanly returns it to unassigned
    clear_segment_person_attributions(config=config, segment_ids=[short_ids[1]])

    identify_session_speakers(config=config, session_id=session_id)

    conn = connect(config.database_path)
    try:
        after = {
            str(r["segment_id"]): (str(r["person_id"]), str(r["source"]))
            for r in fetch_all(conn, "select segment_id, person_id, source from segment_person_overrides")
        }
    finally:
        conn.close()

    assert after[short_ids[0]] == ("per_alice", "manual")
    assert after[short_ids[2]] == (noise_id, "auto_short")
    assert after[short_ids[3]] == (noise_id, "auto_short")
