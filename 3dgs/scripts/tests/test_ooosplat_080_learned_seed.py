import importlib.util
import json
from pathlib import Path
import sqlite3
import sys

import pytest


def test_full_reference_is_explicit_not_an_arbitrary_other_sparse_model(tmp_path):
    project=tmp_path/'project'
    full=project/'work/colmap/sparse/0'
    assert module.seed_location_allowed(full,project,'full')
    assert not module.seed_location_allowed(project/'work/colmap/sparse/1',project,'full')
    assert not module.seed_location_allowed(full,project,'main')


def test_fixed_map_is_preserved_through_mapper_triangulation_and_final_ba():
    original=['colmap','mapper','--Mapper.fix_existing_frames','0']
    finals=[['colmap','point_triangulator'],['colmap','bundle_adjuster']]
    mapper,(tri,ba)=module.frozen_reference_commands(original,finals)
    assert original[-1]=='0' and finals==[['colmap','point_triangulator'],['colmap','bundle_adjuster']]
    assert mapper[mapper.index('--Mapper.fix_existing_frames')+1]=='1'
    for flag in ['--Mapper.ba_refine_focal_length','--Mapper.ba_refine_extra_params']:
        assert mapper[mapper.index(flag)+1]=='0'
    assert not any(flag.startswith('--Mapper.abs_pose_refine') for flag in mapper)
    assert tri[tri.index('--Mapper.fix_existing_frames')+1]=='1'
    assert ba[ba.index('--BundleAdjustment.refine_rig_from_world')+1]=='0'
    assert ba[ba.index('--BundleAdjustment.refine_sensor_from_rig')+1]=='0'
    assert '--BundleAdjustment.refine_extrinsics' not in ba  # Not a 4.2 CLI option.


def test_preflight_catches_python_options_not_exposed_by_native_cli():
    help_text='  --Mapper.ba_refine_focal_length arg (=1)\n  --database_path arg\n'
    assert module.unsupported_options(['colmap','mapper','--Mapper.ba_refine_focal_length','0'],help_text)==[]
    assert module.unsupported_options(['colmap','mapper','--Mapper.abs_pose_refine_focal_length','0'],help_text)==['--Mapper.abs_pose_refine_focal_length']
    with pytest.raises(ValueError):
        module.unsupported_options(['colmap','mapper'],'unexpected diagnostic instead of help')

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('learned_seed080',DIRECTORY/'learned_seed_mapper.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_rename_original_frames_keeps_learned_image_ids_and_detector_axis():
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE images (image_id INTEGER PRIMARY KEY,name TEXT UNIQUE)')
        db.executemany('INSERT INTO images VALUES (?,?)',[(1,'alias-b'),(2,'alias-a')])
        aliases={'frame_8.jpg':'alias-a','frame_56.jpg':'alias-b'}
        assert module.rename_images(db,aliases)=={'frame_8.jpg':2,'frame_56.jpg':1}
        assert list(db.execute('SELECT * FROM images ORDER BY image_id'))==[(1,'frame_56.jpg'),(2,'frame_8.jpg')]


def test_partial_or_duplicate_alias_axis_is_not_accepted():
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE images (image_id INTEGER PRIMARY KEY,name TEXT UNIQUE)')
        db.executemany('INSERT INTO images VALUES (?,?)',[(1,'alias-b'),(2,'alias-a')])
        with pytest.raises(ValueError):
            module.rename_images(db,{'frame_8.jpg':'alias-a'})
        with pytest.raises(ValueError):
            module.rename_images(db,{'frame_8.jpg':'alias-a','frame_56.jpg':'alias-a'})


def test_native_observations_use_only_explicit_hashed_original_database(tmp_path):
    original=tmp_path/'native.db';original.write_bytes(b'original detector axis')
    learned=tmp_path/'learned.db';learned.write_bytes(b'another detector axis')
    inputs={'source_observation_database':str(original),'learned_observation_database':str(learned),
            'source_hashes':{str(original):'sha1',str(learned):'sha2'}}
    assert module.mapping_observations(inputs,True)==(original,'native_sift')
    assert module.mapping_observations(inputs,False)==(learned,'superpoint')
    del inputs['source_hashes'][str(original)]
    with pytest.raises(ValueError):
        module.mapping_observations(inputs,True)


def test_native_names_are_verified_without_any_alias_renaming():
    with sqlite3.connect(':memory:') as db:
        db.execute('CREATE TABLE images(image_id INTEGER,name TEXT)')
        db.executemany('INSERT INTO images VALUES (?,?)',[(3,'frame_a.jpg'),(9,'frame_b.jpg')])
        assert module.native_image_ids(db,['frame_b.jpg','frame_a.jpg'])=={'frame_a.jpg':3,'frame_b.jpg':9}
        with pytest.raises(ValueError):
            module.native_image_ids(db,['alias_a','alias_b'])
        with pytest.raises(ValueError):
            module.native_image_ids(db,['frame_a.jpg','frame_a.jpg','frame_b.jpg'])


def test_known_pose_seed_has_no_calibration_or_camera_updates():
    argv=module.known_pose_arguments('colmap','learned.db','original-rgb','pose-only','new-seed')
    assert argv[:2]==['colmap','point_triangulator']
    for flag,value in [('--clear_points','1'),('--refine_intrinsics','0'),
            ('--Mapper.fix_existing_frames','1'),('--Mapper.ba_refine_focal_length','0'),
            ('--Mapper.ba_refine_extra_params','0')]:
        assert argv[argv.index(flag)+1]==value


def test_completed_known_pose_seed_can_be_reused_without_reading_active_mapper_output(tmp_path,monkeypatch):
    monkeypatch.setattr(module,'EXPERIMENTS',tmp_path)
    monkeypatch.setattr(module.subprocess,'check_output',lambda *a,**kw:'InvocationID=original\n')
    root=tmp_path/'attempt'
    (root/'learned-seed').mkdir(parents=True)
    (root/'models').mkdir()
    (root/'models/partial.bin').write_bytes(b'not-a-completed-stage')
    for name in ('images.bin','cameras.bin','points3D.bin'):
        (root/'learned-seed'/name).write_bytes(b'finished-before-mapper')
    (root/'input-identity.json').write_text(json.dumps({'source_hashes':{'same-input':'same-sha'}}))
    (root/'learned-seed-identity.json').write_text(json.dumps({'all_seed_image_ids_names_cameras_and_feature_rows_verified':True}))
    (root/'splatcapture-ba-060.json').write_text(json.dumps([{'command':'point_triangulator','exit_code':0,
        'effective_arguments':['colmap','point_triangulator','--output_path',str(root/'learned-seed')]}]))
    result=module.verified_seed_checkpoint(root,'unit','original',{'same-input':'same-sha'})
    assert result['active_later_mapping_output_not_used']
    assert str(root/'models/partial.bin') not in result['source_hashes']
    assert str(root/'splatcapture-ba-060.json') not in result['source_hashes']  # Later stages append receipts.
    with pytest.raises(ValueError):
        module.verified_seed_checkpoint(root,'unit','replacement',{'same-input':'same-sha'})
    with pytest.raises(ValueError):
        module.verified_seed_checkpoint(root,'unit','original',{'different-input':'sha'})


def test_experimental_gpu_heuristic_changes_only_keypoint_size_not_geometry_or_budgets():
    original={'caspar':{'minimumKeypoints':2000000,'minimumVerifiedMatches':2000000},
        'brushProfiles':{'balanced':{'maxSplats':1000000}},'qualities':{'balanced':{'sfmMaxFeatures':8192}}}
    selected=module.experimental_ba_configuration(original,1000000)
    assert original['caspar']['minimumKeypoints']==2000000
    assert selected['caspar']=={'minimumKeypoints':1000000,'minimumVerifiedMatches':2000000}
    assert selected['brushProfiles']==original['brushProfiles'] and selected['qualities']==original['qualities']
    with pytest.raises(ValueError):
        module.experimental_ba_configuration(original,0)
