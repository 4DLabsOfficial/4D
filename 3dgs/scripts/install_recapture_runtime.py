"""Stage a fresh production runtime from the explicitly verified native binary."""

import argparse
import hashlib
import json
import shlex
import shutil
from pathlib import Path

from gsplat_service.recapture_resources import install_vocabulary


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--repo", type=Path, required=True)
    p.add_argument("--driver", type=Path, required=True)
    p.add_argument("--destination", type=Path, required=True)
    p.add_argument(
        "--vocabulary-source",
        type=Path,
        required=True,
        help="Existing hash-pinned official offline vocabulary; no downloads",
    )
    args = p.parse_args()
    if not all(
        path.is_absolute()
        for path in (args.repo, args.driver, args.destination, args.vocabulary_source)
    ):
        p.error("explicit absolute paths required")
    args.destination.mkdir(parents=True, exist_ok=False)
    driver = args.destination / "splatcapture-recapture"
    shutil.copy2(args.driver, driver)
    driver.chmod(0o755)
    python = "/data/3dgs/conda_envs/gsplat-service/bin/python"
    commands = {
        "linux/colmap/bin/colmap": [
            python,
            str(args.repo / "scripts/recapture_colmap_engine.py"),
        ],
        "linux/brush/brush_app": [
            python,
            str(args.repo / "scripts/recapture_brush_engine.py"),
        ],
        "ffprobe": [python, str(args.repo / "scripts/recapture_ffprobe.py")],
        "ffmpeg": ["/usr/bin/ffmpeg"],
    }
    for name, command in commands.items():
        target = args.destination / "engines" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            "#!/usr/bin/env bash\nset -euo pipefail\nexec "
            + shlex.join(command)
            + ' "$@"\n'
        )
        target.chmod(0o755)
    vocabulary = install_vocabulary(
        args.repo, args.destination / "engines", args.vocabulary_source
    )
    (args.destination / "manifest.json").write_text(
        json.dumps(
            {
                "upstream": "82d46203635dfb338f8fa5118c9c09bd66f905ec",
                "native_sha256": hashlib.sha256(driver.read_bytes()).hexdigest(),
                "source_repository": str(args.repo),
                "gpus": list(range(6)),
                "normal_recipe": "balanced-15000-1000000",
                "vocabulary": vocabulary,
            },
            indent=2,
        )
        + "\n"
    )
    print(
        json.dumps(
            {
                "installed": str(args.destination),
                "native_sha256": hashlib.sha256(driver.read_bytes()).hexdigest(),
            }
        )
    )


if __name__ == "__main__":
    main()
