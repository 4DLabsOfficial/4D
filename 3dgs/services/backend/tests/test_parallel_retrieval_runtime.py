import importlib
import json
from pathlib import Path

import pytest


@pytest.fixture
def runtime(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / "scripts"))
    module = importlib.import_module("ooosplat_retrieval_runtime")
    engine = importlib.import_module("ooosplat_engine")
    monkeypatch.setattr(engine, "colmap_configuration", lambda env: {
        "binary": "/verified/native42", "sha256": "pinned", "library_path": "/verified/lib"})
    monkeypatch.setattr(engine, "verify_colmap", lambda config: config)
    database = tmp_path / "own.db"
    database.touch()
    return module, database


@pytest.mark.parametrize("method", ["vocab_tree_retriever", "vocab_tree_matcher", "sequential_matcher"])
def test_automatic_native_cpu_uses_safe_faiss_without_changing_candidate_parameters(runtime, method):
    module, db = runtime
    command = ["/pinned/060", method, "--database_path", str(db), "--num_images", "50", "--num_checks", "64"]
    env = {"OOOSPLAT_COLMAP_BACKEND": "ooosplat-060", "SPLAT_RUNTIME_SFM_THREADS": "auto",
           "CUDA_VISIBLE_DEVICES": "2", "OMP_THREAD_LIMIT": "12"}
    actual, selected, audit = module.select(command, env)
    assert actual[0] == "/verified/native42" and actual[1:len(command)] == command[1:]
    assert "OMP_THREAD_LIMIT" not in selected and selected["CUDA_VISIBLE_DEVICES"] == "2"
    assert audit["candidate_parameters_unchanged"] and audit["binary_sha256"] == "pinned"
    assert json.loads((db.parent / "splatcapture-retrieval-runtime.json").read_text())[0]["effective_arguments"] == actual
    if method == "vocab_tree_retriever":
        assert actual[-2:] == ["--num_threads", "-1"]
    assert command[0] == "/pinned/060" and env["OMP_THREAD_LIMIT"] == "12"


@pytest.mark.parametrize("method", ["feature_extractor", "exhaustive_matcher", "mapper", "bundle_adjuster"])
def test_gpu_features_exhaustive_matching_and_ba_keep_current_engine(runtime, method):
    module, db = runtime
    command = ["/pinned/060", method, "--database_path", str(db)]
    env = {"OOOSPLAT_COLMAP_BACKEND": "ooosplat-060", "SPLAT_RUNTIME_SFM_THREADS": "auto"}
    assert module.select(command, env) == (command, env, None)


def test_legacy_jobs_do_not_switch_engine(runtime):
    module, db = runtime
    command = ["/pinned/060", "vocab_tree_retriever", "--database_path", str(db), "--num_threads", "1"]
    env = {"SPLAT_RUNTIME_SFM_THREADS": "12", "OOOSPLAT_COLMAP_BACKEND": "ooosplat-060"}
    assert module.select(command, env) == (command, env, None)


def test_unknown_runtime_rejected_before_execution(runtime):
    module, db = runtime
    with pytest.raises(ValueError, match="unknown"):
        module.select(["colmap", "vocab_tree_retriever", "--database_path", str(db)],
                      {module.PROFILE_VARIABLE: "unverified"})


def test_pool_passes_explicit_runtime_choice():
    source = (Path(__file__).parents[1] / "src/gsplat_service/ooosplat_pool.py").read_text()
    assert '"OOOSPLAT_RETRIEVAL_RUNTIME",' in source
