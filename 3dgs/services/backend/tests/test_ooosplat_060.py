"""Experimental 0.6 uses new engine/presets, without changing API or old jobs."""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))


def test_official_balanced_budget_and_ba_thresholds():
    from ooosplat_060_runtime import MANIFEST
    config = json.loads((MANIFEST.parents[1] / "config/pipeline-optimization.json").read_text())
    preset = config["brushProfiles"]["balanced"]
    assert (preset["totalSteps"], preset["maxSplats"], preset["maxResolution"]) == (
        15000, 1000000, 1920,
    )
    assert preset["densification"] == {
        "growthGradThreshold": 0.002, "growthSelectFraction": 0.12, "growthStopIter": 13000,
    }
    assert config["caspar"]["minimumKeypoints"] == 2000000
    assert config["caspar"]["minimumVerifiedMatches"] == 2000000


def test_new_ba_policy_does_not_inject_old_ceres_gpu_flags():
    from ooosplat_engine import ba_configuration, colmap_ba_arguments
    env = {"OOOSPLAT_COLMAP_BACKEND": "ooosplat-060", "OOOSPLAT_BA_PROFILE": "upstream-060-v1"}
    args = ["mapper", "--Mapper.ba_global_backend", "CASPAR", "--Mapper.ba_gpu_index", "0"]
    assert colmap_ba_arguments(args, env) == args
    assert ba_configuration(env)["small_adjustments"].startswith("Ceres CPU")


@pytest.mark.parametrize("command", ["mapper", "point_triangulator", "image_registrator", "bundle_adjuster"])
@pytest.mark.parametrize("gpu_index", [None, 0])
def test_two_level_ba_keeps_solver_quality_and_lease(command, gpu_index):
    from ooosplat_060_ba import arguments
    args = ["/new/colmap", command, "--output_path", "/new/out",
            "--Mapper.ba_use_gpu=1", "--Mapper.ba_gpu_index", "5",
            "--BundleAdjustmentCeres.use_gpu", "1",
            "--Mapper.ba_global_function_tolerance", "0"]
    actual = arguments(args, {"gpu_index": gpu_index})
    assert "--Mapper.ba_use_gpu=1" not in actual
    assert "--BundleAdjustmentCeres.use_gpu" not in actual
    assert actual[actual.index("--Mapper.ba_global_function_tolerance") + 1] == "0"
    assert ("CASPAR" in actual) == (gpu_index is not None)
    for flag in ("--Mapper.ba_gpu_index", "--BundleAdjustmentCaspar.gpu_index"):
        if flag in actual:
            assert actual[actual.index(flag) + 1] == "0"


@pytest.mark.parametrize("exit_code", [0, 1])
def test_caspar_retry_only_on_nonzero_preserves_failed_data(tmp_path, monkeypatch, exit_code):
    import ooosplat_060_ba as ba
    monkeypatch.setenv("OOOSPLAT_COLMAP_BACKEND", "ooosplat-060")
    monkeypatch.setenv("GPU", "3")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "3")
    monkeypatch.setattr(ba, "configuration", lambda _: {"binary": "/new/colmap", "library_path": "/new/lib"})
    monkeypatch.setattr(ba.subprocess, "check_output", lambda *a, **k: '{"gpu_index":0,"detail":"passed"}')
    ba.DISABLED.clear()
    database, output = tmp_path / "database.db", tmp_path / "model"
    database.touch()
    output.mkdir()
    calls = []

    def execute(command, **kwargs):
        calls.append(command)
        assert kwargs["env"]["CUDA_VISIBLE_DEVICES"] == "3"
        assert "LD_PRELOAD" not in kwargs["env"]
        (output / "partial.txt").write_text("owned experiment data")
        return SimpleNamespace(returncode=exit_code if len(calls) == 1 else 0)

    monkeypatch.setattr(ba.subprocess, "run", execute)
    receipt = ba.run(["/new/colmap", "mapper", "--output_path", str(output)], database)
    assert len(calls) == (2 if exit_code else 1)
    assert receipt["retried_ceres"] == bool(exit_code)
    if exit_code:
        assert (Path(receipt["failed_output"]) / "partial.txt").is_file()
        assert "CASPAR" not in calls[1]


def test_upstream_selector_is_compiled_not_reimplemented():
    root = Path(__file__).resolve().parents[3]
    source = (root / "tools/ooosplat-headless/src/ba_select.rs").read_text()
    assert "colmap_ba::select_for_mapper" in source
    assert "2_000_000" not in source
    assert "WorldMirror" not in source


def test_new_matcher_and_version_do_not_inherit_pycolmap_abi(monkeypatch):
    import ooosplat_060_ba as ba
    monkeypatch.setenv("OOOSPLAT_COLMAP_BACKEND", "ooosplat-060")
    monkeypatch.setenv("LD_LIBRARY_PATH", "/old/pycolmap/lib")
    monkeypatch.setenv("LD_PRELOAD", "/old/libcrypto.so")
    monkeypatch.setattr(ba, "configuration", lambda _: {"binary": "/new/colmap", "library_path": "/new/lib"})
    calls = []
    monkeypatch.setattr(ba.subprocess, "run", lambda *a, **kw: calls.append(kw))
    ba.run(["/new/colmap", "sequential_matcher", "--database_path", "/new/db"])
    assert calls[0]["env"]["LD_LIBRARY_PATH"] == "/new/lib"
    assert "LD_PRELOAD" not in calls[0]["env"]


def test_ba_never_overwrites_preexisting_or_symlinked_models(tmp_path, monkeypatch):
    import ooosplat_060_ba as ba
    monkeypatch.setenv("OOOSPLAT_COLMAP_BACKEND", "ooosplat-060")
    monkeypatch.setenv("GPU", "3")
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "3")
    monkeypatch.setattr(ba, "configuration", lambda _: {"binary": "/new/colmap", "library_path": "/new/lib"})
    monkeypatch.setattr(ba.subprocess, "check_output", lambda *a, **k: '{"gpu_index":0,"detail":"passed"}')
    ba.DISABLED.clear()
    database = tmp_path / "database.db"
    database.touch()
    output = tmp_path / "existing"
    output.mkdir()
    saved = output / "points3D.bin"
    saved.write_bytes(b"original model")
    calls = []
    monkeypatch.setattr(ba.subprocess, "run", lambda *a, **k: calls.append(a))
    with pytest.raises(ValueError, match="new empty"):
        ba.run(["/new/colmap", "mapper", "--output_path", str(output)], database)
    empty = tmp_path / "empty"
    empty.mkdir()
    linked = tmp_path / "linked"
    linked.symlink_to(empty, target_is_directory=True)
    with pytest.raises(ValueError, match="inside this job"):
        ba.run(["/new/colmap", "mapper", "--output_path", str(linked)], database)
    assert saved.read_bytes() == b"original model" and calls == []
