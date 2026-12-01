"""Coverage/reprojection/trajectory reports must never change the dataset."""

import copy
import importlib
import sqlite3
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def diagnostics(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[3] / "scripts"))
    return importlib.import_module("ooosplat_sfm_diagnostics")


def test_empty_and_nonfinite_statistics_are_json_safe(diagnostics):
    assert diagnostics.distribution([])["p95"] is None
    assert diagnostics.distribution([1, 2, float("nan"), float("inf")]) == {
        "count": 2,
        "mean": 1.5,
        "p50": 1.5,
        "p90": 1.9,
        "p95": 1.95,
        "max": 2.0,
    }


def test_coverage_counts_full_final_inventory_and_all_missing_runs(diagnostics):
    names = [f"{i}.png" for i in range(10)]
    result = diagnostics.coverage(names, {"1.png", "2.png", "7.png"})
    assert result["prepared_images"] == 10 and result["registered_images"] == 3
    assert result["registration_fraction"] == 0.3 and result["largest_missing_run"] == 4
    assert [(r["start_index"], r["length"]) for r in result["missing_runs"]] == [
        (0, 1),
        (3, 4),
        (8, 2),
    ]
    with pytest.raises(ValueError):
        diagnostics.coverage(names, {"wrong-job.png"})
    with pytest.raises(ValueError):
        diagnostics.coverage(["same", "same"], {"same"})


def test_undistorted_training_folder_cannot_fake_full_coverage(diagnostics, tmp_path):
    colmap = tmp_path / "work/colmap"
    colmap.mkdir(parents=True)
    with closing(sqlite3.connect(colmap / "database.db")) as connection:
        connection.execute("CREATE TABLE images (image_id INTEGER PRIMARY KEY, name TEXT)")
        connection.executemany(
            "INSERT INTO images VALUES (?, ?)", [(i, f"{i}.png") for i in range(10)]
        )
        connection.commit()
    prepared = diagnostics.prepared_inventory(tmp_path)
    result = diagnostics.coverage(prepared, {"1.png", "2.png", "7.png"})
    assert result["registration_fraction"] == 0.3
    assert len(prepared) == 10


def test_missing_full_database_is_not_created_or_silently_substituted(diagnostics, tmp_path):
    with pytest.raises(ValueError, match="full prepared-frame database"):
        diagnostics.prepared_inventory(tmp_path)
    assert not (tmp_path / "work/colmap/database.db").exists()


def model_fixture():
    np = pytest.importorskip("numpy")
    camera = SimpleNamespace(
        camera_id=1,
        width=100,
        height=100,
        params=np.array([10.0, 50.0, 50.0]),
        model_name="SIMPLE_PINHOLE",
        focal_length_idxs=lambda: [0],
        principal_point_idxs=lambda: [1, 2],
        img_from_cam=lambda xyz: xyz[..., :2] / xyz[..., 2:3] * 10 + 50,
    )
    point = SimpleNamespace(
        xyz=np.array([0.0, 0.0, 10.0]),
        track=SimpleNamespace(elements=[SimpleNamespace(image_id=1), SimpleNamespace(image_id=2)]),
    )
    images = {}
    for i, x, measured in ((1, 0, 50), (2, 1, 53)):
        matrix = np.eye(4)[:3].copy()
        matrix[0, 3] = x
        images[i] = SimpleNamespace(
            image_id=i,
            camera_id=1,
            name=f"{i}.png",
            cam_from_world=lambda m=matrix: SimpleNamespace(matrix=lambda: m),
            points2D=[
                SimpleNamespace(
                    has_point3D=lambda: True, point3D_id=9, xy=np.array([measured, 50.0])
                )
            ],
        )
    return SimpleNamespace(cameras={1: camera}, images=images, points3D={9: point})


def test_actual_reprojection_components_pose_units_and_read_only(diagnostics, tmp_path):
    model = model_fixture()
    before = copy.deepcopy(model.images[2].points2D[0].xy)
    report, rows = diagnostics.analyze(
        model, ["1.png", "missing.png", "2.png"], {"1.png": 0.0, "2.png": 2.0}, temporal=True
    )
    assert report["reprojection_error_px"]["mean"] == 1.0
    assert report["track_connected_component_sizes"] == [2]
    step = report["trajectory"]["largest_translation_steps"][0]
    assert step["translation_model_units"] == 1.0
    assert step["translation_per_second_model_units"] == 0.5
    assert step["prepared_index_gap"] == 2 and step["rotation_degrees"] == 0
    assert report["camera_filtering_applied"] is False
    assert report["cameras"][0]["finite_positive_focal"]
    assert len(rows) == 2
    import numpy as np

    np.testing.assert_equal(before, model.images[2].points2D[0].xy)
    path = tmp_path / "sfm-diagnostics.json"
    diagnostics.write_reports(
        model, ["1.png", "2.png"], {"1.png": 0.0, "2.png": 2.0}, path, temporal=True
    )
    assert path.is_file() and path.with_suffix(".csv").is_file()


def test_photo_order_is_not_fabricated_as_capture_trajectory(diagnostics):
    report, _ = diagnostics.analyze(
        model_fixture(), ["1.png", "2.png"], {"1.png": 0.0, "2.png": 0.5}, temporal=False
    )
    assert not report["trajectory"]["temporal_order_known"]
    assert report["trajectory"]["largest_translation_steps"] == []
