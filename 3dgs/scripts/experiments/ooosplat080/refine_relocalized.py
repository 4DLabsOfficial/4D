"""COLMAP known-pose triangulation and joint BA of a derived experiment only.

Old tracks MUST be cleared after frozen-map relocalization. Reuse original raw
RGB/features/verified matches and fixed calibrated intrinsics, never the source
model's stale 2D->3D associations. The production API does not call this tool.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil
import time

import numpy as np

from pnp_audit import digest, save
from source_model import recorded_database, recorded_model


def load(path):
    return json.loads(path.read_text())


def source_unchanged(root):
    recorded = load(root / "intent.json")["source_hashes"]
    if recorded != {path: digest(Path(path)) for path in recorded}:
        raise ValueError("The frozen source map/database changed")


def assert_intrinsics_same(first, second):
    if set(first.cameras) != set(second.cameras):
        raise ValueError("Camera identities changed")
    for identifier, camera in first.cameras.items():
        other = second.cameras[identifier]
        if (camera.model_name, camera.width, camera.height) != (other.model_name, other.width, other.height):
            raise ValueError("Camera geometry changed")
        if not np.array_equal(camera.params, other.params):
            raise ValueError("Intrinsics changed in a fixed-calibration experiment")


def camera_report(source_root, output_root, model, label):
    # Same calibrated raw K => same paired-undistorted references and pixel K.
    # Only the corresponding model's world-to-camera is replaced. No video
    # decoding/time-axis approximation or image re-encoding is necessary.
    reference = load(source_root / "job/cameras.json")
    by_name = {image.name: image for image in model.images.values()}
    if set(by_name) != {view["name"] for view in reference["views"]}:
        raise ValueError("Registered-view identities changed")
    for view in reference["views"]:
        matrix = np.eye(4)
        matrix[:3] = by_name[view["name"]].cam_from_world().matrix()
        if not np.isfinite(matrix).all():
            raise ValueError("Nonfinite pose")
        view["w2c"] = matrix.tolist()
    reference.update(scope=f"{label}; original paired RGB/K and exact source PTS; not ground truth")
    save(output_root / f"cameras-{label}.json", reference)


def triangulation_options(options, camera_ids):
    options.num_threads = 8
    options.random_seed = 42
    options.fix_existing_frames = True
    options.mapper.fix_existing_frames = True
    options.constant_cameras = set(camera_ids)
    options.mapper.constant_cameras = set(camera_ids)
    options.ba_refine_focal_length = False
    options.ba_refine_principal_point = False
    options.ba_refine_extra_params = False
    options.ba_refine_sensor_from_rig = False
    options.ba_global_function_tolerance = 1e-6
    return options


def ba_options(options):
    options.refine_focal_length = False
    options.refine_principal_point = False
    options.refine_extra_params = False
    options.refine_sensor_from_rig = False
    options.ceres.use_gpu = True
    options.ceres.gpu_index = "0"
    options.ceres.solver_options.num_threads = 8
    options.ceres.solver_options.function_tolerance = 1e-6
    return options


def main():
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source_root", type=Path)
    parser.add_argument("output_root", type=Path)
    parser.add_argument("phase", choices=["proposal-audit", "triangulate", "ba"])
    args = parser.parse_args()
    root, source = args.output_root, args.source_root
    assert load(root / "localization.json")["source_unchanged"]
    assert (source / "complete.json").is_file()
    source_unchanged(root)
    project = Path(load(source / "native-result.json")["projectPath"])
    source_identity = load(root / "intent.json")
    original = pycolmap.Reconstruction(recorded_model(source_identity))
    started = time.monotonic()
    if args.phase == "proposal-audit":
        model = pycolmap.Reconstruction(root / "proposal-pending-triangulation")
        assert_intrinsics_same(original, model)
        camera_report(source, root, model, "proposal")
    elif args.phase == "triangulate":
        model = pycolmap.Reconstruction(root / "proposal-pending-triangulation")
        assert_intrinsics_same(original, model)
        poses = {image.name: image.cam_from_world().matrix().copy() for image in model.images.values()}
        output = root / "triangulated"
        output.mkdir(exist_ok=False)
        database = root / "triangulation-work.db"
        if database.exists():
            raise FileExistsError("Keep previous triangulation databases; use a fresh attempt")
        original_database = recorded_database(source_identity)
        shutil.copy2(original_database, database)
        assert digest(database) == digest(original_database)
        options = triangulation_options(pycolmap.IncrementalPipelineOptions(), model.cameras.keys())
        save(root / "triangulation-intent.json", {"clear_points": True, "fixed_poses": True,
             "fixed_intrinsics": True, "options": options.summary(), "images": len(model.images)})
        result = pycolmap.triangulate_points(model, database, project / "work/colmap_frames",
            output, clear_points=True, options=options, refine_intrinsics=False)
        assert_intrinsics_same(original, result)
        assert set(poses) == {image.name for image in result.images.values()}
        assert all(np.allclose(image.cam_from_world().matrix(), poses[image.name], atol=1e-10, rtol=0)
                   for image in result.images.values()), "Known-pose triangulation unexpectedly changed camera poses"
        camera_report(source, root, result, "triangulated")
        save(root / "triangulation.json", {"source_unchanged": True, "old_tracks_cleared": True,
            "registered_images": len(result.images), "points3D": len(result.points3D),
            "intrinsics_unchanged": True, "poses_unchanged": True, "elapsed_seconds": time.monotonic()-started,
            "training_permitted": False, "joint_ba_pending": True})
    else:
        assert load(root / "triangulation.json")["old_tracks_cleared"]
        model = pycolmap.Reconstruction(root / "triangulated")
        assert_intrinsics_same(original, model)
        output = root / "final-sparse"
        output.mkdir(exist_ok=False)
        options = ba_options(pycolmap.BundleAdjustmentOptions())
        options.backend = pycolmap.BundleAdjustmentBackend.CERES
        config = pycolmap.BundleAdjustmentConfig()
        for image_id in model.images:
            config.add_image(image_id)
        for camera_id in model.cameras:
            config.set_constant_cam_intrinsics(camera_id)
        config.fix_gauge(pycolmap.BundleAdjustmentGauge.TWO_CAMS_FROM_WORLD)
        save(root / "ba-intent.json", {"backend": "CERES", "gpu_requested": True,
            "options": options.summary(), "config": config.summary(), "loss": "official default TRIVIAL"})
        adjuster = pycolmap.create_default_bundle_adjuster(options, config, model)
        summary = adjuster.solve()
        if not summary.is_solution_usable():
            raise RuntimeError("Official Ceres BA summary reports unusable solution")
        assert_intrinsics_same(original, model)
        assert all(np.isfinite(point.xyz).all() for point in model.points3D.values())
        model.write(output)
        camera_report(source, root, model, "ba")
        save(root / "ba-report.json", {"source_unchanged": True, "old_tracks_cleared": True,
            "intrinsics_unchanged": True, "registered_images": len(model.images), "points3D": len(model.points3D),
            "elapsed_seconds": time.monotonic()-started, "summary": summary.summary(),
            "solution_usable": True, "termination_type": str(summary.termination_type),
            "num_residuals": int(summary.num_residuals), "training_permitted": True,
            "scope": "Sparse geometry refinement passed; NOT proof of visual quality or a final 3DGS product"})
    source_unchanged(root)
    print(json.dumps({"phase_complete": args.phase, "elapsed_seconds": time.monotonic()-started}), flush=True)


if __name__ == "__main__":
    main()
