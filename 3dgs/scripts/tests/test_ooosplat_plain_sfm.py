import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

import pytest

DIRECTORY=Path(__file__).parents[1]
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('ordinary_sfm',DIRECTORY/'ooosplat_plain_sfm.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def environment():
    return {module.VARIABLE:module.PROFILE,module.INPUT_VARIABLE:'video',
            'OOOSPLAT_COLMAP_BACKEND':'ooosplat-060','GPU':'2','CUDA_VISIBLE_DEVICES':'2'}


def prepared(tmp_path,count):
    root=tmp_path/'colmap';root.mkdir()
    database=root/'database.db'
    with sqlite3.connect(database) as db:
        db.execute('CREATE TABLE images(image_id INTEGER,name TEXT)')
        db.executemany('INSERT INTO images VALUES (?,?)',[(i+1,f'frame-{i:04d}.jpg') for i in range(count)])
    images=tmp_path/'frames';images.mkdir()
    return database,['mapper','--database_path',str(database),'--image_path',str(images),'--output_path',str(root/'sparse')]


def test_absent_profile_leaves_inflight_and_other_branches_unchanged():
    assert module.configuration({}) is None
    assert module.plan(['mapper'],{}) is None
    assert module.configure_environment({},video=True) is None


def test_explicit_internal_profile_uses_tested_control_options():
    config=module.configuration(environment())
    assert config['feature_family']=='superpoint' and config['matcher']=='lightglue'
    assert config['degensac'] is False and config['research_only_weights']
    assert config['mapper_global_function_tolerance']==1e-6
    with pytest.raises(ValueError):module.configuration({module.VARIABLE:'wrong'})


def test_photo_and_native_recapture_never_enter_ordinary_video_sfm(tmp_path):
    _,args=prepared(tmp_path,2)
    env=environment();module.configure_environment(env,video=False)
    assert module.plan(args,env) is None
    assert module.plan(args+['--input_path','existing-source'],environment()) is None
    assert module.plan(['mapper','--help'],environment()) is None
    assert 'SPLAT_PLAIN_SPEED_PROFILE' not in env


def test_speed_policy_is_explicitly_bound_to_the_actual_video_child():
    env=environment();module.configure_environment(env,video=True)
    assert env['SPLAT_PLAIN_SPEED_PROFILE']=='main-gpu-single-verification-v1'


def test_best_n_photos_share_the_sfm_after_exhaustive_matching(tmp_path):
    _,args=prepared(tmp_path,25)
    env=environment()
    module.configure_environment(env,video=False,photos=True)
    assert env[module.INPUT_VARIABLE]=='images' and module.shared_route(env)
    matcher=['exhaustive_matcher','--database_path','db','--FeatureMatching.use_gpu','1']
    assert module.shared_matching_arguments(matcher,env,{'prepared_images':500,'threshold':500}) == matcher
    assert module.shared_matching_arguments(matcher,env,{'prepared_images':501,'threshold':500}) == [
        'sequential_matcher',*matcher[1:],'--SequentialMatching.overlap','10']
    assert module.shared_matching_arguments(matcher,environment(),{'prepared_images':501,'threshold':500})==matcher
    assert module.plan(args,env) is None
    assert module.plan(args+['--input_path','existing-source'],env) is None


def test_small_video_switches_from_sequential_to_exhaustive():
    env=environment()
    args=['sequential_matcher','--database_path','db','--SequentialMatching.overlap','10',
          '--SequentialMatching.loop_detection=1','--FeatureMatching.use_gpu','1']
    assert module.shared_matching_arguments(args,env,{'prepared_images':500,'threshold':500}) == [
        'exhaustive_matcher','--database_path','db','--FeatureMatching.use_gpu','1']
    assert module.shared_matching_arguments(args,env,{'prepared_images':501,'threshold':500}) == args
    assert module.shared_matching_arguments(args,env,None) == args
    assert module.shared_matching_arguments(['sequential_matcher','-h'],env,
        {'prepared_images':500,'threshold':500}) == ['sequential_matcher','-h']


def test_pipeline_binds_native_backend_before_validating_ordinary_profile():
    source=(DIRECTORY/'ooosplat_pipeline.py').read_text()
    assert source.index('env[BACKEND_VARIABLE] = BACKEND_060')<source.index('plain_profile=configure_plain(')


@pytest.mark.parametrize('count',[12,90,499,500])
@pytest.mark.parametrize('photos',[False,True])
def test_small_inputs_use_native_map_without_learned_continuation(tmp_path,count,photos):
    _,args=prepared(tmp_path,count)
    env=environment()
    module.configure_environment(env,video=not photos,photos=photos)
    assert module.continuation_image_count(args,env) is None
    assert module.plan(args,env) is None


def test_large_video_requires_actual_completed_same_job_seed(tmp_path):
    database,args=prepared(tmp_path,501)
    with pytest.raises(ValueError,match='main-first'):module.plan(args,environment())
    env=environment();env['OOOSPLAT_MAIN_MAP_MATCHING_PROFILE']='exhaustive-then-sequential-v1'
    root=database.parent/'splatcapture-main-first';root.mkdir()
    (root/'receipt.json').write_text(json.dumps({'status':'complete','database_path':str(database)}))
    assert module.plan(args,env)['main_map_receipt']==str(root/'receipt.json')
    (root/'receipt.json').write_text(json.dumps({'status':'running','database_path':str(database)}))
    with pytest.raises(ValueError):module.plan(args,env)


def test_large_selected_photos_require_the_same_completed_main_first_seed(tmp_path):
    database,args=prepared(tmp_path,1200)
    env=environment()
    module.configure_environment(env,video=False,photos=True)
    env['OOOSPLAT_MAIN_MAP_MATCHING_PROFILE']='exhaustive-then-sequential-v1'
    with pytest.raises(FileNotFoundError):
        module.plan(args,env)
    root=database.parent/'splatcapture-main-first';root.mkdir()
    (root/'receipt.json').write_text(json.dumps({'status':'complete','database_path':str(database)}))
    result=module.plan(args,env)
    assert result['main_map_receipt']==str(root/'receipt.json')
    assert result['input_kind']=='images' and result['prepared_images']==1200
    assert result['photo_per_image_intrinsics'] is False
    env['OOOSPLAT_MULTICAMERA_PROFILE']='per-image-v1'
    assert module.plan(args,env)['photo_per_image_intrinsics'] is True


@pytest.mark.parametrize('gpu',['8','-1','0,1'])
def test_forbidden_or_multi_card_selector_cannot_reenter(tmp_path,gpu):
    _,args=prepared(tmp_path,501);env=environment();env['GPU']=gpu;env['CUDA_VISIBLE_DEVICES']=gpu
    with pytest.raises(ValueError):module.plan(args,env)


def test_nonempty_models_never_overwritten(tmp_path):
    database,args=prepared(tmp_path,501)
    output=database.parent/'sparse';output.mkdir();(output/'images.bin').write_bytes(b'keep')
    with pytest.raises(ValueError,match='overwrite'):module.plan(args,environment())


def test_progress_only_tracks_real_phase_events_not_time_or_queue(tmp_path):
    assert module.progress_message('unrelated log',tmp_path) is None
    first=module.progress_message(module.PHASE_MARKER+'features',tmp_path)
    last=module.progress_message(module.PHASE_MARKER+'complete',tmp_path)
    assert first[0]<last[0]==100
