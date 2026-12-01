#!/usr/bin/env python3
"""Render gsplat training views with their learned per-frame PPISP parameters.

The upstream trainer intentionally evaluates novel views with ``frame_idcs=None``.
That is correct for deployment, but it is not comparable to Graphdeco's training-view
renderer, which applies the learned PPISP parameters for every captured frame.  This
script loads a gsplat checkpoint and renders the training split with the exact frame
indices used during optimization.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import torch
from tqdm import tqdm


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data-dir", required=True, type=Path)
    parser.add_argument("--checkpoint", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--gsplat-root", required=True, type=Path)
    parser.add_argument("--test-every", type=int, default=263)
    parser.add_argument("--max-steps", type=int, default=10_000)
    parser.add_argument("--ppisp-activation-step", type=int, default=8_000)
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    data_dir = args.data_dir.resolve()
    checkpoint_path = args.checkpoint.resolve()
    output_dir = args.output_dir.resolve()
    gsplat_root = args.gsplat_root.resolve()

    if not (data_dir / "images").is_dir() or not (data_dir / "sparse" / "0").is_dir():
        raise SystemExit(f"Not a COLMAP dataset: {data_dir}")
    if not checkpoint_path.is_file():
        raise SystemExit(f"Checkpoint not found: {checkpoint_path}")
    if not (gsplat_root / "examples" / "simple_trainer.py").is_file():
        raise SystemExit(f"gsplat example trainer not found below: {gsplat_root}")
    if args.test_every < 2:
        raise SystemExit("--test-every must be at least 2")

    examples_dir = gsplat_root / "examples"
    sys.path.insert(0, str(examples_dir))

    import simple_trainer as trainer
    from ppisp import PPISP, PPISPConfig
    from ppisp.report import export_ppisp_report

    # Runner resolves these lazily in its normal CLI entry point.
    trainer.PPISP = PPISP
    trainer.PPISPConfig = PPISPConfig
    trainer.export_ppisp_report = export_ppisp_report

    checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    step = int(checkpoint["step"])
    method_dir = output_dir / "test" / f"ours_{step}"
    render_dir = method_dir / "renders"
    gt_dir = method_dir / "gt"
    mapping_path = output_dir / "frame_mapping.json"
    if mapping_path.exists() or any(render_dir.glob("*.png")) or any(gt_dir.glob("*.png")):
        raise SystemExit(f"Refusing to overwrite an existing evaluation: {output_dir}")

    cfg = trainer.Config(
        data_dir=str(data_dir),
        data_factor=1,
        result_dir=str(output_dir / "runner_state"),
        test_every=args.test_every,
        max_steps=args.max_steps,
        disable_viewer=True,
        disable_video=True,
        packed=True,
        load_exposure=False,
        post_processing="ppisp",
        ppisp_controller_activation_num_steps=args.ppisp_activation_step,
    )
    runner = trainer.Runner(local_rank=0, world_rank=0, world_size=1, cfg=cfg)

    checkpoint_splats = checkpoint.get("splats")
    if checkpoint_splats is None:
        raise RuntimeError("Checkpoint has no 'splats' state")
    if set(checkpoint_splats) != set(runner.splats):
        raise RuntimeError(
            "Splat keys differ: "
            f"checkpoint={sorted(checkpoint_splats)}, runner={sorted(runner.splats)}"
        )
    for key, parameter in runner.splats.items():
        parameter.data = checkpoint_splats[key].to(runner.device)

    runner.scene = trainer.GaussianScene.from_splats(runner.splats, id="scene")
    runner.splats = runner.scene.splats
    runner.stage = trainer.Stage()
    runner.stage.add_scene(runner.scene, runner.rasterize_splats)

    ppisp_state = checkpoint.get("post_processing")
    if ppisp_state is None:
        raise RuntimeError("Checkpoint has no PPISP post-processing state")
    runner.post_processing_module.load_state_dict(ppisp_state)
    runner.post_processing_module.eval()

    render_dir.mkdir(parents=True, exist_ok=True)
    gt_dir.mkdir(parents=True, exist_ok=True)

    records: list[dict[str, object]] = []
    render_seconds = 0.0
    dataset = runner.trainset
    for dataset_index in tqdm(range(len(dataset)), desc="Rendering PPISP training views"):
        data = dataset[dataset_index]
        image_id = torch.tensor([int(data["image_id"])], device=runner.device)
        camera_idx = torch.tensor([int(data["camera_idx"])], device=runner.device)
        camtoworlds = data["camtoworld"].unsqueeze(0).to(runner.device)
        intrinsics = data["K"].unsqueeze(0).to(runner.device)
        pixels = data["image"].unsqueeze(0).to(runner.device) / 255.0
        masks = data["mask"].unsqueeze(0).to(runner.device) if "mask" in data else None
        exposure = (
            data["exposure"].reshape(1).to(runner.device)
            if "exposure" in data
            else None
        )
        height, width = pixels.shape[1:3]

        torch.cuda.synchronize()
        started = time.perf_counter()
        with torch.inference_mode():
            colors, _, _ = runner.stage.render(
                runner.scene.id,
                camtoworlds=camtoworlds,
                Ks=intrinsics,
                width=width,
                height=height,
                sh_degree=cfg.sh_degree,
                near_plane=cfg.near_plane,
                far_plane=cfg.far_plane,
                image_ids=image_id,
                render_mode="RGB",
                masks=masks,
                frame_idcs=image_id,
                camera_idcs=camera_idx,
                exposure=exposure,
            )
        torch.cuda.synchronize()
        elapsed = time.perf_counter() - started
        render_seconds += elapsed

        colors = colors.clamp(0.0, 1.0)
        rendered_u8 = (
            colors[0].mul(255.0).add(0.5).clamp(0.0, 255.0).to(torch.uint8).cpu().numpy()
        )
        gt_u8 = data["image"].to(torch.uint8).numpy()

        original_index = int(dataset.indices[dataset_index])
        source_name = str(runner.parser.image_names[original_index])
        output_name = f"{original_index:05d}.png"
        trainer.imageio.imwrite(render_dir / output_name, rendered_u8)
        trainer.imageio.imwrite(gt_dir / output_name, gt_u8)
        records.append(
            {
                "dataset_index": dataset_index,
                "original_index": original_index,
                "source_name": source_name,
                "output_name": output_name,
                "render_seconds": elapsed,
            }
        )

    summary = {
        "data_dir": str(data_dir),
        "checkpoint": str(checkpoint_path),
        "checkpoint_step": step,
        "test_every": args.test_every,
        "training_views": len(dataset),
        "gaussians": int(len(runner.splats["means"])),
        "render_seconds_total": render_seconds,
        "render_seconds_per_image": render_seconds / len(dataset),
        "method_dir": str(method_dir),
        "frames": records,
    }
    output_dir.mkdir(parents=True, exist_ok=True)
    mapping_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n")
    runner.writer.close()
    print(json.dumps({key: value for key, value in summary.items() if key != "frames"}, indent=2))


if __name__ == "__main__":
    main()
