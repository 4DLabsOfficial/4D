from pathlib import Path
import sqlite3
import sys
from types import SimpleNamespace

import numpy as np
import pytest

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS))

from ooosplat_photo_calibration import apply_calibration, new_learned_database


def seed_database(path):
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE cameras(camera_id INTEGER PRIMARY KEY, model, width, height, params, prior_focal_length);
            CREATE TABLE images(image_id INTEGER PRIMARY KEY, name UNIQUE, camera_id REFERENCES cameras(camera_id));
            CREATE TABLE rigs(rig_id INTEGER PRIMARY KEY);
            CREATE TABLE frames(frame_id INTEGER PRIMARY KEY, rig_id REFERENCES rigs(rig_id));
            INSERT INTO rigs VALUES (1), (2);
            INSERT INTO frames VALUES (5,1),(18,2);
            INSERT INTO cameras VALUES (4,2,1920,1080,X'0100',0), (21,2,1440,1080,X'0100',0);
            INSERT INTO images VALUES (5,'frame_0001.png',4), (18,'frame_0002.png',21);
        """)
        for table in ("keypoints", "descriptors", "two_view_geometries", "matches"):
            db.execute(f"CREATE TABLE {table} (data BLOB)")
            db.execute(f"INSERT INTO {table} VALUES (X'ABCDEF')")


def test_fresh_learned_db_keeps_camera_frame_axis_and_removes_only_sift(tmp_path):
    source, new = tmp_path / "native.db", tmp_path / "learned.db"
    seed_database(source)
    assert new_learned_database(source, new, {"frame_0001.png": "sp_1.png", "frame_0002.png": "sp_2.png"}) == {
        "sp_1.png": 5, "sp_2.png": 18}
    with sqlite3.connect(new) as db:
        assert list(db.execute("SELECT image_id,name,camera_id FROM images")) == [(5,"sp_1.png",4),(18,"sp_2.png",21)]
        assert list(db.execute("SELECT * FROM frames")) == [(5,1),(18,2)]
        assert all(db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0 for table in
                   ("keypoints","descriptors","two_view_geometries","matches"))
    with sqlite3.connect(source) as db:
        assert db.execute("SELECT COUNT(*) FROM keypoints").fetchone()[0] == 1
        assert db.execute("SELECT name FROM images WHERE image_id=5").fetchone()[0] == "frame_0001.png"


def test_calibration_binds_each_id_and_preserves_unregistered_camera(tmp_path):
    source = tmp_path / "native.db"
    seed_database(source)
    camera = SimpleNamespace(camera_id=21, model=2, width=1440, height=1080,
                             params=np.array([1200, 720, 540, 0.1]))
    with sqlite3.connect(source) as db:
        assert apply_calibration(db, [camera]) == 1
        rows = dict((cid, (blob, prior)) for cid, blob, prior in
                    db.execute("SELECT camera_id,params,prior_focal_length FROM cameras"))
        assert rows[4] == (b"\x01\x00", 0)
        np.testing.assert_allclose(np.frombuffer(rows[21][0], dtype="<f8"), camera.params)
        assert rows[21][1] == 1
        camera.width = 1920
        with pytest.raises(ValueError, match="native pixel domain"):
            apply_calibration(db, [camera])
