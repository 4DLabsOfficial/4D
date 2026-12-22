"""Opt-in speed changes; no frame/pair, geometry gate or training-budget cuts."""
from __future__ import annotations

import copy
from contextlib import closing
import os
import sqlite3

import numpy as np

from artifact_io import save
from calibrated_verification import accepted_graph_fingerprint, verification_options
from global_viewgraph_benchmark import table_fingerprints

PROFILE = 'main-gpu-single-verification-v1'
VARIABLE = 'SPLAT_PLAIN_SPEED_PROFILE'


def enabled():
    value = os.environ.get(VARIABLE)
    if value not in (None, '', PROFILE):
        raise ValueError('Unknown private plain performance profile')
    return value == PROFILE


def main_gpu_configuration(configuration):
    selected = copy.deepcopy(configuration)
    if selected['caspar'] != configuration['caspar']:
        raise AssertionError('Configuration copy failed')
    # These are backend selection size gates, NOT matching/registration gates.
    selected['caspar']['minimumKeypoints'] = 1
    selected['caspar']['minimumVerifiedMatches'] = 1
    return selected


def bound_mapper_threads(command):
    result=command.copy()
    if enabled() and '--Mapper.num_threads' in result:
        result[result.index('--Mapper.num_threads')+1]='16'
    return result


def verify_once(database, pairs, camera, root, pycolmap, *, photo_cameras=None):
    """Import the same real main-map K before the only RANSAC pass.

    Matches below official min_num_inliers are normalized by COLMAP itself,
    exactly as in the old two-pass route. Never emulate its DB mutations.
    """
    options = verification_options(random_seed=42)
    # Python and native COLMAP can use separate SQLite libraries. Commit or
    # roll back first, then release WAL and SHM before switching libraries.
    with closing(sqlite3.connect(database)) as db, db:
        if photo_cameras is not None:
            from ooosplat_photo_calibration import apply_calibration
            calibrated = apply_calibration(db, photo_cameras)
        else:
            rows = list(db.execute('SELECT camera_id,model,width,height FROM cameras'))
            expected = (camera.camera_id, int(camera.model), camera.width, camera.height)
            if rows != [expected]:
                raise ValueError('Main-map calibration pixel domain differs from fresh SP images')
            db.execute('UPDATE cameras SET params=?,prior_focal_length=1 WHERE camera_id=?',
                       (np.asarray(camera.params, dtype='<f8').tobytes(), camera.camera_id))
            calibrated = 1
        if db.execute('SELECT count(*) FROM two_view_geometries').fetchone()[0]:
            raise ValueError('Single-pass verification requires a new unverified database')
    pycolmap.verify_matches(database, pairs, options=options)
    with closing(sqlite3.connect(database)) as db:
        tables = table_fingerprints(db)
        graph = accepted_graph_fingerprint(db.execute(
            'SELECT pair_id,config,rows,cols,data FROM two_view_geometries'))
    receipt = {'profile': PROFILE, 'options': options, 'seed': 42,
               'accepted_match_graph_sha256': graph, 'tables': tables,
               'initial_uncalibrated_verification_skipped': True,
               'official_calibrated_verification_completed': True}
    if photo_cameras is not None:
        receipt['calibrated_photo_cameras'] = calibrated
    save(root/'single-calibrated-verification.json', receipt)
    return receipt


def reuse_verified(database, receipt, random_seed, use_degensac=False, profile='hloc'):
    """Validate exact new-run DB snapshot; image alias renaming is permitted."""
    if (receipt['profile'] != PROFILE or profile != 'hloc' or use_degensac
            or receipt['options'] != verification_options(random_seed=random_seed)
            or not receipt['official_calibrated_verification_completed']):
        raise ValueError('Cannot reuse verification with different algorithm/options')
    with closing(sqlite3.connect(database)) as db:
        actual = table_fingerprints(db)
        # images.name aliases alone were canonicalized by learned_seed_mapper;
        # source-hash verification and rename_images validate that bijection.
        expected = receipt['tables']
        if {k:v for k,v in actual.items() if k != 'images'} != {
                k:v for k,v in expected.items() if k != 'images'}:
            raise ValueError('Calibrated features/raw matches/cameras/geometries changed')
        graph = accepted_graph_fingerprint(db.execute(
            'SELECT pair_id,config,rows,cols,data FROM two_view_geometries'))
        if graph != receipt['accepted_match_graph_sha256']:
            raise ValueError('Calibrated accepted observation graph changed')
    return {**receipt, 'seconds': 0., 'reused_same_fresh_run_verification': True,
            'old_job_data_reused': False}
