"""Feed still-image inputs into the pinned video Best-N and SfM workflow."""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import errno
import json
import math
import os
from pathlib import Path
import re
import shutil

from ooosplat_multicamera import IMAGE_SUFFIXES
from ooosplat_sharp_frames import INITIAL_LIMIT, MIN_BUFFER, UPSTREAM, load_upstream

PROFILE = "sharp-frames-photo-best-n-v1"


def natural_order(path: Path):
    name = path.name
    return tuple(int(piece) if i % 2 else piece
                 for i, piece in enumerate(re.split(r"([0-9]+)", name.casefold()))), name


def select_positions(scores, methods, limit=INITIAL_LIMIT):
    if len(scores) < 2 or limit < 2 or any(not math.isfinite(s) or s < 0 for s in scores):
        raise ValueError("invalid photo Best-N candidates")
    target = min(limit, len(scores))
    # Still photos are already sparsely captured. Reuse the upstream Best-N
    # ranking and only relax its spacing when it would make the quota impossible.
    buffer = min(MIN_BUFFER, max(0, (len(scores) - 1) // (target - 1) - 1))
    records = [{"index": i, "source_index": i, "sharpnessScore": score}
               for i, score in enumerate(scores)]
    selected = [row["source_index"] for row in methods.select_best_n_frames_core(
        records, target, buffer)]
    if len(selected) != target or selected != sorted(set(selected)) or not (
        0 <= selected[0] <= selected[-1] < len(scores)
    ):
        raise ValueError("photo Best-N returned an invalid ordered selection")
    return selected, buffer


def materialize(source: Path, target: Path) -> None:
    try:
        os.link(source, target)
    except OSError as error:
        if error.errno != errno.EXDEV:
            raise
        with source.open("rb") as incoming, target.open("xb") as outgoing:
            shutil.copyfileobj(incoming, outgoing)


def prepare(source: Path, output: Path, manifest: Path) -> dict:
    import cv2

    source = source.resolve(strict=True)
    if not source.is_dir() or output.resolve().is_relative_to(source):
        raise ValueError("photo selection needs a separate job-owned directory")
    if output.exists() or manifest.exists():
        raise FileExistsError("photo selection output already exists")
    paths = sorted((p for p in source.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES),
                   key=natural_order)
    if len(paths) < 2 or any(p.is_symlink() or not p.is_file() for p in paths):
        raise ValueError("photo selection requires at least two regular images")
    focus, methods = load_upstream()
    cv2.setNumThreads(1)

    def score(path):
        image = cv2.imread(str(path), cv2.IMREAD_COLOR)
        if image is None:
            raise ValueError(f"cannot decode photo for Best-N: {path.name}")
        return float(focus.calculate_focus_score(image))

    with ThreadPoolExecutor(max_workers=8) as workers:
        scores = list(workers.map(score, paths))
    indices, buffer = select_positions(scores, methods)
    output.mkdir()
    selected = []
    for index, source_index in enumerate(indices):
        original = paths[source_index]
        name = f"photo_{index:08d}{original.suffix.lower()}"
        materialize(original, output / name)
        selected.append({"source_index": source_index, "original_name": original.name,
                         "selected_name": name, "focus_score": scores[source_index]})
    result = {"profile": PROFILE, "upstream_revision": UPSTREAM, "input_kind": "images",
              "order": "natural-filename", "candidate_count": len(paths), "cap": INITIAL_LIMIT,
              "selected_count": len(selected), "min_buffer": buffer,
              "sharpness_weight": 0.7, "distribution_weight": 0.3,
              "source_reencoded": False, "selected": selected}
    pending = manifest.with_suffix(".tmp")
    with pending.open("x") as handle:
        json.dump(result, handle, ensure_ascii=False, indent=2)
    pending.replace(manifest)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("manifest", type=Path)
    args = parser.parse_args()
    result = prepare(args.source, args.output, args.manifest)
    print(f"Photo Best-N: {result['selected_count']}/{result['candidate_count']} selected", flush=True)
