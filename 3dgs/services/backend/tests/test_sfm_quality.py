from __future__ import annotations

import importlib.util
import math
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT_PATH = Path(__file__).parents[3] / "scripts" / "run_sfm.py"
SPEC = importlib.util.spec_from_file_location("run_sfm", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
run_sfm = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = run_sfm
SPEC.loader.exec_module(run_sfm)


def rotation_z(degrees: float):
    radians = math.radians(degrees)
    cosine = math.cos(radians)
    sine = math.sin(radians)
    return ((cosine, -sine, 0.0), (sine, cosine, 0.0), (0.0, 0.0, 1.0))


def sample(index: int, x: float, degrees: float = 0.0):
    return run_sfm.PoseSample(
        name=f"{index:06d}.jpg",
        ordinal=index,
        center=(x, 0.0, 0.0),
        rotation=rotation_z(degrees),
    )


def test_smooth_video_trajectory_has_no_diagnostic_warning() -> None:
    samples = [sample(index, index * 0.1, index * 1.0) for index in range(30)]
    diagnostics = run_sfm.reconstruction_diagnostics(
        samples,
        total_images=30,
        sparse_points=12_000,
        mean_reprojection_error=0.8,
        min_registration_ratio=0.9,
        min_sparse_points=1000,
        max_reprojection_error=2.5,
        max_step_ratio=12.0,
        max_rotation_degrees=45.0,
    )

    assert diagnostics["advisory_only"] is True
    assert diagnostics["warnings"] == []
    assert diagnostics["trajectory"]["suspicious_edges"] == []


def test_large_pose_branch_jump_is_reported_without_becoming_a_gate() -> None:
    samples = [sample(index, index * 0.1, index * 1.0) for index in range(30)]
    samples[15] = sample(15, 12.0, 165.0)
    diagnostics = run_sfm.reconstruction_diagnostics(
        samples,
        total_images=30,
        sparse_points=12_000,
        mean_reprojection_error=0.8,
        min_registration_ratio=0.9,
        min_sparse_points=1000,
        max_reprojection_error=2.5,
        max_step_ratio=12.0,
        max_rotation_degrees=45.0,
    )

    assert diagnostics["advisory_only"] is True
    assert len(diagnostics["trajectory"]["suspicious_edges"]) == 2
    assert any(
        "implausible temporal pose" in warning
        for warning in diagnostics["warnings"]
    )


def test_missing_frames_are_normalized_by_temporal_gap() -> None:
    samples = [
        sample(0, 0.0, 0.0),
        sample(10, 1.0, 20.0),
        sample(20, 2.0, 40.0),
        sample(30, 3.0, 60.0),
    ]
    trajectory = run_sfm.trajectory_metrics(
        samples,
        max_step_ratio=12.0,
        max_rotation_degrees=45.0,
    )

    assert trajectory["max_frame_gap"] == 10
    assert trajectory["max_step_per_frame"] == 0.1
    assert trajectory["max_rotation_degrees_per_frame"] == pytest.approx(2.0)
    assert trajectory["suspicious_edges"] == []


def test_video_sfm_uses_one_pycolmap_release_and_builtin_loop_detector(
    tmp_path: Path,
) -> None:
    parser = run_sfm.build_parser()
    args = parser.parse_args(
        [
            "--dataset",
            str(tmp_path / "dataset"),
            "--vocab-tree-path",
            str(tmp_path / "vocab.bin"),
        ]
    )
    calls = {}

    def record(name):
        def call(**kwargs):
            calls[name] = kwargs

        return call

    fake_pycolmap = SimpleNamespace(
        Device=SimpleNamespace(cuda="cuda", cpu="cpu"),
        CameraMode=SimpleNamespace(SINGLE="single"),
        ImageReaderOptions=lambda: SimpleNamespace(),
        FeatureExtractionOptions=lambda: SimpleNamespace(),
        FeatureMatchingOptions=lambda: SimpleNamespace(),
        SequentialPairingOptions=lambda: SimpleNamespace(),
        extract_features=record("extract_features"),
        match_sequential=record("match_sequential"),
    )

    pipeline_name = run_sfm.extract_and_match_video(
        fake_pycolmap,
        tmp_path / "database.db",
        tmp_path / "images",
        args,
    )

    assert pipeline_name == "pycolmap-sequential-loop-global"
    assert calls["extract_features"]["device"] == "cuda"
    assert calls["extract_features"]["camera_mode"] == "single"
    assert calls["extract_features"]["reader_options"].camera_model == "OPENCV"
    assert calls["extract_features"]["extraction_options"].use_gpu is True
    assert calls["extract_features"]["extraction_options"].num_threads == 24
    assert calls["match_sequential"]["matching_options"].num_threads == 24
    pairing = calls["match_sequential"]["pairing_options"]
    assert pairing.num_threads == 24
    assert pairing.overlap == 30
    assert pairing.quadratic_overlap is True
    assert pairing.loop_detection is True
    assert pairing.loop_detection_period == 10
    assert pairing.loop_detection_num_images == 50
    assert pairing.loop_detection_num_images_after_verification == 0
    assert pairing.vocab_tree_path == tmp_path / "vocab.bin"
    assert args.loop_detection_period == 10
    assert args.loop_detection_num_images == 50
    assert args.loop_detection_num_images_after_verification == 0

    source = SCRIPT_PATH.read_text(encoding="utf-8")
    assert '"vocab_tree_matcher"' not in source
    assert "subprocess" not in source
    assert "prepare_global_database" not in source
    assert "run_database_command" not in source
    assert "filter_long_range_matches" not in source


def test_legacy_colmap_fallback_is_not_available() -> None:
    parser = run_sfm.build_parser()
    mode_action = next(action for action in parser._actions if action.dest == "mode")

    assert run_sfm.PIPELINE_VERSION == "pycolmap-4.2-glomap-adaptive-keyframes-v2"
    assert parser.get_default("sequential_overlap") == 30
    assert parser.get_default("loop_detection_period") == 10
    assert parser.get_default("loop_detection_num_images") == 50
    assert parser.get_default("loop_detection_num_images_after_verification") == 0
    assert parser.get_default("num_threads") == 24
    assert parser.get_default("min_registration_ratio") == 0.6
    assert not any(action.dest == "max_prunable_pose_island" for action in parser._actions)
    assert mode_action.default == "global"
    assert tuple(mode_action.choices) == ("global",)
    assert not hasattr(run_sfm, "run_legacy_incremental")
    assert not any(action.dest == "colmap_bin" for action in parser._actions)
    source = SCRIPT_PATH.read_text(encoding="utf-8")
    assert '"exhaustive_matcher"' not in source
    assert '"mapper"' not in source
    assert '"vocab_tree_matcher"' not in source
    assert "image_deleter" not in source
