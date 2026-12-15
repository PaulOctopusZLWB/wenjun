# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
"""Bounded local ASR second pass; proposals never overwrite source evidence."""
from dataclasses import asdict
from difflib import SequenceMatcher
import fcntl
import hashlib
import json
from pathlib import Path
import time
import sys
from uuid import uuid4

from personal_context_node.knowledge_coverage import _digest
from personal_context_node.storage.sqlite import connect, initialize
from personal_context_node.transcription import _slice_wav, _read_wav_metadata


def _source(config, ids):
    conn = connect(config.database_path)
    try:
        initialize(conn)
        rows = [dict(r) for r in conn.execute(f'''select t.segment_id,t.audio_file_id,t.session_id,
            t.start_ms,t.end_ms,t.text,t.is_active,a.sha256,a.local_raw_path
            from transcript_segments t join audio_files a using(audio_file_id)
            where t.segment_id in ({','.join('?' for _ in ids)}) order by t.start_ms,t.segment_id''', ids)]
        if len(rows) != len(ids) or any(not r['is_active'] for r in rows):
            raise ValueError('recheck requires current active source segments')
        if len({r['audio_file_id'] for r in rows}) != 1:
            raise ValueError('one recheck must stay within one recording')
        return rows
    finally:
        conn.close()


def recheck_audio(*, config, asr, segment_ids: list[str], reason: str,
                  engine_id: str, padding_ms: int = 2000) -> dict:
    if not reason.strip() or not engine_id.strip():
        raise ValueError('recheck requires a reason and versioned engine identifier')
    if not segment_ids or len(segment_ids) > 100 or len(set(segment_ids)) != len(segment_ids):
        raise ValueError('select 1 to 100 unique segments')
    if not 0 <= padding_ms <= 10000:
        raise ValueError('padding must be between zero and ten seconds')
    root = config.data_dir / 'exports/audio_rechecks'
    root.mkdir(parents=True, exist_ok=True)
    with (root / 'recheck.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('local audio recheck is already running') from exc
        source = _source(config, segment_ids)
        raw = Path(source[0]['local_raw_path'])
        meta = _read_wav_metadata(raw)
        block = int(meta['channels']) * int(meta['bits_per_sample']) // 8
        duration = int(meta['data_size']) * 1000 // (block * int(meta['sample_rate']))
        if any(r['start_ms'] < 0 or r['end_ms'] > duration or r['start_ms'] >= r['end_ms'] for r in source):
            raise ValueError('segment bounds do not fit source audio')
        start = max(0, min(r['start_ms'] for r in source) - padding_ms)
        end = min(duration, max(r['end_ms'] for r in source) + padding_ms)
        if end - start > 60000:
            raise ValueError('local recheck window exceeds sixty seconds')
        folder = root / ('recheck_' + uuid4().hex)
        folder.mkdir()
        clip = _slice_wav(raw, folder / 'clip.wav', start, end)
        if clip is None:
            raise ValueError('cannot extract source audio')
        clip_hash = hashlib.sha256(clip.read_bytes()).hexdigest()
        key = _digest([source, start, end, clip_hash, engine_id])
        cache = root / (key + '.json')
        if cache.is_file():
            saved = json.loads(cache.read_text())
            if saved['source'] == source and saved['clip_sha256'] == clip_hash:
                if _source(config, segment_ids) != source:
                    raise ValueError('source changed before cached recheck could be reused')
                clip.unlink()
                folder.rmdir()
                return {**saved, 'reused': True}
        started = time.monotonic()
        result = asdict(asr.transcribe(clip))
        try:
            unchanged = _source(config, segment_ids) == source
        except ValueError:
            unchanged = False
        timing_valid = all(0 <= s['start_ms'] < s['end_ms'] <= end - start + 200 for s in result['segments'])
        proposed = ''.join(s['text'] for s in result['segments'])
        report = {'recheck_id': folder.name, 'source': source, 'engine_id': engine_id,
            'reason': reason, 'start_ms': start, 'end_ms': end, 'clip_sha256': clip_hash,
            'clip_path': str(clip), 'result': result, 'duration_seconds': round(time.monotonic() - started, 3),
            'text_similarity': SequenceMatcher(None, ''.join(r['text'] for r in source), proposed).ratio(),
            'status': ('source_changed' if not unchanged else 'no_speech_result' if not result['segments']
                       else 'proposal_only' if timing_valid else 'timing_unresolved'),
            'source_modified': False, 'reused': False}
        (folder / 'result.json').write_text(json.dumps(report, ensure_ascii=False, indent=2))
        if unchanged:
            cache.write_text(json.dumps(report, ensure_ascii=False, indent=2))
        return report


def configured_recheck(*, config, segment_ids, reason, padding_ms=2000):
    from personal_context_node.pipeline_adapters import build_asr
    options = {k: getattr(config, k) for k in ('asr_backend', 'asr_command', 'asr_device', 'asr_mode',
        'asr_diarize_model', 'asr_punc_model', 'asr_spk_model', 'asr_spk_mode', 'asr_preset_spk_num', 'asr_precision')}
    options.update(mock_text=None, language=config.asr_language, model_name=config.asr_model_name,
        model_id=config.asr_model_id, model_version=config.asr_model_version, timeout_seconds=min(config.command_timeout_seconds, 180))
    asr = build_asr(**options)
    if not config.asr_command and hasattr(asr, 'command') and asr.command[0] == 'python3':
        asr.command[0] = sys.executable
    code_hashes = {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in
                  [Path(__file__), *Path('scripts').glob('funasr_*wrapper.py')]}
    try:
        return recheck_audio(config=config, asr=asr, segment_ids=segment_ids, reason=reason,
                             engine_id=_digest([options, code_hashes]), padding_ms=padding_ms)
    finally:
        if hasattr(asr, 'close'):
            asr.close()
