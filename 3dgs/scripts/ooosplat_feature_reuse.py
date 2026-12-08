"""Exact official HLOC/LightGlue inference with a bounded feature-tensor cache.

No thresholds, keypoints, precision or matcher layers are changed. Only repeated
HDF5 reads/CPU-to-GPU copies and HDF5 open/close are removed. Cache dies with the
job. Output dtypes/schema match HLOC writer_fn (int16 matches, float16 scores).
"""
from __future__ import annotations

import copy
import json
import time
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

PROFILE = "gpu-lru-exact-v1"


class LRU:
    def __init__(self, budget, loader):
        self.budget, self.loader = budget, loader
        self.values = OrderedDict()
        self.bytes = self.hits = self.misses = 0

    def get(self, name):
        if name in self.values:
            self.hits += 1
            value, size = self.values.pop(name)
            self.values[name] = value, size
            return value
        self.misses += 1
        value, size = self.loader(name)
        while self.values and self.bytes + size > self.budget:
            _, (_, old_size) = self.values.popitem(last=False)
            self.bytes -= old_size
        if size <= self.budget:
            self.values[name] = value, size
            self.bytes += size
        return value


def match(conf, pairs_path, features, *, matches, receipt=None, pair_order=None):
    import h5py
    import torch
    from hloc import matchers
    from hloc.match_features import find_unique_new_pairs
    from hloc.utils.base_model import dynamic_load
    from hloc.utils.parsers import names_to_pair, parse_retrieval
    from tqdm import tqdm

    if not torch.cuda.is_available() or torch.cuda.device_count() != 1:
        raise RuntimeError("Exact feature cache requires the same one leased CUDA device")
    pairs_path, features, matches = map(Path, (pairs_path, features, matches))
    if matches.exists():
        raise FileExistsError("Exact-cache output must be new, never overwrite a completed matcher")
    retrieved = parse_retrieval(pairs_path)
    pairs = pair_order or find_unique_new_pairs([(a, b) for a, bs in retrieved.items() for b in bs])
    if not pairs:
        raise ValueError("No candidate image pairs")
    free, _ = torch.cuda.mem_get_info()
    budget = min(12 * 1024**3, int(free * 0.3))
    model = dynamic_load(matchers, conf["model"]["name"])(copy.deepcopy(conf["model"])).eval().cuda()
    started = time.monotonic()
    with torch.no_grad(), h5py.File(features, "r") as source, h5py.File(matches, "x", libver="latest") as output:
        def load(name):
            group = source[name]
            # Exactly FeaturePairsDataset's float() then DataLoader batch axis.
            data = {k: torch.from_numpy(v.__array__()).float()[None].cuda()
                    for k, v in group.items()}
            width, height = map(int, group["image_size"][:])
            # Official matcher uses this only for image shape. Like upstream,
            # do not transfer unused image pixels to the GPU.
            data["image"] = (height, width)
            size = sum(v.numel() * v.element_size() for k, v in data.items() if k != "image")
            return data, size
        cache = LRU(budget, load)

        def write(pair, pred):
            group = output.create_group(pair)
            group.create_dataset("matches0", data=pred["matches0"][0].cpu().short().numpy())
            if "matching_scores0" in pred:
                group.create_dataset("matching_scores0", data=pred["matching_scores0"][0].cpu().half().numpy())

        with ThreadPoolExecutor(max_workers=1) as writer:
            pending = []
            for a, b in tqdm(pairs, smoothing=0.1):
                data = {}
                for suffix, name in [("0", a), ("1", b)]:
                    values = cache.get(name)
                    data.update({k + suffix: v for k, v in values.items() if k != "image"})
                    data["image" + suffix] = torch.empty((1, 1) + values["image"])
                pred = model(data)
                pending.append(writer.submit(write, names_to_pair(a, b), pred))
                if len(pending) >= 5:
                    pending.pop(0).result()  # Propagate disk failures; bounded GPU outputs.
            for item in pending:
                item.result()
        result = {"profile": PROFILE, "pairs": len(pairs), "feature_cache_budget_bytes": budget,
                  "feature_cache_bytes": cache.bytes, "feature_cache_hits": cache.hits,
                  "feature_cache_misses": cache.misses, "elapsed_seconds": time.monotonic() - started,
                  "matcher_configuration": conf, "precision_changed": False,
                  "thresholds_changed": False, "candidate_pairs_changed": False}
    del model, cache, data, pred
    torch.cuda.empty_cache()
    if receipt:
        Path(receipt).write_text(json.dumps(result, indent=2) + "\n")
    return matches
