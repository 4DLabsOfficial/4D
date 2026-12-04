"""Inventory existing reconstruction inputs, extracting only benchmark RGB photos.

Never turns photo collections into videos; never deletes or overwrites originals.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

from gsplat_service.config import Settings
from gsplat_service.database import create_database_engine, create_session_factory
from gsplat_service.media import sha256_file
from gsplat_service.models import Upload
from gsplat_service.stage4_process import write_json
from sqlalchemy import select


def copy_member(source, target, size):
    if target.exists():
        if target.is_symlink() or not target.is_file() or target.stat().st_size != size:
            raise ValueError(f"existing corpus file conflicts: {target}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    partial = target.with_suffix(target.suffix + ".partial")
    with partial.open("xb") as output:
        shutil.copyfileobj(source, output, 1024 * 1024)
    if partial.stat().st_size != size:
        raise ValueError(f"short archive member: {target}")
    partial.rename(target)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    if not root.is_relative_to(Path("/data/3dgs/3dgs_experiments")):
        raise SystemExit("expected benchmark workspace")
    datasets, downloads = root / "datasets", root / "downloads"
    inventory = []
    for name in ("tandt_db.zip", "360_v2.zip"):
        with zipfile.ZipFile(downloads / name) as archive:
            for entry in archive.infolist():
                path = PurePosixPath(entry.filename)
                if path.suffix.lower() not in {".jpg", ".jpeg", ".png"} or path.parent.name != "images":
                    continue
                if path.is_absolute() or ".." in path.parts or "\\" in entry.filename:
                    raise ValueError("unsafe archive member")
                if name == "tandt_db.zip" and not (len(path.parts) == 4 and path.parts[0] in {"db", "tandt"}):
                    continue
                if name == "360_v2.zip" and len(path.parts) != 3:
                    continue
                with archive.open(entry) as source:
                    copy_member(source, datasets / path, entry.file_size)
    for package in sorted(downloads.glob("*_iphone.tar.gz")):
        with tarfile.open(package) as archive:
            for entry in archive:
                path = PurePosixPath(entry.name)
                if path.suffix.lower() not in {".jpg", ".jpeg", ".png"} or path.parent.name != "images":
                    continue
                if (path.is_absolute() or ".." in path.parts or not entry.isfile()
                        or len(path.parts) != 6 or path.parts[0] != "room_datasets"
                        or path.parts[2] != "iphone" or path.parts[3] not in {"long_capture", "short_capture"}):
                    raise ValueError("unexpected public dataset layout")
                with archive.extractfile(entry) as source:
                    copy_member(source, datasets / "mushroom" / path, entry.size)
    seen = set()
    for directory in sorted(datasets.rglob("images")):
        # Only the recognized public reconstruction datasets, not arbitrary personal photos.
        relative = directory.relative_to(datasets)
        if relative.parts[0] not in {
            "db", "tandt", "mushroom", "bicycle", "bonsai", "counter", "garden", "kitchen", "room", "stump",
        }:
            continue
        files = sorted(p for p in directory.iterdir() if p.suffix.lower() in {".jpg", ".jpeg", ".png"})
        if len(files) < 2:
            continue
        digest = hashlib.sha256()
        for photo in files:
            if photo.is_symlink():
                raise ValueError("unexpected linked source photo")
            digest.update(photo.name.encode() + b"\0" + sha256_file(photo).encode() + b"\n")
        fingerprint = digest.hexdigest()
        if fingerprint in seen:
            continue
        seen.add(fingerprint)
        inventory.append({"kind": "images", "relative_path": str(relative), "sha256": fingerprint,
                          "image_count": len(files), "bytes": sum(p.stat().st_size for p in files),
                          "name": "stage4 " + " ".join(relative.parts[:-1])})
    settings = Settings(_env_file="/data/3dgs/3dgs_app/config/service.env")
    factory = create_session_factory(create_database_engine(settings))
    with factory() as session:
        for upload in session.scalars(select(Upload).where(Upload.status == "ready").order_by(Upload.created_at)):
            source = Path(upload.storage_path or "/nonexistent")
            if not source.is_file() or not upload.filename.lower().endswith((".mp4", ".mov", ".m4v")):
                continue
            fingerprint = sha256_file(source)
            if fingerprint in seen:
                continue
            seen.add(fingerprint)
            inventory.append({"kind": "video", "upload_id": upload.id, "sha256": fingerprint,
                              "source": str(source), "bytes": source.stat().st_size, "name": upload.filename})
    write_json(root / "stage4-corpus.json", {"schema": 1, "sources": inventory})
    print(json.dumps({"videos": sum(row["kind"] == "video" for row in inventory),
                      "image_collections": sum(row["kind"] == "images" for row in inventory),
                      "total_photos": sum(row.get("image_count", 0) for row in inventory)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
