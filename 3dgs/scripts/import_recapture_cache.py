"""Import one explicitly selected completed experiment, never touch the original."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import tempfile

from gsplat_service.config import Settings
from gsplat_service.media import sha256_file
from gsplat_service.recapture_cache import promote, root, source, stage
from gsplat_service.recapture_runtime import save


def rebase(value, previous, current):
    if isinstance(value,str):
        if value==previous or value.startswith(previous+'/'):
            return current+value[len(previous):]
        return value
    if isinstance(value,list):return [rebase(v,previous,current) for v in value]
    if isinstance(value,dict):return {k:rebase(v,previous,current) for k,v in value.items()}
    return value


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root',type=Path,required=True)
    parser.add_argument('--source-project',type=Path,required=True)
    parser.add_argument('--native-job-state',type=Path,required=True)
    parser.add_argument('--camera-views',type=Path,required=True)
    parser.add_argument('--source-job-id',required=True)
    parser.add_argument('--dataset-id',type=int,required=True)
    args=parser.parse_args()
    settings=Settings(_env_file=None,data_root=args.data_root,recapture_enabled=True)
    state=json.loads(args.native_job_state.read_text())
    if state['status']!='completed' or Path(state['native_project']).resolve()!=args.source_project.resolve():
        raise ValueError('only the specified completed experiment may be imported')
    existing=root(settings)/'sources'/args.source_job_id/'manifest.json'
    if existing.exists():
        ready=source(settings,args.source_job_id,dataset_id=args.dataset_id)
        if ready['model_sha256']!=state['artifacts'][0]['sha256']:raise ValueError('different prior cache import')
        print(json.dumps(dict(already_imported=True,source_job_id=args.source_job_id)))
        return
    final=settings.jobs_dir/args.source_job_id
    if final.exists():raise FileExistsError('destination already exists; inspect, do not overwrite')
    settings.jobs_dir.mkdir(parents=True,exist_ok=True)
    temporary=Path(tempfile.mkdtemp(prefix='.recapture-cache-import-',dir=settings.jobs_dir))
    project=final/'ooosplat'/args.source_project.name
    copied=temporary/'ooosplat'/args.source_project.name
    original=args.source_project.resolve(strict=True)
    before=sha256_file(original/'final.ply')
    if before!=state['artifacts'][0]['sha256']:raise ValueError('source model identity differs')
    shutil.copytree(original,copied)
    old,new=str(original),str(project)
    for path in copied.rglob('*.json'):
        if path.is_symlink():raise ValueError('cache import must not contain symlinks')
        try: data=json.loads(path.read_text())
        except (ValueError,UnicodeError):continue
        changed=rebase(data,old,new)
        if changed!=data:save(path,changed)
    if sha256_file(copied/'final.ply')!=before:raise ValueError('model changed during copy')
    if sha256_file(copied/'work/colmap/database.db')!=sha256_file(original/'work/colmap/database.db'):
        raise ValueError('feature database changed during copy')
    save(temporary/'ooosplat-result.json',rebase(state['native_result'],old,new))
    save(temporary/'camera-views.json',rebase(json.loads(args.camera_views.read_text()),old,new))
    save(temporary/'provenance.json',dict(kind='latest-completed-experiment',native_job_id=state['job_id'],
        source_project=str(original),source_model_sha256=before,original_modified=False))
    temporary.rename(final)
    sequence=float(state['completed_at'])
    stage(settings,args.source_job_id,final,dataset_id=args.dataset_id,platform_job_id=state['job_id'],sequence=sequence)
    promote(settings,args.source_job_id)
    assert sha256_file(original/'final.ply')==before
    print(json.dumps(dict(imported=True,source_job_id=args.source_job_id,model_sha256=before,
        native_job_id=state['job_id'],registered_images=state['registered_total_images'],original_unchanged=True)))


if __name__=='__main__':main()
