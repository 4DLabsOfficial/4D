"""Same-budget Brush/PLY/SOG/full-video benchmark of completed HLOC geometry.

New geometry must have a completed independent observation receipt. This is
NOT an automatic quality gate or a production route. Use upstream COLMAP
paired undistortion with the NEW calibration; never paste old pinhole K onto
old undistorted RGB when the new calibration differs. Raw video/frame inputs
are identical; calibrated training pixels may necessarily differ.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import sys
import time

from artifact_io import digest,save
from compare_hloc_geometry import observation_context
from refinement_benchmark import EXPERIMENTS,brush_arguments,child_environment,execute,lease,production_identity,status

CODE=Path(__file__).resolve().parent


def allowed_control_source(source, inputs):
    if source.is_relative_to(EXPERIMENTS):
        return True
    jobs=Path('/data1/3dgs/3dgs_app/jobs')
    # Actual completed production controls are READ ONLY inputs. A hashed
    # receipt must identify this exact job/project; outputs remain private.
    if source.parent!=jobs or len(source.name)!=32 or any(c not in '0123456789abcdef' for c in source.name):
        return False
    if 'source_completion' not in inputs:
        return False
    project,_=observation_context(inputs,source)
    receipt=json.loads(Path(inputs['source_completion']).read_text())
    return (project.is_relative_to(source) and receipt.get('completed_control_read_only') is True
        and receipt.get('native')==json.loads((source/'ooosplat-result.json').read_text()))


def original_brush_arguments(path):
    """Read the native control's real argv header, preserving values with spaces."""
    with path.open() as stream:
        executable=next(stream).rstrip('\n')
        if not executable.startswith('executable: ') or next(stream).strip()!='arguments:':
            raise ValueError('Missing authoritative native Brush argument header')
        arguments=[]
        for line in stream:
            if not line.startswith('  '):
                break
            arguments.append(line[2:].rstrip('\n'))
    if not arguments:
        raise ValueError('Native Brush argv is empty')
    return arguments


def undistort_arguments(binary,images,model,dataset):
    if dataset.exists():
        raise FileExistsError('Never overwrite a calibrated dataset')
    return [str(binary),'image_undistorter','--image_path',str(images),'--input_path',str(model),
        '--output_path',str(dataset),'--output_type','COLMAP','--copy_policy','copy',
        '--max_image_size','1920','--num_threads','8']


def checked_evidence(evidence,model):
    if not evidence.get('maps_unchanged') or not evidence.get('source_images_and_database_unchanged'):
        raise ValueError('Independent geometry audit did not bind unchanged source data')
    if Path(evidence['new_model']).resolve()!=model.resolve():
        raise ValueError('Geometry evidence refers to another model')
    paths={str(p.resolve()):digest(p) for p in model.glob('*.bin')}
    required={'images.bin','cameras.bin','points3D.bin'}
    if not required<={Path(p).name for p in paths} or any(evidence['model_hashes'].get(p)!=sha for p,sha in paths.items()):
        raise ValueError('The audited geometry changed before training')
    return paths


def paired_geometry_audit(raw,paired):
    import numpy as np
    before={image.name:image for image in raw.images.values()}
    after={image.name:image for image in paired.images.values()}
    if set(before)!=set(after):
        raise ValueError('Paired undistortion changed registered camera identities')
    pose_error=0.
    for name,image in before.items():
        other=after[name]
        delta=float(np.max(abs(image.cam_from_world().matrix()-other.cam_from_world().matrix())))
        if not np.isfinite(delta) or delta>1e-9:
            raise ValueError('Paired undistortion moved an existing pose')
        pose_error=max(pose_error,delta)
    if not set(paired.points3D)<=set(raw.points3D):
        raise ValueError('Paired undistortion created unexpected 3D landmark IDs')
    point_error=0.
    for identifier,point in paired.points3D.items():
        delta=float(np.max(abs(point.xyz-raw.points3D[identifier].xyz)))
        if not np.isfinite(delta) or delta>1e-9:
            raise ValueError('Paired undistortion changed 3D geometry')
        point_error=max(point_error,delta)
    for camera in paired.cameras.values():
        if camera.model_name not in {'PINHOLE','SIMPLE_PINHOLE'} or not np.isfinite(camera.params).all():
            raise ValueError('Expected actual paired finite pinhole calibration')
    return {'registered_camera_identities_preserved':True,'registered_images':len(after),
        'max_pose_matrix_error':pose_error,'max_landmark_coordinate_error':point_error,
        'raw_point_count':len(raw.points3D),'paired_point_count':len(paired.points3D),
        'point_removal_if_any_is_official_pixel_domain_conversion':True,
        'actual_new_calibration_used':True}


def audit_pair_cli():
    import pycolmap
    parser=argparse.ArgumentParser()
    parser.add_argument('raw',type=Path)
    parser.add_argument('paired',type=Path)
    parser.add_argument('receipt',type=Path)
    args=parser.parse_args(sys.argv[2:])
    paired=args.paired/'sparse'
    if not (paired/'cameras.bin').exists():
        paired=paired/'0'
    save(args.receipt,paired_geometry_audit(pycolmap.Reconstruction(args.raw),pycolmap.Reconstruction(paired)))


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    for name in ('geometry','source','output','runtime-repo','geometry-evidence'):
        parser.add_argument('--'+name,type=Path,required=True)
    parser.add_argument('--gpu',type=int,choices=[1,2,3,4],required=True)
    args=parser.parse_args()
    geometry,source,runtime=args.geometry.resolve(strict=True),args.source.resolve(strict=True),args.runtime_repo.resolve(strict=True)
    root=args.output.resolve()
    if root.exists() or root.parent!=EXPERIMENTS or not geometry.is_relative_to(EXPERIMENTS):
        raise ValueError('Use a NEW private data1 benchmark')
    new_complete=json.loads((geometry/'complete.json').read_text())
    new_report=json.loads((geometry/'report.json').read_text())
    if not new_complete['production_identity_unchanged']:
        raise ValueError('Expected cleanly completed private geometry')
    evidence=json.loads(args.geometry_evidence.read_text())
    hashes=checked_evidence(evidence,geometry/'sfm')
    inputs=json.loads((geometry/'input-identity.json').read_text())
    assert inputs['source_hashes']=={p:digest(Path(p)) for p in inputs['source_hashes']}
    if not allowed_control_source(source,inputs):
        raise ValueError('Source is not an explicitly bound read-only completed control')
    fresh='source_preparation' in inputs
    legacy='source_completion' in inputs or fresh
    extra_hashes={}
    if legacy:
        if not (new_report.get('main_seed_reused') or new_report.get('source_full_reference_reused')) or not new_report['source_geometry_imported']:
            raise ValueError('Expected an explicitly identified original main/full-reference continuation')
        project,_=observation_context(inputs,source)
        video=Path(inputs['source_video']).resolve(strict=True)
        video_sha=inputs['source_video_sha256']
        if fresh:
            recipe_path=source/'plain-training-recipe.json'
            recipe=json.loads(recipe_path.read_text())
            if recipe['kind']!='algorithm-arguments-only-no-model-or-calibration':
                raise ValueError('Fresh training must not import a previous result')
            source_args=recipe['arguments']
            source_dataset=Path(recipe['input_dataset_argument'])
            extra_hashes[str(recipe_path)]=digest(recipe_path)
        else:
            log=project/'logs/brush.log'
            source_args=original_brush_arguments(log)
            source_dataset=project/'work/brush/dataset'
            extra_hashes[str(log)]=digest(log)
    else:
        if new_report['source_geometry_imported']:
            raise ValueError('Unexpected imported geometry in the new HLOC map')
        native=json.loads((source/'native-result.json').read_text())
        project=Path(native['projectPath']).resolve(strict=True)
        source_intent=json.loads((source/'intent.json').read_text())
        video=Path(source_intent['source']).resolve(strict=True)
        video_sha=source_intent['source_sha256']
        rows=[json.loads(line) for line in (source/'engine-commands.jsonl').read_text().splitlines()]
        source_args=[r['effective_arguments'] for r in rows if r.get('engine')=='brush_app'
                     and '--total-train-iters' in r.get('effective_arguments',[])][-1]
        source_dataset=project/'work/brush/dataset'
    if digest(video)!=video_sha or not project.is_relative_to(source):
        raise ValueError('Source video/project identity changed')
    sys.path.insert(0,str(runtime/'scripts'))
    from ooosplat_060_runtime import configuration
    from ooosplat_engine import verify_colmap
    from ooosplat_pipeline import PYCOLMAP,RENDER_PYTHON,pycolmap_environment
    engines=verify_colmap(configuration({}))
    before=production_identity()
    root.mkdir()
    job,results=root/'job',root/'job/results'
    job.mkdir()
    results.mkdir()
    dataset=job/'dataset'
    save(root/'intent.json',{'source':str(source),'geometry':str(geometry),'geometry_model_hashes':hashes,
        'geometry_evidence':str(args.geometry_evidence),'geometry_evidence_sha256':digest(args.geometry_evidence),
        'time':time.time(),'physical_gpu':args.gpu,'original_rgb_inputs_unchanged':True,
        'source_control_brush_argv':source_args,'extra_source_hashes':extra_hashes,
        'training_pixels_may_differ_due_to_new_calibration':True,'iterations':15000,'max_splats':1000000,
        'max_resolution':1920,'cold_sfm_replayed':False,'runtime_repo':str(runtime),
        'source_code_sha256':{p.name:digest(p) for p in CODE.glob('*.py')}})
    env=child_environment(runtime,root,args.gpu,'nerfstudio080')
    cpu=env.copy()
    cpu['CUDA_VISIBLE_DEVICES']=''
    cpu['LD_LIBRARY_PATH']=engines['library_path']
    started=time.monotonic()
    timings,waits={},[]
    try:
        timings['paired_undistortion']=execute(root,'paired-undistortion',undistort_arguments(
            engines['binary'],project/'work/colmap_frames',geometry/'sfm',dataset),cpu)
        timings['paired_geometry_audit']=execute(root,'paired-geometry-audit',[PYCOLMAP,str(Path(__file__)),
            'audit-pair',str(geometry/'sfm'),str(dataset),str(root/'paired-geometry-audit.json')],pycolmap_environment(cpu))
        camera_command=([PYCOLMAP,str(CODE/'cameras.py'),'from-timeline',str(dataset),str(geometry/'input-identity.json'),str(job/'cameras.json')]
            if legacy else [PYCOLMAP,str(CODE/'cameras.py'),str(project),str(dataset),str(video),
                str(source/'inputs/frame-inventory.json'),str(job/'cameras.json')])
        timings['cameras']=execute(root,'cameras',camera_command,pycolmap_environment(cpu))
        cameras=json.loads((job/'cameras.json').read_text())
        if len(cameras['views'])!=new_report['registered_images'] or cameras['prepared_frames']!=new_report['input_images']:
            raise ValueError('Official paired undistortion lost a registered image/source identity')
        arguments=brush_arguments(source_args,source_dataset,dataset,results)
        wrapper=root/'brush_app'
        shutil.copy2(runtime/'scripts/ooosplat_080_engine.py',wrapper)
        wrapper.chmod(0o755)
        for variable,name in [('XDG_CACHE_HOME','cache'),('XDG_CONFIG_HOME','config'),('XDG_DATA_HOME','data')]:
            directory=root/'training-xdg'/name
            directory.mkdir(parents=True)
            env[variable]=str(directory)
        with lease(args.gpu) as waited:
            waits.append(waited)
            timings['training_including_transport']=execute(root,'brush-training',['/usr/bin/python3',str(wrapper),*arguments],env)
            timings['render']=execute(root,'render',[RENDER_PYTHON,str(runtime/'scripts/ooosplat_render.py'),
                str(results/'model.ply'),str(job/'cameras.json'),str(results/'model.mp4')],env)
            timings['sog']=execute(root,'sog',['/data/3dgs/conda_envs/gsplat-service/bin/python',
                str(runtime/'scripts/ooosplat_sog.py'),'--gpu','0',str(results/'model.ply'),str(results/'model.sog')],env)
        assert hashes=={p:digest(Path(p)) for p in hashes}
        assert inputs['source_hashes']=={p:digest(Path(p)) for p in inputs['source_hashes']}
        assert extra_hashes=={p:digest(Path(p)) for p in extra_hashes}
        after=production_identity()
        save(root/'complete.json',{'time':time.time(),'source':str(source),'geometry':str(geometry),
            'registered_images':len(cameras['views']),'input_images':cameras['prepared_frames'],
            'same_original_rgb_input':True,'same_training_budget_as_control':True,
            'paired_undistortion_uses_actual_new_calibration':True,'phase_seconds':timings,
            'queue_seconds':sum(waits),'elapsed_seconds_excluding_queue':time.monotonic()-started-sum(waits),
            'cold_sfm_replayed':False,'reused_geometry_seconds':new_complete['elapsed_active_seconds'],
            'artifacts':{name:{'path':str(results/name),'bytes':(results/name).stat().st_size,'sha256':digest(results/name)}
                         for name in ('model.ply','model.sog','model.mp4')},
            'production_before':before,'production_after':after,'production_identity_unchanged':before==after,
            'visual_quality_accepted':None})
        status(root,'completed')
    except BaseException as error:
        save(root/'failure.json',{'time':time.time(),'type':type(error).__name__,'message':str(error)})
        raise


if __name__=='__main__':
    if len(sys.argv)>1 and sys.argv[1]=='audit-pair':
        audit_pair_cli()
    else:
        main()
