"""Order, same-job identity, failures and cancellation-safe native integration."""

import importlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def main_first(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    return importlib.import_module("ooosplat_main_first")


@pytest.fixture
def scene(tmp_path, main_first):
    work = tmp_path / "work"
    folder, images = work / "colmap", work / "frames"
    folder.mkdir(parents=True)
    images.mkdir()
    database = folder / "database.db"
    with closing(sqlite3.connect(database)) as db:
        db.executescript("""
            CREATE TABLE cameras (camera_id INTEGER PRIMARY KEY, params BLOB);
            CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT, camera_id INTEGER);
            CREATE TABLE keypoints (image_id INTEGER PRIMARY KEY, data BLOB);
            CREATE TABLE descriptors (image_id INTEGER PRIMARY KEY, data BLOB);
            CREATE TABLE matches (pair_id INTEGER PRIMARY KEY, rows INTEGER, data BLOB);
            CREATE TABLE two_view_geometries (pair_id INTEGER PRIMARY KEY, rows INTEGER, data BLOB);
        """)
        db.execute("INSERT INTO cameras VALUES (1, ?)", (b"same-camera",))
        for i in range(1, 502):
            db.execute("INSERT INTO images VALUES (?, ?, 1)", (i, f"{i:06}.png"))
            for table in ("keypoints", "descriptors"):
                db.execute(f"INSERT INTO {table} VALUES (?, ?)", (i, b"actual-feature"))
        db.commit()
    processing = dict(
        commands=[
            dict(
                command="feature_extractor",
                effective_arguments=[
                    "feature_extractor",
                    "--image_path",
                    str(images),
                    "--database_path",
                    str(database),
                ],
            )
        ]
    )
    (folder / "splatcapture-processing.json").write_text(json.dumps(processing))
    args = [
        "sequential_matcher",
        "--database_path",
        str(database),
        "--FeatureMatching.use_gpu",
        "1",
        "--FeatureMatching.gpu_index",
        "0",
        "--SequentialMatching.overlap",
        "10",
        "--SequentialMatching.loop_detection",
        "1",
    ]
    env = {
        main_first.VARIABLE: main_first.PROFILE,
        "OOOSPLAT_COLMAP_BACKEND": "ooosplat-060",
        "GPU": "1",
        "CUDA_VISIBLE_DEVICES": "1",
    }
    return database, images, args, env


def test_opt_in_only_and_no_bridge_pair_imports(main_first, scene):
    _, _, args, env = scene
    matching = dict(upstream_command="sequential_matcher")
    assert main_first.plan(args, {}, matching) is None
    assert main_first.plan(["matches_importer"], env, None) is None
    assert main_first.plan(["mapper", "--input_path", "old"], env, None) is None
    assert main_first.plan(["sequential_matcher", "--help"], env, matching) is None
    assert main_first.plan(args, env, dict(upstream_command="exhaustive_matcher")) is None
    result = main_first.plan(args, env, matching)
    assert result["prepared_images"] == 501 and result["main_map_max_images"] == 500
    assert result["tri_ignore_two_view_tracks"] == 1
    assert result["sequential_arguments"] == args


@pytest.mark.parametrize(
    "variable,value",
    [
        ("OOOSPLAT_MAIN_MAP_MATCHING_PROFILE", "bad"),
        ("OOOSPLAT_MAIN_MAP_IMAGES", "5000"),
        ("OOOSPLAT_COLMAP_BACKEND", "conda42"),
    ],
)
def test_bad_profile_fails_visible(main_first, scene, variable, value):
    _, _, args, env = scene
    with pytest.raises(ValueError):
        main_first.plan(args, {**env, variable: value}, dict(upstream_command="sequential_matcher"))


def test_identity_excludes_matches_not_calibration_or_features(main_first, scene):
    database, _, _, _ = scene
    before = main_first.feature_identity(database)
    with closing(sqlite3.connect(database)) as db:
        db.execute("INSERT INTO matches VALUES (2147483649, 20, ?)", (b"match",))
        db.commit()
    assert main_first.feature_identity(database) == before
    with closing(sqlite3.connect(database)) as db:
        db.execute("UPDATE cameras SET params=?", (b"changed",))
        db.commit()
    assert main_first.feature_identity(database) != before


@pytest.mark.parametrize(
    "flag,value",
    [
        ("--SiftExtraction.normalization", "L2"),
        ("--FeatureExtraction.type", "ALIKED_N16ROT"),
    ],
)
def test_learned_rescue_never_reinterprets_different_features(
    main_first, scene, monkeypatch, flag, value
):
    import ooosplat_lightglue

    database, _, args, env = scene
    monkeypatch.setattr(ooosplat_lightglue, "configuration", lambda environment: {"test": True})
    receipt = database.parent / "splatcapture-processing.json"
    processing = json.loads(receipt.read_text())
    processing["commands"][0]["effective_arguments"] += [flag, value]
    receipt.write_text(json.dumps(processing))
    with pytest.raises(ValueError, match="L1_ROOT"):
        main_first.plan(args, env, dict(upstream_command="sequential_matcher"))


def fake_run(main_first, scene, monkeypatch, *, fail_at=None):
    database, images, args, env = scene
    calls = []
    import ooosplat_060_ba

    def select(command, **kwargs):
        assert kwargs["check"] and "LD_LIBRARY_PATH" not in kwargs["env"]
        calls.append("selection")
        destination = Path(command[command.index("--manifest") + 1])
        destination.write_text(
            json.dumps(dict(selected_files=[f"{i:06}.png" for i in range(1, 21)]))
        )

    monkeypatch.setattr(main_first.subprocess, "run", select)

    def build(pycolmap, binary, full, frames, output, names, kind, tri, timings):
        calls.extend(("exhaustive", "main_mapping"))
        assert kind == "images" and tri == 1 and full == database
        (output / "0").mkdir()
        (output / "0/cameras.bin").write_bytes(b"model")
        if fail_at == "main_map":
            raise RuntimeError("mapper failed")
        timings.update(main_matching_seconds=1.0, main_mapping_seconds=2.0)
        return {}, dict(selected_files=names, profile="ooosplat-upstream-gpu-v1")

    monkeypatch.setattr(main_first, "build", build)

    def sequential(command, db):
        calls.append("full_sequential")
        assert command[1:] == args and db == database
        if fail_at == "sequential":
            raise RuntimeError("sequential failed")

    monkeypatch.setattr(ooosplat_060_ba, "run", sequential)

    def merge(main, full):
        calls.append("merge_main_pairs")
        assert full == database
        return {"matches": 3, "two_view_geometries": 2}

    monkeypatch.setattr(main_first, "merge_main_pairs", merge)
    policy = main_first.plan(args, env, dict(upstream_command="sequential_matcher"))
    if fail_at:
        with pytest.raises(RuntimeError):
            main_first.run(policy, "/colmap", env, pycolmap=object())
        return calls, None
    result = main_first.run(policy, "/colmap", env, pycolmap=object())
    return calls, result


def test_actual_order_complete_only_after_both_phases(main_first, scene, monkeypatch):
    calls, receipt = fake_run(main_first, scene, monkeypatch)
    assert calls == [
        "selection",
        "exhaustive",
        "main_mapping",
        "full_sequential",
        "merge_main_pairs",
    ]
    assert receipt["status"] == "complete" and receipt["merged_pairs"]["two_view_geometries"] == 2
    database, images, args, env = scene
    path = database.parent / main_first.DIRECTORY / main_first.RECEIPT
    assert main_first.validate_receipt(path, database, images, receipt["selected_files"]) == receipt
    assert main_first.plan(args, env, dict(upstream_command="sequential_matcher")) is None
    with pytest.raises(ValueError):
        main_first.validate_receipt(path, database, images, receipt["selected_files"][::-1])


@pytest.mark.parametrize("failure", ["main_map", "sequential"])
def test_failed_phase_never_reports_completion_or_restarts(main_first, scene, monkeypatch, failure):
    calls, _ = fake_run(main_first, scene, monkeypatch, fail_at=failure)
    database, _, args, env = scene
    receipt = json.loads((database.parent / main_first.DIRECTORY / main_first.RECEIPT).read_text())
    assert receipt["status"] == "failed" and "merge_main_pairs" not in calls
    if failure == "main_map":
        assert "full_sequential" not in calls
    with pytest.raises(ValueError, match="incomplete"):
        main_first.plan(args, env, dict(upstream_command="sequential_matcher"))


def test_reuse_never_rematches_and_keeps_stable_ids(main_first, scene, monkeypatch):
    _, receipt = fake_run(main_first, scene, monkeypatch)
    database, images, _, _ = scene
    path = database.parent / main_first.DIRECTORY / main_first.RECEIPT
    reconstruction = SimpleNamespace(
        num_reg_images=lambda: 2,
        images={1: SimpleNamespace(name="000001.png"), 2: SimpleNamespace(name="000002.png")},
    )
    fake = SimpleNamespace(Reconstruction=lambda p: reconstruction)
    output = database.parent / "copy"
    output.mkdir()
    models, audit = main_first.reuse(
        fake, path, database, images, receipt["selected_files"], output, {}
    )
    assert list(models) == [0] and audit["reused_prebuilt_main_map"]
    assert (output / "0/cameras.bin").read_bytes() == b"model"
    with pytest.raises(ValueError, match="empty"):
        main_first.reuse(fake, path, database, images, receipt["selected_files"], output, {})


def test_only_owned_card_can_run(main_first, scene):
    database, images, args, env = scene
    policy = main_first.plan(args, env, dict(upstream_command="sequential_matcher"))
    with pytest.raises(ValueError, match="lease"):
        main_first.run(policy, "/colmap", {**env, "CUDA_VISIBLE_DEVICES": "6"}, pycolmap=object())
    assert not (database.parent / main_first.DIRECTORY).exists()


def test_pool_forwards_experiment_selector():
    source = (
        Path(__file__).resolve().parents[1] / "src/gsplat_service/ooosplat_pool.py"
    ).read_text()
    assert '"OOOSPLAT_MAIN_MAP_MATCHING_PROFILE"' in source


def test_engine_dispatch_precedes_existing_mapper():
    source = (Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py").read_text()
    assert source.index("main_first_policy = main_first_plan") < source.index(
        "large_policy = large_dataset_plan"
    )
    assert "os.execve(" in source and "start_new_session=True" not in source


def test_native_symlink_entry_resolves_real_helper(main_first, tmp_path, monkeypatch):
    import sys

    import ooosplat_engine as engine

    actual = Path(engine.__file__).resolve()
    alias = tmp_path / "colmap"
    alias.symlink_to(actual)
    monkeypatch.setattr(engine, "__file__", str(alias))
    monkeypatch.setattr(sys, "argv", [str(alias), "sequential_matcher", "--database_path", "db"])
    monkeypatch.setenv("GPU", "1")
    monkeypatch.setattr(engine, "engine_environment", lambda gpu: {})
    monkeypatch.setattr(engine, "routed_colmap_environment", lambda args, env: (env, None))
    monkeypatch.setattr(
        engine,
        "colmap_configuration",
        lambda env: {
            "backend": "native-success42",
            "binary": "/fake/colmap",
            "library_path": "/fake/lib",
        },
    )
    monkeypatch.setattr(engine, "verify_colmap", lambda config: None)
    monkeypatch.setattr(engine, "matching_arguments", lambda args, env: (args, None))
    monkeypatch.setattr(engine, "colmap_sfm_arguments", lambda args, env: args)
    monkeypatch.setattr(engine, "colmap_ba_arguments", lambda args, env: args)
    monkeypatch.setattr(engine, "matching_gpu_arguments", lambda args: args)
    monkeypatch.setattr(engine, "main_first_plan", lambda args, env, matching: {"test": True})
    calls = []

    class Dispatched(Exception):
        pass

    def capture(executable, args, env):
        calls.append((executable, args, env))
        raise Dispatched

    monkeypatch.setattr(engine.os, "execve", capture)
    with pytest.raises(Dispatched):
        engine.main()
    assert Path(calls[0][1][1]) == actual.with_name("ooosplat_main_first.py")
    assert Path(calls[0][1][1]).is_file()
