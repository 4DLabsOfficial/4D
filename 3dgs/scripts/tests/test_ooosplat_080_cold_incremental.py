import importlib.util
from pathlib import Path
import sys

import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('cold_incremental080',DIRECTORY/'cold_incremental_mapper.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def test_official_incremental_map_has_no_pose_seed_or_hidden_new_features():
    command=module.cold_mapper_arguments('colmap','same-db','same-images','new-models')
    assert command[:2]==['colmap','mapper']
    assert '--input_path' not in command and 'NO_POSE_SEED' not in command
    assert command[command.index('--Mapper.random_seed')+1]=='42'
    assert command[command.index('--Mapper.ba_global_function_tolerance')+1]=='0.000001'
    assert command[command.index('--database_path')+1]=='same-db'
    assert command[command.index('--image_path')+1]=='same-images'


def test_requires_completed_native_not_implicitly_learned_feature_map():
    module.check_source_records({'production_identity_unchanged':True},{'mapping_feature_family':'native_sift','input_images':1200})
    with pytest.raises(ValueError):
        module.check_source_records({'production_identity_unchanged':False},{'mapping_feature_family':'native_sift','input_images':1200})
    with pytest.raises(ValueError):
        module.check_source_records({'production_identity_unchanged':True},{'mapping_feature_family':'superpoint','input_images':1200})


def test_no_quality_claim_is_inferred_from_registration_count():
    module.check_source_records({'production_identity_unchanged':True},{'mapping_feature_family':'native_sift','input_images':2})
    with pytest.raises(ValueError):
        module.check_source_records({'production_identity_unchanged':True},{'mapping_feature_family':'native_sift','input_images':1})


def test_absolute_pose_priors_cannot_silently_enter_the_no_seed_control():
    module.assert_no_absolute_pose_prior({'pose_priors':{'rows':0}})
    for snapshot in ({},{'pose_priors':{'rows':1}},{'pose_priors':{}}):
        with pytest.raises(ValueError):
            module.assert_no_absolute_pose_prior(snapshot)
