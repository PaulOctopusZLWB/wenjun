# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
from personal_context_node.anonymous_voices import synchronize_anonymous_voices, anonymous_voice_inventory
from test_attribution_skips import fixture


def sync(cfg, groups):
    return synchronize_anonymous_voices(config=cfg, groups=[{'group_id': k, 'voices': []} for k in groups], members=groups)


def test_new_recording_extends_same_voice_handle(tmp_path):
    cfg = fixture(tmp_path)
    first = sync(cfg, {'g1': ['a', 'b', 'c']})[0]
    second = sync(cfg, {'g2': ['a', 'b', 'c', 'd', 'e']})[0]
    assert second['entity_id'] == first['entity_id']
    assert second['display_label'] == first['display_label']
    assert second['entity_revision_id'] != first['entity_revision_id']
    assert sync(cfg, {'g2': ['a', 'b', 'c', 'd', 'e']})[0]['entity_revision_id'] == second['entity_revision_id']


def test_merged_clusters_do_not_silently_merge_prior_entities(tmp_path):
    cfg = fixture(tmp_path)
    first = sync(cfg, {'a': ['1', '2'], 'b': ['3', '4']})
    merged = sync(cfg, {'combined': ['1', '2', '3', '4']})[0]
    assert merged['entity_id'] not in {x['entity_id'] for x in first}
    assert merged['requires_regrouping_review']
    again = sync(cfg, {'combined': ['1', '2', '3', '4']})[0]
    assert again['entity_id'] == merged['entity_id']
    assert again['entity_revision_id'] == merged['entity_revision_id']
    assert again['requires_regrouping_review']


def test_split_cluster_does_not_reuse_one_identity_for_both_halves(tmp_path):
    cfg = fixture(tmp_path)
    old = sync(cfg, {'whole': ['1', '2', '3', '4']})[0]
    split = sync(cfg, {'a': ['1', '2'], 'b': ['3', '4']})
    assert len({g['entity_id'] for g in split}) == 2
    assert all(g['entity_id'] != old['entity_id'] for g in split)
    assert any(e['state'] == 'replaced_by_regrouping' for e in anonymous_voice_inventory(config=cfg))


def test_partial_merge_still_requires_review(tmp_path):
    cfg = fixture(tmp_path)
    previous = sync(cfg, {'a': ['1', '2', '3', '4', '5'], 'b': ['6', '7', '8', '9', '10']})
    current = sync(cfg, {'mixed': ['1', '2', '3', '4', '5', '6'], 'rest': ['7', '8', '9', '10']})
    merged = next(g for g in current if g['group_id'] == 'mixed')
    assert merged['requires_regrouping_review']
    assert merged['entity_id'] not in {g['entity_id'] for g in previous}
    assert next(g for g in current if g['group_id'] == 'rest')['entity_id'] == previous[1]['entity_id']


def test_temporary_missing_inventory_does_not_create_new_handle_on_return(tmp_path):
    cfg = fixture(tmp_path)
    old = sync(cfg, {'a': ['1', '2']})[0]
    sync(cfg, {})
    returned = sync(cfg, {'a': ['1', '2']})[0]
    assert returned['entity_id'] == old['entity_id']
    assert anonymous_voice_inventory(config=cfg)[0]['state'] == 'unresolved'
