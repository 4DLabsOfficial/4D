"""The 500-image main map uses upstream matching/mapper, not old capped SfM."""

import hashlib
import importlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def main_map(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    return importlib.import_module("ooosplat_main_map")


@pytest.fixture
def database(tmp_path, main_map):
    path = tmp_path / "source.db"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
            CREATE TABLE cameras (camera_id INTEGER PRIMARY KEY, params BLOB);
            CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT, camera_id INTEGER,
                                 FOREIGN KEY(camera_id) REFERENCES cameras(camera_id));
            CREATE TABLE keypoints (image_id INTEGER PRIMARY KEY, data BLOB,
                                    FOREIGN KEY(image_id) REFERENCES images(image_id));
            CREATE TABLE descriptors (image_id INTEGER PRIMARY KEY, data BLOB,
                                      FOREIGN KEY(image_id) REFERENCES images(image_id));
            CREATE TABLE frames (frame_id INTEGER PRIMARY KEY);
            CREATE TABLE frame_data (frame_id INTEGER, data_id INTEGER, sensor_type INTEGER);
            CREATE TABLE pose_priors (corr_data_id INTEGER, corr_sensor_type INTEGER);
            CREATE TABLE matches (pair_id INTEGER PRIMARY KEY, rows INTEGER, data BLOB);
            CREATE TABLE two_view_geometries (pair_id INTEGER PRIMARY KEY, rows INTEGER, data BLOB);
        """)
        db.execute("INSERT INTO cameras VALUES (1, ?)", (b"same-calibration",))
        for i in range(1, 7):
            db.execute("INSERT INTO images VALUES (?, ?, 1)", (i, f"{i}.png"))
            for table in ("keypoints", "descriptors"):
                db.execute(f"INSERT INTO {table} VALUES (?, ?)", (i, f"{table}-{i}".encode()))
            db.execute("INSERT INTO frames VALUES (?)", (i,))
            db.execute("INSERT INTO frame_data VALUES (?, ?, 0)", (i, i))
            db.execute("INSERT INTO pose_priors VALUES (?, 0)", (i,))
        for pair in ((1, 2), (2, 3), (3, 4), (5, 6)):
            pair_id = pair[0] * main_map.PAIR_BASE + pair[1]
            for table in ("matches", "two_view_geometries"):
                db.execute(f"INSERT INTO {table} VALUES (?, 20, ?)", (pair_id, b"old-pair"))
        db.commit()
    return path


def test_subset_retains_ids_pixels_features_and_calibration_not_large_matches(main_map, database):
    before = hashlib.sha256(database.read_bytes()).hexdigest()
    target = database.with_name("main.db")
    report = main_map.subset_database(database, target, ["1.png", "2.png", "3.png"])
    assert report["fresh_matching"] and report["stable_image_ids"]
    assert hashlib.sha256(database.read_bytes()).hexdigest() == before
    with closing(sqlite3.connect(target)) as db:
        assert db.execute("SELECT image_id FROM images").fetchall() == [(1,), (2,), (3,)]
        assert db.execute("SELECT params FROM cameras").fetchone()[0] == b"same-calibration"
        for table in ("keypoints", "descriptors"):
            assert (
                db.execute(f"SELECT data FROM {table} WHERE image_id=3").fetchone()[0]
                == f"{table}-3".encode()
            )
        for table in ("matches", "two_view_geometries"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
        for table in ("frames", "frame_data", "pose_priors"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 3


@pytest.mark.parametrize(
    "names",
    [[], ["1.png"], ["1.png", "1.png"], [f"{i}.png" for i in range(501)], ["1.png", "missing.png"]],
)
def test_invalid_selection_never_creates_database(main_map, database, names):
    target = database.with_name("invalid.db")
    with pytest.raises(ValueError):
        main_map.subset_database(database, target, names)
    assert not target.exists()


def test_cannot_overwrite_any_source_or_result(main_map, database):
    with pytest.raises(ValueError, match="must be new"):
        main_map.subset_database(database, database, ["1.png", "2.png"])


def test_learned_rescue_runs_after_native_exhaustive_before_mapper(
    main_map, database, tmp_path, monkeypatch
):
    import ooosplat_060_ba

    calls = []
    output = tmp_path / "sparse"
    output.mkdir()

    def run(command, db):
        calls.append(command[1])
        if command[1] == "mapper":
            (output / "0").mkdir()
            (output / "0/cameras.bin").write_bytes(b"model")

    monkeypatch.setattr(ooosplat_060_ba, "run", run)

    def rescue(db):
        calls.append("lightglue_verified_rescue")
        return {"status": "complete"}

    timings = {}
    _, report = main_map.build(
        SimpleNamespace(Reconstruction=lambda p: object()),
        Path("/colmap"),
        database,
        tmp_path,
        output,
        ["1.png", "2.png"],
        "images",
        1,
        timings,
        matching_rescue=rescue,
    )
    assert calls == ["exhaustive_matcher", "lightglue_verified_rescue", "mapper"]
    assert report["lightglue_rescue"]["status"] == "complete"
    assert "main_lightglue_rescue_seconds" in timings


@pytest.mark.parametrize("kind", ["images", "video"])
@pytest.mark.parametrize("tri", [0, 1])
def test_upstream_commands_only_add_gpu_ba(main_map, tmp_path, kind, tri):
    binary, db, images, output = (tmp_path / n for n in ("colmap", "main.db", "frames", "sparse"))
    matching, mapping = main_map.commands(binary, db, images, output, kind, tri)
    assert matching == [
        str(binary),
        "sequential_matcher" if kind == "video" else "exhaustive_matcher",
        "--database_path",
        str(db),
        "--FeatureMatching.use_gpu",
        "1",
        "--FeatureMatching.gpu_index",
        "0",
    ] + (["--SequentialMatching.overlap", "10"] if kind == "video" else [])
    assert mapping == [
        str(binary),
        "mapper",
        "--database_path",
        str(db),
        "--image_path",
        str(images),
        "--output_path",
        str(output),
    ] + (["--Mapper.tri_ignore_two_view_tracks", "0"] if tri == 0 else []) + [
        "--Mapper.ba_use_gpu",
        "1",
        "--Mapper.ba_gpu_index",
        "0",
    ]
    for option in (
        "num_threads",
        "random_seed",
        "max_num_models",
        "loop_detection",
        "function_tolerance",
    ):
        assert not any(option in v for v in matching + mapping)


def test_merge_replaces_only_selected_pairs_preserving_remaining_registration(main_map, database):
    subset = database.with_name("main.db")
    main_map.subset_database(database, subset, ["1.png", "2.png", "3.png"])
    with closing(sqlite3.connect(subset)) as db:
        for table in ("matches", "two_view_geometries"):
            db.execute(
                f"INSERT INTO {table} VALUES (?, 50, ?)", (main_map.PAIR_BASE + 2, b"official-new")
            )
        db.commit()
    counts = main_map.merge_main_pairs(subset, database)
    assert counts == {"matches": 1, "two_view_geometries": 1}
    with closing(sqlite3.connect(database)) as db:
        assert db.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 6
        for table in ("matches", "two_view_geometries"):
            assert (
                db.execute(
                    f"SELECT data FROM {table} WHERE pair_id=?", (main_map.PAIR_BASE + 2,)
                ).fetchone()[0]
                == b"official-new"
            )
            assert (
                db.execute(
                    f"SELECT data FROM {table} WHERE pair_id=?", (3 * main_map.PAIR_BASE + 4,)
                ).fetchone()[0]
                == b"old-pair"
            )
            assert (
                db.execute(
                    f"SELECT COUNT(*) FROM {table} WHERE pair_id=?", (2 * main_map.PAIR_BASE + 3,)
                ).fetchone()[0]
                == 0
            )


def test_processing_profile_selects_upstream_main_map_only_for_new_jobs(
    main_map, monkeypatch, tmp_path
):
    import ooosplat_large
    from ooosplat_routing import PROFILE, PROFILE_VARIABLE

    db = tmp_path / "database.db"
    with closing(sqlite3.connect(db)) as connection:
        connection.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT)")
        connection.executemany(
            "INSERT INTO images VALUES (?, ?)", [(i, f"{i}.png") for i in range(1, 502)]
        )
        connection.commit()
    (tmp_path / "splatcapture-matching.json").write_text(
        json.dumps(
            {
                "prepared_images": 501,
                "database_path": str(db),
                "selected_command": "vocab_tree_matcher",
                "upstream_command": "exhaustive_matcher",
            }
        )
    )
    images = tmp_path / "frames"
    images.mkdir()
    args = [
        "mapper",
        "--database_path",
        str(db),
        "--image_path",
        str(images),
        "--output_path",
        str(tmp_path / "sparse"),
    ]
    env = {
        ooosplat_large.PROFILE_VARIABLE: ooosplat_large.PROFILE,
        "OOOSPLAT_COLMAP_BACKEND": "native-success42",
    }
    assert ooosplat_large.plan(args, env)["main_map_profile"] is None
    assert (
        ooosplat_large.plan(args, {**env, PROFILE_VARIABLE: PROFILE})["main_map_profile"]
        == main_map.PROFILE
    )
