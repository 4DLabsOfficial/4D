"""Run with the deployed COLMAP4.2 Python; no GPU computation required."""

import tempfile
import unittest
from pathlib import Path

import numpy as np
import pycolmap
from remap_worldmirror_seed import remap_seed_to_database


class SeedRemappingTests(unittest.TestCase):
    def fixture(self, database, count=64):
        seed = pycolmap.Reconstruction()
        for index in range(count):
            name = f"frame_{index:04d}.png"
            camera = pycolmap.Camera(
                camera_id=index + 1,
                model="PINHOLE",
                width=100,
                height=80,
                params=[110 + index, 111 + index, 50, 40],
            )
            seed.add_camera_with_trivial_rig(camera)
            pose = pycolmap.Rigid3d(np.column_stack([np.eye(3), [index, 2.0, 3.0]]))
            seed.add_image_with_trivial_frame(
                pycolmap.Image(name=name, image_id=index + 1, camera_id=index + 1), pose
            )
            db_id = 1000 + (count - index) * 3
            camera_id = 3000 + (count - index) * 5
            database.write_camera(
                pycolmap.Camera(
                    camera_id=camera_id,
                    model="SIMPLE_PINHOLE",
                    width=100,
                    height=80,
                    params=[120, 50, 40],
                ),
                use_camera_id=True,
            )
            database.write_image(
                pycolmap.Image(name=name, image_id=db_id, camera_id=camera_id),
                use_image_id=True,
            )
        return seed

    def test_noncontiguous_shuffled_ids_32_and_64_preserve_cameras_and_poses(self):
        for count in (32, 64):
            with self.subTest(count=count), tempfile.TemporaryDirectory() as directory:
                with pycolmap.Database.open(
                    Path(directory) / "database.db"
                ) as database:
                    original = self.fixture(database, count)
                    mapped = remap_seed_to_database(original, database)
                    self.assertEqual(mapped.num_reg_images(), count)
                    for image in mapped.images.values():
                        source = original.image(int(image.name[6:10]) + 1)
                        target = database.read_image_with_name(image.name)
                        self.assertEqual(image.image_id, target.image_id)
                        self.assertEqual(image.camera_id, target.camera_id)
                        self.assertEqual(image.frame_id, image.image_id)
                        np.testing.assert_allclose(
                            image.cam_from_world().matrix(),
                            source.cam_from_world().matrix(),
                        )
                        np.testing.assert_array_equal(
                            mapped.camera(image.camera_id).params,
                            original.camera(source.camera_id).params,
                        )
                        np.testing.assert_array_equal(
                            database.read_camera(image.camera_id).params,
                            original.camera(source.camera_id).params,
                        )

    def test_missing_image_does_not_partially_update_database(self):
        with tempfile.TemporaryDirectory() as directory:
            with pycolmap.Database.open(Path(directory) / "database.db") as database:
                seed = self.fixture(database, 3)
                seed.image(3).name = "missing.png"
                with self.assertRaises(ValueError):
                    remap_seed_to_database(seed, database)
                self.assertEqual(
                    database.read_camera(3015).model_name, "SIMPLE_PINHOLE"
                )

    def test_anisotropic_resize_preserves_pose_and_transforms_projection(self):
        with tempfile.TemporaryDirectory() as directory:
            with pycolmap.Database.open(Path(directory) / "database.db") as database:
                original = self.fixture(database, 3)
                mappings = {}
                for image in original.images.values():
                    target = database.read_image_with_name(image.name)
                    camera = database.read_camera(target.camera_id)
                    camera.width, camera.height = 200, 168
                    database.update_camera(camera)
                    mappings[image.name] = {"source_size": [100, 80], "target_size": [200, 168],
                                            "scale_x": 2., "scale_y": 2.1,
                                            "translate_x": 0., "translate_y": 0.}
                mapped = remap_seed_to_database(original, database, mappings)
                for image in mapped.images.values():
                    source = original.image(int(image.name[6:10]) + 1)
                    a = original.camera(source.camera_id)
                    b = mapped.camera(image.camera_id)
                    np.testing.assert_allclose(b.params, a.params * [2, 2.1, 2, 2.1])
                    np.testing.assert_allclose(image.cam_from_world().matrix(), source.cam_from_world().matrix())


if __name__ == "__main__":
    unittest.main()
