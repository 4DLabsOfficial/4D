#!/usr/bin/env python3
"""Run independent WorldMirror chunks concurrently on one GPU each."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REQUIRED_OUTPUTS = (
    "gaussians.ply",
    "sparse/0/cameras.bin",
    "sparse/0/images.bin",
)


def _is_complete(path: Path) -> bool:
    return all(
        (path / relative).is_file() and (path / relative).stat().st_size > 0
        for relative in REQUIRED_OUTPUTS
    )


def _run_chunk(
    chunk: dict,
    gpu: str,
    output_root: Path,
    log_root: Path,
    python: Path,
    repository: Path,
    model_root: Path,
    target_size: int,
    resume: bool,
) -> dict:
    chunk_index = int(chunk["chunk_index"])
    chunk_name = f"chunk_{chunk_index:03d}"
    input_dir = Path(chunk["input_dir"]).resolve()
    output_dir = output_root / chunk_name
    temporary_dir = output_root / f".{chunk_name}.tmp"
    log_path = log_root / f"{chunk_name}.log"
    frame_count = int(chunk["frame_count"])

    if output_dir.exists():
        if resume and _is_complete(output_dir):
            print(f"[WorldMirror] {chunk_name} already complete; skipping", flush=True)
            return {
                "chunk_index": chunk_index,
                "gpu": gpu,
                "output_dir": str(output_dir),
                "status": "skipped",
            }
        raise RuntimeError(f"refusing to overwrite chunk output: {output_dir}")
    if temporary_dir.exists():
        raise RuntimeError(f"incomplete temporary chunk exists: {temporary_dir}")
    if not input_dir.is_dir():
        raise RuntimeError(f"chunk input directory is unavailable: {input_dir}")

    command = [
        str(python),
        "-m",
        "hyworld2.worldrecon.pipeline",
        "--input_path",
        str(input_dir),
        "--strict_output_path",
        str(temporary_dir),
        "--pretrained_model_name_or_path",
        str(model_root),
        "--subfolder",
        "HY-WorldMirror-2.0",
        "--target_size",
        str(target_size),
        "--video_min_frames",
        str(frame_count),
        "--video_max_frames",
        str(frame_count),
        "--save_colmap",
        "--enable_bf16",
        "--no_interactive",
    ]
    environment = os.environ.copy()
    environment["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    environment["CUDA_VISIBLE_DEVICES"] = gpu
    environment["PYTHONPATH"] = os.pathsep.join(
        filter(None, (str(repository), environment.get("PYTHONPATH")))
    )

    print(
        f"[WorldMirror] starting {chunk_name} ({frame_count} frames) on GPU {gpu}",
        flush=True,
    )
    with log_path.open("wb") as log:
        completed = subprocess.run(
            command,
            cwd=repository,
            env=environment,
            stdout=log,
            stderr=subprocess.STDOUT,
            check=False,
        )
    if completed.returncode != 0:
        raise RuntimeError(
            f"{chunk_name} failed on GPU {gpu} with status "
            f"{completed.returncode}; see {log_path}"
        )
    if not _is_complete(temporary_dir):
        raise RuntimeError(f"{chunk_name} produced incomplete output; see {log_path}")
    temporary_dir.rename(output_dir)
    print(f"[WorldMirror] completed {chunk_name} on GPU {gpu}", flush=True)
    return {
        "chunk_index": chunk_index,
        "gpu": gpu,
        "output_dir": str(output_dir),
        "status": "completed",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, required=True)
    parser.add_argument("--hyworld-repo", type=Path, required=True)
    parser.add_argument("--python", type=Path, required=True)
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--gpus", required=True)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    manifest_path = args.manifest.resolve()
    output_root = args.output_root.resolve()
    repository = args.hyworld_repo.resolve()
    python = args.python.resolve()
    model_root = args.model_root.resolve()
    for path in (manifest_path, repository, python, model_root):
        if not path.exists():
            raise SystemExit(f"required input is unavailable: {path}")
    gpus = [value.strip() for value in args.gpus.split(",") if value.strip()]
    if not gpus or len(gpus) != len(set(gpus)):
        raise SystemExit("GPU list must contain unique comma-separated IDs")

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    chunks = list(manifest["chunks"])
    if not chunks:
        raise SystemExit("chunk manifest contains no work")
    target_size = int(manifest["target_size"])
    output_root.mkdir(parents=True, exist_ok=True)
    log_root = output_root / "logs"
    log_root.mkdir(exist_ok=True)

    def worker(gpu: str, assigned: list[dict]) -> list[dict]:
        return [
            _run_chunk(
                chunk,
                gpu,
                output_root,
                log_root,
                python,
                repository,
                model_root,
                target_size,
                args.resume,
            )
            for chunk in assigned
        ]

    assignments = [chunks[index :: len(gpus)] for index in range(len(gpus))]
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=len(gpus)) as executor:
        futures = [
            executor.submit(worker, gpu, assigned)
            for gpu, assigned in zip(gpus, assignments, strict=True)
            if assigned
        ]
        for future in futures:
            results.extend(future.result())

    report = {
        "schema_version": 1,
        "manifest": str(manifest_path),
        "gpus": gpus,
        "chunks": sorted(results, key=lambda result: result["chunk_index"]),
    }
    report_path = output_root / "worldmirror_chunks.json"
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(f"[WorldMirror] all {len(chunks)} chunks completed", flush=True)


if __name__ == "__main__":
    main()
