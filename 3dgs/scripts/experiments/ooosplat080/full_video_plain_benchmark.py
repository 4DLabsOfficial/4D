"""Complete plain benchmark after a fresh original-MP4 preparation stage.

Waits for one exact active preparation invocation; never replays it. All
intermediate RGB/main maps/matches used here come ONLY from that same fresh
run. Only the original algorithm's Brush argv recipe is copied for control.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from artifact_io import digest,save
from compare_hloc_geometry import wait_for_source
from hloc_training_benchmark import original_brush_arguments
from refinement_benchmark import EXPERIMENTS,production_identity,status,execute

CODE=Path(__file__).resolve().parent


def main():
    p=argparse.ArgumentParser(description=__doc__)
    for key in ['source','output','runtime-repo']:
        p.add_argument('--'+key,type=Path,required=True)
    p.add_argument('--preparation-unit',required=True)
    p.add_argument('--preparation-invocation',required=True)
    p.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    a=p.parse_args()
    root,source=a.output.resolve(),a.source.resolve(strict=True)
    if root.parent!=EXPERIMENTS or root.exists() or source.parent!=EXPERIMENTS or os.environ.get('CUDA_VISIBLE_DEVICES')!=str(a.gpu):
        raise ValueError('Use one NEW private full-video continuation and the same owned GPU')
    root.mkdir()
    before=production_identity()
    save(root/'intent.json',{'time':time.time(),'fresh_video_source':str(source),'gpu':a.gpu,
        'preparation_unit':a.preparation_unit,'preparation_invocation':a.preparation_invocation,
        'old_selected_images_features_cameras_maps_or_models_reused':False,'production_before':before})
    features,geometry,training=[EXPERIMENTS/(root.name+'_'+suffix) for suffix in ['features','geometry','training']]
    env=os.environ.copy()
    try:
        status(root,'waiting-for-same-run-fresh-video-preparation')
        wait_for_source(a.preparation_unit,a.preparation_invocation,timeout=18000)
        preparation=json.loads((source/'complete-native-preparation.json').read_text())
        source_intent=json.loads((source/'intent.json').read_text())
        if preparation['intermediate_caches_reused'] or not preparation['production_identity_unchanged']:
            raise ValueError('Preparation must be a fresh raw-video run')
        original=Path(source_intent['original_online_job']).resolve(strict=True)
        old_native=json.loads((original/'ooosplat-result.json').read_text())
        old_project=Path(old_native['projectPath'])
        log=old_project/'logs/brush.log'
        # Arguments are a recipe, not optimized parameters, RGB or model data.
        save(source/'plain-training-recipe.json',{'kind':'algorithm-arguments-only-no-model-or-calibration',
            'arguments':original_brush_arguments(log),'input_dataset_argument':str(old_project/'work/brush/dataset'),
            'recipe_origin_log_sha256':digest(log),'iterations':15000,'max_splats':1000000,'max_resolution':1920})
        timings={}
        timings['fresh_learned_observations']=execute(root,'fresh-learned-observations',[
            sys.executable,str(CODE/'production_control_benchmark.py'),'prepare-fresh',str(source),str(features),str(a.gpu)],env,10800)
        feature_receipt=json.loads((features/'complete.json').read_text())
        timings['plain_geometry']=execute(root,'plain-geometry',[sys.executable,str(CODE/'learned_seed_mapper.py'),
            '--source',str(features),'--seed-model',feature_receipt['seed_model'],'--runtime-repo',str(a.runtime_repo),
            '--output',str(geometry),'--gpu',str(a.gpu),'--mapper-function-tolerance','0.000001',
            '--experimental-caspar-min-keypoints','1000000','--reverify-calibration','--post-ba-cleanup',
            '--verification-seed','42','--allow-official-cpu-ba'],env,14400)
        evidence=geometry/'postflight-common-observations-v1.json'
        timings['fresh_geometry_audit']=execute(root,'fresh-geometry-audit',[
            sys.executable,str(CODE/'compare_hloc_geometry.py'),'--source',str(source),
            '--source-model',feature_receipt['seed_model'],'--new',str(geometry),'--output',str(evidence)],env,3600)
        timings['training_and_exports']=execute(root,'training-and-exports',[
            sys.executable,str(CODE/'hloc_training_benchmark.py'),'--source',str(source),'--geometry',str(geometry),
            '--geometry-evidence',str(evidence),'--runtime-repo',str(a.runtime_repo),'--output',str(training),
            '--gpu',str(a.gpu)],env,14400)
        trained=json.loads((training/'complete.json').read_text())
        feature_done=json.loads((features/'complete.json').read_text())
        geometry_done=json.loads((geometry/'complete.json').read_text())
        later_queue=sum(record['queue_seconds'] for record in [feature_done,geometry_done,trained])
        elapsed=preparation['elapsed_active_seconds']+sum(timings.values())
        save(root/'complete.json',{'time':time.time(),'source':str(source),'original_online_job':str(original),
            'fresh_video_pipeline':True,'intermediate_caches_reused':False,'phase_seconds':timings,
            'fresh_native_preparation_phase_seconds':preparation['phase_seconds'],
            'preparation_queue_seconds':preparation['queue_seconds'],
            'sum_fresh_stage_wall_seconds':elapsed,'elapsed_seconds_excluding_queue':elapsed-later_queue,
            'all_queue_seconds':preparation['queue_seconds']+later_queue,
            'features':str(features),'geometry':str(geometry),'training':str(training),'artifacts':trained['artifacts'],
            'production_identity_unchanged':before==production_identity(),'platform_mutated':False,
            'visual_quality_accepted':None})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':main()
