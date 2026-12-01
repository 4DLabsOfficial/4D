"""Read-only cross-feature review of a completed HLOC map's new regressions.

SIFT/KLT are not ground truth; SP matches also built the new map, so are NOT
independent validation. Inspect all large old/new disagreements plus broad
controls, using each map's real radial camera, and actual RGB match contacts.
No new inference, training, camera updates, frame deletion or source writes.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sqlite3
import sys

import numpy as np

from artifact_io import digest,save
from compare_hloc_geometry import pair_evidence,virtual_pixels,pose,observation_context,observation_database
from learned_observation_audit import RUNTIME,verified_runtime
from motion_audit import epipolar_errors,opencv_to_colmap,summarize
from pnp_audit import oriented_matches


def targets(rows):
    return [row for row in rows if row.get('candidate_only_pair',False) or row['source_sequence_index']%150==0 or any(
        row[label]['count']>=20 and (row[label]['median_px'] or 0)>10 for label in ('before','after'))]


def tracked_raw_pixels(points,raw_shape,analysis_shape):
    return opencv_to_colmap(points)/np.array([analysis_shape[0]/raw_shape[0],analysis_shape[1]/raw_shape[1]])


def verified_pixels(db,ids,pixels,which,a,b,aliases):
    """A missing detector pair is unknown evidence, not an audit failure/zero error."""
    aa,bb=(aliases.get(a,a),aliases.get(b,b)) if which==1 else (a,b)
    if aa not in ids or bb not in ids:
        return np.empty((0,2)),np.empty((0,2))
    mm=oriented_matches(db,ids[aa],ids[bb])
    if mm is None or len(mm)==0:
        return np.empty((0,2)),np.empty((0,2))
    return pixels(which,a)[mm[:,0]],pixels(which,b)[mm[:,1]]


def raw_tracks(first,second):
    import cv2
    aa,bb=[cv2.imread(str(p),cv2.IMREAD_GRAYSCALE) for p in (first,second)]
    if aa is None or bb is None or aa.shape!=bb.shape:
        return np.empty((0,2)),np.empty((0,2))
    height,width=aa.shape
    scale=min(1.,640/max(width,height))
    shape=(round(width*scale),round(height*scale))
    aa,bb=[cv2.resize(image,shape,interpolation=cv2.INTER_AREA) for image in (aa,bb)]
    points=cv2.goodFeaturesToTrack(aa,1500,.01,7)
    if points is None:
        return np.empty((0,2)),np.empty((0,2))
    forward,valid1,_=cv2.calcOpticalFlowPyrLK(aa,bb,points,None,winSize=(31,31),maxLevel=4)
    if forward is None:
        return np.empty((0,2)),np.empty((0,2))
    back,valid2,_=cv2.calcOpticalFlowPyrLK(bb,aa,forward,None,winSize=(31,31),maxLevel=4)
    if back is None:
        return np.empty((0,2)),np.empty((0,2))
    keep=(valid1.ravel()==1)&(valid2.ravel()==1)&(np.linalg.norm(points[:,0]-back[:,0],axis=1)<=1)
    return tuple(tracked_raw_pixels(pts[:,0][keep],(width,height),shape) for pts in (points,forward))


def contact(path,paths,observations,models,maps,a,b,k,timestamp,learned_used=True):
    from PIL import Image,ImageDraw
    with Image.open(paths[0]) as image:
        width,height=image.size
    scale=min(1.,640/max(width,height))
    shape=(round(width*scale),round(height*scale))
    sx,sy=shape[0]/width,shape[1]/height
    row_height=shape[1]+28
    sheet=Image.new('RGB',(1280,row_height*4),'white')
    draw=ImageDraw.Draw(sheet)
    learned_label='SP+LG USED in candidate map' if learned_used else 'independent SP+LG (not used to map)'
    for method,(label,(aa,bb)) in enumerate([('native verified SIFT',observations['native_sift']),
                                           (learned_label,observations['learned_verified'])]):
        for model_index,model in enumerate(models):
            row=method*2+model_index
            if a not in maps[model_index] or b not in maps[model_index]:
                errors=None
            else:
                ia,ib=maps[model_index][a],maps[model_index][b]
                ca,cb=model.cameras[ia.camera_id],model.cameras[ib.camera_id]
                errors=epipolar_errors(virtual_pixels(ca,aa,k),virtual_pixels(cb,bb,k),k,k,pose(ia),pose(ib))
            finite=errors[np.isfinite(errors)] if errors is not None else []
            median=float(np.median(finite)) if len(finite) else None
            draw.text((4,row*row_height+4),f'{label}; {"baseline map" if model_index==0 else "candidate map"}; {timestamp:.3f}s; median={median}; NOT GT',fill='black')
            for column,p in enumerate(paths):
                with Image.open(p) as image:
                    sheet.paste(image.convert('RGB').resize(shape),(640*column,row*row_height+28))
            chosen=np.linspace(0,len(aa)-1,min(40,len(aa))).astype(int)
            for index in chosen:
                pa,pb=aa[index]*[sx,sy]-.5,bb[index]*[sx,sy]-.5
                color='gold' if errors is None or not np.isfinite(errors[index]) else ('lime' if errors[index]<=2 else 'red')
                draw.line((float(pa[0]),float(pa[1]+row*row_height+28),float(pb[0]+640),float(pb[1]+row*row_height+28)),fill=color,width=1)
    sheet.save(path,quality=92)


def main():
    import cv2
    import pycolmap
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--new',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    root=args.new.resolve(strict=True)
    evidence=json.loads((root/'postflight-common-observations-v1.json').read_text())
    if args.output.exists() or not evidence['maps_unchanged']:
        raise ValueError('Use NEW evidence output and a completed immutable map')
    for p in (RUNTIME/'python-deps',RUNTIME/'hloc'):
        sys.path.insert(0,str(p))
    verified_runtime()
    from hloc.utils.io import get_keypoints,get_matches
    source=Path(json.loads((root/'intent.json').read_text())['source'])
    inputs=json.loads((root/'input-identity.json').read_text())
    project,_=observation_context(inputs,source)
    image_root=project/'work/colmap_frames'
    models=[pycolmap.Reconstruction(evidence['source_model']),pycolmap.Reconstruction(root/'sfm')]
    maps=[{image.name:image for image in model.images.values() if image.has_pose} for model in models]
    k=np.array(evidence['common_virtual_analysis_K'])
    timestamps=inputs.get('frame_timestamps')
    if timestamps is None:
        timestamps=json.loads((source/'job/cameras.json').read_text())['frame_timestamps']
    selected=targets(evidence['pairs']+evidence.get('candidate_only_pairs',[]))
    features=Path(inputs.get('feature_cache_path',str(root/'features.h5')))
    matches=Path(inputs.get('match_cache_path',str(root/'matches.h5')))
    for cache in (features,matches):
        if cache.parent!=root and inputs['source_hashes'].get(str(cache))!=digest(cache):
            raise ValueError('Reused feature/match cache lacks an immutable source identity')
    db_paths=[observation_database(inputs),Path(inputs.get('learned_observation_database',str(root/'sfm/database.db')))]
    aliases=inputs.get('learned_image_name_by_model_image',{})
    learned_used=inputs.get('learned_features_used_for_candidate_mapping',True)
    inspected={**evidence['model_hashes'],**{str(p):digest(p) for p in [features,matches,*db_paths,root/'postflight-common-observations-v1.json']}}
    for row in selected:
        for key in ('first','second'):
            p=image_root/row[key]
            inspected[str(p)]=digest(p)
    assert inspected=={p:digest(Path(p)) for p in inspected}
    args.output.mkdir()
    cv2.setNumThreads(4)
    cv2.setRNGSeed(42)
    dbs=[sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) for p in db_paths]
    try:
        ids=[]
        for db in dbs:
            db.execute('PRAGMA query_only=ON')
            ids.append({name:i for i,name in db.execute('SELECT image_id,name FROM images')})
        keypoints={}
        def pixels(which,name):
            key=(which,name)
            if key not in keypoints:
                detector_name=aliases.get(name,name) if which==1 else name
                rows,cols,data=dbs[which].execute('SELECT rows,cols,data FROM keypoints WHERE image_id=?',(ids[which][detector_name],)).fetchone()
                value=np.frombuffer(data,dtype='<f4').reshape(rows,cols)[:,:2].astype(float)
                if which==1 and not np.allclose(value,get_keypoints(features,detector_name)+.5,atol=1e-6):
                    raise ValueError('HLOC imported feature rows differ from the actual detector cache')
                keypoints[key]=value
            return keypoints[key]
        rows=[]
        for row in selected:
            a,b=row['first'],row['second']
            paths=[image_root/a,image_root/b]
            observations={}
            for which,label in [(0,'native_sift'),(1,'learned_verified')]:
                observations[label]=verified_pixels(dbs[which],ids[which],pixels,which,a,b,aliases)
            aa,bb=aliases.get(a,a),aliases.get(b,b)
            try:
                raw,_=get_matches(matches,aa,bb)
            except KeyError:
                # Sparse proposal graphs need not contain every adjacent pair.
                observations['learned_raw']=(np.empty((0,2)),np.empty((0,2)))
            else:
                observations['learned_raw']=(get_keypoints(features,aa)[raw[:,0]]+.5,get_keypoints(features,bb)[raw[:,1]]+.5)
            observations['independent_klt']=raw_tracks(*paths)
            report={'first':a,'second':b,'source_sequence_index':row['source_sequence_index'],'timestamp':timestamps[a],
                'candidate_only_pair':row.get('candidate_only_pair',False),
                'learned_correspondences_are_used_in_new_map_not_independent':learned_used}
            for label,(aa,bb) in observations.items():
                report[label]={}
                for name,model,mapping in zip(('before','after'),models,maps):
                    if a not in mapping or b not in mapping:
                        report[label][name]=summarize(None)
                    else:
                        ia,ib=mapping[a],mapping[b]
                        report[label][name]=pair_evidence(ia,ib,model.cameras[ia.camera_id],model.cameras[ib.camera_id],aa,bb,k)
            contact(args.output/f'pair-{row["source_sequence_index"]:04d}.jpg',paths,observations,models,maps,a,b,k,timestamps[a],learned_used)
            rows.append(report)
    finally:
        for db in dbs:
            db.close()
    assert inspected=={p:digest(Path(p)) for p in inspected}
    save(args.output/'report.json',{'inspected_source_hashes':inspected,'inspected_sources_unchanged':True,
        'model_updates_or_training':False,'pose_ground_truth':False,
        'all_large_old_and_new_sift_disagreements_and_fixed_controls_reviewed':True,
        'all_candidate_only_adjacent_pairs_reviewed':True,'pairs':rows})


if __name__=='__main__':
    main()
