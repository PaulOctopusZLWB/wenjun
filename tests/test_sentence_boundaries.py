# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from personal_context_node.sentence_boundaries import refine_sentence


def test_silence_is_not_merged_into_a_single_speaker_sample():
    parts = refine_sentence({"text":"你好，我们开始。", "_tokens":["你","好","我","们","开","始"],
        "timestamp":[[0,150],[150,350],[180000,180150],[180150,180350],[180350,180550],[180550,180800]],
        "start":0,"end":180800,"spk":2})
    assert [p['text'] for p in parts]==['你好，','我们开始。']
    assert [(p['start'],p['end']) for p in parts]==[(0,350),(180000,180800)]
    assert all(p['spk']==2 for p in parts)  # anonymous local label, never a real identity


def test_token_boundaries_preserve_english_words_and_punctuation():
    parts=refine_sentence({'text':'调用 TPT API，现在开始。','_tokens':['调','用','TPT','API','现','在','开','始'],
       'timestamp':[[0,100],[100,200],[200,600],[600,1000],[9000,9200],[9200,9300],[9300,9400],[9400,9600]]})
    assert [p['text'] for p in parts]==['调用 TPT API，','现在开始。']


def test_long_turn_splits_at_words_without_losing_text():
    tokens=list('一二三四五六七八九十')
    parts=refine_sentence({'text':''.join(tokens)+'。','_tokens':tokens,
        'timestamp':[[i*1000,i*1000+800] for i in range(10)]},max_span_ms=3500)
    assert ''.join(p['text'] for p in parts)==''.join(tokens)+'。'
    assert all(p['end']-p['start']<=3500 for p in parts)


def test_unalignable_or_invalid_timestamps_keep_original_evidence():
    sentence={'text':'这段文字不能乱切。','timestamp':[[0,200],[9000,9200]],'start':0,'end':9200}
    result=refine_sentence(sentence)
    assert len(result)==1 and result[0]['text']==sentence['text']
    assert 'quality:unaligned_token_text' in result[0]['tags']
    bad=refine_sentence({'text':'你','_tokens':['你'],'timestamp':[[300,100]]})
    assert bad[0]['text']=='你' and 'quality:invalid_token_timestamps' in bad[0]['tags']
