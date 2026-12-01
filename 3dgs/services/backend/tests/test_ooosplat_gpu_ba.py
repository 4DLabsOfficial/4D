"""GPU BA is explicit, backward compatible and limited to the leased card."""

import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def engine(monkeypatch):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "gpu_ba_engine_test", scripts / "ooosplat_engine.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def environment(engine):
    return {
        engine.BACKEND_VARIABLE: "native-success42",
        engine.BA_PROFILE_VARIABLE: engine.BA_PROFILE,
    }


@pytest.mark.parametrize(
    ("command", "prefix"), [("mapper", "Mapper.ba_"), ("bundle_adjuster", "BundleAdjustmentCeres.")]
)
def test_gpu_ba_replaces_duplicates_without_changing_quality(engine, environment, command, prefix):
    use = f"--{prefix}use_gpu"
    index = f"--{prefix}gpu_index"
    quality = ["--Mapper.ba_global_max_refinements", "5"] if command == "mapper" else []
    original = [
        command,
        "--input_path",
        "/reference",
        *quality,
        use,
        "0",
        index + "=6,7",
        use + "=0",
        index,
        "-1",
    ]
    actual = engine.colmap_ba_arguments(original, environment)
    assert actual == [command, "--input_path", "/reference", *quality, use, "1", index, "0"]
    assert engine.colmap_ba_arguments(actual, environment) == actual
    assert original[-1] == "-1"


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["mapper", "-h"],
        ["bundle_adjuster", "--help"],
        ["--version"],
        ["feature_extractor"],
        ["vocab_tree_matcher"],
        ["image_undistorter"],
    ],
)
def test_non_ba_commands_and_probes_unchanged(engine, environment, args):
    assert engine.colmap_ba_arguments(args, environment) == args


def test_legacy_parent_retains_cpu_defaults(engine):
    original = ["mapper", "--Mapper.ba_use_gpu", "0"]
    assert engine.ba_configuration({}) is None
    assert engine.colmap_ba_arguments(original, {}) == original


def test_invalid_selector_backend_and_missing_options_fail(engine, environment):
    with pytest.raises(ValueError, match="unknown BA profile"):
        engine.ba_configuration({**environment, engine.BA_PROFILE_VARIABLE: "invalid"})
    with pytest.raises(ValueError, match="pinned native"):
        engine.ba_configuration({**environment, engine.BACKEND_VARIABLE: "conda42"})
    with pytest.raises(ValueError, match="missing COLMAP"):
        engine.colmap_ba_arguments(["mapper", "--Mapper.ba_gpu_index"], environment)


def test_actual_engine_ba_uses_only_leased_physical_gpu(engine, environment, monkeypatch):
    for key, value in environment.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("GPU", "2")
    monkeypatch.setattr(engine, "verify_colmap", lambda config: config)
    monkeypatch.setattr(engine.sys, "argv", ["/test/colmap", "mapper", "--Mapper.ba_gpu_index=6,7"])
    captured = []

    def capture(executable, arguments, env):
        captured.append((arguments, env))
        raise RuntimeError("captured")

    monkeypatch.setattr(engine.os, "execve", capture)
    with pytest.raises(RuntimeError, match="captured"):
        engine.main()
    arguments, env = captured[0]
    assert arguments[-4:] == ["--Mapper.ba_use_gpu", "1", "--Mapper.ba_gpu_index", "0"]
    assert env["CUDA_VISIBLE_DEVICES"] == "2"
    assert engine.ba_configuration(environment)["gpu_requested"] is True
