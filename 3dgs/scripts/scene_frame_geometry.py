"""Separate native WorldMirror pixels from detail-preserving real observations.

Coordinates follow COLMAP's continuous image-coordinate convention. The seed
projection is transformed, not the extrinsic pose or the Gaussian coordinate
system. No upscaling or synthetic detail is introduced in real observations.
"""

from __future__ import annotations

import math
import shutil
from pathlib import Path


def frame_geometry(
    width: int, height: int, mirror_size: int, dense_max_edge: int
) -> dict:
    if min(width, height, mirror_size, dense_max_edge) <= 0:
        raise ValueError("image dimensions and size limits must be positive")
    # HY-World inference_utils._calculate_resize_dims / crop, patch size 14.
    if width >= height:
        rw, rh = mirror_size, round(height * mirror_size / width / 14) * 14
    else:
        rw, rh = round(width * mirror_size / height / 14) * 14, mirror_size
    if min(rw, rh) <= 0:
        raise ValueError(
            "image aspect ratio is outside the WorldMirror preprocessing range"
        )
    mw, mh = min(rw, mirror_size), min(rh, mirror_size)
    crop_x, crop_y = (rw - mw) // 2, (rh - mh) // 2
    ratio = min(1.0, dense_max_edge / max(width, height))
    dw, dh = max(1, round(width * ratio)), max(1, round(height * ratio))
    sx, sy = dw / rw, dh / rh
    return {
        "original_size": [width, height],
        "worldmirror_size": [mw, mh],
        "dense_size": [dw, dh],
        "worldmirror_to_dense": {
            "source_size": [mw, mh],
            "target_size": [dw, dh],
            "scale_x": sx,
            "scale_y": sy,
            "translate_x": crop_x * sx,
            "translate_y": crop_y * sy,
        },
    }


def transform_pinhole(params, mapping: dict, source_size, target_size) -> list[float]:
    """K_dense = A_dense @ inverse(A_worldmirror) @ K_worldmirror."""
    if (
        list(source_size) != mapping["source_size"]
        or list(target_size) != mapping["target_size"]
    ):
        raise ValueError("camera/pixel-transform dimensions differ")
    sx, sy = float(mapping["scale_x"]), float(mapping["scale_y"])
    tx, ty = float(mapping["translate_x"]), float(mapping["translate_y"])
    fx, fy, cx, cy = map(float, params)
    if (
        not all(math.isfinite(v) for v in (sx, sy, tx, ty, fx, fy, cx, cy))
        or min(sx, sy, fx, fy) <= 0
    ):
        raise ValueError("nonfinite or nonpositive camera/pixel-transform parameters")
    return [sx * fx, sy * fy, sx * cx + tx, sy * cy + ty]


def preserve_real_frame(
    source: Path,
    output: Path,
    mirror_size: int,
    dense_max_edge: int,
    original_dir: Path,
    mask_dir: Path,
) -> dict:
    from PIL import Image

    original_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, original_dir / output.name)
    with Image.open(source) as image:
        geometry = frame_geometry(*image.size, mirror_size, dense_max_edge)
        has_alpha = image.mode in ("RGBA", "LA") or "transparency" in image.info
        image = image.convert("RGBA" if has_alpha else "RGB")
        if image.size != tuple(geometry["dense_size"]):
            image = image.resize(geometry["dense_size"], Image.Resampling.LANCZOS)
        if has_alpha:
            if output.suffix.lower() != ".png":
                raise ValueError("alpha observations require PNG output")
            mask_dir.mkdir(parents=True, exist_ok=True)
            # COLMAP expects the full image name, including extension, + .png.
            mask = mask_dir / (output.name + ".png")
            image.getchannel("A").point(lambda alpha: 255 if alpha else 0).save(mask)
            geometry["alpha_mask"] = str(mask)
        if output.suffix.lower() in (".jpg", ".jpeg"):
            image.save(output, quality=95, subsampling=0)
        else:
            image.save(output, format="PNG")
        geometry["has_alpha"] = has_alpha
    return geometry
