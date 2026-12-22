"""Two-level dispatch, prepared DB safety, budget and API progress contracts."""

import hashlib
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def large(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location("large_test", scripts / "ooosplat_large.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def environment(large):
    return {
        large.PROFILE_VARIABLE: large.PROFILE,
        "OOOSPLAT_COLMAP_BACKEND": "native-success42",
        "GPU": "1",
        "CUDA_VISIBLE_DEVICES": "1",
    }


@pytest.fixture
def prepared(tmp_path):
    def create(count):
        work = tmp_path / str(count) / "work"
        folder, images = work / "colmap", work / "frames"
        folder.mkdir(parents=True)
        images.mkdir()
        database = folder / "database.db"
        names = [f"{index:06}.png" for index in range(count)]
        with closing(sqlite3.connect(database)) as db:
            db.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT)")
            db.execute("CREATE TABLE keypoints (image_id INTEGER PRIMARY KEY)")
            db.execute("CREATE TABLE descriptors (image_id INTEGER PRIMARY KEY)")
            db.execute("CREATE TABLE two_view_geometries (rows INTEGER)")
            db.executemany("INSERT INTO images VALUES (?, ?)", enumerate(names, start=1))
            for table in ("keypoints", "descriptors"):
                db.executemany(f"INSERT INTO {table} VALUES (?)", [(i + 1,) for i in range(count)])
            db.execute("INSERT INTO two_view_geometries VALUES (40)")
            db.commit()
        (folder / "splatcapture-matching.json").write_text(
            json.dumps(
                {
                    "prepared_images": count,
                    "database_path": str(database),
                    "selected_command": "vocab_tree_matcher",
                    "upstream_command": "exhaustive_matcher",
                }
            )
        )
        args = [
            "mapper",
            "--database_path",
            str(database),
            "--image_path",
            str(images),
            "--output_path",
            str(folder / "sparse"),
            "--Mapper.num_threads",
            "8",
            "--Mapper.ba_use_gpu",
            "1",
            "--Mapper.ba_gpu_index",
            "0",
        ]
        return args, names

    return create


@pytest.mark.parametrize("count", [2, 90, 249, 250])
def test_small_jobs_keep_original_mapper(large, environment, prepared, count):
    args, _ = prepared(count)
    assert large.plan(args, environment) is None


@pytest.mark.parametrize("count", [501, 2743, 4041, 5000, 5001])
def test_explicit_five_thousand_main_map_boundary(large, environment, prepared, count):
    args, _ = prepared(count)
    policy = large.plan(args, {**environment, "OOOSPLAT_MAIN_MAP_IMAGES": "5000"})
    if count <= 5000:
        assert policy is None
    else:
        assert policy["main_map_max_images"] == 5000
        assert policy["prepared_images"] == 5001


@pytest.mark.parametrize("count", [251, 501, 1920, 10000])
def test_large_jobs_keep_all_images_and_bound_only_main_map(large, environment, prepared, count):
    args, _ = prepared(count)
    source = Path(args[2])
    before = hashlib.sha256(source.read_bytes()).hexdigest()
    policy = large.plan(args, environment)
    assert policy["prepared_images"] == count
    assert policy["main_map_max_images"] == 250
    assert policy["all_source_images_retained"]
    assert policy["ba_function_tolerance"] == 0
    assert not policy["capture_order_known"]
    assert policy["effective_mapper_arguments"] == args
    assert hashlib.sha256(source.read_bytes()).hexdigest() == before


def test_video_order_and_high_tracks_preserved(large, environment, prepared):
    args, _ = prepared(550)
    metadata = Path(args[2]).parent / "splatcapture-matching.json"
    policy = json.loads(metadata.read_text())
    policy.update(selected_command="sequential_matcher", upstream_command="sequential_matcher")
    metadata.write_text(json.dumps(policy))
    actual = large.plan(args + ["--Mapper.tri_ignore_two_view_tracks=0"], environment)
    assert actual["capture_order_known"] and actual["input_kind"] == "video"
    assert actual["tri_ignore_two_view_tracks"] == "0"


@pytest.mark.parametrize(
    "args", [[], ["mapper", "-h"], ["feature_extractor"], ["mapper", "--input_path", "existing"]]
)
def test_old_jobs_probes_and_continuation_not_rerouted(large, environment, args):
    assert large.plan(args, environment) is None
    assert large.plan(["mapper", "--database_path", "/missing"], {}) is None


def test_explicit_incremental_mode_never_opens_database(large, environment):
    assert large.plan(["mapper"], {**environment, "OOOSPLAT_MAPPING_MODE": "incremental"}) is None


@pytest.mark.parametrize(
    "key,value",
    [
        ("OOOSPLAT_MAIN_MAP_IMAGES", "19"),
        ("OOOSPLAT_MAPPING_MODE", "bad"),
        ("OOOSPLAT_COLMAP_BACKEND", "conda42"),
        ("OOOSPLAT_LARGE_DATASET_PROFILE", "bad"),
    ],
)
def test_invalid_config_visible(large, environment, key, value):
    with pytest.raises(ValueError):
        large.configuration({**environment, key: value})


def test_never_overwrites_model_or_silently_discards_custom_options(large, environment, prepared):
    args, _ = prepared(501)
    with pytest.raises(ValueError, match="unsupported"):
        large.plan(args + ["--Mapper.random_seed", "42"], environment)
    output = Path(args[6])
    output.mkdir()
    (output / "cameras.bin").write_bytes(b"preserve")
    with pytest.raises(ValueError, match="nonempty"):
        large.plan(args, environment)
    assert (output / "cameras.bin").read_bytes() == b"preserve"


def test_matching_audit_is_required_and_must_describe_this_job(large, environment, prepared):
    args, _ = prepared(501)
    audit = Path(args[2]).parent / "splatcapture-matching.json"
    audit.write_text(json.dumps({"prepared_images": 999, "database_path": args[2]}))
    with pytest.raises(ValueError, match="does not describe"):
        large.plan(args, environment)
    audit.unlink()
    with pytest.raises(ValueError, match="recorded completed"):
        large.plan(args, environment)


def test_snapshot_preserves_source_and_existing_calibration(large, prepared, monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "two_level_test", scripts / "run_colmap42_two_level.py"
    )
    core = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(core)
    args, names = prepared(501)
    source = Path(args[2])
    before = source.read_bytes()
    destination = tmp_path / "snapshot.db"
    report = core.snapshot_prepared_database(source, destination, names)
    assert report["complete_matching_graph_reused"] and report["calibration_unchanged"]
    assert source.read_bytes() == before
    with closing(sqlite3.connect(destination)) as db:
        assert db.execute("SELECT COUNT(*) FROM images").fetchone()[0] == 501
    with pytest.raises(ValueError, match="must be new"):
        core.snapshot_prepared_database(source, destination, names)
    with pytest.raises(ValueError, match="inventory"):
        core.snapshot_prepared_database(source, tmp_path / "wrong.db", names[:-1])
    assert not (tmp_path / "wrong.db").exists()


def test_phase_progress_uses_work_boundaries_not_native_fake_total(large, prepared, environment):
    args, _ = prepared(501)
    policy = large.plan(args, environment)
    root = Path(args[2]).parents[2]
    target = root / "ooosplat" / "scene" / "work" / "colmap"
    target.mkdir(parents=True)
    path = target / large.POLICY_FILE
    policy["stage"] = "registration"
    path.write_text(json.dumps(policy))
    assert large.progress_message("Registered 9999 images", root) == (82, "Registering the remaining images")
    policy["stage"] = "main_map"
    path.write_text(json.dumps(policy))
    assert large.progress_message("unrelated", root) == (68, "Reconstructing the keyframe map (up to 250 images)")
    path.write_text("partial JSON")
    assert large.progress_message("ignored", root) is None


def test_native_entrypoint_keeps_single_gpu_and_dispatches_to_own_helper(
    large, prepared, environment, monkeypatch
):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    spec = importlib.util.spec_from_file_location(
        "large_engine_test", scripts / "ooosplat_engine.py"
    )
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr(engine, "verify_colmap", lambda config: config)
    args, _ = prepared(501)
    monkeypatch.setattr(engine.sys, "argv", ["colmap", *args])
    calls = []

    def capture(executable, argv, env):
        calls.append((executable, argv, env))
        raise RuntimeError("captured")

    monkeypatch.setattr(engine.os, "execve", capture)
    with pytest.raises(RuntimeError, match="captured"):
        engine.main()
    _, argv, env = calls[0]
    policy = json.loads(argv[2])
    assert Path(argv[1]).name == "ooosplat_large.py"
    assert policy["physical_gpu"] == 1 and policy["main_map_max_images"] == 250
    assert env["CUDA_VISIBLE_DEVICES"] == "1"
    assert "LD_PRELOAD" not in env


@pytest.mark.parametrize("gpu,visible", [(8, "8"), (6, "7"), (7, "6")])
def test_cancellation_and_locked_gpu_scope_stay_with_existing_job(large, environment, gpu, visible):
    with pytest.raises(ValueError, match="single GPU0-7"):
        large.run({}, "/unused", {**environment, "GPU": str(gpu), "CUDA_VISIBLE_DEVICES": visible})


@pytest.mark.parametrize("gpu", [6, 7])
def test_large_sfm_keeps_newly_authorized_single_gpu_lease(large, environment, prepared, monkeypatch, gpu):
    args, _ = prepared(501)
    selected = {**environment, "GPU": str(gpu), "CUDA_VISIBLE_DEVICES": str(gpu)}
    policy = large.plan(args, selected)
    calls = []
    def capture(command, **kwargs):
        calls.append(kwargs["env"])
        raise RuntimeError("selector captured before any GPU work")
    monkeypatch.setattr(large.subprocess, "run", capture)
    with pytest.raises(RuntimeError, match="selector captured"):
        large.run(policy, "/unused", selected)
    assert calls[0]["CUDA_VISIBLE_DEVICES"] == str(gpu)


def test_selector_uses_stage5_analysis_environment_without_native_loader_overrides(
    large, environment, prepared, monkeypatch
):
    args, _ = prepared(501)
    policy = large.plan(args, environment)
    calls = []

    def capture(command, **kwargs):
        calls.append((command, kwargs))
        raise RuntimeError("selector captured")

    monkeypatch.setattr(large.subprocess, "run", capture)
    with pytest.raises(RuntimeError, match="selector captured"):
        large.run(
            policy,
            "/unused",
            {**environment, "LD_PRELOAD": "/native/libcrypto", "LD_LIBRARY_PATH": "/native"},
        )
    command, options = calls[0]
    assert command[0] == "/data/3dgs/conda_envs/gsplat-ppisp/bin/python"
    assert Path(command[1]).name == "select_sfm_keyframes.py"
    assert command[command.index("--max-frames") + 1] == "250"
    assert options["env"]["CUDA_VISIBLE_DEVICES"] == "1"
    assert "LD_LIBRARY_PATH" not in options["env"] and "LD_PRELOAD" not in options["env"]


def test_smoke_zero_points_does_not_count_as_acceptance(large):
    import ooosplat_two_level_smoke as smoke

    tiny = smoke.smoke_validation(
        {"stage": "complete", "registered_images": 2, "points3D": 0},
        {"input_images": 90, "main_map": {"registered_images": 2}},
        90,
    )
    assert not all(tiny.values())
    assert not tiny["remaining_registration_exercised"] and not tiny["nonempty_geometry"]
    proper = smoke.smoke_validation(
        {"stage": "complete", "registered_images": 90, "points3D": 5000},
        {"input_images": 90, "main_map": {"registered_images": 60}},
        90,
    )
    assert all(proper.values())
