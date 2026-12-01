"""Validate/install the pinned upstream offline vocabulary; never download it."""

from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path, PurePosixPath

from .media import sha256_file

VOCABULARY_PATH = "lib/colmap/vocab_tree_faiss_flickr100K_words256K.bin"


def resource_spec(repo: Path, engines: Path):
    lock = Path(repo) / "third_party/ooosplat-recapture/engines/colmap-runtime.json"
    expected = json.loads(lock.read_text())["offlineVocabulary"]
    relative = PurePosixPath(expected["path"])
    if (
        relative.is_absolute()
        or ".." in relative.parts
        or str(relative) != VOCABULARY_PATH
        or type(expected["bytes"]) is not int
        or not 0 < expected["bytes"] <= 256 * 1024 * 1024
        or not re.fullmatch(r"[0-9a-f]{64}", expected["sha256"])
    ):
        raise ValueError("invalid pinned recapture vocabulary identity")
    base = Path(engines).resolve(strict=True) / "linux/colmap"
    if not (base / "bin/colmap").is_file():
        raise ValueError("recapture COLMAP launcher is missing")
    path = base / relative
    if not path.resolve().is_relative_to(base.resolve()) or path.is_symlink():
        raise ValueError("recapture vocabulary must be a regular file within its engine pack")
    return path, expected


def verify_file(path: Path, expected):
    if not path.is_file():
        raise ValueError(f"The recapture engine is missing the official loop vocabulary tree: {path}. Repair the deployment; frame selection has not started.")
    if path.stat().st_size != expected["bytes"]:
        raise ValueError("The recapture vocabulary tree size differs from the pinned engine manifest. Repair the deployment.")
    if sha256_file(path) != expected["sha256"]:
        raise ValueError("The recapture vocabulary tree SHA-256 differs from the pinned engine manifest. Repair the deployment.")


def verify_vocabulary(repo: Path, engines: Path):
    path, expected = resource_spec(repo, engines)
    verify_file(path, expected)
    return {"path": str(path), "bytes": expected["bytes"], "sha256": expected["sha256"]}


def install_vocabulary(repo: Path, engines: Path, source: Path):
    """Atomically add a missing resource only. Existing files are never overwritten."""
    target, expected = resource_spec(repo, engines)
    verify_file(Path(source).resolve(strict=True), expected)
    if target.exists():
        return {**verify_vocabulary(repo, engines), "installed": False}
    target.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix=".vocabulary-", dir=target.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, "wb") as output, Path(source).open("rb") as incoming:
            shutil.copyfileobj(incoming, output, length=1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
        verify_file(temporary, expected)
        temporary.chmod(0o644)
        try:
            os.link(temporary, target)  # atomic publication, cannot clobber an existing asset
            installed = True
        except FileExistsError:
            installed = False
        return {**verify_vocabulary(repo, engines), "installed": installed}
    finally:
        temporary.unlink(missing_ok=True)
