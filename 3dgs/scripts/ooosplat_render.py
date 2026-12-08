"""Render the actual Brush PLY along all registered real camera observations.

gsplat is only a PLY rasterizer here: it does not train or modify the model.
Video timing preserves the complete source duration; images use ordered slides.
"""

from __future__ import annotations

import json
import math
import subprocess
import sys
import time
from pathlib import Path

from preview_timing import presentation_counts


def view_dimensions(view: dict) -> tuple[int, int]:
    scale = min(1, 952 / max(view["width"], view["height"]))
    return (max(2, round(view["width"] * scale) // 2 * 2),
            max(2, round(view["height"] * scale) // 2 * 2))


def preview_canvas(frame, width: int, height: int):
    import numpy as np
    own_height, own_width, channels = frame.shape
    if channels != 3 or own_width > width or own_height > height:
        raise ValueError("preview frame does not fit its fixed canvas")
    canvas = np.full((height, width, 3), 255, dtype=np.uint8)
    top, left = (height - own_height) // 2, (width - own_width) // 2
    canvas[top:top + own_height, left:left + own_width] = frame
    return canvas


def main() -> None:
    import numpy as np
    import torch
    import torch.nn.functional as F
    from gsplat import rasterization
    from PIL import Image
    from plyfile import PlyData

    ply, cameras, output = map(Path, sys.argv[1:])
    started = time.monotonic()
    data = json.loads(cameras.read_text())
    views = data["views"]
    if not views:
        raise RuntimeError("upstream exported no registered camera")
    vertex = PlyData.read(ply)["vertex"].data

    def tensor(names):
        array = np.stack([vertex[n] for n in names], axis=-1).astype(np.float32)
        if not np.isfinite(array).all():
            raise RuntimeError("nonfinite Brush PLY parameters")
        return torch.from_numpy(array).cuda().contiguous()

    means = tensor(["x", "y", "z"])
    scales = tensor([f"scale_{i}" for i in range(3)]).exp()
    quats = F.normalize(tensor([f"rot_{i}" for i in range(4)]), dim=-1)
    opacity = tensor(["opacity"]).flatten().sigmoid()
    rest = sorted(
        [n for n in vertex.dtype.names if n.startswith("f_rest_")],
        key=lambda n: int(n.rsplit("_", 1)[1]),
    )
    colors = tensor([f"f_dc_{i}" for i in range(3)]).unsqueeze(1)
    if rest:
        colors = torch.cat(
            (colors, tensor(rest).reshape(len(vertex), 3, -1).transpose(1, 2)), dim=1
        )
    degree = math.isqrt(colors.shape[1]) - 1
    if (degree + 1) ** 2 != colors.shape[1]:
        raise RuntimeError("invalid SH coefficient count")
    dimensions = [view_dimensions(view) for view in views]
    canvas_width = max(d[0] for d in dimensions)
    canvas_height = max(d[1] for d in dimensions)
    fps = 16 if data["input_kind"] == "video" else 2
    counts = presentation_counts([v["timestamp"] for v in views], data["duration"], fps)
    encode = [
        "ffmpeg",
        "-hide_banner",
        "-loglevel",
        "error",
        "-n",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-s",
        f"{canvas_width}x{canvas_height}",
        "-r",
        str(fps),
        "-i",
        "-",
        "-an",
        "-c:v",
        "libx264",
        "-threads",
        "4",
        "-preset",
        "medium",
        "-crf",
        "18",
        "-pix_fmt",
        "yuv420p",
        "-movflags",
        "+faststart",
        str(output),
    ]
    encoder = subprocess.Popen(encode, stdin=subprocess.PIPE)
    gaussian = torch.exp(
        -torch.arange(-5, 6, device="cuda").float().square() / (2 * 1.5**2)
    )
    gaussian /= gaussian.sum()
    window = (gaussian[:, None] * gaussian[None, :]).expand(3, 1, 11, 11).contiguous()

    def ssim(a, b):
        a, b = a.permute(2, 0, 1)[None], b.permute(2, 0, 1)[None]

        def blur(x):
            return F.conv2d(x, window, groups=3)

        ma, mb = blur(a), blur(b)
        va, vb, cov = (
            blur(a * a) - ma * ma,
            blur(b * b) - mb * mb,
            blur(a * b) - ma * mb,
        )
        return float(
            (
                ((2 * ma * mb + 0.01**2) * (2 * cov + 0.03**2))
                / ((ma * ma + mb * mb + 0.01**2) * (va + vb + 0.03**2))
            )
            .mean()
            .item()
        )

    records = []
    try:
        with torch.inference_mode():
            for i, view in enumerate(views):
                width, height = dimensions[i]
                K = np.array(view["K"], dtype=np.float32)
                K[0, :] *= width / view["width"]
                K[1, :] *= height / view["height"]
                rgb, alpha, _ = rasterization(
                    means=means,
                    scales=scales,
                    quats=quats,
                    opacities=opacity,
                    colors=colors,
                    viewmats=torch.tensor(
                        view["w2c"], device="cuda", dtype=torch.float32
                    )[None],
                    Ks=torch.tensor(K, device="cuda")[None],
                    width=width,
                    height=height,
                    sh_degree=degree,
                    backgrounds=torch.ones((1, 3), device="cuda"),
                    packed=True,
                    eps2d=0.3,
                    rasterize_mode="classic",
                )
                rendered = rgb[0].clamp(0, 1)
                with Image.open(view["path"]) as original:
                    rgba = np.asarray(
                        original.convert("RGBA").resize(
                            (width, height), Image.Resampling.LANCZOS
                        )
                    ).copy()
                source = torch.from_numpy(rgba.astype(np.float32) / 255).cuda()
                reference = source[..., :3] * source[..., 3:4] + 1 - source[..., 3:4]
                error = (rendered - reference).square()
                records.append(
                    {
                        "name": view["name"],
                        "timestamp": view["timestamp"],
                        "psnr": -10
                        * math.log10(max(float(error.mean().item()), 1e-12)),
                        "foreground_psnr": -10
                        * math.log10(
                            max(
                                float((error * source[..., 3:4]).sum().item())
                                / max(float(source[..., 3:4].sum().item()) * 3, 1),
                                1e-12,
                            )
                        ),
                        "ssim": ssim(rendered, reference),
                        "alpha_mae": float(
                            (alpha[0] - source[..., 3:4]).abs().mean().item()
                        ),
                    }
                )
                pixels = (rendered * 255).round().to(torch.uint8).cpu().numpy()
                frame = preview_canvas(pixels, canvas_width, canvas_height).tobytes()
                for _ in range(counts[i]):
                    encoder.stdin.write(frame)
                if i in {0, len(views) // 2, len(views) - 1}:
                    Image.frombytes("RGB", (canvas_width, canvas_height), frame).save(
                        output.parent / f"view-{i:04d}.png"
                    )
                if i % 20 == 0:
                    print(f"Brush PLY preview {i + 1}/{len(views)}", flush=True)
        encoder.stdin.close()
        if encoder.wait(timeout=90) != 0:
            raise RuntimeError("MP4 encoding failed")
    except BaseException:
        encoder.terminate()
        encoder.wait(timeout=10)
        raise
    metrics = {
        k: float(np.mean([r[k] for r in records]))
        for k in ("psnr", "ssim", "foreground_psnr", "alpha_mae")
    }
    summary = {
        "metrics": metrics,
        "metric_scope": "fitted training views, NOT held-out",
        "gaussians": len(vertex),
        "render_seconds": time.monotonic() - started,
        "preview": {
            "fps": fps,
            "frame_count": sum(counts),
            "seconds": sum(counts) / fps,
            "cameras": len(views),
            "timing": data["timing"],
            "input_kind": data["input_kind"],
            "gap_policy": "hold last registered camera; never invent geometry",
        },
        "per_view": records,
    }
    output.with_suffix(".metrics.json").write_text(json.dumps(summary, indent=2) + "\n")
    # Preserve the existing App's image-dataset preview endpoint contract. It
    # selects each rendered observation from this MP4 using these real counts.
    output.with_suffix(".json").write_text(
        json.dumps(
            {
                "fps": fps,
                "encoded_frames": sum(counts),
                "frames": [
                    {"image_name": view["name"], "encoded_frame_count": count}
                    for view, count in zip(views, counts)
                    if count > 0
                ],
                "source_timing": data["timing"],
                "renderer": "actual exported Brush PLY",
            },
            indent=2,
        )
        + "\n"
    )
    print(
        json.dumps({"metrics": metrics, "video_seconds": sum(counts) / fps}), flush=True
    )


if __name__ == "__main__":
    main()
