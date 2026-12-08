"""Keep the native multi-camera axis in the learned SfM and reshoot databases."""

from contextlib import closing
from pathlib import Path
import sqlite3

import numpy as np


def new_learned_database(source, destination, aliases):
    """Retain real IDs, cameras and rigs; discard SIFT observations before SP."""
    source = Path(source)
    destination = Path(destination)
    if destination.exists() or not aliases or len(set(aliases.values())) != len(aliases):
        raise ValueError("learned photo database needs a new path and unique aliases")
    if set(aliases) & set(aliases.values()):
        raise ValueError("learned photo aliases collide with source names")
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as native:
        with closing(sqlite3.connect(destination)) as db:
            native.backup(db)
            original = dict(db.execute("SELECT name,image_id FROM images"))
            if set(original) != set(aliases):
                raise ValueError("learned photos must cover the exact native inventory")
            for table in ("two_view_geometries", "matches", "keypoints", "descriptors"):
                db.execute(f"DELETE FROM {table}")
            db.executemany("UPDATE images SET name=? WHERE image_id=?",
                           [(alias, original[name]) for name, alias in aliases.items()])
            if db.execute("PRAGMA foreign_key_check").fetchone() is not None:
                raise ValueError("invalid photo camera, rig or frame references")
            db.commit()
    return {alias: original[name] for name, alias in aliases.items()}


def apply_calibration(db, cameras):
    """Update calibrated views only; retain unsolved views' native priors."""
    actual = {row[0]: row[1:] for row in db.execute(
        "SELECT camera_id,model,width,height FROM cameras")}
    cameras = tuple(cameras)
    if not cameras or len({camera.camera_id for camera in cameras}) != len(cameras):
        raise ValueError("multi-intrinsics calibration requires unique native cameras")
    updates = []
    for camera in cameras:
        if actual.get(camera.camera_id) != (int(camera.model), camera.width, camera.height):
            raise ValueError("photo calibration does not match its native pixel domain")
        params = np.asarray(camera.params, dtype="<f8")
        if not np.isfinite(params).all():
            raise ValueError("invalid photo calibration from SfM")
        updates.append((params.tobytes(), camera.camera_id))
    db.executemany("UPDATE cameras SET params=?,prior_focal_length=1 WHERE camera_id=?", updates)
    return len(updates)
