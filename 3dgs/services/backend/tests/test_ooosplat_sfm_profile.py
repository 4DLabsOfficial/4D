"""Explicit official SfM parameters, with legacy/in-flight compatibility."""

import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    path = Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py"
    spec = importlib.util.spec_from_file_location("sfm_profile_engine_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def environment(engine):
    return {
        engine.BACKEND_VARIABLE: "native-success42",
        engine.SFM_PROFILE_VARIABLE: engine.SFM_PROFILE,
    }


@pytest.mark.parametrize(
    "command",
    ["exhaustive_matcher", "sequential_matcher", "vocab_tree_matcher", "matches_importer"],
)
def test_matching_selects_official_seed_and_threads(engine, environment, command):
    original = [command, "--database_path", "/new/database.db", "--FeatureMatching.use_gpu", "1"]
    actual = engine.colmap_sfm_arguments(original, environment)
    assert original == actual[:-4]
    assert actual[-4:] == [
        "--FeatureMatching.num_threads",
        "32",
        "--TwoViewGeometry.random_seed",
        "42",
    ]
    assert engine.colmap_sfm_arguments(actual, environment) == actual


def test_profile_replaces_all_duplicate_option_forms(engine, environment):
    args = [
        "exhaustive_matcher",
        "--FeatureMatching.num_threads",
        "128",
        "--TwoViewGeometry.random_seed=-1",
        "--FeatureMatching.num_threads=64",
        "--TwoViewGeometry.random_seed",
        "0",
        "--database_path",
        "/new/database.db",
    ]
    assert engine.colmap_sfm_arguments(args, environment) == [
        "exhaustive_matcher",
        "--database_path",
        "/new/database.db",
        "--FeatureMatching.num_threads",
        "32",
        "--TwoViewGeometry.random_seed",
        "42",
    ]


@pytest.mark.parametrize(
    "seed", [[], ["--Mapper.random_seed", "-1"], ["--Mapper.random_seed", "42"]]
)
def test_mapper_bounds_threads_but_does_not_override_seed(engine, environment, seed):
    args = ["mapper", "--database_path", "/new/database.db", *seed]
    actual = engine.colmap_sfm_arguments(args, environment)
    assert actual == args + ["--Mapper.num_threads", "8"]
    assert engine.colmap_sfm_arguments(actual, environment) == actual


@pytest.mark.parametrize("backend", ["native-success42", "conda42"])
def test_absent_profile_keeps_inflight_arguments(engine, backend):
    env = {engine.BACKEND_VARIABLE: backend}
    original = ["mapper", "--Mapper.num_threads", "-1", "--Mapper.random_seed", "42"]
    actual = engine.colmap_sfm_arguments(original, env)
    assert actual == original and actual is not original
    assert engine.sfm_configuration(env) is None


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["-h"],
        ["--version"],
        ["mapper", "-h"],
        ["mapper", "--help"],
        ["sequential_matcher", "-h"],
        ["feature_extractor", "--image_path", "/frames"],
        ["image_undistorter", "--image_path", "/frames"],
    ],
)
def test_probes_and_other_commands_unchanged(engine, environment, args):
    assert engine.colmap_sfm_arguments(args, environment) == args


def test_invalid_profile_and_unverified_backend_fail_visibly(engine, environment):
    with pytest.raises(ValueError, match="unknown SfM profile"):
        engine.sfm_configuration({**environment, engine.SFM_PROFILE_VARIABLE: "unknown"})
    with pytest.raises(ValueError, match="pinned native COLMAP"):
        engine.sfm_configuration({**environment, engine.BACKEND_VARIABLE: "conda42"})
    with pytest.raises(ValueError, match="missing COLMAP option value"):
        engine.colmap_sfm_arguments(["mapper", "--Mapper.num_threads"], environment)


def test_native_execution_uses_profile_and_keeps_single_gpu(engine, environment, monkeypatch):
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GPU", "3")
    monkeypatch.setenv("LD_PRELOAD", "/unrelated.so")
    monkeypatch.setattr(engine, "verify_colmap", lambda config: config)
    args = ["exhaustive_matcher", "--FeatureMatching.use_gpu", "0", "--database_path", "/new/db"]
    monkeypatch.setattr(engine.sys, "argv", ["/test/colmap", *args])
    calls = []

    def capture(executable, arguments, env):
        calls.append((executable, arguments, env))
        raise RuntimeError("captured without execution")

    monkeypatch.setattr(engine.os, "execve", capture)
    with pytest.raises(RuntimeError, match="captured without execution"):
        engine.main()
    executable, actual, env = calls[0]
    assert executable == str(engine.NATIVE_COLMAP)
    assert actual[actual.index("--TwoViewGeometry.random_seed") + 1] == "42"
    assert actual[actual.index("--FeatureMatching.num_threads") + 1] == "32"
    assert actual[actual.index("--FeatureMatching.use_gpu") + 1] == "1"
    assert actual[actual.index("--FeatureMatching.gpu_index") + 1] == "0"
    assert env["CUDA_VISIBLE_DEVICES"] == "3"
    assert "LD_PRELOAD" not in env
    assert env["LD_LIBRARY_PATH"] == engine.NATIVE_LIBRARIES


@pytest.mark.parametrize("images", [True, False])
def test_new_photos_and_videos_use_full_upstream_cli_with_audit(
    engine, tmp_path, monkeypatch, images
):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "sfm_profile_pipeline_test", scripts / "ooosplat_pipeline.py"
    )
    pipeline = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pipeline)
    source, job = tmp_path / ("photos" if images else "video.mp4"), tmp_path / "job"
    if images:
        source.mkdir()
        monkeypatch.setenv("OOOSPLAT_PLAIN_SFM_PROFILE","plain-seeded-superpoint-lightglue-v1")
        def select_photos(command, **kwargs):
            assert command[1].endswith("ooosplat_photo_frames.py")
            Path(command[-2]).mkdir()
            Path(command[-1]).write_text("{}")
        monkeypatch.setattr(pipeline.subprocess,"run",select_photos)
    else:
        source.touch()
    job.mkdir()
    monkeypatch.setenv("GPU", "2")
    monkeypatch.delenv(engine.SFM_PROFILE_VARIABLE, raising=False)
    monkeypatch.delenv(engine.BACKEND_VARIABLE, raising=False)
    monkeypatch.setattr(pipeline.sys, "argv", ["pipeline", str(source), str(job)])
    monkeypatch.setattr(
        pipeline.subprocess, "check_output", lambda *_args, **_kwargs: pipeline.UPSTREAM + "\n"
    )
    monkeypatch.setattr(pipeline, "verify_colmap", lambda config: config)
    monkeypatch.setattr(pipeline, "colmap_configuration", lambda c: {"backend": "ooosplat-060"})
    monkeypatch.setattr(pipeline, "verify_geometry_runtime", lambda *a: {"unit_test": True})
    monkeypatch.setattr(pipeline.shutil, "which", lambda name: "/usr/bin/" + name)
    calls = []

    def capture(command, **kwargs):
        calls.append((command, kwargs["env"]))
        raise RuntimeError("captured upstream launch")

    monkeypatch.setattr(pipeline.subprocess, "Popen", capture)
    with pytest.raises(RuntimeError, match="captured upstream launch"):
        pipeline.main()
    command, env = calls[0]
    assert command[3:5] == ["generate", str(job / "photo-best-n" if images else source)]
    assert command[-2:] == ["--quality", "balanced"]
    assert env[engine.SFM_PROFILE_VARIABLE] == engine.SFM_PROFILE
    assert env[engine.BACKEND_VARIABLE] == "ooosplat-060"
    assert env["CUDA_VISIBLE_DEVICES"] == "2"
    audit = json.loads((job / "ooosplat-command.json").read_text())
    assert audit["command"] == command
    assert audit["sfm_profile"] == engine.sfm_configuration(environment=env)
    assert audit["sfm_profile"]["reuse_previous_reconstruction"] is False
    assert env[engine.BA_PROFILE_VARIABLE] == engine.BA_PROFILE_060
    assert audit["ba_profile"] == engine.ba_configuration(env)
