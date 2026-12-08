"""Admin-only, allowlisted image imports with service-owned snapshots."""

from __future__ import annotations

import fcntl
import hashlib
import json
import shutil
import stat
import tempfile
import zipfile
from importlib.resources import files as resource_files
from pathlib import Path, PurePosixPath

from PIL import Image

from .media import sha256_file

IMAGE_DATASET_TYPE = "application/x-3dgs-image-dataset"
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
IMAGE_ARCHIVE_TYPE = "application/x-3dgs-image-zip"
MIN_NEW_RECONSTRUCTION_PHOTOS = json.loads(
    resource_files(__package__).joinpath("photo_requirements.json").read_text(encoding="utf-8")
)["new_reconstruction_minimum"]


class TooFewPhotosError(ValueError):
    """The archive contains fewer candidate photos than the caller requires."""


def _validate_photo_count(count: int, minimum: int) -> None:
    if count < minimum:
        raise TooFewPhotosError(f"image dataset contains {count} photos; at least {minimum} required")
    if count > 10000:
        raise ValueError("image dataset exceeds the 10000-photo limit")


def extract_image_archive(
    archive: Path, destination: Path, max_bytes: int, *, min_photos: int = 2
) -> dict:
    """Serialize retries; recover an extraction committed before an API restart."""
    with archive.open("rb") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        source_hash = sha256_file(archive)
        marker = destination / ".dataset.json"
        if destination.exists():
            if marker.is_file():
                saved = json.loads(marker.read_text())
                if saved.get("archive_sha256") == source_hash:
                    metadata = saved["metadata"]
                    _validate_photo_count(metadata["image_count"], min_photos)
                    return metadata
            raise ValueError("image dataset destination belongs to a different archive")
        return _extract_image_archive(archive, destination, max_bytes, source_hash, min_photos)


def _extract_image_archive(archive, destination, max_bytes, source_hash, min_photos):
    """Validate a single photo collection and atomically publish owned images.

    Never extractall: reject traversal, links, duplicate names and oversized ZIPs.
    A dataset archive may contain metadata, but multiple image directories require
    the user to select one scene/resolution instead of mixing views and masks.
    """
    if destination.exists():
        raise ValueError("image dataset destination already exists")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if len(entries) > 20000:
            raise ValueError("archive has too many entries")
        pictures = []
        seen = set()
        for entry in entries:
            name = PurePosixPath(entry.filename)
            mode = entry.external_attr >> 16
            if (
                name.is_absolute()
                or ".." in name.parts
                or "\\" in entry.filename
                or ":" in entry.filename
                or stat.S_ISLNK(mode)
            ):
                raise ValueError("archive contains unsafe paths or links")
            if entry.filename in seen:
                raise ValueError("archive contains duplicate entries")
            seen.add(entry.filename)
            if entry.flag_bits & 1:
                raise ValueError("encrypted archives are not supported")
            if entry.is_dir() or "__MACOSX" in name.parts or name.name.startswith("."):
                continue
            if name.suffix.lower() in IMAGE_SUFFIXES:
                pictures.append(entry)
        _validate_photo_count(len(pictures), min_photos)
        if len({PurePosixPath(e.filename).parent for e in pictures}) != 1:
            raise ValueError("select one image directory; archive contains multiple collections")
        if sum(e.file_size for e in pictures) > max_bytes:
            raise ValueError("uncompressed image dataset exceeds size limit")
        names = [PurePosixPath(e.filename).name for e in pictures]
        if len(set(n.casefold() for n in names)) != len(names):
            raise ValueError("image names must be unique ignoring case")
        with tempfile.TemporaryDirectory(prefix=".image-import-", dir=destination.parent) as temp:
            work = Path(temp) / "images"
            work.mkdir()
            total = 0
            digest = hashlib.sha256()
            for entry in sorted(pictures, key=lambda e: e.filename):
                name = PurePosixPath(entry.filename).name
                output = work / name
                with bundle.open(entry) as source, output.open("xb") as target:
                    while block := source.read(1024 * 1024):
                        total += len(block)
                        if total > max_bytes:
                            raise ValueError("uncompressed image dataset exceeds size limit")
                        target.write(block)
                with Image.open(output) as photo:
                    photo.verify()
                digest.update(name.encode() + b"\0" + sha256_file(output).encode() + b"\n")
            metadata = dict(
                input_kind="images",
                image_count=len(pictures),
                size_bytes=total,
                sha256=digest.hexdigest(),
                first_image=sorted(names)[0],
            )
            (work / ".dataset.json").write_text(
                json.dumps(
                    {
                        "archive_sha256": source_hash,
                        "metadata": metadata,
                    }
                )
            )
            work.rename(destination)
            return metadata


def snapshot_images(root: Path, relative: str, destination: Path, max_bytes: int) -> dict:
    """Copy verified images; deleting the managed snapshot cannot delete originals."""
    path = Path(relative)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError("dataset path must be relative to the configured import root")
    allowed = root.resolve(strict=True)
    source = (allowed / path).resolve(strict=True)
    if not source.is_relative_to(allowed) or source == allowed or not source.is_dir():
        raise ValueError("dataset is outside the configured import root")
    files = sorted(p for p in source.iterdir() if p.suffix.lower() in IMAGE_SUFFIXES)
    if not 2 <= len(files) <= 10000:
        raise ValueError("image dataset must contain 2 to 10000 images")
    if any(p.is_symlink() or not p.is_file() for p in files):
        raise ValueError("image dataset must contain regular image files, not symlinks")
    if sum(p.stat().st_size for p in files) > max_bytes:
        raise ValueError("image dataset exceeds size limit")
    destination.mkdir(parents=True, exist_ok=False)
    try:
        digest = hashlib.sha256()
        size = 0
        for source_file in files:
            output = destination / source_file.name
            shutil.copyfile(source_file, output)
            size += output.stat().st_size
            if size > max_bytes:
                raise ValueError("image dataset exceeds size limit")
            with Image.open(output) as image:
                image.verify()
            digest.update(source_file.name.encode() + b"\0" + sha256_file(output).encode() + b"\n")
        return {
            "input_kind": "images",
            "image_count": len(files),
            "size_bytes": size,
            "sha256": digest.hexdigest(),
            "first_image": files[0].name,
        }
    except Exception:
        shutil.rmtree(destination)
        raise


def prepare_job_source(
    storage: Path, upload_root: Path, source_dir: Path, *, image_dataset: bool, extension: str
) -> Path:
    """Create a job-owned source for normal worker retry/cancel/delete semantics."""
    storage = storage.resolve()
    if not storage.is_relative_to(upload_root.resolve()) or storage == upload_root.resolve():
        raise ValueError("source is outside managed uploads")
    if image_dataset:
        if not storage.is_dir():
            raise ValueError("image snapshot is unavailable")
        target = source_dir / "input.images"
        shutil.copytree(storage, target)
        return target
    if not storage.is_file():
        raise ValueError("uploaded video file is missing")
    target = source_dir / f"input{extension}"
    try:
        target.hardlink_to(storage)
    except OSError:
        shutil.copy2(storage, target)
    return target
