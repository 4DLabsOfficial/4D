"""CPU-only checks for experimental mixed-camera inputs and isolation."""

import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np
from ooosplat_multicamera import prepare_brush_arguments, undistortion_plan
from ooosplat_render import preview_canvas, view_dimensions


class MulticameraTests(unittest.TestCase):
    def test_uniform_video_preview_is_unchanged(self):
        self.assertEqual(view_dimensions({"width": 1920, "height": 1080}), (952, 536))
        frame = np.zeros((536, 952, 3), dtype=np.uint8)
        np.testing.assert_array_equal(preview_canvas(frame, 952, 536), frame)

    def test_portrait_and_landscape_are_not_stretched(self):
        self.assertEqual(view_dimensions({"width": 768, "height": 1024}), (714, 952))
        frame = np.full((20, 31, 3), 17, dtype=np.uint8)
        result = preview_canvas(frame, 41, 42)
        self.assertEqual(result.shape, (42, 41, 3))
        np.testing.assert_array_equal(result[11:31, 5:36], frame)
        self.assertEqual(int(result[0, 0, 0]), 255)

    def test_unmodified_profile_does_not_prepare_new_dataset(self):
        args = ["--total-steps", "15000", "not-a-dataset"]
        self.assertIs(prepare_brush_arguments(args, {}), args)

    def test_incomplete_camera_model_is_rejected(self):
        with tempfile.TemporaryDirectory() as root, self.assertRaises(ValueError):
            undistortion_plan(Path(root))

    def test_original_dataset_is_not_the_undistortion_target(self):
        with tempfile.TemporaryDirectory() as root:
            dataset = Path(root) / "dataset"
            (dataset / "images").mkdir(parents=True)
            model = dataset / "sparse/0"
            model.mkdir(parents=True)
            for name in ("cameras.bin", "images.bin", "points3D.bin"):
                (model / name).touch()
            plan = undistortion_plan(dataset)
            self.assertNotEqual(plan["input_dataset"], plan["output_dataset"])
            self.assertTrue(plan["raw_dataset_retained"])
            self.assertIn("-1", plan["arguments"])

    def test_private_queue_never_overlaps_production(self):
        from gsplat_service.ooosplat_experiment import queue_directory

        settings = SimpleNamespace(data_root=Path("/test"))
        with patch.dict(
            os.environ, {"OOOSPLAT_QUEUE_NAMESPACE": "ooosplat-arc-multicamera"}
        ):
            self.assertEqual(
                queue_directory(settings), Path("/test/ooosplat-arc-multicamera/queue")
            )
        with (
            patch.dict(os.environ, {"OOOSPLAT_QUEUE_NAMESPACE": "../../ooosplat-full"}),
            self.assertRaises(ValueError),
        ):
            queue_directory(settings)


if __name__ == "__main__":
    unittest.main()
