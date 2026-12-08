"""Candidate selection, actual counts, input order, dependency and lease safety."""

import hashlib
import importlib.util
import json
import sqlite3
import struct
import sys
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def matching(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("matching_test", scripts / "ooosplat_matching.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def environment(matching, tmp_path):
    tree = tmp_path / "fixture-faiss.bin"
    # Unit tests validate dispatch/header/checksum, not native FAISS contents.
    tree.write_bytes(struct.pack("<iii", 2, 128, 64) + b"unit-test-payload")
    return {
        matching.MATCHING_PROFILE_VARIABLE: matching.MATCHING_PROFILE,
        "OOOSPLAT_COLMAP_BACKEND": "native-success42",
        "OOOSPLAT_VOCAB_TREE": str(tree),
        "OOOSPLAT_VOCAB_TREE_SHA256": hashlib.sha256(tree.read_bytes()).hexdigest(),
    }


@pytest.fixture
def database(tmp_path):
    def create(count):
        path = tmp_path / f"database-{count}.db"
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT)")
            connection.executemany(
                "INSERT INTO images VALUES (?, ?)",
                [(i, f"image{i:06d}.jpg") for i in range(count)],
            )
            connection.commit()
        return path

    return create


@pytest.mark.parametrize(
    "count,command", [(2, "exhaustive"), (500, "exhaustive"), (501, "vocab_tree")]
)
def test_auto_image_boundary_uses_real_database_count(
    matching, environment, database, count, command
):
    path = database(count)
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    args = ["exhaustive_matcher", "--database_path", str(path), "--FeatureMatching.use_gpu", "1"]
    output, audit = matching.matching_arguments(args, environment)
    assert output[0] == command + "_matcher"
    assert audit["prepared_images"] == count
    assert audit["candidate_pairs_exhaustive"] == (command == "exhaustive")
    assert audit["single_owned_gpu"] and not audit["loop_detection"]
    assert args[0] == "exhaustive_matcher"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    assert matching.matching_arguments(output, environment)[0] == output


@pytest.mark.parametrize("count", [2, 80, 501])
def test_video_is_sequential_plus_global_loop_candidates(matching, environment, database, count):
    args = [
        "sequential_matcher",
        "--database_path=" + str(database(count)),
        "--SequentialMatching.overlap",
        "10",
        "--FeatureMatching.gpu_index",
        "0",
        "--SequentialMatching.loop_detection=0",
    ]
    actual, audit = matching.matching_arguments(args, environment)
    assert actual[0] == "sequential_matcher"
    assert matching.option_value(actual, "--SequentialMatching.loop_detection") == "1"
    assert matching.option_value(actual, "--SequentialMatching.overlap") == "10"
    assert matching.option_value(actual, "--SequentialMatching.num_threads") == "32"
    assert audit["loop_detection"] and audit["vocabulary_tree"]["format_version"] == 2
    assert not any("min_index_distance" in a for a in actual)
    assert matching.matching_arguments(actual, environment)[0] == actual


def test_numeric_photo_names_are_not_assumed_to_be_capture_order(matching, environment, database):
    args = ["exhaustive_matcher", "--database_path", str(database(600))]
    assert matching.matching_arguments(args, environment)[0][0] == "vocab_tree_matcher"
    env = {**environment, "OOOSPLAT_IMAGE_ORDER": "filename"}
    output, _ = matching.matching_arguments(args, env)
    assert output[0] == "sequential_matcher"
    assert matching.option_value(output, "--SequentialMatching.overlap") == "10"
    with pytest.raises(ValueError, match="explicit filename capture order"):
        matching.matching_arguments(args, {**environment, "OOOSPLAT_MATCHING_MODE": "sequential"})


def test_mode_override_removes_command_specific_options_only(matching, environment, database):
    args = [
        "sequential_matcher",
        "--database_path",
        str(database(80)),
        "--SequentialMatching.overlap=10",
        "--SequentialMatching.loop_detection",
        "1",
        "--FeatureMatching.num_threads",
        "32",
        "--TwoViewGeometry.random_seed",
        "42",
    ]
    output, _ = matching.matching_arguments(
        args, {**environment, "OOOSPLAT_MATCHING_MODE": "vocab_tree"}
    )
    assert output[0] == "vocab_tree_matcher"
    assert not any(a.startswith("--SequentialMatching.") for a in output)
    assert matching.option_value(output, "--FeatureMatching.num_threads") == "32"
    assert matching.option_value(output, "--TwoViewGeometry.random_seed") == "42"
    output, _ = matching.matching_arguments(
        args, {**environment, "OOOSPLAT_MATCHING_MODE": "exhaustive"}
    )
    assert output[0] == "exhaustive_matcher"
    assert not any(a.startswith("--SequentialMatching.") for a in output)


@pytest.mark.parametrize(
    "args",
    [
        ["exhaustive_matcher", "--help"],
        ["sequential_matcher", "-h"],
        ["vocab_tree_matcher", "--version"],
        ["matches_importer", "--database_path", "/no/db"],
        ["feature_extractor"],
        ["mapper"],
        [],
    ],
)
def test_capability_probes_custom_pairs_other_commands_unchanged(matching, args):
    env = {matching.MATCHING_PROFILE_VARIABLE: "invalid-profile"}
    assert matching.matching_arguments(args, env) == (args, None)


def test_absent_profile_preserves_old_and_inflight_parents(matching):
    args = ["exhaustive_matcher", "--database_path", "/does-not-exist.db"]
    actual, audit = matching.matching_arguments(args, {})
    assert actual == args and actual is not args and audit is None


def test_bad_database_not_created_or_silently_ignored(matching, environment, tmp_path, database):
    missing = tmp_path / "nonexistent.db"
    with pytest.raises(FileNotFoundError):
        matching.matching_arguments(
            ["exhaustive_matcher", "--database_path", str(missing)], environment
        )
    assert not missing.exists()
    with pytest.raises(ValueError, match="at least two"):
        matching.matching_arguments(
            ["exhaustive_matcher", "--database_path", str(database(1))], environment
        )
    with pytest.raises(ValueError, match="exactly one"):
        matching.option_value(["--database_path=a", "--database_path", "b"], "--database_path")


@pytest.mark.parametrize("value", ["missing", "legacy", "corrupt"])
def test_tree_errors_visible_without_silent_exhaustive_fallback(
    matching, environment, database, value
):
    path = Path(environment["OOOSPLAT_VOCAB_TREE"])
    if value == "missing":
        path.unlink()
    elif value == "legacy":
        path.write_bytes(struct.pack("<iii", 32768, 128, 64))
    else:
        path.write_bytes(path.read_bytes() + b"corruption")
    args = ["exhaustive_matcher", "--database_path", str(database(600))]
    with pytest.raises((ValueError, FileNotFoundError)):
        matching.matching_arguments(args, environment)
    # Small collections need no retrieval dependency at all.
    args[2] = str(database(90))
    assert matching.matching_arguments(args, environment)[0][0] == "exhaustive_matcher"


@pytest.mark.parametrize(
    "key,value",
    [
        ("OOOSPLAT_MATCHING_PROFILE", "unknown"),
        ("OOOSPLAT_COLMAP_BACKEND", "conda42"),
        ("OOOSPLAT_MATCHING_MODE", "typo"),
        ("OOOSPLAT_IMAGE_ORDER", "guess"),
        ("OOOSPLAT_EXHAUSTIVE_MAX_IMAGES", "1"),
        ("OOOSPLAT_VOCAB_TREE_SHA256", "bad"),
    ],
)
def test_invalid_config_rejected(matching, environment, key, value):
    with pytest.raises(ValueError):
        matching.matching_configuration({**environment, key: value})


def test_real_engine_entrypoint_keeps_native_single_gpu_geometry_and_audit(
    matching, environment, database, monkeypatch
):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    spec = importlib.util.spec_from_file_location(
        "adaptive_engine_test", scripts / "ooosplat_engine.py"
    )
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GPU", "5")
    monkeypatch.setenv(engine.SFM_PROFILE_VARIABLE, engine.SFM_PROFILE)
    monkeypatch.setenv("OOOSPLAT_MATCHING_GPU_POOL", "0,1,2,3,4,5,6,7")
    monkeypatch.setattr(engine, "verify_colmap", lambda c: c)
    db = database(700)
    monkeypatch.setattr(sys, "argv", ["colmap", "exhaustive_matcher", "--database_path", str(db)])
    calls = []

    def capture(binary, argv, env):
        calls.append((binary, argv, env))
        raise RuntimeError("captured real engine exec")

    monkeypatch.setattr(engine.os, "execve", capture)
    with pytest.raises(RuntimeError, match="captured real engine exec"):
        engine.main()
    binary, argv, env = calls[0]
    assert binary == str(engine.NATIVE_COLMAP) and argv[1] == "vocab_tree_matcher"
    assert env["CUDA_VISIBLE_DEVICES"] == "5"
    assert matching.option_value(argv, "--FeatureMatching.gpu_index") == "0"
    assert matching.option_value(argv, "--FeatureMatching.num_threads") == "32"
    assert matching.option_value(argv, "--TwoViewGeometry.random_seed") == "42"
    audit = json.loads((db.parent / "splatcapture-matching.json").read_text())
    assert audit["prepared_images"] == 700 and audit["physical_gpu"] == 5
    assert audit["effective_arguments"] == argv[1:]


def test_pipeline_pins_profile_for_new_jobs_only(matching, monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    spec = importlib.util.spec_from_file_location(
        "adaptive_pipeline_test", scripts / "ooosplat_pipeline.py"
    )
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    video, job = tmp_path / "video.mp4", tmp_path / "job"
    video.touch()
    job.mkdir()
    monkeypatch.setenv("GPU", "1")
    monkeypatch.delenv(matching.MATCHING_PROFILE_VARIABLE, raising=False)
    monkeypatch.setattr(sys, "argv", ["pipeline", str(video), str(job)])
    monkeypatch.setattr(pipeline.subprocess, "check_output", lambda *a, **kw: pipeline.UPSTREAM)
    monkeypatch.setattr(pipeline, "verify_colmap", lambda c: c)
    monkeypatch.setattr(pipeline, "colmap_configuration", lambda c: {"backend": "ooosplat-060"})
    monkeypatch.setattr(pipeline, "verify_geometry_runtime", lambda *a: {"unit_test": True})
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: "/usr/bin/" + name)
    calls = []

    def capture(command, **kwargs):
        calls.append(kwargs["env"])
        raise RuntimeError("captured new upstream launch")

    monkeypatch.setattr(pipeline.subprocess, "Popen", capture)
    with pytest.raises(RuntimeError, match="captured new upstream launch"):
        pipeline.main()
    assert calls[0][matching.MATCHING_PROFILE_VARIABLE] == matching.MATCHING_PROFILE
    audit = json.loads((job / "ooosplat-command.json").read_text())
    assert audit["matching_profile"]["mode"] == "auto"
    assert audit["quality"] == "balanced" and audit["gpu"] == 1


def test_native_smoke_prunes_only_its_copy_with_colmap42_rig_schema(
    matching, monkeypatch, tmp_path
):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    spec = importlib.util.spec_from_file_location(
        "smoke_test", scripts / "ooosplat_matching_smoke.py"
    )
    smoke = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(smoke)
    source, target = tmp_path / "reference.db", tmp_path / "copy.db"
    with closing(sqlite3.connect(source)) as db:
        db.executescript("""
            CREATE TABLE images(image_id INTEGER PRIMARY KEY, name TEXT);
            CREATE TABLE keypoints(image_id INTEGER PRIMARY KEY);
            CREATE TABLE descriptors(image_id INTEGER PRIMARY KEY);
            CREATE TABLE pose_priors(pose_prior_id INTEGER PRIMARY KEY, corr_data_id INTEGER);
            CREATE TABLE frame_data(frame_id INTEGER, data_id INTEGER);
            CREATE TABLE frames(frame_id INTEGER PRIMARY KEY);
            CREATE TABLE matches(pair_id INTEGER PRIMARY KEY);
            CREATE TABLE two_view_geometries(pair_id INTEGER PRIMARY KEY);
        """)
        for i in range(1, 5):
            db.execute("INSERT INTO images VALUES (?, ?)", (i, f"image{i:06d}.jpg"))
            for table in ("keypoints", "descriptors", "frames"):
                db.execute(f"INSERT INTO {table} VALUES (?)", (i,))
            for table in ("pose_priors", "frame_data"):
                db.execute(f"INSERT INTO {table} VALUES (?, ?)", (i, i))
        db.execute("INSERT INTO matches VALUES (123)")
        db.execute("INSERT INTO two_view_geometries VALUES (123)")
        db.commit()
    before = smoke.sha256(source)
    smoke.prepare(source, target, 2)
    assert smoke.sha256(source) == before
    with closing(sqlite3.connect(target)) as db:
        for table in ("images", "keypoints", "descriptors", "pose_priors", "frame_data", "frames"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 2
        for table in ("matches", "two_view_geometries"):
            assert db.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0] == 0
    with pytest.raises(FileExistsError):
        smoke.prepare(source, target, 2)


@pytest.mark.parametrize(
    "command,label",
    [
        ("exhaustive_matcher", "Exhaustive matching"),
        ("sequential_matcher", "Sequential and loop matching"),
        ("vocab_tree_matcher", "Vocabulary-tree matching"),
    ],
)
def test_app_status_uses_actual_matcher_not_old_upstream_label(matching, tmp_path, command, label):
    import ooosplat_pipeline as pipeline

    path = tmp_path / "ooosplat/project/work/colmap/splatcapture-matching.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"selected_command": command}))
    assert pipeline.matching_progress_message(tmp_path) == "COLMAP CUDA: " + label
    path.write_text("invalid-status-metadata")
    assert "Feature matching (automatic routing)" in pipeline.matching_progress_message(tmp_path)
