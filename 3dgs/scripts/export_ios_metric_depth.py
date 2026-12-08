"""Compile the same pinned indoor Depth Anything V2 checkpoint for Apple Core ML."""
import argparse
import hashlib
from pathlib import Path

import coremltools as ct
import numpy as np
import torch
from transformers import AutoModelForDepthEstimation


WIDTH, HEIGHT = 336, 252
WEIGHTS_SHA = "e990eb82fbf11b05b7813261196a2b841bdcf5a05f64396724a8987fa90504a3"


class IndoorDepth(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, rgb):
        return self.model(pixel_values=rgb).predicted_depth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--fixture", type=Path, help="Optional RGB tensor and float32 reference for local validation")
    args = parser.parse_args()
    with (args.checkpoint / "model.safetensors").open("rb") as handle:
        if hashlib.file_digest(handle, "sha256").hexdigest() != WEIGHTS_SHA:
            raise SystemExit("Unexpected indoor depth checkpoint")
    if args.destination.exists() or args.destination.suffix != ".mlpackage":
        raise SystemExit("Use a new output ending in .mlpackage")
    torch.set_num_threads(2)
    model = AutoModelForDepthEstimation.from_pretrained(
        args.checkpoint, local_files_only=True, trust_remote_code=False, attn_implementation="eager",
    ).eval()
    assert model.config.depth_estimation_type == "metric" and model.config.max_depth == 20
    model.backbone.config._attn_implementation = "eager"
    y, x = np.indices((HEIGHT, WIDTH))
    image = (55 + (y + x // 3) % 160).astype(np.float32) / 255
    rgb = np.stack([(image - m) / s for m, s in [(0.485, 0.229), (0.456, 0.224), (0.406, 0.225)]])[None]
    frame = torch.from_numpy(rgb)
    embed = model.backbone.embeddings
    with torch.no_grad():
        patches = embed.patch_embeddings(frame)
        pos = embed.interpolate_pos_encoding(torch.cat((embed.cls_token, patches), dim=1), HEIGHT, WIDTH)
        embed.register_buffer("mobile_fixed_positions", pos)
        embed.interpolate_pos_encoding = lambda *_: embed.mobile_fixed_positions
        traced = torch.jit.trace(IndoorDepth(model).eval(), frame, strict=True)
        expected = traced(frame).numpy()
    assert expected.shape == (1, HEIGHT, WIDTH) and np.isfinite(expected).all()
    converted = ct.convert(traced, convert_to="mlprogram", minimum_deployment_target=ct.target.iOS15,
                           compute_precision=ct.precision.FLOAT16,
                           inputs=[ct.TensorType(name="rgb", shape=(1, 3, HEIGHT, WIDTH), dtype=np.float32)],
                           outputs=[ct.TensorType(name="depth_metres", dtype=np.float32)])
    converted.author = "Depth Anything V2 contributors"
    converted.license = "Apache-2.0"
    converted.user_defined_metadata["checkpoint_sha256"] = WEIGHTS_SHA
    converted.save(str(args.destination))
    if args.fixture:
        args.fixture.mkdir(parents=True, exist_ok=True)
        rgb.astype("<f4").tofile(args.fixture / "rgb.bin")
        expected.astype("<f4").tofile(args.fixture / "depth.bin")
    print(args.destination)


if __name__ == "__main__":
    main()
