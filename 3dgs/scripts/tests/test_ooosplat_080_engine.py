import importlib.util
import json
import os
from pathlib import Path
import sys
import time

import pytest

PATH = Path(__file__).parents[1] / "ooosplat_080_engine.py"
spec = importlib.util.spec_from_file_location("experiment080", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_official_profile_does_not_inject_tolerance_or_geometry():
    source = ["mapper", "--database_path", "/private/db", "--Mapper.ba_gpu_index", "4"]
    result = module.colmap_arguments(source, "upstream080")
    assert result[result.index("--Mapper.ba_gpu_index") + 1] == "0"
    assert not any("tolerance" in value for value in result)
    assert not any("tri_angle" in value or "init_min" in value for value in result)
    assert source[-1] == "4"


def test_nerfstudio_profile_has_one_convergence_setting():
    result = module.colmap_arguments(["mapper", "--Mapper.ba_global_function_tolerance=0"], "nerfstudio080")
    assert result.count("--Mapper.ba_global_function_tolerance") == 1
    assert result[result.index("--Mapper.ba_global_function_tolerance") + 1] == "1e-6"
    assert not any("input_path" in value or "image_list" in value for value in result)


def test_guided_matching_is_one_official_opt_in_not_a_geometry_threshold_change():
    source = ["sequential_matcher", "--FeatureMatching.guided_matching=0",
              "--SequentialMatching.overlap", "10", "--SequentialMatching.loop_detection", "1"]
    reference = module.colmap_arguments(source, "nerfstudio080")
    candidate = module.colmap_arguments(source, "nerfstudio080-guided")
    assert "--FeatureMatching.guided_matching=0" in reference
    assert candidate.count("--FeatureMatching.guided_matching") == 1
    assert candidate[candidate.index("--FeatureMatching.guided_matching") + 1] == "1"
    position = candidate.index("--FeatureMatching.guided_matching")
    assert candidate[:position] + candidate[position + 2:] == [
        value for value in reference if value != "--FeatureMatching.guided_matching=0"]
    assert not any("inlier" in flag or "error" in flag or "tri_angle" in flag for flag in candidate)


def test_guided_profile_keeps_the_same_mapper_configuration():
    args = ["mapper", "--Mapper.ba_gpu_index", "4"]
    assert module.colmap_arguments(args, "nerfstudio080-guided") == module.colmap_arguments(args, "nerfstudio080")


@pytest.mark.parametrize("profile", sorted(module.PROFILES))
def test_matching_retains_loop_geometry_and_only_owned_cuda(profile):
    original = ["sequential_matcher", "--FeatureMatching.gpu_index=4",
                "--SequentialMatching.overlap", "10", "--SequentialMatching.loop_detection", "1",
                "--SequentialMatching.vocab_tree_path", "/private/tree"]
    result = module.colmap_arguments(original, profile)
    assert "--FeatureMatching.gpu_index=4" not in result
    for key in ("--SequentialMatching.overlap", "--SequentialMatching.loop_detection",
                "--SequentialMatching.vocab_tree_path"):
        assert result[result.index(key) + 1] == original[original.index(key) + 1]


@pytest.mark.parametrize("command", ["mapper", "feature_extractor", "sequential_matcher"])
def test_help_never_adds_algorithm_options(command):
    assert module.colmap_arguments([command, "-h"], "nerfstudio080") == [command, "-h"]


def test_unknown_profile_fails_closed():
    with pytest.raises(ValueError):
        module.colmap_arguments(["mapper"], "typo")


def test_controlled_brush_records_the_same_online_budget():
    result = module.brush_arguments(["--total-train-iters", "15000", "--max-splats=9000000", "/private/dataset"])
    assert result.count("--max-splats") == 1
    assert result[result.index("--max-splats") + 1] == "1000000"
    assert "/private/dataset" in result


def test_malformed_override_is_rejected():
    with pytest.raises(ValueError):
        module.colmap_arguments(["mapper", "--Mapper.num_threads"], "nerfstudio080")


def test_feature_threads_are_not_confused_with_retrieval_threads():
    result = module.colmap_arguments(["sequential_matcher", "--SequentialMatching.num_threads=-1"], "nerfstudio080")
    assert result[result.index("--FeatureMatching.num_threads") + 1] == "32"
    assert result[result.index("--SequentialMatching.num_threads") + 1] == "8"


def test_healthy_quiet_native_is_not_declared_failed(tmp_path):
    audit = tmp_path / "exit.jsonl"
    assert module.guarded_colmap([sys.executable, "-c", "import time;time.sleep(.05);print('healthy')"],
                                os.environ.copy(), audit=audit) == 0
    record = json.loads(audit.read_text())
    assert record["fatal_output"] is None and record["child_exit_code"] == 0


def test_explicit_allocator_abort_never_hangs_the_pipeline(tmp_path):
    audit = tmp_path / "fatal.jsonl"
    started = time.monotonic()
    code = "import signal,time;signal.signal(signal.SIGTERM,signal.SIG_IGN);print('corrupted size vs. prev_size',flush=True);time.sleep(60)"
    assert module.guarded_colmap([sys.executable, "-c", code], os.environ.copy(), audit=audit) == 134
    assert time.monotonic() - started < 8
    record = json.loads(audit.read_text())
    assert record["reported_exit_code"] == 134 and record["fatal_output"]
    assert not Path(f'/proc/{record["native_pid"]}').exists()


def test_native_nonzero_exit_is_preserved():
    assert module.guarded_colmap([sys.executable, "-c", "raise SystemExit(7)"], os.environ.copy()) == 7
