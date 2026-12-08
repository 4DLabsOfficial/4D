"""Standard-library-only activation of a verified ordinary native cache.

The pipeline parent uses system Python, not the learned-feature environment.
Never import NumPy, Torch, HLOC or PyCOLMAP just to move validated files.
"""
import json
from pathlib import Path
import shutil
import time

from ooosplat_plain_sfm import DIRECTORY,record


def finalize(project):
    project=Path(project).resolve(strict=True);root=project/'work/colmap'/DIRECTORY
    receipt=json.loads((root/'receipt.json').read_text())
    if receipt.get('status')!='complete' or receipt.get('cache_activated'):
        raise ValueError('Cache finalization requires one successful new ordinary job')
    if Path(receipt['database_path']).resolve()!=project/'work/colmap/database.db':
        raise ValueError('Cache activation belongs to another project')
    canonical=project/'work/colmap';cache=receipt['recapture_cache']
    if not cache['audit']['all_seed_image_ids_names_cameras_and_feature_rows_verified']:
        raise ValueError('Recapture feature axis was not validated')
    if (root/'training-sparse').exists() or (root/'original-native-sift.db').exists():
        raise FileExistsError('Do not replay a partially activated cache')
    (canonical/'sparse').rename(root/'training-sparse')
    target=canonical/'sparse';target.mkdir()
    shutil.copytree(Path(cache['model']),target/'0')
    (canonical/'database.db').rename(root/'original-native-sift.db')
    shutil.copy2(cache['database'],canonical/'database.db')
    receipt.update(cache_activated=True,cache_activation_time=time.time(),
                   training_sparse_retained=str(root/'training-sparse'),
                   original_sift_database_retained=str(root/'original-native-sift.db'))
    record(receipt)
    return {'training_features':'superpoint','recapture_features':'sift',
            'same_final_poses_and_calibration':True,'trained_ply_unchanged':True}
