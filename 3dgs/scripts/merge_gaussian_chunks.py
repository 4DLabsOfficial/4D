#!/usr/bin/env python3
"""Merge aligned Graphdeco Gaussian PLY chunks with a confidence cap."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np

EXPECTED_PROPERTIES = (
    "x",
    "y",
    "z",
    "nx",
    "ny",
    "nz",
    "f_dc_0",
    "f_dc_1",
    "f_dc_2",
    "opacity",
    "scale_0",
    "scale_1",
    "scale_2",
    "rot_0",
    "rot_1",
    "rot_2",
    "rot_3",
)


def _read_header(path: Path) -> tuple[list[bytes], int, tuple[str, ...], int]:
    lines: list[bytes] = []
    vertex_count: int | None = None
    properties: list[str] = []
    binary_little_endian = False
    with path.open("rb") as stream:
        while True:
            line = stream.readline()
            if not line:
                raise ValueError(f"PLY ended before end_header: {path}")
            lines.append(line)
            fields = line.decode("ascii").strip().split()
            if fields[:2] == ["format", "binary_little_endian"]:
                binary_little_endian = True
            elif fields[:2] == ["element", "vertex"]:
                vertex_count = int(fields[2])
            elif fields[:2] == ["property", "float"]:
                properties.append(fields[2])
            if fields == ["end_header"]:
                break
        offset = stream.tell()
    if vertex_count is None:
        raise ValueError(f"PLY has no vertex count: {path}")
    if not binary_little_endian:
        raise ValueError(f"PLY is not binary little-endian: {path}")
    if tuple(properties) != EXPECTED_PROPERTIES:
        raise ValueError(f"unsupported PLY properties in {path}: {properties}")
    expected_size = offset + vertex_count * len(properties) * np.dtype("<f4").itemsize
    if path.stat().st_size != expected_size:
        raise ValueError(
            f"PLY payload size mismatch for {path}: "
            f"{path.stat().st_size} != {expected_size}"
        )
    return lines, vertex_count, tuple(properties), offset


def _allocate_quotas(counts: list[int], maximum: int) -> list[int]:
    total = sum(counts)
    if total <= maximum:
        return counts.copy()
    exact = [maximum * count / total for count in counts]
    quotas = [min(count, int(value)) for count, value in zip(counts, exact, strict=True)]
    remaining = maximum - sum(quotas)
    order = sorted(
        range(len(counts)),
        key=lambda index: (exact[index] - quotas[index], counts[index], -index),
        reverse=True,
    )
    for index in order:
        if remaining == 0:
            break
        if quotas[index] < counts[index]:
            quotas[index] += 1
            remaining -= 1
    if remaining != 0:
        raise RuntimeError("failed to allocate the requested Gaussian quota")
    return quotas


def _output_header(lines: list[bytes], vertex_count: int) -> bytes:
    output: list[bytes] = []
    replaced = False
    for line in lines:
        if line.startswith(b"element vertex "):
            output.append(f"element vertex {vertex_count}\n".encode("ascii"))
            replaced = True
        else:
            output.append(line)
    if not replaced:
        raise ValueError("PLY header has no vertex element")
    return b"".join(output)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--inputs", type=Path, nargs="+", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--max-gaussians", type=int, default=8_000_000)
    args = parser.parse_args()

    inputs = [path.resolve() for path in args.inputs]
    output = args.output.resolve()
    report_path = args.report.resolve()
    if args.max_gaussians < 1:
        raise SystemExit("maximum Gaussian count must be positive")
    for path in inputs:
        if not path.is_file():
            raise SystemExit(f"input PLY is unavailable: {path}")
    temporary = output.with_name(output.name + ".tmp")
    if output.exists() or temporary.exists() or report_path.exists():
        raise SystemExit(f"refusing to overwrite Gaussian output: {output}")

    headers = [_read_header(path) for path in inputs]
    counts = [header[1] for header in headers]
    quotas = _allocate_quotas(counts, args.max_gaussians)
    output_count = sum(quotas)
    output.parent.mkdir(parents=True, exist_ok=True)
    chunk_reports: list[dict] = []
    with temporary.open("wb") as destination:
        destination.write(_output_header(headers[0][0], output_count))
        for path, header, count, quota in zip(
            inputs, headers, counts, quotas, strict=True
        ):
            offset = header[3]
            values = np.memmap(
                path,
                dtype="<f4",
                mode="r",
                offset=offset,
                shape=(count, len(EXPECTED_PROPERTIES)),
            )
            if quota < count:
                selected = np.argpartition(values[:, 9], count - quota)[count - quota :]
                selected.sort()
                output_values = np.asarray(values[selected], dtype="<f4")
                opacity_threshold = float(np.min(output_values[:, 9]))
            else:
                output_values = np.asarray(values, dtype="<f4")
                opacity_threshold = float(np.min(output_values[:, 9]))
            output_values.tofile(destination)
            chunk_reports.append(
                {
                    "input": str(path),
                    "input_gaussians": count,
                    "output_gaussians": quota,
                    "minimum_selected_opacity": opacity_threshold,
                }
            )
            del output_values
            del values
    os.replace(temporary, output)

    report = {
        "schema_version": 1,
        "method": "per-chunk-highest-opacity-proportional-cap",
        "max_gaussians": args.max_gaussians,
        "input_gaussians": sum(counts),
        "output_gaussians": output_count,
        "output": str(output),
        "output_bytes": output.stat().st_size,
        "chunks": chunk_reports,
    }
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)


if __name__ == "__main__":
    main()
