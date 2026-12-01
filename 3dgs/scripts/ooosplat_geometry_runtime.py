"""Resolve and probe the paired Alpha-warp runtime used by actual App jobs."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

VARIABLE = "OOOSPLAT_VIDEO_GEOMETRY_PYTHON"
PILLOW_VERSION = "12.1.1"


def geometry_python(environment: dict[str, str], repository: Path | None = None) -> str:
    repository = repository or Path(__file__).resolve().parents[1]
    python = Path(environment.get(VARIABLE) or str(repository / ".venv/geometry/bin/python"))
    # Preserve the venv entry path: resolving its symlink would bypass pyvenv.cfg.
    if not python.is_absolute() or not python.is_file() or not os.access(python, os.X_OK):
        raise RuntimeError(
            f"Paired Alpha geometry Python is missing or not executable: {python}. "
            "Run scripts/bootstrap_ooosplat_geometry_a100.py in this worktree; "
            f"or configure {VARIABLE} for the task supervisor."
        )
    return str(python)


def geometry_environment(environment: dict[str, str]) -> dict[str, str]:
    from ooosplat_pipeline import pycolmap_environment

    # Never mix the new native COLMAP libraries with the installed PyCOLMAP ABI.
    return pycolmap_environment(environment)


def verify_geometry_runtime(environment: dict[str, str], repository: Path | None = None) -> dict:
    python = geometry_python(environment, repository)
    probe = subprocess.run(
        [python, "-c", "import json,sys,numpy,pycolmap,PIL; "
         "print(json.dumps(dict(python=sys.executable, pillow=PIL.__version__, "
         "numpy=numpy.__version__, pycolmap=pycolmap.__version__)))"],
        env=geometry_environment(environment), check=True, capture_output=True, text=True, timeout=30,
    )
    result = json.loads(probe.stdout)
    if result["pillow"] != PILLOW_VERSION:
        raise RuntimeError(f"Paired Alpha runtime needs Pillow {PILLOW_VERSION}: {python}")
    result["entrypoint"] = python
    return result
