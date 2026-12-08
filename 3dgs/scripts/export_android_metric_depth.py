"""Export the pinned indoor Small checkpoint for an offline mobile preview."""

import argparse
import hashlib
from pathlib import Path

import numpy as np
import onnx
import onnxruntime as ort
import torch
from onnxruntime.quantization import QuantType, quantize_dynamic
from transformers import AutoModelForDepthEstimation


WIDTH, HEIGHT = 336, 252
WEIGHTS_SHA = "e990eb82fbf11b05b7813261196a2b841bdcf5a05f64396724a8987fa90504a3"


def digest(path: Path) -> str:
    sha = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            sha.update(chunk)
    return sha.hexdigest()


class MetricModel(torch.nn.Module):
    def __init__(self, model):
        super().__init__()
        self.model = model

    def forward(self, rgb):
        return self.model(pixel_values=rgb).predicted_depth


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkpoint", type=Path)
    parser.add_argument("destination", type=Path)
    options = parser.parse_args()
    assert digest(options.checkpoint / "model.safetensors") == WEIGHTS_SHA, "Unexpected checkpoint"
    torch.set_num_threads(2)
    model = AutoModelForDepthEstimation.from_pretrained(
        options.checkpoint, local_files_only=True, trust_remote_code=False, attn_implementation="eager",
    ).eval()
    assert model.config.depth_estimation_type == "metric" and model.config.max_depth == 20
    model.backbone.config._attn_implementation = "eager"
    wrapper = MetricModel(model).eval()
    torch.manual_seed(31)
    frame = torch.randn((1, 3, HEIGHT, WIDTH), dtype=torch.float32) * 0.6
    original = options.destination.with_name(options.destination.stem + "-fp32.onnx")
    # Freeze the fixed-input positional interpolation, which does not depend on pixels.
    embed = model.backbone.embeddings
    with torch.no_grad():
        patches = embed.patch_embeddings(frame)
        pos = embed.interpolate_pos_encoding(torch.cat((embed.cls_token, patches), dim=1), HEIGHT, WIDTH)
        embed.register_buffer("mobile_fixed_positions", pos)
        embed.interpolate_pos_encoding = lambda *_: embed.mobile_fixed_positions
        expected = wrapper(frame).numpy()
        torch.onnx.export(
            wrapper, (frame,), str(original), input_names=["rgb"], output_names=["depth_metres"],
            opset_version=17, dynamo=False, do_constant_folding=True,
        )
    quantize_dynamic(original, options.destination, op_types_to_quantize=["MatMul", "Gemm"],
                     per_channel=True, weight_type=QuantType.QInt8)
    onnx.checker.check_model(str(options.destination))
    ort_options = ort.SessionOptions()
    ort_options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(options.destination), sess_options=ort_options, providers=["CPUExecutionProvider"])
    result = session.run(["depth_metres"], {"rgb": frame.numpy()})[0]
    assert result.shape == (1, HEIGHT, WIDTH) and np.isfinite(result).all()
    relative = np.abs(result - expected) / np.maximum(expected, 0.1)
    print(f"p50 quant rel diff={np.median(relative):.4f}, p95={np.percentile(relative, 95):.4f}", flush=True)
    assert np.percentile(relative, 95) < 0.12, "Quantization degraded the reference output"
    print(f"{options.destination.stat().st_size} bytes SHA256={digest(options.destination)}", flush=True)


if __name__ == "__main__":
    main()
