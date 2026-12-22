"""Reverify cached 2D matches after importing a real main-map calibration.

Use the same official HLOC verification settings. Only a new private working
database may be changed; keypoint IDs, raw matches, RGB and cameras stay fixed.
This does not claim a focal prior makes a degenerate pair unambiguous.
"""
from __future__ import annotations

import sqlite3
from contextlib import closing
import time
import hashlib
import struct

import numpy as np

from artifact_io import save
from global_viewgraph_benchmark import table_fingerprints
from refinement_benchmark import EXPERIMENTS


def verification_options(use_degensac=False,random_seed=None,profile='hloc'):
    # Exact settings from pinned HLOC triangulation.py's
    # estimation_and_geometric_verification; not stricter inlier gates.
    if profile not in {'hloc','native'}:
        raise ValueError('Unknown official verification profile')
    result={'ransac': {'max_num_trials': 20000, 'min_inlier_ratio': 0.1}} if profile=='hloc' else {}
    if use_degensac:result['use_degensac']=True
    if random_seed is not None:result.setdefault('ransac',{})['random_seed']=random_seed
    return result


def accepted_graph_fingerprint(rows):
    """Exclude F/E/H floating-point bytes; compare actual accepted tracks.

    Inlier row order is irrelevant. A changed matrix alone must not be called
    a different observation graph or proof of an effective mapper treatment.
    """
    sha=hashlib.sha256()
    for pair,config,count,columns,blob in sorted(rows):
        if count<=0:continue
        matches=np.frombuffer(blob,dtype='<u4').reshape(count,columns)
        matches=matches[np.lexsort((matches[:,1],matches[:,0]))]
        sha.update(struct.pack('<QIII',pair,config,count,columns)+matches.tobytes())
    return sha.hexdigest()


def reverify_calibrated_matches(database, root, pycolmap,use_degensac=False,random_seed=None,profile='hloc'):
    options=verification_options(use_degensac,random_seed,profile)
    if database != root/'database.db' or root.parent != EXPERIMENTS:
        raise ValueError('Only a NEW private working database can be reverified')
    pair_path = root/'calibrated-verification-pairs.txt'
    if pair_path.exists() or (root/'calibrated-verification.json').exists():
        raise FileExistsError('Never replay verification or overwrite its receipt')
    with closing(sqlite3.connect(database)) as db, db:
        cameras = list(db.execute('SELECT camera_id,prior_focal_length FROM cameras'))
        if len(cameras) != 1 or not cameras[0][1]:
            raise ValueError('A real shared calibration must be explicitly imported first')
        fingerprints = table_fingerprints(db)
        ids = dict(db.execute('SELECT image_id,name FROM images'))
        pairs = []
        for pair, in db.execute('SELECT pair_id FROM matches ORDER BY pair_id'):
            a, b = divmod(pair, 2147483647)
            if a not in ids or b not in ids or a >= b:
                raise ValueError('Raw match contains another feature/image identity')
            pairs.append((ids[a], ids[b]))
        if not pairs:
            raise ValueError('No cached raw matches to reverify')
        old = list(db.execute('SELECT config,count(*),sum(rows) FROM two_view_geometries GROUP BY config'))
        db.execute('DELETE FROM two_view_geometries')
    with pair_path.open('x') as stream:
        stream.write(''.join(f'{a} {b}\n' for a,b in pairs))
    started = time.monotonic()
    pycolmap.verify_matches(database, pair_path, options=options)
    elapsed = time.monotonic()-started
    with closing(sqlite3.connect(database)) as db:
        after = table_fingerprints(db)
        if {k:v for k,v in fingerprints.items() if k != 'two_view_geometries'} != {
                k:v for k,v in after.items() if k != 'two_view_geometries'}:
            raise ValueError('Verification altered calibration, raw matches or feature identities')
        new = list(db.execute('SELECT config,count(*),sum(rows) FROM two_view_geometries GROUP BY config'))
        columns={row[1] for row in db.execute('PRAGMA table_info(two_view_geometries)')}
        if not {'pair_id','cols','data'}<=columns:raise ValueError('Native geometry table schema is incomplete')
        graph=accepted_graph_fingerprint(db.execute('SELECT pair_id,config,rows,cols,data FROM two_view_geometries'))
    result = {'seconds': elapsed, 'raw_pairs': len(pairs), 'options': options, 'official_verification_profile':profile,
              'accepted_match_graph_sha256':graph,
              'configuration_counts_before': old, 'configuration_counts_after': new,
              'all_other_database_tables_unchanged': True,
              'source_camera_prior_set_before_verification': True,
              'reextraction_or_new_feature_inference': False}
    save(root/'calibrated-verification.json', result)
    return result
