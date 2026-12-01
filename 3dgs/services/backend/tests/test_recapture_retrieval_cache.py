import importlib.util
from pathlib import Path

import pytest


@pytest.fixture
def cache(monkeypatch, tmp_path):
    scripts = Path(__file__).resolve().parents[3] / "scripts"
    monkeypatch.syspath_prepend(str(scripts))
    spec = importlib.util.spec_from_file_location(
        "retrieval_cache", scripts / "recapture_retrieval_cache.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tree = tmp_path / "vocab.bin"
    tree.write_bytes(b"pinned official tree fixture")
    registered = tmp_path / "old.txt"
    registered.write_text("old1.jpg\nold2.jpg\n")
    query = tmp_path / "new.txt"
    query.write_text("new1.jpg\n")
    args = [
        "vocab_tree_retriever",
        "--database_path",
        str(tmp_path / "copied.db"),
        "--vocab_tree_path",
        str(tree),
        "--database_image_list_path",
        str(registered),
        "--query_image_list_path",
        str(query),
        "--num_images",
        "30",
        "--num_threads",
        "1",
    ]
    environment = {
        "SPLATCAPTURE_RECAPTURE_SOURCE_IDENTITY": "a" * 64,
        "SPLATCAPTURE_RECAPTURE_EXECUTION_IDENTITY": "b" * 64,
        "SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE": str(tmp_path / "private-cache"),
    }
    calls = []

    def execute(values, observe):
        calls.append(values.copy())
        output = module.value(values, "--output_index_path")
        if output:
            Path(output).write_bytes(b"complete serialized visual index")
            observe("Querying for image new1.jpg [1/1]")
        else:
            assert (
                Path(module.value(values, "--vocab_tree_path")).read_bytes()
                == b"complete serialized visual index"
            )
        return 0

    return module, args, environment, calls, execute


def test_cold_then_warm_cache_keeps_queries_candidates_and_original_tree(cache):
    module, args, env, calls, execute = cache
    original = Path(module.value(args, "--vocab_tree_path")).read_bytes()
    assert module.run_cached(args, env, execute=execute) == 0
    assert module.run_cached(args, env, execute=execute) == 0
    assert len(calls) == 2 and module.value(calls[0], "--output_index_path")
    assert not module.value(calls[1], "--output_index_path")
    for key in [
        "--num_images",
        "--num_threads",
        "--database_image_list_path",
        "--query_image_list_path",
    ]:
        assert module.value(calls[0], key) == module.value(calls[1], key) == module.value(args, key)
    assert Path(module.value(args, "--vocab_tree_path")).read_bytes() == original


def test_different_source_runtime_or_registered_list_never_reuses_old_index(cache):
    module, args, env, calls, execute = cache
    module.run_cached(args, env, execute=execute)
    changed = {**env, "SPLATCAPTURE_RECAPTURE_SOURCE_IDENTITY": "c" * 64}
    module.run_cached(args, changed, execute=execute)
    changed = {**env, "SPLATCAPTURE_RECAPTURE_EXECUTION_IDENTITY": "d" * 64}
    module.run_cached(args, changed, execute=execute)
    Path(module.value(args, "--database_image_list_path")).write_text("different.jpg\n")
    module.run_cached(args, env, execute=execute)
    assert all(module.value(call, "--output_index_path") for call in calls)


def test_damaged_cache_is_preserved_and_rebuilt_not_loaded(cache):
    module, args, env, calls, execute = cache
    module.run_cached(args, env, execute=execute)
    root = Path(env["SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE"])
    target = next(root.glob("*/index.bin"))
    target.write_bytes(b"corrupt")
    module.run_cached(args, env, execute=execute)
    assert module.value(calls[-1], "--output_index_path")
    assert next(root.glob("*/index.bin.rejected-*")).read_bytes() == b"corrupt"
    assert not list(root.glob("*/index.pending-*"))


@pytest.mark.parametrize(
    "command", ["vocab_tree_matcher", "mapper", "feature_extractor", "matches_importer"]
)
def test_other_commands_unchanged_including_matcher_without_index_skip(cache, command):
    module, args, env, calls, execute = cache
    assert module.run_cached([command, *args[1:]], env, execute=execute) is None
    assert calls == []


def test_failed_indexing_never_publishes_partial_cache(cache):
    module, args, env, _, _ = cache

    def failure(values, observe):
        Path(module.value(values, "--output_index_path")).write_bytes(b"partial")
        return 4

    assert module.run_cached(args, env, execute=failure) == 4
    root = Path(env["SPLATCAPTURE_RECAPTURE_RETRIEVAL_CACHE"])
    assert not list(root.glob("*/index.bin"))
    assert not list(root.glob("*/index.pending-*"))
