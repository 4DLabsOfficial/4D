"""Budget and timeline checks for the opt-in video frame experiment."""

from __future__ import annotations

import importlib
from itertools import pairwise
from pathlib import Path

import pytest


@pytest.fixture
def modules(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    return (
        importlib.import_module("ooosplat_dynamic_frames"),
        importlib.import_module("select_sfm_keyframes"),
    )


@pytest.mark.parametrize(
    ("duration", "total", "expected_initial", "expected_candidates"),
    [(30.0, 900, 360, 360), (115.0, 3450, 1380, 1380),
     (864.0148, 25926, 1800, 10368), (2.0, 60, 24, 24)],
)
def test_all_video_lengths_use_the_same_budget(
    modules, duration, total, expected_initial, expected_candidates,
):
    frames, _ = modules
    assert frames.budgets({"duration": duration, "total_frames": total}) == (
        expected_initial, expected_candidates,
    )
    assert expected_initial <= frames.INITIAL_LIMIT
    assert frames.TOTAL_LIMIT == 2000


def test_uniform_candidate_indices_are_unique_and_ordered(modules):
    frames, _ = modules
    indices = frames.uniform_indices(25926, 10368)
    assert len(indices) == 10368 and indices[0] == 0
    assert all(first < second for first, second in pairwise(indices))
    assert "eq(n\\,0)" in frames.balanced_expression(indices[:4])


def test_main_map_budget_respects_true_video_time_not_ordinal_distance(modules):
    _, selector = modules
    times = [*range(40), *(40 + index * 0.2 for index in range(1, 61))]
    transitions = [
        selector.TransitionMetric(i, 0.03 if i < 40 else 0.001, 0.8, 200, 150)
        for i in range(1, len(times))
    ]
    selected, reasons, gap = selector.budgeted_timestamp_path(
        times, [100.0] * len(times), transitions, {}, maximum=20,
    )
    assert len(selected) == 20 and selected[0] == 0 and selected[-1] == len(times) - 1
    assert all(times[b] - times[a] <= gap + 1e-7 for a, b in pairwise(selected))
    assert all(reasons[i].startswith("time-budget-dp:") for i in selected)


def test_bad_timestamps_fail_instead_of_silently_using_index_gap(modules):
    _, selector = modules
    with pytest.raises(ValueError, match="strictly"):
        selector.budgeted_timestamp_path([0.0, 2.0, 2.0], [1.0] * 3, [], {}, 2)
