"""Reuse completed 2D work across camera models, never old 3D/two-view geometry.

This is a per-job hand-off, not a global cache. Prepared image hashes and COLMAP
feature/matcher options must match. Camera/rig/frame metadata is rebuilt through
the official database API and geometric verification runs under the new camera.
"""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path


def digest(path):
    # Defer until the caller has loaded PyCOLMAP's native libraries. Importing
    # hashlib first can preload the venv's incompatible OpenSSL on this Ceres ABI.
    import hashlib
    value = hashlib.sha256()
    with Path(path).open('rb') as stream:
        while block := stream.read(4 * 1024 * 1024):
            value.update(block)
    return value.hexdigest()


def option_contract(options):
    values = options.todict()
    # Execution placement does not change the feature/matcher algorithm.
    values.pop('gpu_index', None)
    values.pop('num_threads', None)
    return json.loads(json.dumps(values, default=str, sort_keys=True))


def matching_contract(matching_options, *, method, pairing=None, vocab_tree=None):
    result = {'feature_matching': option_contract(matching_options), 'method': method}
    if pairing is not None:
        values = option_contract(pairing)
        values.pop('vocab_tree_path', None)
        result['pairing'] = values
    if vocab_tree is not None:
        result['vocab_tree_sha256'] = digest(vocab_tree)
    return result


def record_features(receipt_path, image_path, names, options, version):
    payload = {
        'schema_version': 1, 'pycolmap_version': version,
        'feature_options': option_contract(options),
        'image_order': names,
        'images': {name: digest(Path(image_path) / name) for name in names},
        'matching_complete': False,
    }
    Path(receipt_path).write_text(json.dumps(payload, sort_keys=True, indent=2) + '\n')


def record_matching(receipt_path, contract):
    path = Path(receipt_path)
    payload = json.loads(path.read_text())
    payload['matching_complete'] = True
    payload['matching_contract'] = contract
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(payload, sort_keys=True, indent=2) + '\n')
    temporary.replace(path)


def validate_receipt(receipt, image_path, names, options, version):
    if not isinstance(receipt, dict) or not isinstance(receipt.get('images'), dict):
        return 'invalid_feature_receipt'
    if receipt.get('schema_version') != 1 or receipt.get('pycolmap_version') != version:
        return 'incompatible_cache_version'
    if receipt.get('image_order') != names or set(receipt.get('images', {})) != set(names):
        return 'image_inventory_changed'
    if receipt.get('feature_options') != option_contract(options):
        return 'feature_options_changed'
    for name in names:
        if receipt['images'][name] != digest(Path(image_path) / name):
            return 'prepared_image_changed'
    return None


def reuse_database(pycolmap, *, source, receipt_path, destination, image_path,
                   names, camera_model, extraction_options, contract, pairs_path):
    """Return a cache miss without creating a DB, or import validated 2D data.

    Do not copy two_view_geometries: their calibrated E/relative poses can depend
    on the former WorldMirror intrinsics. All imported raw matches are verified
    anew before the destination is used for incremental reconstruction.
    """
    source, destination = Path(source), Path(destination)
    if destination.exists():
        raise ValueError('refusing to overwrite feature-cache destination')
    if not source.is_file() or not Path(receipt_path).is_file():
        return {'reused': False, 'reason': 'no_completed_feature_cache'}
    try:
        receipt = json.loads(Path(receipt_path).read_text())
    except (OSError, ValueError):
        return {'reused': False, 'reason': 'invalid_feature_receipt'}
    if not names or len(names) != len(set(names)):
        raise ValueError('feature cache requires a nonempty unique image inventory')
    reason = validate_receipt(receipt, image_path, names, extraction_options, pycolmap.__version__)
    if reason:
        return {'reused': False, 'reason': reason}
    reuse_matches = receipt.get('matching_complete') is True and receipt.get('matching_contract') == contract
    with closing(sqlite3.connect(source.resolve().as_uri() + '?mode=ro', uri=True)) as previous:
        previous.execute('PRAGMA query_only=ON')
        images = {name: iid for iid, name in previous.execute('SELECT image_id,name FROM images')}
        if set(images) != set(names):
            return {'reused': False, 'reason': 'database_image_inventory_changed'}
        for name in names:
            iid = images[name]
            kp = previous.execute('SELECT rows FROM keypoints WHERE image_id=?', (iid,)).fetchone()
            desc = previous.execute('SELECT rows FROM descriptors WHERE image_id=?', (iid,)).fetchone()
            if not kp or not desc or kp[0] != desc[0]:
                return {'reused': False, 'reason': 'incomplete_feature_database'}
        dimensions = set(previous.execute('SELECT width,height FROM cameras'))
        if len(dimensions) != 1:
            return {'reused': False, 'reason': 'mixed_image_dimensions'}

    temporary = destination.with_suffix('.importing.db')
    if temporary.exists():
        raise ValueError('refusing to overwrite an unfinished feature import')
    reader = pycolmap.ImageReaderOptions()
    reader.camera_model = camera_model
    camera = pycolmap.infer_camera_from_image(Path(image_path) / names[0], options=reader)
    if (camera.width, camera.height) not in dimensions:
        raise ValueError('inferred camera differs from cached feature dimensions')
    with pycolmap.Database.open(temporary) as database:
        camera_id = database.write_camera(camera)
        sensor = pycolmap.sensor_t(pycolmap.SensorType.CAMERA, camera_id)
        rig = pycolmap.Rig()
        rig.add_ref_sensor(sensor)
        rig_id = database.write_rig(rig)
        for name in names:
            iid = images[name]
            database.write_image(pycolmap.Image(name=name, camera_id=camera_id, image_id=iid), use_image_id=True)
            frame = pycolmap.Frame(rig_id=rig_id)
            frame.add_data_id(pycolmap.data_t(sensor, iid))
            database.write_frame(frame)
    tables = ['keypoints', 'descriptors'] + (['matches'] if reuse_matches else [])
    with closing(sqlite3.connect(temporary, uri=True)) as database:
        with database:
            database.execute('ATTACH DATABASE ? AS previous', (source.resolve().as_uri() + '?mode=ro',))
            for table in tables:
                old_columns = [r[1] for r in database.execute(f'PRAGMA previous.table_info({table})')]
                new_columns = [r[1] for r in database.execute(f'PRAGMA main.table_info({table})')]
                if old_columns != new_columns:
                    raise ValueError('feature cache database schema changed')
                database.execute(f'INSERT INTO main.{table} SELECT * FROM previous.{table}')
        # sqlite3's context manager only commits; closing/checkpointing WAL
        # must happen before renaming the database, otherwise imported rows
        # remain in <temporary>-wal and silently disappear at the new path.
        database.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    temporary.replace(destination)
    pairs = []
    if reuse_matches:
        by_id = {iid: name for name, iid in images.items()}
        with closing(sqlite3.connect(destination.resolve().as_uri() + '?mode=ro', uri=True)) as database:
            for (pid,) in database.execute('SELECT pair_id FROM matches ORDER BY pair_id'):
                b = pid % 2_147_483_647
                a = (pid - b) // 2_147_483_647
                pairs.append(f'{by_id[a]} {by_id[b]}\n')
        Path(pairs_path).write_text(''.join(pairs))
    return {
        'reused': True, 'images': len(names), 'raw_matches_reused': reuse_matches,
        'raw_match_pairs': len(pairs), 'complete_matching_graph_reused': reuse_matches,
        'old_two_view_geometry_reused': False, 'camera_model': camera_model,
        'source_database': str(source), 'receipt': str(receipt_path),
    }
