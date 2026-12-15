# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import pytest

from personal_context_node.logical_meetings import save_logical_meeting, audit_logical_meeting, logical_meeting_evidence
from personal_context_node.storage.sqlite import connect
from test_attribution_skips import fixture


def span(first, last, session='s'):
    return {'session_id': session, 'first_segment_id': str(first), 'last_segment_id': str(last)}


def save(cfg, title, spans, **kw):
    return save_logical_meeting(config=cfg, title=title, spans=spans, reason='Reviewed boundary',
                                state='accepted', decision_source='user', **kw)


def test_split_and_merge_keep_original_sessions_and_prior_decisions(tmp_path):
    cfg = fixture(tmp_path)
    a = save(cfg, 'First meeting', [span(0, 3)])
    b = save(cfg, 'Second meeting', [span(4, 8)])
    with pytest.raises(ValueError, match='already belongs'):
        save(cfg, 'Overlapping meeting', [span(3, 5)])
    merged = save(cfg, 'Combined meeting', [span(0, 8)], supersedes=[a['meeting_id'], b['meeting_id']])
    assert audit_logical_meeting(config=cfg, meeting_id=a['meeting_id'])['superseded_by'] == merged['meeting_id']
    assert audit_logical_meeting(config=cfg, meeting_id=merged['meeting_id'])['current']
    again = save(cfg, 'Combined meeting', [span(0, 8)], meeting_id=merged['meeting_id'], supersedes=[a['meeting_id'], b['meeting_id']])
    assert again['revision_id'] == merged['revision_id']
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from sessions').fetchone()[0] == 1
    assert c.execute('select count(*) from transcript_segments where session_id="s"').fetchone()[0] == 9
    assert c.execute('select count(*) from logical_meeting_revisions').fetchone()[0] == 3
    c.close()


def test_cross_session_mapping_and_source_revision_detection(tmp_path):
    cfg = fixture(tmp_path)
    c = connect(cfg.database_path)
    c.execute("""insert into sessions(session_id,date_key,started_at,ended_at,source,
      segment_count,active_speech_ms,first_segment_id,created_at,updated_at)
      values('second','2026-09-14','2026-09-14T01:00:00+08:00','2026-09-14T02:00:00+08:00','test',5,10000,'4','now','now')""")
    c.execute("update transcript_segments set session_id='second' where segment_id in ('4','5','6','7','8')")
    c.commit(); c.close()
    meeting = save(cfg, 'Across recordings', [span(0, 3), span(4, 8, 'second')])
    assert len(meeting['spans']) == 2
    evidence = logical_meeting_evidence(config=cfg, meeting_id=meeting['meeting_id'])
    assert len(evidence['segments']) == 9
    assert [s['source_session_id'] for s in evidence['segments']] == ['s'] * 4 + ['second'] * 5
    assert len(evidence['attendance_by_session']['s']) == 1
    assert evidence['attendance_by_session']['second'] == []
    assert evidence['publication_allowed'] is False
    c = connect(cfg.database_path)
    c.execute("update transcript_segments set text='corrected' where segment_id='6'"); c.commit(); c.close()
    audit = audit_logical_meeting(config=cfg, meeting_id=meeting['meeting_id'])
    assert audit['changed_sources'] == ['second']
    with pytest.raises(ValueError, match='source changed'):
        logical_meeting_evidence(config=cfg, meeting_id=meeting['meeting_id'])


@pytest.mark.parametrize('spans', [[span(4, 2)], [span(0, 4), span(3, 8)], [span(0, 99)]])
def test_invalid_boundaries_do_not_create_meetings(tmp_path, spans):
    cfg = fixture(tmp_path)
    with pytest.raises(ValueError):
        save(cfg, 'Invalid', spans)
    c = connect(cfg.database_path)
    assert c.execute('select count(*) from logical_meetings').fetchone()[0] == 0
    c.close()
