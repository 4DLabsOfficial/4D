"""Actual native CLI/undistortion checks; fixtures never enter App training."""

from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
import subprocess
import tempfile
from pathlib import Path

from ooosplat_engine import colmap_configuration, engine_environment
from ooosplat_multicamera import prepare_brush_arguments
from PIL import Image


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gpu", type=int, choices=range(6), default=1)
    options = parser.parse_args()
    env = engine_environment(options.gpu)
    env.update(
        GPU=str(options.gpu),
        OOOSPLAT_COLMAP_BACKEND="native-success42",
        OOOSPLAT_MULTICAMERA_PROFILE="per-image-v1",
    )
    config = colmap_configuration(env)
    native = env.copy()
    native["LD_LIBRARY_PATH"] = config["library_path"]
    native.pop("LD_PRELOAD", None)
    cli = "/data1/3dgs/toolchains/ooosplat-full/releases/arc-multicamera-v1/splatstudio"

    def run(argv, environment=env, success=True):
        result = subprocess.run(
            argv, env=environment, capture_output=True, text=True, timeout=120, check=False
        )
        if success and result.returncode:
            raise RuntimeError(
                f"Fixture command failed: {argv[0]} {result.stderr[-1500:]}"
            )
        return result

    with tempfile.TemporaryDirectory(prefix="arc-multicamera-smoke-") as raw:
        root = Path(raw)
        photos = root / "images"
        photos.mkdir()
        Image.new("RGB", (80, 60), (110, 160, 210)).save(photos / "01.png")
        Image.new("RGB", (60, 90), (200, 90, 40)).save(photos / "02.png")
        source_hashes = [
            hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(photos.iterdir())
        ]
        probe = json.loads(run([cli, "probe", str(photos)]).stdout)
        assert probe["imageCount"] == 2
        no_profile = env.copy()
        no_profile.pop("OOOSPLAT_MULTICAMERA_PROFILE")
        assert run([cli, "probe", str(photos)], no_profile, False).returncode != 0
        frames = root / "frames"
        run([cli, "extract", str(photos), str(frames), "--quality", "balanced"])
        assert source_hashes == [
            hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(frames.iterdir())
        ]
        database = root / "features.db"
        run(
            [
                config["binary"],
                "feature_extractor",
                "--database_path",
                str(database),
                "--image_path",
                str(photos),
                "--ImageReader.camera_model",
                "SIMPLE_RADIAL",
                "--ImageReader.single_camera",
                "0",
                "--ImageReader.single_camera_per_image",
                "1",
                "--FeatureExtraction.use_gpu",
                "1",
                "--FeatureExtraction.gpu_index",
                "0",
                "--FeatureExtraction.num_threads",
                "2",
            ],
            native,
        )
        with sqlite3.connect(database) as db:
            cameras = db.execute(
                "SELECT camera_id,width,height FROM cameras ORDER BY camera_id"
            ).fetchall()
            assignments = db.execute(
                "SELECT name,camera_id FROM images ORDER BY name"
            ).fetchall()
        assert len(cameras) == 2 and len({row[1] for row in assignments}) == 2
        assert {(row[1], row[2]) for row in cameras} == {(80, 60), (60, 90)}
        dataset = root / "dataset"
        (dataset / "images").mkdir(parents=True)
        for p in photos.iterdir():
            (dataset / "images" / p.name).hardlink_to(p)
        model = dataset / "sparse/0"
        model.mkdir(parents=True)
        texts = root / "known-poses"
        texts.mkdir()
        (texts / "cameras.txt").write_text(
            "1 SIMPLE_RADIAL 80 60 70 40 30 0.05\n2 SIMPLE_RADIAL 60 90 65 30 45 -0.05\n"
        )
        (texts / "images.txt").write_text(
            "1 1 0 0 0 0 0 0 1 01.png\n\n2 1 0 0 0 1 0 0 2 02.png\n\n"
        )
        (texts / "points3D.txt").write_text("")
        run(
            [
                config["binary"],
                "model_converter",
                "--input_path",
                str(texts),
                "--output_path",
                str(model),
                "--output_type",
                "BIN",
            ],
            native,
        )
        args = prepare_brush_arguments(["--total-steps", "15000", str(dataset)], env)
        corrected = Path(args[-1])
        exported = root / "corrected-model"
        exported.mkdir()
        run(
            [
                config["binary"],
                "model_converter",
                "--input_path",
                str(corrected / "sparse/0"),
                "--output_path",
                str(exported),
                "--output_type",
                "TXT",
            ],
            native,
        )
        calibrated = [
            line.split()
            for line in (exported / "cameras.txt").read_text().splitlines()
            if line and not line.startswith("#")
        ]
        assert len(calibrated) == 2 and all(row[1] == "PINHOLE" for row in calibrated)
        assert source_hashes == [
            hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(photos.iterdir())
        ]
        assert (
            prepare_brush_arguments(["--total-steps", "15000", str(dataset)], env)
            == args
        )
        options.output.parent.mkdir(parents=True, exist_ok=True)
        options.output.write_text(
            json.dumps(
                {
                    "passed": True,
                    "fixture_images": 2,
                    "gpu": options.gpu,
                    "native_feature_cameras": cameras,
                    "mixed_dimensions_accepted_only_with_profile": True,
                    "source_bytes_preserved": True,
                    "undistorted_pinhole_cameras": calibrated,
                    "repeat_reuses_same_corrected_dataset": True,
                    "fixtures_not_submitted_to_app": True,
                },
                indent=2,
            )
            + "\n"
        )
        print(
            "Actual CLI + native CUDA per-image extraction + pinhole undistortion: PASSED",
            flush=True,
        )


if __name__ == "__main__":
    main()
