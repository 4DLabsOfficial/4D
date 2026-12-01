"""Bind camera-only WorldMirror models to COLMAP's independent database IDs."""

from __future__ import annotations

import pycolmap


def remap_seed_to_database(seed, database, pixel_mappings=None):
    """Rebuild trivial rigs/frames instead of transcribing image IDs alone.

    SIFT PER_IMAGE creates camera IDs in database filename order. WorldMirror
    numbers its cameras in input order. These orders differ for expanded seeds.
    Preserve every pose/intrinsic and key by image name, not integer coincidence.
    """
    if seed.num_points3D():
        raise ValueError("expected a camera-only WorldMirror seed")
    planned = []
    camera_ids = set()
    image_ids = set()
    for image_id in sorted(seed.reg_image_ids()):
        image = seed.image(image_id)
        target = database.read_image_with_name(image.name)
        if target is None:
            raise ValueError(f"seed image absent from database: {image.name}")
        if target.camera_id in camera_ids or target.image_id in image_ids:
            raise ValueError("fixed WorldMirror seed requires unique PER_IMAGE cameras")
        camera_ids.add(target.camera_id)
        image_ids.add(target.image_id)
        original = seed.camera(image.camera_id)
        camera = pycolmap.Camera(
            camera_id=target.camera_id,
            model=original.model_name,
            width=original.width,
            height=original.height,
            params=original.params.copy(),
        )
        target_camera = database.read_camera(target.camera_id)
        if pixel_mappings is not None:
            from scene_frame_geometry import transform_pinhole

            if original.model_name not in ("PINHOLE", "SIMPLE_PINHOLE"):
                raise ValueError("WorldMirror resize mapping requires an undistorted pinhole seed")
            mapping = pixel_mappings.get(image.name)
            if mapping is None:
                raise ValueError(f"missing seed pixel transform: {image.name}")
            k = original.calibration_matrix()
            params = transform_pinhole(
                [k[0, 0], k[1, 1], k[0, 2], k[1, 2]], mapping,
                [original.width, original.height], [target_camera.width, target_camera.height],
            )
            camera = pycolmap.Camera(camera_id=target.camera_id, model="PINHOLE",
                                    width=target_camera.width, height=target_camera.height, params=params)
        if (camera.width, camera.height) != (target_camera.width, target_camera.height):
            raise ValueError(f"seed/database image dimensions differ: {image.name}")
        planned.append((camera, target, image.cam_from_world()))

    result = pycolmap.Reconstruction()
    for camera, target, pose in planned:
        result.add_camera_with_trivial_rig(camera)
        result.add_image_with_trivial_frame(
            pycolmap.Image(
                name=target.name, image_id=target.image_id, camera_id=camera.camera_id
            ),
            pose,
        )
    # Validation above precedes mutations; callers own the database transaction.
    for camera, _, _ in planned:
        database.update_camera(camera)
    return result
