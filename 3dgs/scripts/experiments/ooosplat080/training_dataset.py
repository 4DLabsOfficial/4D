"""Use pixel-identical control RGB for the derived sparse geometry experiment.

The control's native Brush dataset already has a paired pinhole calibration.
Convert new raw-model observations into that SAME pixel coordinate system via
official camera unprojection/projection. Extrinsics, points, colors and tracks
are preserved; images are copied byte-for-byte, never decoded or re-encoded.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import shutil

import numpy as np

from pnp_audit import digest, save


def convert_pixels(xy, raw, target):
    xy = np.asarray(xy, dtype=np.float64).reshape(-1, 2)
    if not len(xy):
        return xy.copy(), 0.0
    rays = raw.cam_from_img(xy)
    projected = target.img_from_cam(np.ascontiguousarray(np.c_[rays, np.ones(len(rays))]))
    reverse = target.cam_from_img(projected)
    if not np.isfinite(projected).all() or not np.isfinite(reverse).all():
        raise ValueError("Nonfinite calibrated observation")
    error = float(np.max(abs(reverse - rays)))
    if error > 1e-8:
        raise ValueError("Calibrated image-ray identity was not preserved")
    return projected, error


def main():
    import pycolmap
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("model", type=Path)
    parser.add_argument("control_dataset", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(exist_ok=False)
    images = args.output / "images"
    images.mkdir()
    sparse = args.output / "sparse/0"
    sparse.mkdir(parents=True)
    source_paths = [*args.model.glob("*.bin"), *(args.control_dataset / "sparse/0").glob("*.bin")]
    before = {str(path.resolve()): digest(path) for path in source_paths}
    model = pycolmap.Reconstruction(args.model)
    target = pycolmap.Reconstruction(args.control_dataset / "sparse/0")
    assert set(model.cameras) == set(target.cameras)
    assert {image.name for image in model.images.values()} == {image.name for image in target.images.values()}
    xyz = {identifier: point.xyz.copy() for identifier, point in model.points3D.items()}
    poses = {image.name: image.cam_from_world().matrix().copy() for image in model.images.values()}
    image_hashes, max_error = {}, 0.0
    for image in model.images.values():
        raw, dest = model.cameras[image.camera_id], target.cameras[image.camera_id]
        assert dest.model_name in {"PINHOLE", "SIMPLE_PINHOLE"}
        converted, error = convert_pixels([point.xy for point in image.points2D], raw, dest)
        max_error = max(max_error, error)
        for point, pixel in zip(image.points2D, converted):
            point.xy = pixel
        assert np.allclose([point.xy for point in image.points2D], converted, atol=1e-12, rtol=0)
        name = Path(image.name)
        if name.is_absolute() or ".." in name.parts:
            raise ValueError("Image path outside the source collection")
        source, copied = args.control_dataset / "images" / name, images / name
        copied.parent.mkdir(parents=True, exist_ok=True)
        image_hashes[image.name] = digest(source)
        shutil.copy2(source, copied)
        assert digest(copied) == image_hashes[image.name]
    for identifier, camera in model.cameras.items():
        dest = target.cameras[identifier]
        camera.model = dest.model
        camera.width, camera.height = dest.width, dest.height
        camera.params = dest.params.copy()
    assert all(np.array_equal(point.xyz, xyz[identifier]) for identifier, point in model.points3D.items())
    assert all(np.array_equal(image.cam_from_world().matrix(), poses[image.name]) for image in model.images.values())
    model.write(sparse)
    assert before == {path: digest(Path(path)) for path in before}
    assert all(digest(args.control_dataset / "images" / name) == value for name, value in image_hashes.items())
    save(args.output / "dataset-identity.json", {"all_rgb_hashes_equal_control": True,
        "source_files_unchanged": True, "poses_and_points_unchanged": True,
        "only_observation_pixel_coordinates_reprojected": True, "max_ray_round_trip_error": max_error,
        "registered_images": len(model.images), "points3D": len(model.points3D), "image_sha256": image_hashes,
        "camera_calibration": [{"id": i, "model": c.model_name, "width": c.width, "height": c.height,
                                "params": c.params.tolist()} for i, c in model.cameras.items()]})


if __name__ == "__main__":
    main()
