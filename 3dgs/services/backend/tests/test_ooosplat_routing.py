"""Actual 500/501 dispatch and unchanged upstream options, with CUDA/GPU BA."""

import hashlib
import importlib.util
import json
import sqlite3
from contextlib import closing
from pathlib import Path

import pytest


@pytest.fixture
def modules(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    import ooosplat_routing

    spec = importlib.util.spec_from_file_location(
        "routed_engine_test", scripts / "ooosplat_engine.py"
    )
    engine = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(engine)
    return ooosplat_routing, engine


@pytest.fixture
def environment(modules):
    routing, engine = modules
    return {
        routing.PROFILE_VARIABLE: routing.PROFILE,
        engine.BACKEND_VARIABLE: "native-success42",
        engine.SFM_PROFILE_VARIABLE: engine.SFM_PROFILE,
        engine.BA_PROFILE_VARIABLE: engine.BA_PROFILE,
        "OOOSPLAT_MATCHING_PROFILE": "adaptive-candidates-v1",
        "OOOSPLAT_LARGE_DATASET_PROFILE": "stage5-two-level-500-v1",
    }


@pytest.fixture
def prepared(tmp_path):
    def create(count):
        root = tmp_path / str(count)
        images = root / "frames"
        images.mkdir(parents=True)
        db = root / "database.db"
        with closing(sqlite3.connect(db)) as connection:
            connection.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT)")
            connection.executemany(
                "INSERT INTO images VALUES (?, ?)",
                ((i + 1, f"frame_{i:06d}.PNG") for i in range(count)),
            )
            connection.commit()
        for i in range(count):
            (images / f"frame_{i:06d}.PNG").touch()
        (images / "Thumbs.db").touch()
        return db, images

    return create


@pytest.mark.parametrize("count", [2, 90, 499, 500, 501, 1106])
@pytest.mark.parametrize(
    "command",
    ["feature_extractor", "exhaustive_matcher", "sequential_matcher", "mapper", "matches_importer"],
)
def test_actual_count_boundary_and_read_only_inputs(modules, environment, prepared, count, command):
    routing, engine = modules
    db, images = prepared(count)
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    args = [command, "--database_path", str(db)]
    if command == "feature_extractor":
        args += ["--image_path", str(images)]
    selected, audit = routing.colmap_environment(args, environment)
    assert (
        selected is not environment
        and environment[engine.SFM_PROFILE_VARIABLE] == engine.SFM_PROFILE
    )
    assert audit["prepared_images"] == count and audit["threshold"] == 500
    assert audit["route"] == ("upstream-small" if count <= 500 else "improved-large")
    for variable in routing.CONDITIONAL_PROFILES:
        assert selected.get(variable) == (None if count <= 500 else environment[variable])
    assert selected[engine.BA_PROFILE_VARIABLE] == engine.BA_PROFILE
    assert selected[engine.BACKEND_VARIABLE] == "native-success42"
    assert hashlib.sha256(db.read_bytes()).hexdigest() == before


@pytest.mark.parametrize(
    "args",
    [[], ["mapper", "-h"], ["exhaustive_matcher", "--help"], ["--version"], ["image_undistorter"]],
)
def test_probes_never_require_a_database(modules, environment, args):
    routing, _ = modules
    selected, audit = routing.colmap_environment(args, environment)
    assert selected == environment and audit is None


def test_old_parents_unchanged_and_missing_db_never_created(modules, environment, tmp_path):
    routing, _ = modules
    args = ["mapper", "--database_path", str(tmp_path / "missing.db")]
    old = {k: v for k, v in environment.items() if k != routing.PROFILE_VARIABLE}
    assert routing.colmap_environment(args, old) == (old, None)
    with pytest.raises(FileNotFoundError):
        routing.colmap_environment(args, environment)
    assert not (tmp_path / "missing.db").exists()


@pytest.mark.parametrize(
    "variable,value",
    [
        ("OOOSPLAT_PROCESSING_PROFILE", "invalid"),
        ("OOOSPLAT_COLMAP_BACKEND", "conda42"),
        ("OOOSPLAT_MAIN_MAP_IMAGES", "19"),
        ("OOOSPLAT_EXHAUSTIVE_MAX_IMAGES", "1000"),
    ],
)
def test_inconsistent_profile_rejected(modules, environment, variable, value):
    with pytest.raises(ValueError):
        modules[0].configuration({**environment, variable: value})


@pytest.mark.parametrize("command", ["exhaustive_matcher", "sequential_matcher", "mapper"])
def test_small_engine_preserves_upstream_options_and_requested_gpu_ba(
    modules, environment, prepared, monkeypatch, command
):
    routing, engine = modules
    db, _ = prepared(500)
    original = [command, "--database_path", str(db)]
    if command == "sequential_matcher":
        original += ["--SequentialMatching.overlap", "10"]
    if command in {"exhaustive_matcher", "sequential_matcher"}:
        original += ["--FeatureMatching.use_gpu", "1", "--FeatureMatching.gpu_index", "0"]
    else:
        original += ["--Mapper.tri_ignore_two_view_tracks", "0"]
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GPU", "2")
    monkeypatch.setattr(engine, "verify_colmap", lambda config: config)
    monkeypatch.setattr(engine.sys, "argv", ["/test/colmap", *original])
    calls = []

    def capture(executable, arguments, env):
        calls.append((arguments[1:], env))
        raise RuntimeError("captured safely")

    monkeypatch.setattr(engine.os, "execve", capture)
    with pytest.raises(RuntimeError, match="captured safely"):
        engine.main()
    actual, selected = calls[0]
    expected = original + (
        ["--Mapper.ba_use_gpu", "1", "--Mapper.ba_gpu_index", "0"] if command == "mapper" else []
    )
    if command == "sequential_matcher":
        expected = [
            "exhaustive_matcher", "--database_path", str(db),
            "--FeatureMatching.use_gpu", "1", "--FeatureMatching.gpu_index", "0",
        ]
    assert actual == expected
    assert selected["CUDA_VISIBLE_DEVICES"] == "2"
    assert engine.SFM_PROFILE_VARIABLE not in selected
    assert engine.BA_PROFILE_VARIABLE in selected
    proof = json.loads((db.parent / routing.POLICY_FILE).read_text())["commands"][-1]
    assert proof["route"] == "upstream-small" and proof["effective_arguments"] == actual
    if command == "sequential_matcher":
        assert proof["requested_command"] == "sequential_matcher"
        assert proof["command"] == "exhaustive_matcher"


def test_large_route_preserves_existing_matching_and_sfm(modules, environment, prepared):
    routing, engine = modules
    db, _ = prepared(501)
    args = ["exhaustive_matcher", "--database_path", str(db)]
    selected, audit = routing.colmap_environment(args, environment)
    assert selected == environment and audit["route"] == "improved-large"
    actual = engine.colmap_sfm_arguments(args, selected)
    assert actual[-4:] == [
        "--FeatureMatching.num_threads",
        "32",
        "--TwoViewGeometry.random_seed",
        "42",
    ]


def test_new_parents_select_the_routing_profile():
    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_pipeline.py"
    code = path.read_text()
    assert "env.setdefault(PROCESSING_PROFILE_VARIABLE, PROCESSING_PROFILE)" in code
    assert '"processing_policies": processing_policies' in code


def test_main_map_budget_does_not_change_matching_route(modules, environment, prepared):
    routing, _ = modules
    environment["OOOSPLAT_MAIN_MAP_IMAGES"] = "5000"
    config = routing.configuration(environment)
    assert config["threshold"] == 500 and config["main_map_max_images"] == 5000
    db, _ = prepared(2743)
    original = ["sequential_matcher", "--database_path", str(db)]
    selected, audit = routing.colmap_environment(original, environment)
    assert audit["route"] == "improved-large"
    assert selected["OOOSPLAT_MAIN_MAP_IMAGES"] == "5000"
    assert selected["OOOSPLAT_MATCHING_PROFILE"] == environment["OOOSPLAT_MATCHING_PROFILE"]
