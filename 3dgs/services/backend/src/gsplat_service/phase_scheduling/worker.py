"""Start only after CPU preparation admission by the U1 supervisor."""

import os
import subprocess as sp
import sys
import zipfile
from pathlib import Path

from .lease import slot


def main():
    if sys.stdin.buffer.read(1) != b"G":
        raise RuntimeError("Missing preparation grant")
    os.sched_setaffinity(0, set(map(int, os.environ.pop("SPLAT_PHASE_CPUS").split(","))))
    repo = Path(sys.argv[1])
    job = sys.argv[2]
    if job != os.environ["SPLAT_PHASE_JOB"]:
        raise ValueError("Invalid attempt")
    if len(sys.argv) == 3:
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-m",
                "gsplat_service.ooosplat_pool",
                "task",
                "--repo",
                str(repo),
                "--gpu",
                os.environ["GPU"],
                "--job-id",
                job,
            ],
        )
    source, work = map(Path, sys.argv[3:])
    if work.name != job or not source.is_file():
        raise ValueError("Invalid pressure input")
    scripts = repo / "scripts"
    sp.run(["bash", scripts / "run_ooosplat.sh", source, work], check=True)
    out = work / "results"
    with slot("sog_conversion"):
        sp.run(
            [
                scripts / "ooosplat_sog.py",
                "--overwrite",
                "--gpu",
                "0",
                out / "model.ply",
                out / "model.sog",
            ],
            check=True,
        )
    with zipfile.ZipFile(out / "model.sog") as z:
        if z.testzip() is not None:
            raise ValueError("Invalid SOG")
    sp.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "stream=width,height,duration",
            out / "trajectory_color.mp4",
        ],
        check=True,
    )


if __name__ == "__main__":
    main()
