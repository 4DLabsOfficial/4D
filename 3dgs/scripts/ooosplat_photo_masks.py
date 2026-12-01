"""Apply native photo foreground masks to the learned feature axis."""

import json
from pathlib import Path

from ooosplat_matching import option_value


def native_photo_masks(database):
    receipt = Path(database).parent / "splatcapture-processing.json"
    if not receipt.is_file():
        return None
    commands = json.loads(receipt.read_text())["commands"]
    extract = next((row for row in reversed(commands) if row["command"] == "feature_extractor"), None)
    args = extract["effective_arguments"] if extract else []
    if not any(arg.split("=", 1)[0] == "--ImageReader.mask_path" for arg in args):
        return None
    path = Path(option_value(args, "--ImageReader.mask_path")).resolve(strict=True)
    if not path.is_dir():
        raise ValueError("declared photo foreground masks are unavailable")
    return path


def filter_features(features, names_to_aliases, masks):
    import h5py
    import numpy as np
    from PIL import Image

    changed = before = after = 0
    with h5py.File(features, "r+") as handle:
        for name, alias in names_to_aliases.items():
            mask_path = masks / (name + ".png")
            if not mask_path.is_file():
                continue  # A collection can contain both opaque RGB and RGBA.
            group = handle[alias]
            xy = group["keypoints"][...]
            width, height = (int(x) for x in group["image_size"][...])
            with Image.open(mask_path) as mask:
                if mask.size != (width, height):
                    raise ValueError("photo mask/learned feature pixel domains do not match")
                foreground = np.asarray(mask.convert("L")) >= 128
            if xy.ndim != 2 or xy.shape[1] != 2 or not np.isfinite(xy).all():
                raise ValueError("invalid learned keypoint coordinates")
            x, y = np.rint(xy).astype(np.int64).T
            valid = (x >= 0) & (x < width) & (y >= 0) & (y < height)
            keep = np.zeros(len(x), dtype=bool)
            keep[valid] = foreground[y[valid], x[valid]]
            for key, axis in (("keypoints", 0), ("descriptors", 1), ("scores", 0)):
                if key not in group:
                    continue
                dataset = group[key]
                if dataset.shape[axis] != len(keep):
                    raise ValueError("photo feature rows and descriptors are not aligned")
                attributes = dict(dataset.attrs)
                filtered = np.compress(keep, dataset[...], axis=axis)
                del group[key]
                group.create_dataset(key, data=filtered).attrs.update(attributes)
            changed += 1
            before += len(keep)
            after += int(keep.sum())
    if not changed:
        raise ValueError("no native photo masks correspond to learned features")
    return {"masked_views": changed, "keypoints_before": before, "keypoints_after": after}
