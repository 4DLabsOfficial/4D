import importlib
from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def scripts(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / "scripts"))
    monkeypatch.delenv("SPLAT_RUNTIME_SFM_THREADS", raising=False)


@pytest.mark.parametrize("command,flag", [
    ("feature_extractor", "--FeatureExtraction.num_threads"),
    ("exhaustive_matcher", "--FeatureMatching.num_threads"),
    ("matches_importer", "--FeatureMatching.num_threads"),
    ("mapper", "--Mapper.num_threads"),
    ("point_triangulator", "--Mapper.num_threads"),
    ("image_registrator", "--Mapper.num_threads"),
])
@pytest.mark.parametrize("value,expected", [("32", "12"), ("16", "12"), ("-1", "12"), ("0", "12"), ("1", "1"), ("8", "8")])
def test_direct_native_ceiling_preserves_smaller_pools_and_quality(command, flag, value, expected):
    from ooosplat_cpu_budget import native_command
    original = ["/pinned/colmap", command, flag + "=" + value,
                "--database_path", "own.db", "--TwoViewGeometry.random_seed", "42"]
    result = native_command(original, {"SPLAT_RUNTIME_SFM_THREADS": "12"})
    assert result[-2:] == [flag, expected]
    assert result[:-2] == [original[0], command, *original[3:]]
    assert native_command(result, {"SPLAT_RUNTIME_SFM_THREADS": "12"}) == result
    assert original[2] == flag + "=" + value
    assert native_command(original, {}) == original


@pytest.mark.parametrize("command,flags", [
    ("sequential_matcher", ["--FeatureMatching.num_threads", "--SequentialMatching.num_threads"]),
    ("vocab_tree_matcher", ["--FeatureMatching.num_threads", "--VocabTreeMatching.num_threads"]),
])
def test_each_native_matching_pool_is_bounded(command, flags):
    from ooosplat_cpu_budget import arguments
    result = arguments([command, flags[0], "32", flags[1] + "=-1", "--database_path", "same.db"],
                       {"SPLAT_RUNTIME_SFM_THREADS": "12"})
    assert result[:3] == [command, "--database_path", "same.db"]
    for flag in flags:
        assert result.count(flag) == 1
        assert result[result.index(flag) + 1] == "12"


def test_pinned_vocabulary_serialization_never_expands():
    from ooosplat_cpu_budget import native_command
    args = ["/pinned/colmap", "vocab_tree_retriever", "--num_threads", "1", "--num_images", "50"]
    result = native_command(args, {"SPLAT_RUNTIME_SFM_THREADS": "12"})
    assert result[result.index("--num_threads") + 1] == "1"
    assert result[result.index("--num_images") + 1] == "50"


@pytest.mark.parametrize("probe", ["-h", "--help", "--version"])
def test_probes_never_grow_new_flags(probe):
    from ooosplat_cpu_budget import arguments
    assert arguments(["mapper", probe], {"SPLAT_RUNTIME_SFM_THREADS": "invalid"}) == ["mapper", probe]


@pytest.mark.parametrize("value", ["0", "-1", "33", "bad"])
def test_invalid_budget_fails_before_dispatch(value):
    from ooosplat_cpu_budget import native_command
    with pytest.raises(ValueError):
        native_command(["colmap", "mapper"], {"SPLAT_RUNTIME_SFM_THREADS": value})


@pytest.mark.parametrize("argv", [["mapper", "--Mapper.num_threads"], ["mapper", "--Mapper.num_threads=bad"]])
def test_malformed_thread_flags_are_not_ignored(argv):
    from ooosplat_cpu_budget import arguments
    with pytest.raises(ValueError):
        arguments(argv, {"SPLAT_RUNTIME_SFM_THREADS": "12"})


def test_library_pools_keep_stricter_inherited_limits():
    from ooosplat_cpu_budget import native_environment
    source = {"SPLAT_RUNTIME_SFM_THREADS": "12", "OMP_NUM_THREADS": "8", "OPENBLAS_NUM_THREADS": "1",
              "MKL_NUM_THREADS": "32", "CUDA_VISIBLE_DEVICES": "3"}
    selected = native_environment(source)
    assert selected == {**source, "MKL_NUM_THREADS": "12", "OMP_THREAD_LIMIT": "12"}
    assert source["MKL_NUM_THREADS"] == "32"
    assert native_environment({"MKL_NUM_THREADS": "32"}) == {"MKL_NUM_THREADS": "32"}


def test_main_map_recipe_records_the_effective_cpu_budget(monkeypatch, tmp_path):
    from ooosplat_main_map import commands
    monkeypatch.setenv("SPLAT_PLAIN_SPEED_PROFILE", "main-gpu-single-verification-v1")
    unbounded = commands(Path("/pinned/colmap"), tmp_path/"db", tmp_path/"images", tmp_path/"out", "images", 0)
    monkeypatch.setenv("SPLAT_RUNTIME_SFM_THREADS", "12")
    bounded = commands(Path("/pinned/colmap"), tmp_path/"db", tmp_path/"images", tmp_path/"out", "images", 0)
    for old, new, flag in zip(unbounded, bounded, ["--FeatureMatching.num_threads", "--Mapper.num_threads"], strict=True):
        assert new[new.index(flag) + 1] == "12"
        def without_thread(argv):
            index = argv.index(flag)
            return argv[:index] + argv[index+2:]
        assert without_thread(old) == without_thread(new)


def test_last_native_dispatch_defends_against_internal_recipe_bypass(monkeypatch):
    ba = importlib.import_module("ooosplat_060_ba")
    monkeypatch.setenv("SPLAT_RUNTIME_SFM_THREADS", "12")
    monkeypatch.setattr(ba, "enabled", lambda env: True)
    monkeypatch.setattr(ba, "configuration", lambda env: {"library_path": "/pinned/lib"})
    calls = []
    monkeypatch.setattr(ba.subprocess, "run", lambda command, **kw: calls.append((command, kw)))
    ba.run(["/pinned/colmap", "exhaustive_matcher", "--FeatureMatching.num_threads", "32", "--database_path", "own.db"])
    actual, kw = calls[0]
    assert actual[-2:] == ["--FeatureMatching.num_threads", "12"]
    assert kw["env"]["OMP_THREAD_LIMIT"] == "12"


def test_outer_adapter_uses_the_same_budget_function():
    from ooosplat_cpu_budget import arguments
    from ooosplat_engine import runtime_cpu_arguments
    assert runtime_cpu_arguments is arguments


def test_recapture_and_lightglue_direct_calls_use_shared_budget():
    scripts = Path(__file__).parents[3]/"scripts"
    for file, token in [("recapture_joint_sfm.py", "argv = native_command(argv, environment)"),
                        ("ooosplat_sp_candidates.py", "command=native_command(command, environment)"),
                        ("ooosplat_lightglue.py", "verify = native_command(verify, environment)"),
                        ("ooosplat_plain_sfm_worker.py", "argv=native_command(argv, os.environ)")]:
        assert token in (scripts/file).read_text()


@pytest.mark.parametrize("command,flag", [
    ("feature_extractor", "--FeatureExtraction.num_threads"),
    ("exhaustive_matcher", "--FeatureMatching.num_threads"),
    ("mapper", "--Mapper.num_threads"),
    ("point_triangulator", "--Mapper.num_threads"),
    ("vocab_tree_retriever", "--num_threads"),
])
@pytest.mark.parametrize("old", ["1", "12", "16", "32", "-1"])
def test_automatic_policy_removes_inherited_fixed_pools(command, flag, old):
    from ooosplat_cpu_budget import native_command
    original = ["colmap", command, flag + "=" + old, "--database_path", "same.db"]
    result = native_command(original, {"SPLAT_RUNTIME_SFM_THREADS": "auto"})
    assert result == ["colmap", command, "--database_path", "same.db", flag, "-1"]
    assert native_command(result, {"SPLAT_RUNTIME_SFM_THREADS": "auto"}) == result


def test_automatic_has_no_outer_thread_ceiling_or_nested_blas_teams():
    from ooosplat_cpu_budget import native_environment
    original = {"SPLAT_RUNTIME_SFM_THREADS": "auto", "OMP_NUM_THREADS": "8", "OMP_THREAD_LIMIT": "12",
                "OPENBLAS_NUM_THREADS": "32", "MKL_NUM_THREADS": "32", "CUDA_VISIBLE_DEVICES": "4"}
    result = native_environment(original)
    assert "OMP_NUM_THREADS" not in result and "OMP_THREAD_LIMIT" not in result
    assert result["OPENBLAS_NUM_THREADS"] == result["MKL_NUM_THREADS"] == "1"
    assert result["CUDA_VISIBLE_DEVICES"] == "4" and original["OMP_THREAD_LIMIT"] == "12"


def test_default_service_policy_is_automatic_and_legacy_ceiling_remains_explicit():
    from gsplat_service.config import Settings
    assert Settings(_env_file=None).runtime_sfm_threads == "auto"
    assert Settings(_env_file=None, runtime_sfm_threads=12).runtime_sfm_threads == 12
    with pytest.raises(ValueError):
        Settings(_env_file=None, runtime_sfm_threads=0)
