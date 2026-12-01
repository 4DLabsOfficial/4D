"""Pair existing input Alpha with COLMAP's exact undistorted camera geometry.

COLMAP's RGB undistorter drops Alpha. This helper does not infer a mask: it
projects each output pixel through the published undistorted and source cameras,
then bilinearly samples the original Alpha. Run in the isolated geometry venv
which inherits the installed native PyCOLMAP ABI, never in Brush's runtime.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
from PIL import Image


def sample_alpha(alpha: np.ndarray, pixels: np.ndarray) -> np.ndarray:
    """COLMAP coordinates have pixel centers at .5; array centers start at 0."""
    valid = np.isfinite(pixels).all(axis=-1)
    xy = np.where(valid[..., None], pixels - 0.5, 0.0)
    base = np.floor(xy).astype(np.int64)
    fraction = xy - base
    output = np.zeros(valid.shape, dtype=np.float64)
    height, width = alpha.shape
    for dx, dy in ((0, 0), (1, 0), (0, 1), (1, 1)):
        xx, yy = base[..., 0] + dx, base[..., 1] + dy
        inside = valid & (xx >= 0) & (xx < width) & (yy >= 0) & (yy < height)
        weight = (fraction[..., 0] if dx else 1 - fraction[..., 0]) * (
            fraction[..., 1] if dy else 1 - fraction[..., 1]
        )
        output[inside] += alpha[yy[inside], xx[inside]] * weight[inside]
    return np.rint(np.clip(output, 0, 255)).astype(np.uint8)


def warp_alpha(alpha, original, pinhole):
    width, height = int(pinhole.width), int(pinhole.height)
    if tuple(alpha.shape) != (int(original.height), int(original.width)):
        raise ValueError("source Alpha dimensions differ from calibrated source camera")
    # Official COLMAP may keep an original model when distortion is exactly
    # zero. Project through the actual published camera, not a forced model.
    result = np.empty((height, width), dtype=np.uint8)
    # Bounded temporary projection buffers, including for high-resolution video.
    for start in range(0, height, 64):
        stop = min(height, start + 64)
        yy, xx = np.mgrid[start:stop, :width]
        centers = np.column_stack((xx.ravel() + 0.5, yy.ravel() + 0.5))
        rays = pinhole.cam_from_img(centers)
        points = np.column_stack((rays, np.ones(len(rays))))
        source_pixels = original.img_from_cam(points).reshape(stop - start, width, 2)
        result[start:stop] = sample_alpha(alpha, source_pixels)
    return result


def preserve_alpha(source: Path, target: Path) -> dict:
    import pycolmap

    reconstruction = pycolmap.Reconstruction(source / "sparse/0")
    undistorted = pycolmap.Reconstruction(target / "sparse/0")
    changed = []
    for image_id, image in undistorted.images.items():
        original_image = reconstruction.images[image_id]
        if image.name != original_image.name:
            raise ValueError("source and undistorted image identities differ")
        input_path, output_path = source / "images" / image.name, target / "images" / image.name
        with Image.open(input_path) as original_pixels:
            if "A" not in original_pixels.getbands() and "transparency" not in original_pixels.info:
                continue
            alpha = np.asarray(original_pixels.convert("RGBA").getchannel("A"))
        camera, pinhole = reconstruction.cameras[original_image.camera_id], undistorted.cameras[image.camera_id]
        warped = warp_alpha(alpha, camera, pinhole)
        with Image.open(output_path) as output_pixels:
            if output_pixels.size != (pinhole.width, pinhole.height):
                raise ValueError("undistorted RGB dimensions differ from its camera")
            rgb = output_pixels.convert("RGB")
        if output_path.suffix.lower() != ".png":
            raise ValueError("transparent input images must be PNG")
        rgb.putalpha(Image.fromarray(warped))
        # Replace our output inode, never write through a possible source link.
        temporary = output_path.with_name(f".{output_path.name}.{os.getpid()}.alpha-tmp")
        try:
            rgb.save(temporary, format="PNG")
            temporary.replace(output_path)
        finally:
            temporary.unlink(missing_ok=True)
        changed.append(image.name)
    return {"existing_alpha_warped": len(changed), "alpha_inferred": False,
            "source_alpha_retained": True, "projection": "native-pycolmap-source-and-output-cameras",
            "sampling": "bilinear-pixel-center-0.5", "images": changed}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("target", type=Path)
    args = parser.parse_args()
    result = preserve_alpha(args.source, args.target)
    (args.target / "splatcapture-alpha-undistorted.json").write_text(json.dumps(result, indent=2) + "\n")
    print(f"Original input Alpha warped with COLMAP geometry: {result['existing_alpha_warped']} frames", flush=True)


if __name__ == "__main__":
    main()
