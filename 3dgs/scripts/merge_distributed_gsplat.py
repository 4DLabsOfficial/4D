#!/usr/bin/env python3
"""Merge sharded gsplat checkpoints into one checkpoint and PLY."""

from __future__ import annotations

import argparse
from pathlib import Path

import torch
from gsplat import export_splats

SPLAT_KEYS = ("means", "scales", "quats", "opacities", "sh0", "shN")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint-dir", type=Path, required=True)
    parser.add_argument("--step", type=int, required=True)
    parser.add_argument("--output-checkpoint", type=Path, required=True)
    parser.add_argument("--output-ply", type=Path, required=True)
    args = parser.parse_args()

    checkpoint_paths = sorted(
        args.checkpoint_dir.glob(f"ckpt_{args.step}_rank*.pt")
    )
    if not checkpoint_paths:
        raise SystemExit(
            f"no rank checkpoints found for step {args.step}: {args.checkpoint_dir}"
        )

    shards: list[dict[str, torch.Tensor]] = []
    for checkpoint_path in checkpoint_paths:
        checkpoint = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
        if int(checkpoint.get("step", -1)) != args.step:
            raise SystemExit(f"unexpected step in checkpoint: {checkpoint_path}")
        splats = checkpoint.get("splats")
        missing = [key for key in SPLAT_KEYS if key not in splats]
        if missing:
            raise SystemExit(f"checkpoint is missing {missing}: {checkpoint_path}")
        shards.append(splats)

    merged = {
        key: torch.cat([shard[key].detach().cpu() for shard in shards], dim=0)
        for key in SPLAT_KEYS
    }
    args.output_checkpoint.parent.mkdir(parents=True, exist_ok=True)
    args.output_ply.parent.mkdir(parents=True, exist_ok=True)
    torch.save(
        {
            "step": args.step,
            "splats": merged,
            "source_rank_checkpoints": [path.name for path in checkpoint_paths],
        },
        args.output_checkpoint,
    )
    export_splats(
        means=merged["means"],
        scales=merged["scales"],
        quats=merged["quats"],
        opacities=merged["opacities"],
        sh0=merged["sh0"],
        shN=merged["shN"],
        format="ply",
        save_to=str(args.output_ply),
    )
    print(
        f"Merged {len(checkpoint_paths)} ranks and {merged['means'].shape[0]} "
        f"Gaussians into {args.output_ply}"
    )


if __name__ == "__main__":
    main()
