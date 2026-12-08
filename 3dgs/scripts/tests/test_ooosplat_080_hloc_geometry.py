import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pytest

DIRECTORY=Path(__file__).parents[1]/'experiments/ooosplat080'
sys.path.insert(0,str(DIRECTORY))
spec=importlib.util.spec_from_file_location('hloc_geometry080',DIRECTORY/'compare_hloc_geometry.py')
module=importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_raw_observations_are_unprojected_with_actual_distortion_not_ignored():
    class Camera:
        def cam_from_img(self,raw):
            return raw*.001
    k=np.array([[500.,0.,320.],[0.,500.,180.],[0.,0.,1.]])
    pixels=module.virtual_pixels(Camera(),np.array([[100.,20.]]),k)
    assert np.allclose(pixels,[[370.,190.]])


def test_unknown_or_small_support_pairs_do_not_count_as_zero_error_success():
    rows=[{'before':{'median_px':0.,'count':19}},
          {'before':{'median_px':None,'count':0}},
          {'before':{'median_px':30.,'count':30}}]
    report=module.summary(rows,'before')
    assert report['count']==1 and report['median_px']==30.
    assert report['review_pairs_gt_10_px']==1
    assert report['not_a_training_acceptance_gate']


def test_watcher_follows_only_original_invocation_and_accepts_its_completed_handle():
    assert module.terminal_state({'ActiveState':'active','InvocationID':'original'},'original',False)==(False,True)
    assert module.terminal_state({'ActiveState':'inactive','MainPID':'0','Result':'success','InvocationID':''},'original',True)==(True,True)
    with pytest.raises(ValueError):
        module.terminal_state({'ActiveState':'active','InvocationID':'replacement'},'original',True)
    with pytest.raises(ValueError):
        module.terminal_state({'ActiveState':'inactive','MainPID':'0','Result':'success'},'original',False)
    with pytest.raises(RuntimeError):
        module.terminal_state({'ActiveState':'failed','MainPID':'0','Result':'exit-code'},'original',True)


def test_reused_feature_db_never_implicitly_becomes_independent_sift_observation_db():
    source='/original/native/database.db'
    learned='/learned/new/database.db'
    inputs={'source_hashes':{source:'a',learned:'b'},'source_observation_database':source}
    assert module.observation_database(inputs)==Path(source)
    with pytest.raises(ValueError):
        module.observation_database({'source_hashes':inputs['source_hashes']})
    with pytest.raises(ValueError):
        module.observation_database({**inputs,'source_observation_database':'/unhashed/database.db'})


def test_legacy_observation_context_binds_actual_completed_job_and_project(tmp_path):
    job=tmp_path/'completed-job'
    project=job/'project'
    images=project/'work/colmap_frames'
    images.mkdir(parents=True)
    receipt=tmp_path/'actual-completion.json'
    receipt.write_text(json.dumps({'job':str(job),'summary':{'registered_images':847,
        'main_first_receipts':[{'image_path':str(images)}]}}))
    inputs={'source_completion':str(receipt),'source_hashes':{str(receipt):'already_verified'},
            'observation_project_path':str(project)}
    assert module.observation_context(inputs,job.resolve())==(project.resolve(),847)
    with pytest.raises(ValueError):
        module.observation_context({**inputs,'source_hashes':{}},job.resolve())
