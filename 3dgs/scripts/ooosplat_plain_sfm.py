"""Shared internal-research SfM profile, independent of App contracts.

Large ordinary jobs use SuperPoint + LightGlue after native main-map
initialization. Small jobs finish with the native COLMAP map.
Selected photos share the video route; native recapture remains independent.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from ooosplat_matching import option_value, prepared_image_count, replace_options
from ooosplat_routing import THRESHOLD

VARIABLE='OOOSPLAT_PLAIN_SFM_PROFILE'
PROFILE='plain-seeded-superpoint-lightglue-v1'
INPUT_VARIABLE='OOOSPLAT_PLAIN_INPUT_KIND'
PHOTO_FLAG='OOOSPLAT_PLAIN_SELECTED_PHOTOS'
PYTHON='/data/3dgs/venvs/worldmirror-refine/bin/python'
RUNTIME=Path('/data1/3dgs/toolchains/hloc-superpoint-20261110')
RUNTIME_SHA='61521c4d1aa3267fade7084470b7829239a7a32d74cd374698b718987511c0e8'
DIRECTORY='splatcapture-plain-sfm'
RECEIPT='receipt.json'
PHASE_MARKER='@@SPLATCAPTURE_PLAIN_PHASE\t'
PHASES={
    'preparing':(0,'Preparing SfM'),
    'native-main':(5,'Building the initial map'),
    'candidates':(10,'Selecting candidate pairs from temporal neighbors, the main map, and loop retrieval'),
    'features':(12,'Extracting features from all selected images'),
    'matching':(24,'Neural feature matching'),
    'verification':(42,'Verifying matches with the main-map calibration'),
    'known-pose-seed':(50,'Triangulating new feature tracks in the main map'),
    'mapper':(58,'Incremental mapping with all selected images'),
    'triangulation':(88,'Triangulating all registered views'),
    'bundle-adjustment':(94,'Optimizing cameras and points globally'),
    'recapture-cache':(97,'Preparing the recapture compatibility cache'),
    'complete':(100,'SfM complete'),
}


def digest(path):
    result=hashlib.sha256()
    with Path(path).open('rb') as stream:
        for data in iter(lambda:stream.read(8*1024*1024),b''):result.update(data)
    return result.hexdigest()


def configuration(environment):
    value=environment.get(VARIABLE)
    if value is None:return None
    if value!=PROFILE:raise ValueError('Unknown explicit ordinary SfM profile')
    if environment.get('OOOSPLAT_COLMAP_BACKEND')!='ooosplat-060':
        raise ValueError('Ordinary SfM requires the pinned COLMAP 4.2.1 backend')
    kind=environment.get(INPUT_VARIABLE)
    if kind not in {'video','images'}:raise ValueError('Ordinary SfM requires an explicit input kind')
    return {'profile':PROFILE,'input_kind':kind,'feature_family':'superpoint',
        'matcher':'lightglue','research_only_weights':True,'main_map_max_images':THRESHOLD,
        'mapper_random_seed':42,'verification_random_seed':42,
        'mapper_global_function_tolerance':1e-6,'degensac':False,
        'post_ba_cleanup':'official-colmap-observation-filter',
        'runtime_manifest_sha256':RUNTIME_SHA,'nested_gpu_lease':False}


def configure_environment(environment,*,video,photos=False):
    """Bind the true input kind; only the explicit selected photo path opts in."""
    environment.pop(PHOTO_FLAG,None)
    if environment.get(VARIABLE) is None:return None
    environment[INPUT_VARIABLE]='video' if video else 'images'
    if photos and not video:
        environment[PHOTO_FLAG]='1'
    if video or photos:
        environment['SPLAT_PLAIN_SPEED_PROFILE']='main-gpu-single-verification-v1'
    else:
        environment.pop('SPLAT_PLAIN_SPEED_PROFILE',None)
    return configuration(environment) if video or photos else None


def shared_route(environment):
    kind = environment.get(INPUT_VARIABLE)
    return kind == 'video' or (kind == 'images' and environment.get(PHOTO_FLAG) == '1')


def needs_continuation(prepared_images):
    return prepared_images > THRESHOLD


def continuation_image_count(arguments, environment):
    if (environment.get(VARIABLE) != PROFILE or not shared_route(environment)
            or arguments[:1] != ['mapper']
            or any(arg in {'-h', '--help', '--version'} or arg.partition('=')[0] == '--input_path'
                   for arg in arguments)):
        return None
    count = prepared_image_count(Path(option_value(arguments, '--database_path')))
    return count if needs_continuation(count) else None


def shared_matching_arguments(arguments, environment, routing):
    """Exhaustive SIFT for small inputs; keep the existing larger-input plan."""
    if (routing is None or not arguments
            or arguments[0] not in {'exhaustive_matcher', 'sequential_matcher'}
            or any(arg in {'-h', '--help', '--version'} for arg in arguments)):
        return arguments
    kind = arguments[0]
    if routing['prepared_images'] <= routing['threshold']:
        if kind == 'exhaustive_matcher':
            return arguments
        common = replace_options(arguments[1:], {}, remove_prefixes=('--SequentialMatching.',))
        return ['exhaustive_matcher', *common]
    if (kind == 'exhaustive_matcher' and shared_route(environment)
            and environment.get(INPUT_VARIABLE) == 'images'
            and environment.get(VARIABLE) == PROFILE):
        # This names the video main-first entry point, not a new full
        # sequential SIFT pass. The existing candidate profile skips that pass.
        common = replace_options(arguments[1:], {'--SequentialMatching.overlap': '10'},
                                 remove_prefixes=('--ExhaustiveMatching.',))
        return ['sequential_matcher', *common]
    return arguments


def verify_runtime(root=RUNTIME):
    root=Path(root).resolve(strict=True)
    manifest=root/'runtime.json'
    if manifest.is_symlink() or digest(manifest)!=RUNTIME_SHA:
        raise ValueError('Ordinary feature runtime manifest differs from the tested identity')
    result=json.loads(manifest.read_text())
    for name,expected in result['files'].items():
        target=root/name
        if target.is_symlink() or not target.resolve(strict=True).is_relative_to(root) or digest(target)!=expected:
            raise ValueError('A pinned ordinary feature model/source asset changed')
    return result


def plan(arguments,environment):
    config=configuration(environment)
    if config is None:return None
    count=continuation_image_count(arguments,environment)
    if count is None:return None
    gpu=environment.get('GPU')
    if gpu not in {str(i) for i in range(8)} or environment.get('CUDA_VISIBLE_DEVICES')!=gpu:
        raise ValueError('Ordinary SfM must use the existing single GPU0-7 job lease')
    database=Path(option_value(arguments,'--database_path')).resolve(strict=True)
    images=Path(option_value(arguments,'--image_path')).resolve(strict=True)
    output=Path(option_value(arguments,'--output_path')).resolve()
    if not images.is_dir() or output==database.parent or not output.is_relative_to(database.parent):
        raise ValueError('Ordinary output must stay inside this job COLMAP workspace')
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise ValueError('Never overwrite an existing sparse model')
    receipt=database.parent/'splatcapture-main-first/receipt.json'
    if environment.get('OOOSPLAT_MAIN_MAP_MATCHING_PROFILE')!='exhaustive-then-sequential-v1':
        raise ValueError('Large ordinary input requires its completed main-first map')
    seed=json.loads(receipt.read_text())
    if seed.get('status')!='complete' or Path(seed['database_path']).resolve()!=database:
        raise ValueError('Main map does not bind this completed native database')
    return {**config,'prepared_images':count,'database_path':str(database),'image_path':str(images),
        'photo_per_image_intrinsics': config['input_kind']=='images'
            and environment.get('OOOSPLAT_MULTICAMERA_PROFILE')=='per-image-v1',
        'output_path':str(output),'physical_gpu':int(gpu),'main_map_receipt':str(receipt),
        'upstream_mapper_arguments':arguments.copy(),'stage':'preparing'}


def record(policy):
    path=Path(policy['database_path']).parent/DIRECTORY/RECEIPT
    if not path.parent.is_dir():raise ValueError('Ordinary workspace must be created exclusively first')
    pending=path.with_name(path.name+'.pending')
    pending.write_text(json.dumps(policy,ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    pending.replace(path)


def progress_message(message,job_directory):
    if PHASE_MARKER in message:
        values=message.split(PHASE_MARKER,1)[1].strip().split()
        if not values:return None
        phase=values[0]
    else:
        receipts=list(Path(job_directory).glob('ooosplat/*/work/colmap/'+DIRECTORY+'/'+RECEIPT))
        if len(receipts)!=1:return None
        item=json.loads(receipts[0].read_text())
        if item.get('status')=='failed':return None
        phase=item.get('stage')
    if phase not in PHASES:return None
    percent,label=PHASES[phase]
    return 100*(25+13*percent/100)/38,label


def run(policy,binary,environment):
    verify_runtime()
    worker=Path(__file__).with_name('ooosplat_plain_sfm_worker.py')
    if not worker.is_file():raise RuntimeError('Ordinary SfM worker has not been installed')
    root=Path(policy['database_path']).parent/DIRECTORY
    root.mkdir(exist_ok=False)
    request=root/'request.json'
    request.write_text(json.dumps({**policy,'native_binary':binary},indent=2)+'\n')
    clean=environment.copy()
    clean.pop('LD_PRELOAD',None);clean.pop('LD_LIBRARY_PATH',None)
    # The enclosing whole-job supervisor already owns the GPU and cancellation
    # cgroup. This worker MUST NOT reacquire that flock or allocate another card.
    subprocess.run([PYTHON,str(worker),str(request)],env=clean,check=True)
