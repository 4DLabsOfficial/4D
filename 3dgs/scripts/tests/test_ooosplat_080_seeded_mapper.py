import importlib.util
import json
from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('seeded_mapper080',DIRECTORY/'seeded_mapper_benchmark.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_continue_all_database_frames_with_real_mapper_and_unfixed_main_seed():
    argv=module.command_options('colmap','full.db','all-images','copied-seed','new-models')
    assert argv[:2]==['colmap','mapper']
    assert argv[argv.index('--input_path')+1]=='copied-seed'
    assert argv[argv.index('--Mapper.fix_existing_frames')+1]=='0'
    assert argv[argv.index('--Mapper.ba_global_function_tolerance')+1]=='0.0'
    assert argv[argv.index('--Mapper.random_seed')+1]=='42'
    assert not any('image_list' in x for x in argv)
    assert 'image_registrator' not in argv


def test_final_tri_and_ba_preserve_control_quality_options():
    tri,ba=module.final_commands('colmap','db','images','expanded','tri','ba')
    assert tri[tri.index('--clear_points')+1]=='1'
    assert tri[tri.index('--refine_intrinsics')+1]=='0'
    assert tri[tri.index('--Mapper.tri_ignore_two_view_tracks')+1]=='1'
    assert ba[ba.index('--BundleAdjustmentCeres.function_tolerance')+1]=='0.0'
    assert not any('CASPAR' in x or 'CERES' in x for x in tri+ba)  # Existing official selector chooses them.


def test_same_count_seed_with_different_feature_axis_is_not_accepted():
    xy=np.array([[1.5,2.5],[3.5,4.5]],dtype='<f4')
    image=SimpleNamespace(name='frame_0000000008.jpg',camera_id=1,
        points2D=[SimpleNamespace(xy=x.copy()) for x in xy])
    seed=SimpleNamespace(images={7:image},num_reg_images=lambda:1)
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE images (image_id INTEGER,name TEXT,camera_id INTEGER)')
        db.execute('CREATE TABLE keypoints (image_id INTEGER,rows INTEGER,cols INTEGER,data BLOB)')
        db.execute('INSERT INTO images VALUES (7,?,1)',(image.name,))
        db.execute('INSERT INTO keypoints VALUES (7,2,2,?)',(xy.tobytes(),))
        assert module.seed_feature_identity(seed,db)['seed_registered_images']==1
        image.points2D[0].xy+=1
        with pytest.raises(ValueError):
            module.seed_feature_identity(seed,db)


def test_native_alias_mapping_uses_actual_original_paths_not_ordinal_zip(tmp_path):
    reference=tmp_path/'reference'
    (reference/'inputs').mkdir(parents=True)
    (reference/'job').mkdir()
    project=reference/'project'
    project.mkdir()
    def write(path,value):
        path.write_text(json.dumps(value))
    write(reference/'native-result.json',{'projectPath':str(project)})
    write(reference/'inputs/frame-inventory.json',[
        {'name':'frame_0000000008.jpg','source_frame_index':8,'sha256':'a'},
        {'name':'frame_0000000056.jpg','source_frame_index':56,'sha256':'b'}])
    write(reference/'inputs/selection-plan.json',{'selected_source_indices':[8,56],'source_sha256':'video'})
    write(reference/'job/cameras.json',{'frame_timestamps':{'alias-a':2.,'alias-z':1.},'duration':3.})
    write(project/'state.json',{'inputs':{'sources':[{'id':'video-frames','names':['alias-a','alias-z'],
        'originals':['/raw/frame_0000000056.jpg','/raw/frame_0000000008.jpg']}]}})
    inventory,times,sha,duration,_,_=module.frame_reference(reference,None)
    assert list(inventory)==['frame_0000000008.jpg','frame_0000000056.jpg']
    assert times=={'frame_0000000056.jpg':2.,'frame_0000000008.jpg':1.}
    assert sha=='video' and duration==3.


def test_official_continued_model_can_be_directly_at_output_root(tmp_path):
    numbered=tmp_path/'0'
    numbered.mkdir()
    for directory in (tmp_path,numbered):
        for name in ('cameras.bin','images.bin','points3D.bin'):
            (directory/name).write_bytes(b'actual-model')
    assert module.model_directories(tmp_path)==[tmp_path,numbered]


def test_partial_model_is_not_accepted_by_output_layout_adapter(tmp_path):
    (tmp_path/'cameras.bin').write_bytes(b'not-complete')
    assert module.model_directories(tmp_path)==[]


def test_active_or_replaced_mapper_cannot_be_recovered(monkeypatch,tmp_path):
    monkeypatch.setattr(module,'EXPERIMENTS',tmp_path)
    monkeypatch.setattr(module.subprocess,'check_output',lambda *args,**kwargs:'MainPID=42\nActiveState=active\nInvocationID=original\n')
    with pytest.raises(ValueError):
        module.completed_mapper(tmp_path/'attempt','unit','original',{},tmp_path/'source')
    monkeypatch.setattr(module.subprocess,'check_output',lambda *args,**kwargs:'MainPID=0\nActiveState=failed\nInvocationID=replacement\n')
    with pytest.raises(ValueError,match='Do not read or replay'):
        module.completed_mapper(tmp_path/'attempt','unit','original',{},tmp_path/'source')


def test_only_explicit_experimental_config_can_reach_ba_child_environment(monkeypatch,tmp_path):
    monkeypatch.setenv('OOOSPLAT_PIPELINE_CONFIG','/unrelated-config')
    environment=module.ba_environment(tmp_path,tmp_path/'runtime',3)
    assert 'OOOSPLAT_PIPELINE_CONFIG' not in environment
    configured=module.ba_environment(tmp_path,tmp_path/'runtime',3,tmp_path/'explicit.json')
    assert configured['OOOSPLAT_PIPELINE_CONFIG']==str(tmp_path/'explicit.json')
    assert configured['CUDA_VISIBLE_DEVICES']==configured['GPU']=='3'


def test_gpu_failure_disable_survives_separate_phase_children(tmp_path,monkeypatch):
    request=tmp_path/'request.json'
    database=tmp_path/'database.db'
    request.write_text(json.dumps({'runtime_repo':str(tmp_path),'database':str(database),
        'command':['colmap','bundle_adjuster']}))
    (tmp_path/'splatcapture-ba-060.json').write_text(json.dumps([{'physical_gpu':3,'retried_ceres':True}]))
    calls=[]
    backend=SimpleNamespace(DISABLED={},configuration=lambda env:{'binary':'/pinned/colmap'},
        run=lambda argv,db:calls.append((argv,db)))
    monkeypatch.setitem(sys.modules,'ooosplat_060_ba',backend)
    monkeypatch.setattr(sys,'argv',['controller','run-ba',str(request)])
    monkeypatch.setenv('GPU','3')
    module.run_ba_cli()
    assert '/pinned/colmap:3' in backend.DISABLED
    assert calls==[(['colmap','bundle_adjuster'],database)]
