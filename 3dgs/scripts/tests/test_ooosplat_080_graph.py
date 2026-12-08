import importlib.util
from pathlib import Path

import pytest

PATH = Path(__file__).parents[1] / "experiments/ooosplat080/graph_audit.py"
spec = importlib.util.spec_from_file_location("graph080", PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def pair(first, second, matches=30, config=2):
    return min(first, second) * module.PAIR_BASE + max(first, second), matches, config


def test_isolated_images_are_not_removed_from_the_inventory():
    images = {i: f"frame{i}" for i in range(1, 7)}
    result = module.analyze(images, [pair(1, 2), pair(2, 3), pair(4, 5)], ordered_names=list(images.values()))
    assert result["component_sizes"] == [3, 2, 1]
    assert result["isolated_images"] == ["frame6"]
    assert result["zero_temporal_cut_count"] == 2
    assert result["camera_or_match_filtering_applied"] is False


def test_temporal_cuts_count_nonlocal_edges_instead_of_forbidding_them():
    images = {i: str(i) for i in range(1, 6)}
    result = module.analyze(images, [pair(1, 5), pair(2, 4)], ordered_names=list(images.values()))
    assert [row["verified_edges_crossing"] for row in result["temporal_cuts"]] == [1, 2, 2, 1]


def test_rejected_watermark_or_undefined_geometry_is_not_called_connected():
    images = {i: str(i) for i in range(1, 6)}
    result = module.analyze(images, [pair(1, 2, config=0), pair(2, 3, config=1),
        pair(3, 4, config=7), pair(4, 5, matches=14)])
    assert result["eligible_verified_pairs"] == 0
    assert result["component_sizes"] == [1] * 5


def test_planar_geometry_is_reported_not_silently_deleted():
    result = module.analyze({1: "a", 2: "b"}, [pair(1, 2, config=4)])
    assert result["eligible_verified_pairs"] == 1
    assert result["eligible_planar_or_panoramic_pairs"] == 1
    assert result["component_sizes"] == [2]


def test_unknown_order_is_not_assumed_chronological():
    result = module.analyze({1: "a", 2: "b"}, [pair(1, 2)])
    assert result["temporal_order_known"] is False
    assert "temporal_cuts" not in result


def test_invalid_or_incomplete_inventory_fails():
    with pytest.raises(ValueError):
        module.analyze({1: "a", 2: "b"}, [pair(1, 3)])
    with pytest.raises(ValueError):
        module.analyze({1: "a", 2: "b"}, [], ordered_names=["a"])


def test_missing_database_does_not_create_sqlite_artifacts(tmp_path):
    with pytest.raises(ValueError):
        module.read(tmp_path)
    assert list(tmp_path.iterdir()) == []
