#!/usr/bin/env python3
"""Fail unless COLMAP and PyCOLMAP use the isolated CUDA+cuDSS Ceres build."""

from __future__ import annotations

import argparse
import json
import subprocess
from pathlib import Path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--colmap", required=True, type=Path)
    parser.add_argument("--toolchain-root", required=True, type=Path)
    return parser.parse_args()


def linked_libraries(path: Path) -> str:
    result = subprocess.run(
        ["ldd", str(path)],
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    if "not found" in result.stdout:
        raise SystemExit(f"unresolved shared library for {path}:\n{result.stdout}")
    return result.stdout


def require_gpu_ceres(path: Path, toolchain_root: Path) -> dict[str, str]:
    linkage = linked_libraries(path)
    expected_prefix = str(toolchain_root / "prefix")
    if "libceres.so" not in linkage or expected_prefix not in linkage:
        raise SystemExit(f"{path} is not linked to isolated Ceres:\n{linkage}")
    if "libcudss.so" not in linkage:
        raise SystemExit(f"{path} is not linked to cuDSS:\n{linkage}")
    return {
        "binary": str(path),
        "ceres": next(line.strip() for line in linkage.splitlines() if "libceres.so" in line),
        "cudss": next(line.strip() for line in linkage.splitlines() if "libcudss.so" in line),
    }


def main() -> None:
    args = parse_args()
    colmap = args.colmap.resolve()
    toolchain_root = args.toolchain_root.resolve()
    if not colmap.is_file():
        raise SystemExit(f"COLMAP executable is unavailable: {colmap}")

    import pycolmap
    from pycolmap import _core

    if pycolmap.__version__ != "4.2.0" or not pycolmap.has_cuda:
        raise SystemExit(
            f"expected CUDA PyCOLMAP 4.2.0, got {pycolmap.__version__}, "
            f"has_cuda={pycolmap.has_cuda}"
        )
    version = subprocess.check_output(
        [str(colmap), "version"], text=True, stderr=subprocess.STDOUT
    ).strip()
    if "COLMAP 4.2.0" not in version or "with CUDA" not in version:
        raise SystemExit(f"unexpected COLMAP build: {version}")

    report = {
        "schema_version": 1,
        "colmap_version": version,
        "pycolmap_version": pycolmap.__version__,
        "pycolmap_cuda": bool(pycolmap.has_cuda),
        "colmap_linkage": require_gpu_ceres(colmap, toolchain_root),
        "pycolmap_linkage": require_gpu_ceres(Path(_core.__file__), toolchain_root),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
