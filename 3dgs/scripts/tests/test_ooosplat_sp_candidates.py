from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).parents[1]))
from ooosplat_sp_candidates import anchor_pairs,main_selection,parse_retrieval,temporal_pairs


def test_parser_binds_native_candidates_to_their_actual_query():
    lines=['I Querying for image frame_001.jpg [1/2]',
           'I image_id=5, image_name=frame_020.jpg, score=0.8',
           'I image_id=1, image_name=frame_001.jpg, score=1.0',
           'I Querying for image frame_020.jpg [2/2]',
           'I image_id=1, image_name=frame_001.jpg, score=0.8']
    pairs,observed=parse_retrieval(lines,['frame_001.jpg','frame_020.jpg'])
    assert pairs=={('frame_001.jpg','frame_020.jpg')}
    assert observed=={'frame_001.jpg','frame_020.jpg'}


@pytest.mark.parametrize('lines',[
    ['image_name=a, score=0.1'],
    ['Querying for image unknown [1/1]'],
    ['Querying for image a [1/1]','image_name=other, score=0.4'],
])
def test_unknown_or_unbound_native_results_are_not_silent_local_fallback(lines):
    with pytest.raises(ValueError):parse_retrieval(lines,['a','b'])


def test_temporal_pairs_keep_full_sequence_and_both_main_sides():
    names=[f'frame_{i:03}.jpg' for i in range(100)]
    main={names[i] for i in [0,20,40,60,80,99]}
    pairs=temporal_pairs(names,main)
    assert tuple(sorted((names[50],names[20]))) in pairs
    assert tuple(sorted((names[50],names[80]))) in pairs
    assert (names[50],names[51]) in pairs
    assert (names[50],names[58]) in pairs
    assert all(a!=b and a in names and b in names for a,b in pairs)
    assert set(x for pair in pairs for x in pair)==set(names)


def test_duplicate_inputs_cannot_lose_their_original_order():
    with pytest.raises(ValueError):temporal_pairs(['a','a'],{'a'})
    with pytest.raises(ValueError):temporal_pairs(['a','b'],{'other'})


@pytest.mark.parametrize('count',[351,499,500])
def test_adaptive_main_map_budget_is_a_ceiling(count):
    names=[f'frame_{i:04}.png' for i in range(1039)]
    actual=names[:count]
    selection=main_selection({'status':'complete','selected_files':actual},names)
    assert selection==set(actual)
    assert set(names)-selection <= {name for pair in temporal_pairs(names,selection) for name in pair}


def test_bad_main_map_manifests_cannot_enter_candidate_retrieval():
    names=[f'frame_{i:04}.png' for i in range(1039)]
    for status,selected in [('running',names[:351]),('complete',names[:501]),
                            ('complete',names[:1]),('complete',[names[0],names[0]]),
                            ('complete',[names[0],'external.png'])]:
        with pytest.raises(ValueError):
            main_selection({'status':status,'selected_files':selected},names)


def test_no_sift_skip_when_experimental_profile_absent():
    source=(Path(__file__).parents[1]/'ooosplat_main_first.py').read_text()
    assert 'if candidate_profile:' in source
    assert 'replacement_candidate_profile' in source
    assert 'native_run([binary, *policy["sequential_arguments"]], database)' in source


def test_auxiliary_sift_links_are_only_query_to_main_not_all_video_pairs():
    names=[f'frame_{i:04}.jpg' for i in range(1200)]
    main=set(names[::3])
    pairs=anchor_pairs(names,main)
    assert len(pairs)<=4*(len(names)-len(main))
    assert all((a in main) != (b in main) for a,b in pairs)
    assert set(names)-main <= {v for pair in pairs for v in pair}
    assert pairs <= temporal_pairs(names,main)


def test_auxiliary_links_require_the_same_real_input_inventory():
    with pytest.raises(ValueError):anchor_pairs(['a','b'],set())
    with pytest.raises(ValueError):anchor_pairs(['a','a'],{'a'})
    with pytest.raises(ValueError):anchor_pairs(['a','b'],{'c'})


def test_auxiliary_sift_matching_happens_after_sp_geometry_before_native_cache():
    source=(Path(__file__).parents[1]/'ooosplat_plain_sfm_worker.py').read_text()
    assert source.index("ba('global-ba'") < source.index('links=cache_links(')
    assert source.index('links=cache_links(') < source.index("cache_db=root/'recapture.db'")
