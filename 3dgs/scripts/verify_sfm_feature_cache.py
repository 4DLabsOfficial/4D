"""CPU-only COLMAP 4.2 ABI regression, using synthetic features, not a quality test.

Pass an existing RGB photo to infer image dimensions. All fixture databases and
receipts are written into a new temporary directory, never production job files.
Run with the same PyCOLMAP/Ceres installation as the deployed SfM pipeline.
"""
from __future__ import annotations

import argparse
import itertools
import json
import os
import sqlite3
import tempfile
from pathlib import Path

import numpy as np
import pycolmap

from sfm_feature_cache import digest, matching_contract, record_features, record_matching, reuse_database


def validate(photo: Path, parent: Path):
    with tempfile.TemporaryDirectory(prefix="sfm-cache-abi-", dir=parent) as temporary:
        root = Path(temporary)
        names = [f"frame_{i:08d}.jpg" for i in range(3)]
        for name in names:
            os.link(photo, root / name)
        src, dst, receipt, pairs = (root / n for n in ("source.db", "new.db", "receipt.json", "pairs.txt"))
        camera = pycolmap.infer_camera_from_image(photo)
        width, height = camera.width, camera.height
        focal = 1.2 * width
        rng = np.random.default_rng(42)
        xyz = rng.uniform([-1, -1, 4], [1, 1, 8], (80, 3))
        descriptors = rng.integers(0, 256, (80, 128), dtype=np.uint8)
        with pycolmap.Database.open(src) as db:
            # Deliberately scramble insertion order. COLMAP must use filenames.
            for i in (2, 0, 1):
                cam = pycolmap.Camera.create_from_model_name(i + 1, "SIMPLE_PINHOLE", focal, width, height)
                cid = db.write_camera(cam)
                sensor = pycolmap.sensor_t(pycolmap.SensorType.CAMERA, cid)
                rig = pycolmap.Rig()
                rig.add_ref_sensor(sensor)
                rid = db.write_rig(rig)
                iid = i + 11
                db.write_image(pycolmap.Image(name=names[i], camera_id=cid, image_id=iid), use_image_id=True)
                frame = pycolmap.Frame(rig_id=rid)
                frame.add_data_id(pycolmap.data_t(sensor, iid))
                db.write_frame(frame)
                xy = (xyz[:, :2] - [i * 0.15, 0]) / xyz[:, 2:3] * focal + [width / 2, height / 2]
                keypoints = np.c_[xy, np.tile([1, 0, 0, 1], (len(xy), 1))].astype(np.float32)
                db.write_keypoints(iid, keypoints)
                db.write_descriptors(iid, pycolmap.FeatureDescriptors(pycolmap.FeatureExtractorType.SIFT, descriptors))
            for a, b in itertools.combinations(range(11, 14), 2):
                db.write_matches(a, b, np.c_[np.arange(80), np.arange(80)].astype(np.uint32))
        pairs.write_text("".join(f"{names[a]} {names[b]}\n" for a, b in itertools.combinations(range(3), 2)))
        verifier = pycolmap.GeometricVerifierOptions(num_threads=2, rig_verification=False,
                                                    use_existing_relative_pose=False)
        pycolmap.geometric_verification(src, verifier_options=verifier)
        extraction, matching = pycolmap.FeatureExtractionOptions(), pycolmap.FeatureMatchingOptions()
        pairing = pycolmap.SequentialPairingOptions()
        contract = matching_contract(matching, method="sequential-loop", pairing=pairing)
        record_features(receipt, root, names, extraction, pycolmap.__version__)
        record_matching(receipt, contract)
        source_hash = digest(src)
        report = reuse_database(pycolmap, source=src, receipt_path=receipt, destination=dst,
                                image_path=root, names=names, camera_model="OPENCV",
                                extraction_options=extraction, contract=contract, pairs_path=pairs)
        assert report.get("complete_matching_graph_reused") and report["raw_match_pairs"] == 3, report
        with sqlite3.connect(dst) as db, sqlite3.connect(src) as old:
            assert old.execute("SELECT COUNT(*) FROM two_view_geometries WHERE rows>0").fetchone()[0] == 3
            assert db.execute("SELECT COUNT(*) FROM two_view_geometries").fetchone()[0] == 0
            for table in ("keypoints", "descriptors", "matches"):
                assert db.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall() == old.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
        with pycolmap.Database.open(dst) as db:
            assert db.num_cameras() == 1 and db.num_frames() == 3 and db.num_rigs() == 1
            assert {i.camera_id for i in db.read_all_images()} == {db.read_all_cameras()[0].camera_id}
            assert db.read_all_cameras()[0].model_name == "OPENCV"
            order = pycolmap.SequentialPairingOptions(overlap=1, quadratic_overlap=False, loop_detection=False)
            generator = pycolmap.SequentialPairGenerator(order, db)
            actual = []
            while not generator.has_finished():
                actual.extend(generator.next())
            assert {(min(a, b), max(a, b)) for a, b in actual} == {(11, 12), (12, 13)}, actual
        pycolmap.geometric_verification(dst, verifier_options=verifier)
        with sqlite3.connect(dst) as db:
            assert db.execute("SELECT COUNT(*) FROM two_view_geometries WHERE rows>0").fetchone()[0] == 3
        assert digest(src) == source_hash
        # Changed matcher options can reuse pixels/features but must not reuse
        # the old pairing graph or skip the new matching controller.
        changed_contract = dict(contract, method="different-matcher")
        partial = reuse_database(pycolmap, source=src, receipt_path=receipt,
                                 destination=root / "features-only.db", image_path=root,
                                 names=names, camera_model="OPENCV", extraction_options=extraction,
                                 contract=changed_contract, pairs_path=root / "unused-pairs.txt")
        assert partial["reused"] and not partial["raw_matches_reused"]
        with sqlite3.connect(root / "features-only.db") as db:
            assert db.execute("SELECT COUNT(*) FROM descriptors").fetchone()[0] == 3
            assert db.execute("SELECT COUNT(*) FROM matches").fetchone()[0] == 0
        report.update(passed=True, source_unmodified=True, verified_geometry_pairs=3,
                      chronological_neighbors=True, features_only_on_matcher_change=True,
                      synthetic_features=True, gpu_used=False)
        # Omit temporary paths from the durable regression report.
        for key in ("source_database", "receipt"):
            report.pop(key, None)
        print(json.dumps(report), flush=True)
        return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("photo", type=Path)
    parser.add_argument("--work-parent", type=Path, required=True)
    args = parser.parse_args()
    validate(args.photo, args.work_parent)
