"""Pinned, side-by-side 0.6 runtime. Never selects or overwrites production engines."""

from __future__ import annotations

import hashlib
import json
import os
import tarfile
import urllib.request
from pathlib import Path

UPSTREAM = "c49963e61bf8636409db3af79422f724eec001c6"
BACKEND = "ooosplat-060"
ROOT = Path("/data1/3dgs/toolchains/ooosplat-060")
BRUSH_SHA = "ca819f94716c04add531e69e5f6812a2d1e9a8cefbc2803da000d905d4fccb0a"
COLMAP_SHA = "e3e41010b433e70b41b377f7b2443125e1661d16e8045513fccce4b0e0f88756"
MANIFEST = Path(__file__).resolve().parents[1] / "third_party/ooosplat/engines/manifest.linux.json"


def digest(path: Path) -> str:
    result = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            result.update(chunk)
    return result.hexdigest()


def root(environment: dict[str, str]) -> Path:
    return Path(environment.get("OOOSPLAT_060_RUNTIME", str(ROOT))).resolve()


def configuration(environment: dict[str, str]) -> dict[str, str]:
    location = root(environment)
    receipt = json.loads((location / "runtime.json").read_text())
    manifest = json.loads(MANIFEST.read_text())
    if receipt["upstream"] != UPSTREAM:
        raise RuntimeError("0.6 runtime revision mismatch")
    for engine in ("colmap", "brush"):
        if receipt[engine]["archive_sha256"] != manifest[engine]["archiveSha256"].lower():
            raise RuntimeError(f"untrusted {engine} runtime archive")
        binary = Path(receipt[engine]["binary"]).resolve(strict=True)
        if not binary.is_relative_to(location) or digest(binary) != receipt[engine]["sha256"]:
            raise RuntimeError(f"{engine} differs from the verified 0.6 archive")
    if receipt["brush"]["sha256"] != BRUSH_SHA or receipt["colmap"]["sha256"] != COLMAP_SHA:
        raise RuntimeError("engine differs from its upstream binary pin")
    colmap = Path(receipt["colmap"]["binary"])
    return {
        "backend": BACKEND,
        "version": "4.2.1",
        "binary": str(colmap),
        "sha256": receipt["colmap"]["sha256"],
        "library_path": str(colmap.parents[1] / "lib"),
        "brush_binary": receipt["brush"]["binary"],
        "brush_sha256": BRUSH_SHA,
    }


def install(location: Path) -> dict:
    """Fetch hash-locked public releases; extraction never escapes the new prefix."""
    location = location.resolve()
    if location == Path("/") or location.exists() and any(location.iterdir()):
        raise ValueError("installer requires a NEW empty runtime directory")
    location.mkdir(parents=True, exist_ok=True)
    manifest = json.loads(MANIFEST.read_text())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    receipt = {"upstream": UPSTREAM}
    for name in ("colmap", "brush"):
        specification = manifest[name]
        archive = location / specification["archiveName"]
        print(f"Downloading pinned {name} {specification['version']}", flush=True)
        with opener.open(specification["sourceUrl"], timeout=60) as source, archive.open("xb") as target:
            while chunk := source.read(1024 * 1024):
                target.write(chunk)
        if digest(archive) != specification["archiveSha256"].lower():
            raise RuntimeError(f"{name} archive checksum mismatch")
        destination = location / name
        destination.mkdir()
        with tarfile.open(archive) as package:
            for member in package.getmembers():
                target = (destination / member.name).resolve()
                if not target.is_relative_to(destination):
                    raise RuntimeError("archive path escapes runtime directory")
                if member.issym() and not (target.parent / member.linkname).resolve().is_relative_to(destination):
                    raise RuntimeError("archive symlink escapes runtime directory")
                if member.islnk() and not (destination / member.linkname).resolve().is_relative_to(destination):
                    raise RuntimeError("archive hardlink escapes runtime directory")
                if not (member.isfile() or member.isdir() or member.issym() or member.islnk()):
                    raise RuntimeError("unsupported archive entry")
            package.extractall(destination)
        candidates = sorted(destination.rglob("colmap" if name == "colmap" else "brush_app"))
        if name == "brush" and not any(path.is_file() for path in candidates):
            candidates = sorted(destination.rglob("brush-cli"))
        binaries = [path for path in candidates if path.is_file() and os.access(path, os.X_OK)]
        if len(binaries) != 1:
            raise RuntimeError(f"ambiguous {name} executable layout")
        binary = binaries[0]
        binary_sha = digest(binary)
        if binary_sha != (BRUSH_SHA if name == "brush" else COLMAP_SHA):
            raise RuntimeError(f"{name} binary checksum mismatch")
        if name == "colmap":
            prefix = binary.parents[1]
            for filename, checksum_key in (("SHA256SUMS", "integritySha256"),
                                           ("BUILD-INFO.json", "buildInfoSha256")):
                if digest(prefix / filename) != specification[checksum_key].lower():
                    raise RuntimeError(f"COLMAP {filename} differs from its build manifest")
        receipt[name] = {
            "binary": str(binary), "sha256": binary_sha,
            "archive_sha256": specification["archiveSha256"].lower(),
            "version": specification["version"],
        }
        print(f"Verified {name}: {binary}", flush=True)
    (location / "runtime.json").write_text(json.dumps(receipt, indent=2) + "\n")
    configuration({"OOOSPLAT_060_RUNTIME": str(location)})
    return receipt


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--install", type=Path)
    options = parser.parse_args()
    if options.install:
        install(options.install)
    else:
        print(json.dumps(configuration(dict(os.environ)), indent=2))
