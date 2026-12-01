"""Run pinned official LightGlue offline on byte-identical native SIFT rows.

The adapter follows COLMAP 4.2's LightGlue input conversion: subtract 0.5 from
pixel-corner keypoints, undo uint8 RootSIFT quantization with L2 normalization,
derive affine scale/orientation in radians. Do NOT root-normalize twice.
"""

from __future__ import annotations

import importlib.util
import json
import os
import sqlite3
import sys
from contextlib import closing
from functools import lru_cache
from pathlib import Path


def decode_database_matrix(record, dtype, *, columns: set[int]):
    """COLMAP stores a legitimate zero-row matrix as SQL NULL, not always b''."""
    import numpy as np

    if record is None:
        raise ValueError("missing native feature matrix record")
    rows, cols, blob = record
    if (
        not isinstance(rows, int)
        or not isinstance(cols, int)
        or rows < 0
        or cols not in columns
    ):
        raise ValueError("invalid native matrix dimensions")
    kind = np.dtype(dtype)
    if blob is None:
        if rows != 0:
            raise ValueError("nonempty native matrix has NULL data")
        return np.empty((0, cols), dtype=kind)
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise TypeError("invalid native matrix data")
    if len(blob) != rows * cols * kind.itemsize:
        raise ValueError("native matrix data length differs from dimensions")
    return np.frombuffer(blob, dtype=kind).reshape(rows, cols)


def convert_features(keypoints, descriptors, width: int, height: int) -> dict:
    import numpy as np

    if keypoints.ndim != 2 or keypoints.shape[1] not in {4, 6}:
        raise ValueError("native SIFT needs scale/orientation or affine keypoints")
    if descriptors.shape != (len(keypoints), 128) or descriptors.dtype != np.uint8:
        raise ValueError("not native quantized SIFT128")
    if keypoints.shape[1] == 6:
        a11, a12, a21, a22 = keypoints[:, 2:].T
        scale = (np.hypot(a11, a21) + np.hypot(a12, a22)) / 2
        orientation = np.arctan2(a21, a11)
    else:
        scale, orientation = keypoints[:, 2:].T
    data = descriptors.astype(np.float32)
    norm = np.linalg.norm(data, axis=1, keepdims=True)
    data /= np.maximum(norm, 1e-12)
    if (
        width <= 0
        or height <= 0
        or not np.isfinite(keypoints).all()
        or np.any(scale <= 0)
    ):
        raise ValueError("invalid SIFT image dimensions/keypoints")
    return {
        "keypoints": keypoints[:, :2].astype(np.float32) - 0.5,
        "descriptors": data,
        "scales": scale.astype(np.float32),
        "oris": orientation.astype(np.float32),
        "image_size": np.array([width, height], dtype=np.float32),
    }


def main() -> None:
    from gpu_runtime import wait_for_gpu
    wait_for_gpu(os.environ)
    import numpy as np
    import torch
    from ooosplat_lightglue import PAIR_BASE, digest

    plan = json.loads(Path(sys.argv[1]).read_text())
    gpu = os.environ.get("GPU")
    if (
        gpu not in {str(i) for i in range(8)}
        or os.environ.get("CUDA_VISIBLE_DEVICES") != gpu
    ):
        raise ValueError("LightGlue inference requires one owned GPU0-7")
    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise RuntimeError(
            "LightGlue experiment requires its real CUDA device, no CPU fallback"
        )
    for key in ("source", "weights"):
        if digest(Path(plan[key]["path"])) != plan[key]["sha256"]:
            raise ValueError(f"LightGlue {key} changed after admission")
    specification = importlib.util.spec_from_file_location(
        "splatcapture_official_lightglue", plan["source"]["path"]
    )
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    # features=None prevents TorchHub downloads. Exact official SIFT model
    # architecture/default inference options, explicitly load the local weights.
    matcher = module.LightGlue(features=None, input_dim=128, add_scale_ori=True)
    state = torch.load(plan["weights"]["path"], map_location="cpu", weights_only=True)
    for index in range(matcher.conf.n_layers):
        for name in ("self_attn", "cross_attn"):
            state = {
                key.replace(f"{name}.{index}", f"transformers.{index}.{name}"): value
                for key, value in state.items()
            }
    missing, unexpected = matcher.load_state_dict(state, strict=False)
    if set(missing) - {"confidence_thresholds"} or unexpected:
        raise ValueError("SIFT LightGlue checkpoint architecture mismatch")
    matcher.eval().cuda()
    torch.set_num_threads(4)
    output = Path(plan["output"])
    rows = []
    with closing(
        sqlite3.connect(Path(plan["database"]).as_uri() + "?mode=ro", uri=True)
    ) as db:
        inventory = dict(db.execute("SELECT image_id, name FROM images"))
        if any(any(char.isspace() for char in name) for name in inventory.values()):
            raise ValueError(
                "raw match import requires whitespace-free video frame names"
            )

        @lru_cache(maxsize=4)
        def features(image_id):
            width, height = db.execute(
                "SELECT width, height FROM cameras JOIN images USING(camera_id) WHERE image_id=?",
                (image_id,),
            ).fetchone()
            keypoints = decode_database_matrix(
                db.execute(
                    "SELECT rows, cols, data FROM keypoints WHERE image_id=?",
                    (image_id,),
                ).fetchone(),
                "<f4",
                columns={4, 6},
            )
            descriptors = decode_database_matrix(
                db.execute(
                    "SELECT rows, cols, data FROM descriptors WHERE image_id=?",
                    (image_id,),
                ).fetchone(),
                np.uint8,
                columns={128},
            )
            data = convert_features(
                keypoints,
                descriptors,
                width,
                height,
            )
            return {
                key: torch.from_numpy(value.copy())[None] for key, value in data.items()
            }

        with output.open("x") as stream, torch.inference_mode():
            for index, pair in enumerate(plan["pairs"]):
                a, b = divmod(pair, PAIR_BASE)
                first, second = features(a), features(b)
                native = db.execute(
                    "SELECT rows, cols, data FROM matches WHERE pair_id=?", (pair,)
                ).fetchone()
                native_matches = (
                    decode_database_matrix(native, "<u4", columns={2})
                    if native is not None
                    else np.empty((0, 2), dtype=np.uint32)
                )
                if len(first["keypoints"][0]) and len(second["keypoints"][0]):
                    predicted = matcher(
                        {
                            "image0": {k: v.cuda() for k, v in first.items()},
                            "image1": {k: v.cuda() for k, v in second.items()},
                        }
                    )
                    learned = predicted["matches"][0].cpu().numpy().astype(np.uint32)
                    del predicted
                else:
                    learned = np.empty((0, 2), dtype=np.uint32)
                matches = np.unique(np.vstack([native_matches, learned]), axis=0)
                stream.write(f"{inventory[a]} {inventory[b]}\n")
                for x, y in matches:
                    stream.write(f"{int(x)} {int(y)}\n")
                stream.write("\n")
                rows.append(
                    {
                        "pair_id": pair,
                        "native_raw": len(native_matches),
                        "lightglue": len(learned),
                        "union_raw": len(matches),
                    }
                )
                if index % 25 == 0 or index + 1 == len(plan["pairs"]):
                    print(
                        f"[SplatCapture LightGlue] real CUDA pairs {index + 1}/{len(plan['pairs'])}",
                        flush=True,
                    )
    output.with_suffix(".stats.json").write_text(
        json.dumps(
            {
                "feature_conversion": "COLMAP4.2 pixel corner -> center; dequantized RootSIFT; full original indices",
                "cuda_local_index": 0,
                "physical_gpu": int(gpu),
                "peak_allocated_bytes": torch.cuda.max_memory_allocated(),
                "peak_reserved_bytes": torch.cuda.max_memory_reserved(),
                "official_configuration": vars(matcher.conf),
                "pairs": rows,
            },
            indent=2,
        )
        + "\n"
    )


if __name__ == "__main__":
    main()
