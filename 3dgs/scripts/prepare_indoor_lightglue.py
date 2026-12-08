"""Install public hash-pinned LightGlue assets into a NEW experiment runtime.

No environment/package/binary replacement and no downloads during inference.
Pass already downloaded official source archive and SIFT checkpoint.
"""

from __future__ import annotations

import argparse
import json
import shutil
import tarfile
from pathlib import Path

from ooosplat_lightglue import (
    ARCHIVE_SHA256,
    SOURCE_COMMIT,
    SOURCE_SHA256,
    WEIGHTS_SHA256,
    digest,
)


def install(archive: Path, weights: Path, destination: Path) -> dict:
    if digest(archive) != ARCHIVE_SHA256 or digest(weights) != WEIGHTS_SHA256:
        raise ValueError(
            "LightGlue archive/checkpoint differs from the official hash pin"
        )
    destination = destination.resolve()
    if destination.exists():
        raise ValueError("LightGlue installer requires a NEW isolated runtime")
    prefix = f"LightGlue-{SOURCE_COMMIT}"
    with tarfile.open(archive) as package:
        module = package.extractfile(f"{prefix}/lightglue/lightglue.py")
        license_file = package.extractfile(f"{prefix}/LICENSE")
        if module is None or license_file is None:
            raise ValueError("LightGlue official archive is incomplete")
        code, license_data = module.read(), license_file.read()
    import hashlib

    if hashlib.sha256(code).hexdigest() != SOURCE_SHA256:
        raise ValueError("LightGlue inference source differs from its commit pin")
    destination.mkdir(parents=True, exist_ok=False)
    source = destination / "lightglue.py"
    source.write_bytes(code)
    (destination / "LICENSE-LightGlue").write_bytes(license_data)
    target_weights = destination / "sift_lightglue.pth"
    shutil.copy2(weights, target_weights)
    report = {
        "source_commit": SOURCE_COMMIT,
        "source": {"path": str(source), "sha256": SOURCE_SHA256},
        "weights": {"path": str(target_weights), "sha256": WEIGHTS_SHA256},
        "source_url": f"https://github.com/cvg/LightGlue/tree/{SOURCE_COMMIT}",
        "weights_url": "https://github.com/cvg/LightGlue/releases/download/v0.1_arxiv/sift_lightglue.pth",
        "note": "Official unmodified inference source; PyTorch supplied by an existing experiment interpreter.",
    }
    (destination / "runtime.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--weights", type=Path, required=True)
    parser.add_argument("--destination", type=Path, required=True)
    args = parser.parse_args()
    print(json.dumps(install(args.archive, args.weights, args.destination), indent=2))
