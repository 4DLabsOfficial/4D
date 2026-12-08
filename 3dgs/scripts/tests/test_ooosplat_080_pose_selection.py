import importlib.util
import itertools
from pathlib import Path
import sys

import numpy as np
import pytest

DIRECTORY = Path(__file__).parents[1] / 'experiments/ooosplat080'
sys.path.insert(0, str(DIRECTORY))
spec = importlib.util.spec_from_file_location('selection080', DIRECTORY / 'temporal_pose_selection.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_unknown_evidence_does_not_claim_improvement_or_replace_poses():
    labels, objective = module.choose_chain([True] * 5, [None] * 4)
    assert labels == [0] * 5 and objective == (0., 0)


def test_equal_observation_costs_prefer_original_without_quality_gates():
    assert module.choose_chain([True] * 3, [np.ones((2, 2))] * 2)[0] == [0, 0, 0]


def test_joint_selection_can_repair_two_adjacent_wrong_poses_without_smoothing():
    # Neither individual change helps, but their actual jointly estimated poses do.
    labels, objective = module.choose_chain([True, True], [np.array([[100., 200.], [200., 1.]])])
    assert labels == [1, 1] and objective == (1., 2)


def test_unchanged_camera_is_not_an_available_fake_new_hypothesis():
    labels, _ = module.choose_chain([False, True], [np.array([[10., 2.], [0., 0.]])])
    assert labels == [0, 1]


def test_original_bad_pose_is_kept_when_proposal_worsens_image_evidence():
    labels, _ = module.choose_chain([False, True, False],
        [np.array([[2., 20.], [2., 20.]]), np.array([[3., 3.], [15., 15.]])])
    assert labels == [0, 0, 0]


def test_dynamic_program_matches_exhaustive_optimum_on_random_chains():
    rng = np.random.default_rng(42)
    for length in range(1, 8):
        for _ in range(20):
            allowed = rng.integers(2, size=length).astype(bool).tolist()
            edges = [rng.integers(5, size=(2, 2)).astype(float) for _ in range(length - 1)]
            choices = [labels for labels in itertools.product((0, 1), repeat=length)
                       if all(not value or allowed[i] for i, value in enumerate(labels))]
            best = min((sum(edges[i][labels[i], labels[i + 1]] for i in range(length - 1)),
                        sum(labels)) for labels in choices)
            labels, objective = module.choose_chain(allowed, edges)
            assert objective == best
            assert all(not value or allowed[i] for i, value in enumerate(labels))


@pytest.mark.parametrize('allowed,edges', [([], []), ([True], [None]),
    ([True, True], [np.zeros((3, 2))]), ([True, True], [np.full((2, 2), np.nan)]),
    ([True, True], [-np.ones((2, 2))])])
def test_invalid_chain_or_nonfinite_cost_is_not_a_success(allowed, edges):
    with pytest.raises(ValueError):
        module.choose_chain(allowed, edges)


def test_zero_baseline_cannot_win_by_producing_no_residual():
    first = np.zeros((40, 2))
    split = np.arange(40) % 2 == 0
    a, b = np.eye(4), np.eye(4)
    b[0, 3] = -1
    result = module.edge_scores((first, first, [np.eye(3), np.eye(3)], split), [a, b], [b, a])
    assert result is not None
    assert np.isinf(result[0][0, 1]) and np.isinf(result[0][1, 0])
    assert module.edge_scores((first, first, [np.eye(3), np.eye(3)], split), [a, b], [a, b]) is None


def test_heldout_observations_never_enter_selection_cost(monkeypatch):
    first = np.zeros((40, 2))
    split = np.arange(40) % 2 == 0
    pose = np.eye(4)
    def errors(heldout):
        values = np.ones(40)
        values[~split] = heldout
        return lambda *args: values
    monkeypatch.setattr(module, 'epipolar_errors', errors(1.))
    fitting_a, heldout_a, _, _ = module.edge_scores((first, first, [pose, pose], split), [pose, pose], [pose, pose])
    monkeypatch.setattr(module, 'epipolar_errors', errors(100.))
    fitting_b, heldout_b, _, _ = module.edge_scores((first, first, [pose, pose], split), [pose, pose], [pose, pose])
    assert np.array_equal(fitting_a, fitting_b)
    assert not np.array_equal(heldout_a, heldout_b)


def test_too_few_tracks_are_unknown_not_perfect_error():
    pose = np.eye(4)
    assert module.edge_scores(None, [pose, pose], [pose, pose]) is None
    data = (np.zeros((19, 2)), np.zeros((19, 2)), [np.eye(3)] * 2, np.arange(19) % 2 == 0)
    assert module.edge_scores(data, [pose, pose], [pose, pose]) is None


def test_legacy_source_binding_is_explicit_and_does_not_rewrite_receipts(tmp_path):
    path = str(tmp_path / 'old-completed-source')
    assert module.refinement_source({'geometry_refinement_source': path}) == Path(path)
    assert module.refinement_source({'source': path, 'geometry_refinement_source': path}) == Path(path)
    with pytest.raises(ValueError):
        module.refinement_source({})
    with pytest.raises(ValueError):
        module.refinement_source({'source': path, 'geometry_refinement_source': str(tmp_path / 'other')})
