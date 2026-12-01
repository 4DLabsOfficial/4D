from __future__ import annotations

import importlib.util
import json
import sys
from itertools import combinations, pairwise
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT_PATH = Path(__file__).parents[3] / "scripts" / "select_sfm_keyframes.py"
SPEC = importlib.util.spec_from_file_location("select_sfm_keyframes", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
selector = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = selector
SPEC.loader.exec_module(selector)


def transition(
    destination: int,
    *,
    motion: float = 0.001,
    track_ratio: float = 0.8,
    inliers: int = 160,
) -> selector.TransitionMetric:
    return selector.TransitionMetric(
        destination=destination,
        motion_ratio=motion,
        track_ratio=track_ratio,
        tracked_points=200,
        inlier_points=inliers,
    )


def select(
    sharpness: list[float],
    transitions: list[selector.TransitionMetric],
) -> tuple[list[int], dict[int, str]]:
    return selector.select_keyframe_indices(
        sharpness,
        transitions,
        analysis_fps=16.0,
        min_output_fps=4.0,
        target_motion_ratio=0.012,
        min_track_ratio=0.35,
        min_inliers=40,
        min_frames=2,
        blur_preference_ratio=0.72,
    )


def test_static_scene_is_sparse_but_keeps_a_four_fps_connectivity_floor() -> None:
    sharpness = [100.0] * 17
    transitions = [transition(index) for index in range(1, len(sharpness))]

    selected, reasons = select(sharpness, transitions)

    assert selected == [0, 4, 8, 12, 16]
    assert all(second - first <= 4 for first, second in pairwise(selected))
    assert reasons[4] == "maximum-gap"


def test_fast_motion_keeps_every_candidate_frame() -> None:
    sharpness = [100.0] * 8
    transitions = [transition(index, motion=0.03) for index in range(1, len(sharpness))]

    selected, _ = select(sharpness, transitions)

    assert selected == list(range(len(sharpness)))


def test_weak_tracking_keeps_both_sides_of_the_transition() -> None:
    sharpness = [100.0] * 13
    transitions = [transition(index) for index in range(1, len(sharpness))]
    transitions[5] = transition(6, track_ratio=0.1, inliers=20)

    selected, reasons = select(sharpness, transitions)

    assert 5 in selected
    assert 6 in selected
    assert reasons[5] == "weak-track-bridge-before"
    assert reasons[6] == "weak-track-bridge-after"
    assert all(second - first <= 4 for first, second in pairwise(selected))


def test_local_blur_prefers_the_previous_sharper_candidate() -> None:
    sharpness = [100.0, 120.0, 10.0, 100.0]
    transitions = [
        transition(1, motion=0.01),
        transition(2, motion=0.02),
        transition(3, motion=0.001),
    ]

    selected, reasons = select(sharpness, transitions)

    assert 1 in selected
    assert reasons[1] == "motion+local-clarity"
    assert selected[-1] == 3


def test_frame_cap_removes_redundant_views_without_breaking_connectivity() -> None:
    sharpness = [100.0 + index for index in range(13)]
    transitions = [transition(index, motion=0.03) for index in range(1, 13)]
    selected = list(range(13))
    reasons = {index: "motion" for index in selected}
    reasons[0] = "first-frame"
    reasons[12] = "last-frame"

    limited, limited_reasons = selector.limit_selected_frames(
        selected,
        reasons,
        sharpness,
        transitions,
        maximum=7,
        maximum_gap=2,
    )

    assert len(limited) == 7
    assert limited[0] == 0
    assert limited[-1] == 12
    assert all(second - first <= 2 for first, second in pairwise(limited))
    assert set(limited_reasons) == set(limited)


def test_frame_cap_never_removes_protected_worldmirror_seeds() -> None:
    sharpness = [100.0 + index for index in range(13)]
    transitions = [transition(index, motion=0.03) for index in range(1, 13)]
    selected = list(range(13))
    reasons = {index: "motion" for index in selected}
    reasons[0] = "first-frame"
    reasons[12] = "last-frame"

    limited, _ = selector.limit_selected_frames(
        selected,
        reasons,
        sharpness,
        transitions,
        maximum=8,
        maximum_gap=2,
        protected={3, 5},
    )

    assert len(limited) == 8
    assert {3, 5}.issubset(limited)
    assert all(second - first <= 2 for first, second in pairwise(limited))


def test_manifest_order_and_required_worldmirror_frames(tmp_path: Path) -> None:
    input_dir = tmp_path / "frames"
    input_dir.mkdir()
    names = ["zz_frame_0001.jpg", "wm_0000.jpg", "zz_frame_0002.jpg"]
    for name in names:
        (input_dir / name).touch()
    manifest_path = tmp_path / "manifest.json"
    manifest_path.write_text(
        json.dumps(
            {
                "database_image_order": names,
                "worldmirror_frames": [{"name": "wm_0000.jpg"}],
            }
        ),
        encoding="utf-8",
    )

    candidates = selector.ordered_candidates(input_dir, manifest_path)
    required = selector.required_candidate_indices(candidates, manifest_path)

    assert [path.name for path in candidates] == names
    assert required == {1}


def test_greedy_dead_end_reconsiders_previously_deleted_frames() -> None:
    # Greedy leaves [0, 2, 4, 6], where neither internal frame is removable.
    # Reintroducing frame 3 gives a valid three-frame path without relaxing gap.
    reasons = {i: "motion" for i in range(7)}
    original = reasons.copy()
    result, result_reasons = selector.limit_selected_frames(
        list(range(7)), reasons, [100, 1, 100, 1, 100, 1, 100],
        [transition(i) for i in range(1, 7)], maximum=3, maximum_gap=3,
    )
    assert result == [0, 3, 6]
    assert all(reason.startswith("budget-dp:") for reason in result_reasons.values())
    assert reasons == original


def test_budget_path_matches_exhaustive_small_feasibility() -> None:
    for count in range(3, 9):
        for protected in (set(), {1}, {1, count - 2}):
            for gap in (1, 2, 3):
                for budget in range(2, count + 1):
                    feasible = any(
                        protected.issubset(path)
                        and all(b - a <= gap for a, b in pairwise(path))
                        for middle in combinations(range(1, count - 1), budget - 2)
                        for path in [[0, *middle, count - 1]]
                    )
                    kwargs = dict(maximum=budget, maximum_gap=gap, protected=protected)
                    if not feasible:
                        with pytest.raises(ValueError, match="infeasible keyframe budget"):
                            selector.budgeted_keyframe_path([100] * count, [], {}, **kwargs)
                        continue
                    result, reasons = selector.budgeted_keyframe_path(
                        [100] * count, [], {}, **kwargs,
                    )
                    assert len(result) == budget
                    assert result == sorted(set(result))
                    assert result[0] == 0 and result[-1] == count - 1
                    assert protected.issubset(result)
                    assert all(b - a <= gap for a, b in pairwise(result))
                    assert set(reasons) == set(result)


def test_thousand_candidates_keep_all_seeds_within_400_and_gap_three() -> None:
    protected = {round(i * 999 / 31) for i in range(32)}
    result, _ = selector.budgeted_keyframe_path(
        [100 + i % 17 for i in range(1000)],
        [transition(i, motion=0.01 * (i % 4)) for i in range(1, 1000)],
        {i: "motion" for i in range(1000)},
        maximum=400, maximum_gap=3, protected=protected,
    )
    assert len(result) == 400
    assert protected.issubset(result)
    assert all(b - a <= 3 for a, b in pairwise(result))


def test_mill19_image_budget_uses_feasible_gap_not_fake_video_fps() -> None:
    protected = {round(i * 1919 / 31) for i in range(32)}
    for analysis_fps, minimum_fps in [(8.0, 3.0), (16.0, 4.0), (0.0, 0.0)]:
        gap, minimum = selector.plan_keyframe_gap(
            1920, protected=protected, input_kind="images", maximum=400,
            analysis_fps=analysis_fps, min_output_fps=minimum_fps,
        )
        assert (gap, minimum) == (6, 342)
    result, _ = selector.budgeted_keyframe_path(
        [100 + i % 17 for i in range(1920)],
        [transition(i, motion=0.01 * (i % 4)) for i in range(1, 1920)],
        {i: "motion" for i in range(1920)},
        maximum=400, maximum_gap=gap, protected=protected,
    )
    assert len(result) == 400
    assert protected.issubset(result)
    assert result[0] == 0 and result[-1] == 1919
    assert max(b - a for a, b in pairwise(result)) <= 6


@pytest.mark.parametrize("count", [2, 32, 263, 850, 1000, 1920, 3960, 6024, 10000])
def test_image_gap_is_feasible_and_retains_legacy_gap_when_possible(count: int) -> None:
    seed_count = min(count, 32)
    protected = {round(i * (count - 1) / (seed_count - 1)) for i in range(seed_count)}
    gap, minimum = selector.plan_keyframe_gap(
        count, protected=protected, input_kind="images", maximum=400,
        analysis_fps=8.0, min_output_fps=3.0,
    )
    budget = min(count, 400)
    assert minimum <= budget
    assert gap >= 3
    if count <= 1000:
        assert gap == 3
    if gap > 3:
        assert selector.minimum_keyframe_count(count, protected, gap - 1) > budget


def test_image_budget_cannot_drop_required_seeds_to_become_feasible() -> None:
    with pytest.raises(ValueError, match="protected.*cap"):
        selector.plan_keyframe_gap(
            20, protected=set(range(20)), input_kind="images", maximum=10,
            analysis_fps=8.0, min_output_fps=3.0,
        )


def test_video_gap_is_unchanged_and_impossible_budget_fails_early() -> None:
    assert selector.plan_keyframe_gap(
        1000, protected={round(i * 999 / 31) for i in range(32)},
        input_kind="video", maximum=400, analysis_fps=8.0, min_output_fps=3.0,
    )[0] == 3
    with pytest.raises(ValueError, match="need at least 652.*cap is 400"):
        selector.plan_keyframe_gap(
            1920, protected={round(i * 1919 / 31) for i in range(32)},
            input_kind="video", maximum=400, analysis_fps=8.0, min_output_fps=3.0,
        )


def test_cli_image_input_keeps_all_photos_and_reports_no_fps(tmp_path: Path, monkeypatch) -> None:
    input_dir = tmp_path / "frames"
    input_dir.mkdir()
    count = 1920
    protected = {round(i * (count - 1) / 31) for i in range(32)}
    names = [f"{'wm' if i in protected else 'zz'}_frame_{i:08d}.png" for i in range(count)]
    for name in names:
        (input_dir / name).touch()
    order = tmp_path / "frames.json"
    order.write_text(json.dumps({
        "input_kind": "images", "source_fps": None, "database_image_order": names,
        "worldmirror_frames": [{"name": names[i]} for i in sorted(protected)],
    }))
    output = tmp_path / "selected"
    report = tmp_path / "selected.json"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT_PATH), "--input-dir", str(input_dir),
        "--output-dir", str(output), "--manifest", str(report),
        "--metrics-csv", str(tmp_path / "metrics.csv"),
        "--order-manifest", str(order), "--required-manifest", str(order),
        "--analysis-fps", "8", "--min-output-fps", "3",
        "--min-frames", "300", "--max-frames", "400"])
    monkeypatch.setitem(sys.modules, "cv2", ModuleType("cv2"))
    monkeypatch.setitem(sys.modules, "numpy", ModuleType("numpy"))
    monkeypatch.setattr(selector, "load_analysis_image", lambda *args: object())
    monkeypatch.setattr(selector, "frame_sharpness", lambda *args: 100.0)
    monkeypatch.setattr(
        selector, "transition_metric", lambda *args: transition(args[-1], motion=0.03),
    )
    selector.main()
    result = json.loads(report.read_text())
    assert result["input_kind"] == "images"
    assert result["candidate_frames"] == count
    assert result["selected_frames"] == 400
    assert result["maximum_candidate_gap"] == 6
    assert result["analysis_fps"] is None
    assert result["min_output_fps"] is None
    assert result["effective_selected_fps"] is None
    assert set(result["required_files"]) <= set(result["selected_files"])
    assert len(list(input_dir.iterdir())) == count
    assert len(list(output.iterdir())) == 400


def test_cli_infeasible_video_fails_before_image_analysis(tmp_path: Path, monkeypatch) -> None:
    input_dir = tmp_path / "frames"
    input_dir.mkdir()
    for i in range(1920):
        (input_dir / f"frame_{i:08d}.png").touch()
    monkeypatch.setattr(sys, "argv", [str(SCRIPT_PATH), "--input-dir", str(input_dir),
        "--output-dir", str(tmp_path / "selected"), "--manifest", str(tmp_path / "selected.json"),
        "--metrics-csv", str(tmp_path / "metrics.csv"), "--analysis-fps", "8",
        "--min-output-fps", "3", "--min-frames", "300", "--max-frames", "400"])
    analysis_calls = []
    monkeypatch.setattr(selector, "load_analysis_image", lambda *args: analysis_calls.append(args))
    with pytest.raises(SystemExit, match="infeasible keyframe budget"):
        selector.main()
    assert analysis_calls == []


def test_legacy_video_cli_selection_and_fps_are_unchanged(tmp_path: Path, monkeypatch) -> None:
    input_dir = tmp_path / "frames"
    input_dir.mkdir()
    for i in range(17):
        (input_dir / f"frame_{i:08d}.png").touch()
    report = tmp_path / "selected.json"
    monkeypatch.setattr(sys, "argv", [str(SCRIPT_PATH), "--input-dir", str(input_dir),
        "--output-dir", str(tmp_path / "selected"), "--manifest", str(report),
        "--metrics-csv", str(tmp_path / "metrics.csv"), "--analysis-fps", "16",
        "--min-output-fps", "4", "--min-frames", "2", "--max-frames", "6"])
    monkeypatch.setitem(sys.modules, "cv2", ModuleType("cv2"))
    monkeypatch.setitem(sys.modules, "numpy", ModuleType("numpy"))
    monkeypatch.setattr(selector, "load_analysis_image", lambda *args: object())
    monkeypatch.setattr(selector, "frame_sharpness", lambda *args: 100.0)
    monkeypatch.setattr(selector, "transition_metric", lambda *args: transition(args[-1]))
    selector.main()
    result = json.loads(report.read_text())
    assert result["input_kind"] == "video"
    assert result["selected_indices"] == [0, 4, 8, 12, 16]
    assert result["analysis_fps"] == 16
    assert result["min_output_fps"] == 4
    assert result["effective_selected_fps"] == 4.0
    assert result["maximum_candidate_gap"] == 4
    assert result["algorithm"] == "adaptive-optical-flow-bridge-v2-budget-feasible"


def test_kind_detection_requires_explicit_consistent_photo_metadata(tmp_path: Path) -> None:
    assert selector.input_kind_from_manifests(None, None) == "video"
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"source_fps": None}))
    assert selector.input_kind_from_manifests(manifest) == "video"
    manifest.write_text(json.dumps({"input_kind": "images"}))
    assert selector.input_kind_from_manifests(manifest) == "images"
    other = tmp_path / "other.json"
    other.write_text(json.dumps({"input_kind": "video"}))
    with pytest.raises(ValueError, match="disagree"):
        selector.input_kind_from_manifests(manifest, other)
    manifest.write_text(json.dumps({"input_kind": "unexpected"}))
    with pytest.raises(ValueError, match="unsupported"):
        selector.input_kind_from_manifests(manifest)
