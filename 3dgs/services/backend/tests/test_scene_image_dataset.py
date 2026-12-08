import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "prepare_scene_image_dataset.py"
spec = importlib.util.spec_from_file_location("prepare_scene_image_dataset", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_all_263_images_retained_and_only_seed_subset_capped(tmp_path):
    for index in range(263):
        (tmp_path / f"frame_{index}.JPG").touch()
    (tmp_path / "poses.txt").touch()
    plan = module.image_plan(tmp_path, 32)
    assert len(plan) == len({p["name"] for p in plan}) == 263
    assert sum(p["kind"] == "worldmirror" for p in plan) == 32
    assert [p["source_image"] for p in plan] == [f"frame_{i}.JPG" for i in range(263)]
    assert plan[0]["kind"] == plan[-1]["kind"] == "worldmirror"


def test_small_dataset_not_discarded_or_duplicated(tmp_path):
    for name in ("frame_1.png", "frame_2.png", "frame_10.png"):
        (tmp_path / name).touch()
    plan = module.image_plan(tmp_path)
    assert len(plan) == 3
    assert all(p["kind"] == "worldmirror" for p in plan)
    assert [entry["source_image"] for entry in plan] == [
        "frame_1.png", "frame_2.png", "frame_10.png",
    ]


def test_empty_directory_rejected(tmp_path):
    with pytest.raises(ValueError):
        module.image_plan(tmp_path)


@pytest.mark.parametrize("count", [33, 263, 1920])
def test_colmap_filename_sort_preserves_every_source_neighbor(tmp_path, count):
    for index in range(count):
        (tmp_path / f"{index:06d}.jpg").touch()
    plan = module.image_plan(tmp_path, 32)
    names = [item["name"] for item in plan]
    assert sorted(names) == names
    assert names == [f"frame_{index:08d}.png" for index in range(count)]
    assert sum(item["kind"] == "worldmirror" for item in plan) == 32
