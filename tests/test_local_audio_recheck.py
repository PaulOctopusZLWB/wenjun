# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import wave
import pytest
from personal_context_node.local_audio_recheck import recheck_audio
from personal_context_node.core.ports.asr import ASRResult, ASRSegment
from personal_context_node.storage.sqlite import connect
from test_attribution_skips import fixture


def setup(tmp_path):
    cfg = fixture(tmp_path, main_ms=2000)
    path = tmp_path / 'source.wav'
    with wave.open(str(path), 'wb') as f:
        f.setnchannels(1); f.setsampwidth(2); f.setframerate(16000)
        f.writeframes(b'\0\0' * 16000 * 80)
    c = connect(cfg.database_path)
    c.execute('update audio_files set local_raw_path=?', (str(path),)); c.commit(); c.close()
    return cfg


class Fake:
    def __init__(self): self.calls = 0
    def transcribe(self, path):
        self.calls += 1
        return ASRResult([ASRSegment('Different words', 0, 1000)], 'fake', 'fake', '1')


def test_recheck_is_cached_and_cannot_overwrite_human_evidence(tmp_path):
    cfg = setup(tmp_path); asr = Fake()
    args = dict(config=cfg, asr=asr, segment_ids=['0'], reason='unclear word', engine_id='test-v1')
    result = recheck_audio(**args)
    assert result['status'] == 'proposal_only' and not result['source_modified']
    assert recheck_audio(**args)['reused'] and asr.calls == 1
    c = connect(cfg.database_path)
    assert c.execute("select text from transcript_segments where segment_id='0'").fetchone()[0] == 'Main statement'
    assert c.execute("select source from segment_person_overrides where segment_id='0'").fetchone()[0] == 'manual'
    c.execute("update transcript_segments set text='Human edit' where segment_id='0'"); c.commit(); c.close()
    assert not recheck_audio(**args)['reused'] and asr.calls == 2


def test_long_window_is_rejected_before_inference(tmp_path):
    cfg = setup(tmp_path); asr = Fake(); c = connect(cfg.database_path)
    c.execute("update transcript_segments set end_ms=70000 where segment_id='0'"); c.commit(); c.close()
    with pytest.raises(ValueError, match='sixty seconds'):
        recheck_audio(config=cfg, asr=asr, segment_ids=['0'], reason='check', engine_id='test')
    assert asr.calls == 0


def test_source_change_during_recheck_is_not_a_current_proposal(tmp_path):
    cfg = setup(tmp_path)
    class Changes(Fake):
        def transcribe(self, path):
            c = connect(cfg.database_path)
            c.execute("update transcript_segments set text='Changed concurrently' where segment_id='0'"); c.commit(); c.close()
            return super().transcribe(path)
    result = recheck_audio(config=cfg, asr=Changes(), segment_ids=['0'], reason='check', engine_id='test')
    assert result['status'] == 'source_changed'
