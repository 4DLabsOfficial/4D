#!/usr/bin/env python3
"""Provision this worktree's isolated Alpha-warp helper, without changing old venvs."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

from ooosplat_geometry_runtime import (
    PILLOW_VERSION,
    VARIABLE,
    geometry_environment,
    verify_geometry_runtime,
)


def main() -> None:
    repository = Path(__file__).resolve().parents[1]
    if not repository.is_relative_to(Path("/data1/axzt/projects")):
        raise ValueError("A100 geometry environment must be installed in a data1 project worktree")
    target = repository / ".venv/geometry"
    environment = geometry_environment(os.environ.copy())
    environment.pop(VARIABLE, None)
    for key in ("http_proxy", "https_proxy", "all_proxy", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        environment.pop(key, None)
    if target.exists():
        # Fail on incomplete/incompatible existing installations; never overwrite them.
        print(verify_geometry_runtime(environment, repository))
        return
    base = Path("/data/axzt/toolchains/colmap4-ceres-cudss/venv/bin/python")
    if not base.is_file():
        raise RuntimeError("the installed native PyCOLMAP base environment is missing")
    subprocess.run([str(base), "-m", "venv", "--system-site-packages", str(target)],
                   env=environment, check=True)
    subprocess.run([str(target / "bin/python"), "-m", "pip", "--isolated", "install",
                    "--no-deps", f"Pillow=={PILLOW_VERSION}"], env=environment, check=True)
    print(verify_geometry_runtime(environment, repository))


if __name__ == "__main__":
    main()
