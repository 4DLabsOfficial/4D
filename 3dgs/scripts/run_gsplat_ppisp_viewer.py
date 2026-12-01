#!/usr/bin/env python3
"""Launch the upstream gsplat viewer with PPISP novel-view correction enabled.

The upstream interactive viewer does not provide a camera index to the scene
renderer. PPISP therefore treats a free camera as camera ``-1`` and skips its
distilled novel-view controller. This launcher keeps the upstream trainer and
viewer intact, but supplies the capture's single camera index for free-view
renders so the loaded checkpoint applies exposure, color, vignetting and CRF.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import torch
import tyro

examples_dir = Path(
    os.environ.get("GSPLAT_EXAMPLES", "/data/axzt/projects/3dgs-deps/gsplat/examples")
).resolve()
sys.path.insert(0, str(examples_dir))

import simple_trainer as trainer

camera_index = int(os.environ.get("PPISP_VIEWER_CAMERA_INDEX", "0"))
if camera_index < 0:
    raise ValueError("PPISP_VIEWER_CAMERA_INDEX must be non-negative")

original_rasterize_splats = trainer.Runner.rasterize_splats


def rasterize_splats_with_novel_view_ppisp(self, *args, **kwargs):
    """Select the single capture camera for PPISP free-view inference."""
    if (
        self.cfg.post_processing == "ppisp"
        and kwargs.get("camera_idcs") is None
        and kwargs.get("frame_idcs") is None
    ):
        camtoworlds = kwargs.get("camtoworlds")
        if camtoworlds is None and args:
            camtoworlds = args[0]
        if camtoworlds is None:
            raise RuntimeError("Unable to determine the viewer camera device")
        kwargs["camera_idcs"] = torch.full(
            (1,), camera_index, dtype=torch.long, device=camtoworlds.device
        )
    return original_rasterize_splats(self, *args, **kwargs)


trainer.Runner.rasterize_splats = rasterize_splats_with_novel_view_ppisp

configs = {
    "default": (
        "Gaussian splatting using the original densification heuristics.",
        trainer.Config(strategy=trainer.DefaultStrategy(verbose=True)),
    ),
    "mcmc": (
        "Gaussian splatting using MCMC densification.",
        trainer.Config(
            init_opa=0.5,
            init_scale=0.1,
            opacity_reg=0.01,
            scale_reg=0.01,
            strategy=trainer.MCMCStrategy(verbose=True),
        ),
    ),
}

cfg = tyro.extras.overridable_config_cli(configs)
cfg.adjust_steps(cfg.steps_scaler)
trainer.cli(trainer.main, cfg, verbose=True)
