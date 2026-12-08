"""Learned match rescue cannot replace features, valid geometry or production."""

import hashlib
import importlib
import json
import shutil
import sqlite3
import struct
import sys
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def glue(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    return importlib.import_module("ooosplat_lightglue")


@pytest.fixture
def db(tmp_path, glue):
    path = tmp_path / "main.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.executescript("""
            CREATE TABLE cameras (camera_id INTEGER PRIMARY KEY, params BLOB);
            CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT, camera_id INTEGER);
            CREATE TABLE keypoints (image_id INTEGER PRIMARY KEY,
                                    rows INTEGER, cols INTEGER, data BLOB);
            CREATE TABLE descriptors (image_id INTEGER PRIMARY KEY,
                                      rows INTEGER, cols INTEGER, data BLOB);
            CREATE TABLE matches (pair_id INTEGER PRIMARY KEY,
                                  rows INTEGER, cols INTEGER, data BLOB);
            CREATE TABLE two_view_geometries (pair_id INTEGER PRIMARY KEY,
                                             rows INTEGER, cols INTEGER, data BLOB, config INTEGER);
        """)
        connection.execute("INSERT INTO cameras VALUES (1, ?)", (b"original calibration",))
        for image in (1, 2, 3, 4, 10):
            connection.execute("INSERT INTO images VALUES (?, ?, 1)", (image, f"{image:06}.png"))
            connection.execute(
                "INSERT INTO keypoints VALUES (?, 100, 6, ?)", (image, b"original features")
            )
            connection.execute(
                "INSERT INTO descriptors VALUES (?, 100, 128, ?)", (image, b"original descriptors")
            )
        for a, b, raw, inliers in ((1, 2, 40, 30), (2, 3, 45, 20), (1, 10, 100, 0), (3, 4, 30, 30)):
            connection.execute(
                "INSERT INTO matches VALUES (?, ?, 2, ?)", (glue.pair_id(a, b), raw, b"raw")
            )
            connection.execute(
                "INSERT INTO two_view_geometries VALUES (?, ?, 2, ?, ?)",
                (glue.pair_id(a, b), inliers, b"geometry", 2 if inliers else 0),
            )
        connection.commit()
    return path


def test_off_requires_no_dependencies_and_unknown_profile_fails(glue):
    assert glue.configuration({}) is None
    with pytest.raises(ValueError, match="unknown"):
        glue.configuration({glue.VARIABLE: "mystery"})
    with pytest.raises(ValueError, match="isolated"):
        glue.configuration({glue.VARIABLE: glue.PROFILE})


def test_candidates_retain_nonlocal_pairs_full_ids_and_strict_budget(glue, db):
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    names = [f"{i:06}.png" for i in (1, 2, 3, 4, 10)]
    pairs = glue.candidate_pairs(db, names, 2, 1)
    assert pairs == [glue.pair_id(2, 3), glue.pair_id(1, 10)]
    assert glue.pair_id(1, 2) not in pairs
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before
    with pytest.raises(ValueError, match="inventory"):
        glue.candidate_pairs(db, names[:-1], 512, 4)


def test_pair_id_stable_sorted_and_rejects_invalid(glue):
    assert glue.pair_id(1, 10) == glue.pair_id(10, 1)
    for a, b in ((0, 2), (1, 1), (2, glue.PAIR_BASE)):
        with pytest.raises(ValueError):
            glue.pair_id(a, b)


def candidate_database(db, changes, glue):
    candidate = db.with_name("candidate.db")
    shutil.copy2(db, candidate)
    with closing(sqlite3.connect(candidate)) as connection:
        for pair, inliers, config, match_index in changes:
            data = struct.pack("<II", match_index, 1) * inliers
            for table in ("matches", "two_view_geometries"):
                connection.execute(
                    f"UPDATE {table} SET rows=?, data=? WHERE pair_id=?", (inliers, data, pair)
                )
            connection.execute(
                "UPDATE two_view_geometries SET config=? WHERE pair_id=?", (config, pair)
            )
        connection.commit()
    return candidate


def test_only_improved_native_verified_geometry_is_merged(glue, db):
    p1, p2, p3 = glue.pair_id(1, 2), glue.pair_id(2, 3), glue.pair_id(1, 10)
    candidate = candidate_database(db, [(p1, 10, 2, 1), (p2, 50, 2, 1), (p3, 100, 0, 1)], glue)
    from ooosplat_main_first import feature_identity

    before = feature_identity(db)
    result = glue.merge_verified(candidate, db, [p1, p2, p3])
    assert result["improved_pairs"] == [{"pair_id": p2, "old_inliers": 20, "new_inliers": 50}]
    assert result["unchanged_pairs"] == [p1, p3]
    assert feature_identity(db) == before
    with closing(sqlite3.connect(db)) as connection:
        assert (
            connection.execute("SELECT data FROM matches WHERE pair_id=?", (p1,)).fetchone()[0]
            == b"raw"
        )


def test_invalid_feature_index_rolls_back_entire_merge(glue, db):
    p1, p2 = glue.pair_id(1, 2), glue.pair_id(2, 3)
    candidate = candidate_database(db, [(p1, 50, 2, 1), (p2, 60, 2, 100)], glue)
    with pytest.raises(ValueError, match="original keypoints"):
        glue.merge_verified(candidate, db, [p1, p2])
    with closing(sqlite3.connect(db)) as connection:
        assert (
            connection.execute(
                "SELECT rows FROM two_view_geometries WHERE pair_id=?", (p1,)
            ).fetchone()[0]
            == 30
        )


def test_changed_intrinsics_or_features_never_accepted(glue, db):
    candidate = candidate_database(db, [], glue)
    with closing(sqlite3.connect(candidate)) as connection:
        connection.execute("UPDATE cameras SET params=?", (b"other job",))
        connection.commit()
    with pytest.raises(ValueError, match="identical"):
        glue.merge_verified(candidate, db, [])
    with pytest.raises(ValueError, match="identical"):
        glue.merge_verified(db, db, [])


@pytest.mark.parametrize("visible", ["6", "7", "1,2", "2"])
def test_forbidden_or_unleased_gpu_never_creates_workspace(glue, db, visible):
    with pytest.raises(ValueError, match="lease"):
        glue.rescue(db, Path("/not-used"), [], {}, {"GPU": "1", "CUDA_VISIBLE_DEVICES": visible})
    assert not (db.parent / "lightglue-rescue").exists()


def test_inference_failure_is_visible_and_cannot_mutate_main_geometry(glue, db, monkeypatch):
    import subprocess

    before = hashlib.sha256(db.read_bytes()).hexdigest()

    def failed(command, **kwargs):
        assert kwargs["check"]
        assert "LD_PRELOAD" not in kwargs["env"]
        assert "LD_LIBRARY_PATH" not in kwargs["env"]
        assert "http_proxy" not in kwargs["env"]
        assert "start_new_session" not in kwargs
        raise subprocess.CalledProcessError(1, command)

    monkeypatch.setattr(glue.subprocess, "run", failed)
    with pytest.raises(subprocess.CalledProcessError):
        glue.rescue(
            db,
            Path("/not-called/colmap"),
            [f"{i:06}.png" for i in (1, 2, 3, 4, 10)],
            {"max_pairs": 2, "neighbor_window": 1, "python": "/test/python"},
            {
                "GPU": "1",
                "CUDA_VISIBLE_DEVICES": "1",
                "LD_PRELOAD": "native",
                "LD_LIBRARY_PATH": "native",
                "http_proxy": "proxy",
            },
        )
    receipt = json.loads((db.parent / "lightglue-rescue/receipt.json").read_text())
    assert receipt["status"] == "failed"
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


def test_runtime_identity_is_hash_pinned_not_only_manifest_claim(glue, tmp_path, monkeypatch):
    source, weights = tmp_path / "source.py", tmp_path / "weights.pth"
    source.write_bytes(b"official test source")
    weights.write_bytes(b"official test weights")
    monkeypatch.setattr(glue, "SOURCE_SHA256", glue.digest(source))
    monkeypatch.setattr(glue, "WEIGHTS_SHA256", glue.digest(weights))
    manifest = {
        "source_commit": glue.SOURCE_COMMIT,
        "source": {"path": str(source), "sha256": glue.digest(source)},
        "weights": {"path": str(weights), "sha256": glue.digest(weights)},
    }
    (tmp_path / "runtime.json").write_text(json.dumps(manifest))
    env = {
        glue.VARIABLE: glue.PROFILE,
        "OOOSPLAT_MAIN_MAP_MATCHING_PROFILE": "exhaustive-then-sequential-v1",
        "OOOSPLAT_LIGHTGLUE_RUNTIME": str(tmp_path),
        "OOOSPLAT_LIGHTGLUE_PYTHON": sys.executable,
    }
    assert glue.configuration(env)["max_pairs"] == 512
    source.write_bytes(b"changed")
    manifest["source"]["sha256"] = glue.digest(source)
    (tmp_path / "runtime.json").write_text(json.dumps(manifest))
    with pytest.raises(ValueError, match="identity"):
        glue.configuration(env)


def test_feature_conversion_uses_colmap_convention_without_double_rootsift(glue):
    np = pytest.importorskip("numpy")
    module = importlib.import_module("ooosplat_lightglue_infer")
    keypoints = np.array([[0.5, 0.5, 0, -2, 2, 0], [10.5, 20.5, 3, 0, 0, 3]], dtype=np.float32)
    descriptors = np.zeros((2, 128), dtype=np.uint8)
    descriptors[:, :2] = [3, 4]
    result = module.convert_features(keypoints, descriptors, 100, 200)
    np.testing.assert_allclose(result["keypoints"], [[0, 0], [10, 20]])
    np.testing.assert_allclose(result["descriptors"][:, :2], [[0.6, 0.8], [0.6, 0.8]])
    np.testing.assert_allclose(result["scales"], [2, 3])
    np.testing.assert_allclose(result["oris"], [np.pi / 2, 0])
    np.testing.assert_array_equal(result["image_size"], [100, 200])


@pytest.mark.parametrize("blob", [None, b""])
@pytest.mark.parametrize("dtype,cols", [("<u4", 2), ("<f4", 4), ("<f4", 6), ("u1", 128)])
def test_native_zero_row_matrix_accepts_null_and_empty_blob(glue, blob, dtype, cols):
    np = pytest.importorskip("numpy")
    module = importlib.import_module("ooosplat_lightglue_infer")
    result = module.decode_database_matrix((0, cols, blob), dtype, columns={cols})
    assert result.shape == (0, cols)
    assert result.dtype == np.dtype(dtype)


def test_sqlite_native_empty_match_is_not_missing_or_corrupt(glue, tmp_path):
    np = pytest.importorskip("numpy")
    module = importlib.import_module("ooosplat_lightglue_infer")
    path = tmp_path / "empty-native-match.db"
    with closing(sqlite3.connect(path)) as connection:
        connection.execute(
            "CREATE TABLE matches(pair_id INTEGER, rows INTEGER, cols INTEGER, data BLOB)"
        )
        connection.execute("INSERT INTO matches VALUES (1, 0, 2, NULL)")
        row = connection.execute("SELECT rows, cols, data FROM matches WHERE pair_id=1").fetchone()
        result = module.decode_database_matrix(row, "<u4", columns={2})
        combined = np.unique(np.vstack([result, np.array([[2, 3]], dtype=np.uint32)]), axis=0)
    np.testing.assert_array_equal(combined, [[2, 3]])


@pytest.mark.parametrize("cols", [4, 6])
def test_empty_native_features_keep_shapes_without_filtering_images(glue, cols):
    module = importlib.import_module("ooosplat_lightglue_infer")
    keypoints = module.decode_database_matrix((0, cols, None), "<f4", columns={4, 6})
    descriptors = module.decode_database_matrix((0, 128, None), "u1", columns={128})
    result = module.convert_features(keypoints, descriptors, 1280, 720)
    assert result["keypoints"].shape == (0, 2)
    assert result["descriptors"].shape == (0, 128)
    assert result["scales"].shape == (0,)


@pytest.mark.parametrize(
    "record", [None, (1, 2, None), (-1, 2, b""), (0, 3, None), (1, 2, b"short"), (0, 2, b"extra")]
)
def test_corrupt_native_matrix_is_not_silently_treated_as_no_matches(glue, record):
    module = importlib.import_module("ooosplat_lightglue_infer")
    with pytest.raises(ValueError):
        module.decode_database_matrix(record, "<u4", columns={2})
