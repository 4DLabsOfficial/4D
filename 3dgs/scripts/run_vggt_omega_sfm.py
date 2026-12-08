#!/usr/bin/env python3
"""Build a gsplat-ready COLMAP model from VGGT-Omega predictions.

This is an experimental, feed-forward replacement for the GLOMAP stage.  It
uses VGGT-Omega's camera and depth heads directly, creates a confidence-filtered
initial point cloud, and serializes both through pycolmap.  No feature matching,
bundle adjustment, or optimization-based SfM is performed here.

VGGT-Omega is distributed under the FAIR Noncommercial Research License.  This
adapter deliberately requires a local checkout and checkpoint so accepting and
tracking that license remains an explicit deployment step.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

PIPELINE_VERSION = "vggt-omega-sfm-v2"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}


def emit_event(progress: float, message: str) -> None:
    print(f"@@GSPLAT_EVENT\tcolmap\t{progress:.1f}\t{message}", flush=True)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--image-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    parser.add_argument("--omega-repo", type=Path, required=True)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--image-resolution", type=int, default=512)
    parser.add_argument(
        "--max-images",
        type=int,
        default=300,
        help=(
            "Uniformly sample at most this many frames across the full video. "
            "This bounds VGGT-Omega's global-attention memory use."
        ),
    )
    parser.add_argument(
        "--inference-dtype",
        choices=("float32", "bfloat16"),
        default="float32",
    )
    parser.add_argument(
        "--preprocess-mode", choices=("balanced", "max_size"), default="balanced"
    )
    parser.add_argument(
        "--confidence-percentile",
        type=float,
        default=20.0,
        help="Discard predictions below this global confidence percentile.",
    )
    parser.add_argument("--depth-edge-rtol", type=float, default=0.03)
    parser.add_argument("--max-points", type=int, default=100_000)
    parser.add_argument(
        "--per-frame-cameras",
        action="store_true",
        help="Keep per-frame focal estimates instead of the robust shared median camera.",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--skip-checkpoint-hash", action="store_true")
    return parser.parse_args()


def sha256_file(path: Path, chunk_size: int = 8 * 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(chunk_size):
            digest.update(chunk)
    return digest.hexdigest()


def git_revision(path: Path) -> str | None:
    try:
        return subprocess.run(
            ["git", "-C", str(path), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def image_files(image_dir: Path) -> list[Path]:
    files = sorted(
        path
        for path in image_dir.iterdir()
        if path.is_file() and path.suffix.lower() in IMAGE_SUFFIXES
    )
    if not files:
        raise ValueError(f"no supported images found in {image_dir}")
    return files


def evenly_spaced_paths(paths: list[Path], max_images: int) -> list[Path]:
    """Keep full-video coverage while bounding global-attention memory."""
    if max_images < 10:
        raise ValueError("max_images must be at least 10")
    if len(paths) <= max_images:
        return paths
    last = len(paths) - 1
    denominator = max_images - 1
    indices = [(index * last) // denominator for index in range(max_images)]
    if len(set(indices)) != max_images:
        raise RuntimeError("uniform frame selection produced duplicate indices")
    return [paths[index] for index in indices]


def original_image_size(paths: list[Path]) -> tuple[int, int]:
    sizes: set[tuple[int, int]] = set()
    for path in paths:
        with Image.open(path) as image:
            sizes.add(image.size)
    if len(sizes) != 1:
        raise ValueError(
            f"all frames must have the same dimensions, got {sorted(sizes)}"
        )
    width, height = sizes.pop()
    aspect = height / width
    if not 0.5 <= aspect <= 2.0:
        raise ValueError(
            "this controlled A/B adapter refuses VGGT-Omega's implicit center crop; "
            f"input aspect ratio H/W={aspect:.4f} is outside [0.5, 2.0]"
        )
    return width, height


def depth_edge_mask(depth: np.ndarray, rtol: float, kernel_size: int = 3) -> np.ndarray:
    pad = kernel_size // 2
    padded = np.pad(depth, ((pad, pad), (pad, pad)), mode="edge")
    depth_max = np.full_like(depth, -np.inf)
    depth_min = np.full_like(depth, np.inf)
    for row in range(kernel_size):
        for column in range(kernel_size):
            window = padded[
                row : row + depth.shape[0], column : column + depth.shape[1]
            ]
            depth_max = np.maximum(depth_max, window)
            depth_min = np.minimum(depth_min, window)
    relative_jump = (depth_max - depth_min) / np.maximum(np.abs(depth), 1e-6)
    return relative_jump > rtol


def orthonormalize(rotation: np.ndarray) -> np.ndarray:
    left, _, right_transpose = np.linalg.svd(rotation)
    result = left @ right_transpose
    if np.linalg.det(result) < 0:
        left[:, -1] *= -1
        result = left @ right_transpose
    return result


def rescale_intrinsics(
    intrinsics: np.ndarray,
    *,
    processed_width: int,
    processed_height: int,
    original_width: int,
    original_height: int,
) -> np.ndarray:
    result = np.asarray(intrinsics, dtype=np.float64).copy()
    scale_x = original_width / processed_width
    scale_y = original_height / processed_height
    result[:, 0, 0] *= scale_x
    result[:, 0, 2] *= scale_x
    result[:, 1, 1] *= scale_y
    result[:, 1, 2] *= scale_y
    return result


def confidence_filtered_points(
    *,
    depth: np.ndarray,
    confidence: np.ndarray,
    images: np.ndarray,
    extrinsics: np.ndarray,
    intrinsics: np.ndarray,
    confidence_percentile: float,
    depth_edge_rtol: float,
    max_points: int,
) -> tuple[np.ndarray, np.ndarray, dict[str, Any]]:
    if depth.ndim == 4 and depth.shape[-1] == 1:
        depth = depth[..., 0]
    if confidence.ndim == 4 and confidence.shape[-1] == 1:
        confidence = confidence[..., 0]
    if images.ndim != 4 or images.shape[1] != 3:
        raise ValueError(f"expected images with shape [N,3,H,W], got {images.shape}")
    if depth.shape != confidence.shape:
        raise ValueError(
            f"depth/confidence shape mismatch: {depth.shape} vs {confidence.shape}"
        )
    if depth.shape[0] != images.shape[0] or depth.shape[-2:] != images.shape[-2:]:
        raise ValueError(
            f"prediction/image shape mismatch: {depth.shape} vs {images.shape}"
        )
    if max_points <= 0:
        raise ValueError("max_points must be positive")

    finite_confidence = confidence[np.isfinite(confidence)]
    if not finite_confidence.size:
        raise ValueError("VGGT-Omega produced no finite depth confidence")
    threshold = float(np.percentile(finite_confidence, confidence_percentile))
    frame_quota = max(1, math.ceil(max_points / depth.shape[0]))

    all_points: list[np.ndarray] = []
    all_colors: list[np.ndarray] = []
    valid_per_frame: list[int] = []
    selected_per_frame: list[int] = []

    for frame_index in range(depth.shape[0]):
        frame_depth = depth[frame_index]
        frame_confidence = confidence[frame_index]
        valid = (
            np.isfinite(frame_depth)
            & np.isfinite(frame_confidence)
            & (frame_depth > 1e-6)
            & (frame_confidence >= threshold)
        )
        if depth_edge_rtol > 0:
            valid &= ~depth_edge_mask(frame_depth, depth_edge_rtol)

        candidates = np.flatnonzero(valid.reshape(-1))
        valid_per_frame.append(int(candidates.size))
        if candidates.size > frame_quota:
            positions = np.linspace(0, candidates.size - 1, frame_quota, dtype=np.int64)
            candidates = candidates[positions]
        selected_per_frame.append(int(candidates.size))
        if not candidates.size:
            continue

        rows, columns = np.unravel_index(candidates, frame_depth.shape)
        selected_depth = frame_depth[rows, columns]
        intrinsic = intrinsics[frame_index]
        camera_points = np.stack(
            [
                (columns - intrinsic[0, 2]) / intrinsic[0, 0] * selected_depth,
                (rows - intrinsic[1, 2]) / intrinsic[1, 1] * selected_depth,
                selected_depth,
            ],
            axis=1,
        )
        rotation = extrinsics[frame_index, :3, :3]
        translation = extrinsics[frame_index, :3, 3]
        world_points = (rotation.T @ (camera_points - translation).T).T
        colors = np.transpose(images[frame_index], (1, 2, 0))[rows, columns]
        all_points.append(world_points.astype(np.float64, copy=False))
        all_colors.append((colors * 255.0).clip(0, 255).astype(np.uint8))

    if not all_points:
        raise ValueError(
            "confidence and depth-edge filtering removed every predicted point"
        )
    points = np.concatenate(all_points, axis=0)
    colors = np.concatenate(all_colors, axis=0)
    finite = np.isfinite(points).all(axis=1)
    points = points[finite]
    colors = colors[finite]
    if len(points) > max_points:
        positions = np.linspace(0, len(points) - 1, max_points, dtype=np.int64)
        points = points[positions]
        colors = colors[positions]

    stats = {
        "confidence_percentile": confidence_percentile,
        "confidence_threshold": threshold,
        "depth_edge_rtol": depth_edge_rtol,
        "valid_points_before_sampling": int(sum(valid_per_frame)),
        "selected_points": len(points),
        "valid_points_per_frame": {
            "min": int(min(valid_per_frame)),
            "median": float(np.median(valid_per_frame)),
            "max": int(max(valid_per_frame)),
        },
        "selected_points_per_frame": {
            "min": int(min(selected_per_frame)),
            "median": float(np.median(selected_per_frame)),
            "max": int(max(selected_per_frame)),
        },
    }
    return points, colors, stats


def write_colmap_model(
    *,
    output_path: Path,
    names: list[str],
    width: int,
    height: int,
    extrinsics: np.ndarray,
    intrinsics: np.ndarray,
    points: np.ndarray,
    colors: np.ndarray,
    shared_camera: bool,
) -> dict[str, Any]:
    try:
        import pycolmap
    except ImportError as exc:
        raise RuntimeError(
            "pycolmap is required to serialize the feed-forward reconstruction"
        ) from exc

    output_path.mkdir(parents=True, exist_ok=False)
    reconstruction = pycolmap.Reconstruction()
    if shared_camera:
        shared = np.median(intrinsics, axis=0)
        camera = pycolmap.Camera(
            camera_id=1,
            model="PINHOLE",
            width=width,
            height=height,
            params=[shared[0, 0], shared[1, 1], shared[0, 2], shared[1, 2]],
        )
        reconstruction.add_camera_with_trivial_rig(camera)

    for index, (name, extrinsic, intrinsic) in enumerate(
        zip(names, extrinsics, intrinsics, strict=True), start=1
    ):
        camera_id = 1 if shared_camera else index
        if not shared_camera:
            camera = pycolmap.Camera(
                camera_id=camera_id,
                model="PINHOLE",
                width=width,
                height=height,
                params=[
                    intrinsic[0, 0],
                    intrinsic[1, 1],
                    intrinsic[0, 2],
                    intrinsic[1, 2],
                ],
            )
            reconstruction.add_camera_with_trivial_rig(camera)

        matrix = np.asarray(extrinsic, dtype=np.float64).copy()
        matrix[:3, :3] = orthonormalize(matrix[:3, :3])
        image = pycolmap.Image(image_id=index, camera_id=camera_id, name=name)
        reconstruction.add_image_with_trivial_frame(
            image, pycolmap.Rigid3d(matrix[:3, :4])
        )

    empty_track = pycolmap.Track()
    for xyz, color in zip(points, colors, strict=True):
        reconstruction.add_point3D(xyz, empty_track, color)

    if not reconstruction.is_valid():
        raise RuntimeError(
            "generated pycolmap reconstruction is internally inconsistent"
        )
    reconstruction.write(output_path)
    reloaded = pycolmap.Reconstruction(output_path)
    if reloaded.num_reg_images() != len(names) or reloaded.num_points3D() != len(
        points
    ):
        raise RuntimeError("COLMAP round-trip validation changed image or point counts")
    return {
        "registered_images": reloaded.num_reg_images(),
        "cameras": reloaded.num_cameras(),
        "sparse_points": reloaded.num_points3D(),
        "shared_camera": shared_camera,
    }


def camera_statistics(intrinsics: np.ndarray) -> dict[str, Any]:
    return {
        "fx": {
            "median": float(np.median(intrinsics[:, 0, 0])),
            "std": float(np.std(intrinsics[:, 0, 0])),
            "min": float(np.min(intrinsics[:, 0, 0])),
            "max": float(np.max(intrinsics[:, 0, 0])),
        },
        "fy": {
            "median": float(np.median(intrinsics[:, 1, 1])),
            "std": float(np.std(intrinsics[:, 1, 1])),
            "min": float(np.min(intrinsics[:, 1, 1])),
            "max": float(np.max(intrinsics[:, 1, 1])),
        },
    }


def prepare_output(output_dir: Path, image_dir: Path) -> None:
    """Prepare a new result directory while allowing in-place extracted images.

    Standalone experiments pass an empty output directory and receive an
    ``images`` symlink.  The phone pipeline extracts directly into
    ``output_dir/images`` to avoid duplicating every JPEG, so that one existing
    directory is also safe.  Every other pre-existing entry remains a hard
    error to prevent accidental overwrite of a reconstruction.
    """

    output_dir.mkdir(parents=True, exist_ok=True)
    entries = list(output_dir.iterdir())
    images_entry = output_dir / "images"
    if not entries:
        images_entry.symlink_to(image_dir, target_is_directory=True)
        return
    if (
        len(entries) == 1
        and entries[0].name == "images"
        and images_entry.is_dir()
        and images_entry.resolve() == image_dir.resolve()
    ):
        return
    raise ValueError(f"refusing to overwrite non-empty output directory: {output_dir}")


def main() -> None:
    args = parse_args()
    started = time.perf_counter()
    image_dir = args.image_dir.resolve()
    output_dir = args.output_dir.resolve()
    omega_repo = args.omega_repo.resolve()
    checkpoint = args.checkpoint.resolve()

    if not image_dir.is_dir():
        raise SystemExit(f"image directory not found: {image_dir}")
    if not (omega_repo / "vggt_omega").is_dir():
        raise SystemExit(f"VGGT-Omega checkout not found: {omega_repo}")
    if not checkpoint.is_file():
        raise SystemExit(f"VGGT-Omega checkpoint not found: {checkpoint}")
    if not 0.0 <= args.confidence_percentile < 100.0:
        raise SystemExit("confidence percentile must be in [0, 100)")

    available_paths = image_files(image_dir)
    try:
        paths = evenly_spaced_paths(available_paths, args.max_images)
    except ValueError as exc:
        raise SystemExit(str(exc)) from exc
    original_width, original_height = original_image_size(paths)
    prepare_output(output_dir, image_dir)

    sys.path.insert(0, str(omega_repo))
    try:
        import torch
        from vggt_omega.models import VGGTOmega
        from vggt_omega.utils.load_fn import load_and_preprocess_images
        from vggt_omega.utils.pose_enc import encoding_to_camera
    except ImportError as exc:
        raise SystemExit(f"VGGT-Omega dependencies are incomplete: {exc}") from exc

    if not torch.cuda.is_available():
        raise SystemExit("CUDA is required for VGGT-Omega inference")
    torch.manual_seed(args.seed)
    np.random.seed(args.seed)
    torch.cuda.reset_peak_memory_stats()

    if len(paths) < len(available_paths):
        emit_event(
            5.0,
            f"VGGT-Ω is sampling {len(paths)} of {len(available_paths)} frames at uniform intervals",
        )
    else:
        emit_event(5.0, f"VGGT-Ω is reading {len(paths)} frames")
    load_started = time.perf_counter()
    input_tensor = load_and_preprocess_images(
        [str(path) for path in paths],
        mode=args.preprocess_mode,
        image_resolution=args.image_resolution,
    ).to("cuda")
    processed_height, processed_width = input_tensor.shape[-2:]

    emit_event(15.0, "VGGT-Ω is loading the feed-forward model")
    model = VGGTOmega().eval()
    try:
        state_dict = torch.load(checkpoint, map_location="cpu", weights_only=True)
    except TypeError:
        state_dict = torch.load(checkpoint, map_location="cpu")
    model.load_state_dict(state_dict)
    model = model.to("cuda")
    load_seconds = time.perf_counter() - load_started

    emit_event(25.0, "VGGT-Ω is predicting cameras, depth, and confidence in one forward pass")
    inference_started = time.perf_counter()
    with (
        torch.inference_mode(),
        torch.autocast(
            device_type="cuda",
            dtype=torch.bfloat16,
            enabled=args.inference_dtype == "bfloat16",
        ),
    ):
        predictions = model(input_tensor)
        extrinsics_tensor, intrinsics_tensor = encoding_to_camera(
            predictions["pose_enc"],
            predictions["images"].shape[-2:],
        )
    torch.cuda.synchronize()
    inference_seconds = time.perf_counter() - inference_started
    peak_memory_bytes = int(torch.cuda.max_memory_allocated())

    def numpy_prediction(value: Any) -> np.ndarray:
        array = value.detach().float().cpu().numpy()
        return array[0] if array.shape[0] == 1 else array

    extrinsics = numpy_prediction(extrinsics_tensor)
    processed_intrinsics = numpy_prediction(intrinsics_tensor)
    depth = numpy_prediction(predictions["depth"])
    confidence = numpy_prediction(predictions["depth_conf"])
    processed_images = numpy_prediction(predictions["images"])
    del predictions, input_tensor, model, state_dict
    torch.cuda.empty_cache()

    scaled_intrinsics = rescale_intrinsics(
        processed_intrinsics,
        processed_width=processed_width,
        processed_height=processed_height,
        original_width=original_width,
        original_height=original_height,
    )

    emit_event(75.0, "Building a 3DGS seed point cloud from high-confidence depth")
    export_started = time.perf_counter()
    points, colors, point_stats = confidence_filtered_points(
        depth=depth,
        confidence=confidence,
        images=processed_images,
        extrinsics=extrinsics,
        intrinsics=processed_intrinsics,
        confidence_percentile=args.confidence_percentile,
        depth_edge_rtol=args.depth_edge_rtol,
        max_points=args.max_points,
    )
    sparse_path = output_dir / "sparse" / "0"
    model_stats = write_colmap_model(
        output_path=sparse_path,
        names=[path.name for path in paths],
        width=original_width,
        height=original_height,
        extrinsics=extrinsics,
        intrinsics=scaled_intrinsics,
        points=points,
        colors=colors,
        shared_camera=not args.per_frame_cameras,
    )
    export_seconds = time.perf_counter() - export_started

    np.savez_compressed(
        output_dir / "vggt_omega_cameras.npz",
        image_names=np.asarray([path.name for path in paths]),
        extrinsics=extrinsics,
        intrinsics=scaled_intrinsics,
    )
    checkpoint_hash = None if args.skip_checkpoint_hash else sha256_file(checkpoint)
    report = {
        "schema_version": 1,
        "pipeline_version": PIPELINE_VERSION,
        "method": "VGGT-Omega direct feed-forward cameras and confidence-filtered depth",
        "uses_feature_matching": False,
        "uses_bundle_adjustment": False,
        "input": {
            "image_dir": str(image_dir),
            "images": len(paths),
            "available_images": len(available_paths),
            "max_images": args.max_images,
            "selection": (
                "uniform-full-span" if len(paths) < len(available_paths) else "all"
            ),
            "original_width": original_width,
            "original_height": original_height,
            "processed_width": processed_width,
            "processed_height": processed_height,
            "preprocess_mode": args.preprocess_mode,
            "image_resolution": args.image_resolution,
            "inference_dtype": args.inference_dtype,
        },
        "model": {
            "repository": str(omega_repo),
            "git_revision": git_revision(omega_repo),
            "checkpoint": str(checkpoint),
            "checkpoint_sha256": checkpoint_hash,
            "license": "FAIR Noncommercial Research License",
        },
        "camera_predictions": camera_statistics(scaled_intrinsics),
        "point_cloud": point_stats,
        "colmap": model_stats,
        "timing_seconds": {
            "load_images_and_model": load_seconds,
            "inference": inference_seconds,
            "point_cloud_and_colmap_export": export_seconds,
            "total": time.perf_counter() - started,
        },
        "peak_cuda_memory_bytes": peak_memory_bytes,
    }
    (output_dir / "sfm_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    emit_event(100.0, f"VGGT-Ω produced {len(paths)} cameras and {len(points)} seed points")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
