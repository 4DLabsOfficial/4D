import importlib.util
from pathlib import Path
import sqlite3
import sys

import numpy as np
import pytest

PATH = Path(__file__).parents[1] / "experiments/ooosplat080/pnp_audit.py"
sys.path.insert(0, str(PATH.parent))
spec = importlib.util.spec_from_file_location("pnp080", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_match_direction_uses_colmap_pair_order_and_never_modifies_blob():
    connection = sqlite3.connect(":memory:")
    connection.execute("CREATE TABLE two_view_geometries(pair_id INTEGER,rows INTEGER,cols INTEGER,data BLOB)")
    pairs = np.array([[3, 8], [11, 15]], dtype="<u4")
    connection.execute("INSERT INTO two_view_geometries VALUES(?,?,?,?)", (2 * module.MAX_IMAGE_ID + 9, 2, 2, pairs.tobytes()))
    assert np.array_equal(module.oriented_matches(connection, 2, 9), pairs)
    assert np.array_equal(module.oriented_matches(connection, 9, 2), pairs[:, ::-1])
    assert module.oriented_matches(connection, 1, 2).shape == (0, 2)
    assert np.array_equal(module.oriented_matches(connection, 2, 9), pairs)


def test_self_matches_are_not_pose_validation():
    with pytest.raises(ValueError):
        module.oriented_matches(None, 2, 2)


def test_duplicate_anchor_votes_are_not_extra_independent_correspondences():
    assert module.unique_correspondences([(2, 10), (2, 10), (2, 20), (5, 10)]) == [(2, 10), (2, 20), (5, 10)]


def test_holdout_is_map_identity_not_correspondence_row():
    rows = [(2, 10), (5, 10), (8, 11), (12, 12)]
    fitted = {(i, j) for i, j in rows if not module.holdout(j)}
    assert fitted == {(8, 11), (12, 12)}
    assert not {j for _, j in fitted} & {j for _, j in rows if module.holdout(j)}


def test_empty_validation_is_unknown():
    assert module.errors(np.eye(4), np.eye(3), [], []) == {
        "count": 0, "positive_depth_fraction": None, "median_px": None, "p95_px": None}


def test_behind_camera_is_not_good_low_reprojection_error():
    report = module.errors(np.eye(4), np.eye(3), [[0, 0, -1]], [[0, 0]])
    assert report["positive_depth_fraction"] == 0
    assert report["median_px"] is None


def test_reprojection_uses_world_to_camera_convention():
    matrix = np.eye(4)
    matrix[0, 3] = 2
    report = module.errors(matrix, np.eye(3), [[0, 0, 2], [2, 2, 2]], [[1, 0], [2, 1]])
    assert report["count"] == 2 and report["median_px"] == 0


def test_previous_diagnostic_outputs_cannot_be_overwritten(tmp_path):
    path = tmp_path / "result.json"
    module.save(path, {"original": True})
    with pytest.raises(FileExistsError):
        module.save(path, {"original": False})
    assert path.read_text().find('true') > 0


def test_covisibility_is_induced_reference_subset_not_global_map_connectivity():
    anchors = [
        {"anchor": "a", "map_point_ids": [1, 2]},
        {"anchor": "b", "map_point_ids": [2, 3]},
        {"anchor": "c", "map_point_ids": [8]},
    ]
    assert [[a["anchor"] for a in cluster] for cluster in module.covisibility_clusters(anchors)] == [["a", "b"], ["c"]]
    # The missing reference connecting point3 to point8 is not in this pool.
    assert len(module.covisibility_clusters([anchors[0], anchors[2]])) == 2


def test_empty_point_reference_is_not_an_invented_shared_component():
    assert len(module.covisibility_clusters([
        {"anchor": "a", "map_point_ids": []}, {"anchor": "b", "map_point_ids": []}])) == 2


def test_covisibility_transitivity_and_duplicate_points():
    anchors = [{"anchor": "a", "map_point_ids": [1, 1]},
               {"anchor": "b", "map_point_ids": [1, 2]},
               {"anchor": "c", "map_point_ids": [2]}]
    assert module.covisibility_clusters(anchors) == [anchors]


def test_duplicate_reference_cannot_inflate_cluster_support():
    with pytest.raises(ValueError):
        module.covisibility_clusters([{"anchor": "a", "map_point_ids": []}, {"anchor": "a", "map_point_ids": [1]}])


def test_global_diagnostic_keeps_far_references_without_individual_pnp_explosion():
    anchors = [{"anchor": "local", "map_point_ids": [1], "offset": -1},
               {"anchor": "far", "map_point_ids": [2], "offset": 300}]
    groups = module.candidate_groups(anchors, True)
    assert groups["combined"] == anchors
    assert "offset+300" not in groups
    assert groups["covisibility_cluster1"] == [anchors[1]]
