import importlib.util
import sys
from pathlib import Path

import pytest


@pytest.fixture
def engine(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    spec = importlib.util.spec_from_file_location(
        "single_gpu_engine_test",
        Path(__file__).resolve().parents[3] / "scripts/ooosplat_engine.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("gpu", range(8))
def test_environment_isolates_one_owned_card_even_with_old_pool(engine, monkeypatch, gpu):
    monkeypatch.setenv("OOOSPLAT_MATCHING_GPU_POOL", "0,1,2,3,4,5")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "0,1,2,3,4,5,6,7")
    assert engine.engine_environment(gpu)["CUDA_VISIBLE_DEVICES"] == str(gpu)


@pytest.mark.parametrize("gpu", [-1, 8])
def test_reserved_cards_are_still_forbidden(engine, gpu):
    with pytest.raises(ValueError, match="authorized"):
        engine.engine_environment(gpu)


def test_indices_normalized_without_changing_pairs_seed_or_input(engine):
    original = [
        "exhaustive_matcher",
        "--FeatureMatching.gpu_index=-1",
        "--SiftMatching.gpu_index",
        "0,1,2,3,4,5",
        "--database_path",
        "/one/database.db",
        "--TwoViewGeometry.random_seed",
        "42",
    ]
    expected = [
        "exhaustive_matcher",
        "--FeatureMatching.gpu_index",
        "0",
        "--database_path",
        "/one/database.db",
        "--TwoViewGeometry.random_seed",
        "42",
    ]
    assert engine.matching_gpu_arguments(original) == expected
    assert engine.matching_gpu_arguments(expected) == expected
    assert original[1] == "--FeatureMatching.gpu_index=-1"


@pytest.mark.parametrize("flag", ["--FeatureMatching.gpu_index", "--SiftMatching.gpu_index"])
def test_missing_index_value_rejected(engine, flag):
    with pytest.raises(ValueError, match="missing matching GPU index"):
        engine.matching_gpu_arguments(["exhaustive_matcher", flag, "--database_path", "/db"])


@pytest.mark.parametrize(
    "command",
    ["exhaustive_matcher", "sequential_matcher", "vocab_tree_matcher", "matches_importer"],
)
@pytest.mark.parametrize("gpu", [0, 3, 5, 6, 7])
def test_real_entrypoint_never_borrows_cards(engine, monkeypatch, capsys, command, gpu):
    monkeypatch.setenv("GPU", str(gpu))
    monkeypatch.setenv(engine.BACKEND_VARIABLE, "native-success42")
    monkeypatch.setenv(engine.SFM_PROFILE_VARIABLE, engine.SFM_PROFILE)
    # Deliberately omit loan paths/claim tokens: stale pool selectors must not
    # access locks or claims, query other GPUs or widen CUDA_VISIBLE_DEVICES.
    monkeypatch.setenv("OOOSPLAT_MATCHING_GPU_POOL", "0,1,2,3,4,5")
    monkeypatch.setattr(engine, "verify_colmap", lambda configuration: configuration)

    def forbid_probe(*args, **kwargs):
        pytest.fail("single-card matching must not probe or borrow other cards")

    monkeypatch.setattr(engine.subprocess, "check_output", forbid_probe)
    calls = []

    class ExecCaptured(Exception):
        pass

    def capture_exec(executable, argv, environment):
        calls.append((executable, argv, environment))
        raise ExecCaptured

    monkeypatch.setattr(engine.os, "execve", capture_exec)
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "colmap",
            command,
            "--database_path",
            "/one/database.db",
            "--FeatureMatching.use_gpu",
            "0",
            "--FeatureMatching.gpu_index=0,1,2,3,4,5",
        ],
    )
    with pytest.raises(ExecCaptured):
        engine.main()
    assert len(calls) == 1
    executable, argv, environment = calls[0]
    assert executable == str(engine.NATIVE_COLMAP)
    assert environment["CUDA_VISIBLE_DEVICES"] == str(gpu)
    assert argv[argv.index("--FeatureMatching.gpu_index") + 1] == "0"
    assert argv[argv.index("--FeatureMatching.use_gpu") + 1] == "1"
    assert argv[argv.index("--FeatureMatching.num_threads") + 1] == "32"
    assert argv[argv.index("--TwoViewGeometry.random_seed") + 1] == "42"
    assert argv[argv.index("--database_path") + 1] == "/one/database.db"
    assert sum(arg.startswith("--FeatureMatching.gpu_index") for arg in argv) == 1
    assert f"single physical GPU={gpu}" in capsys.readouterr().err
