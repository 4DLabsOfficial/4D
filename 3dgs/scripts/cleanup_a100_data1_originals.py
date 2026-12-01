"""Delete only validated old migration snapshots; migrated live data is retained.

Run as root with --apply after verify_a100_data1.py has written verification.json.
Default mode reports the exact old copies to remove without deleting anything.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
from pathlib import Path

BACKUP = Path("/data/axzt/.data1-original-20260928")
TARGET = Path("/data1/axzt")
REPORT = TARGET / "migration_20260928"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    verification = json.loads((REPORT / "verification.json").read_text())
    assert verification["data_root"] == str(TARGET / "3dgs_app")
    assert verification["variant"] == "stage5"
    assert verification["health"]["status"] == "ok"
    assert verification["public_health"]["status"] == "ok"
    assert verification["new_tus_upload"]["stored_on_data1"] is True
    expected_kinds = {"source_ply", "mobile_sog", "preview_video"}
    assert set(verification["verified_existing_artifacts"]) == expected_kinds
    assert verification["public_artifact_range_status"] == dict.fromkeys(expected_kinds, 206)
    for name in ("gsplat-postgres", "gsplat-redis"):
        assert verification["database_container_storage"][name]["on_data1"] is True
    assert BACKUP.is_dir() and not BACKUP.is_symlink()
    assert BACKUP.resolve() == BACKUP
    assert BACKUP.stat().st_dev == Path("/data").stat().st_dev
    assert TARGET.stat().st_dev == Path("/data1").stat().st_dev
    assert BACKUP.stat().st_dev != TARGET.stat().st_dev

    asset_script = Path(__file__).with_name("precopy_a100_data1_assets.sh")
    assets = subprocess.check_output(["bash", str(asset_script), "--list"], text=True).splitlines()
    assert len(assets) == 18 and len(set(assets)) == 18
    relatives = ["3dgs_app", *assets]
    allowed_top_level = {Path(relative).parts[0] for relative in relatives}
    assert {p.name for p in BACKUP.iterdir()} == allowed_top_level
    for parent in ("models", ".cache"):
        allowed = {Path(relative).parts[1] for relative in relatives
                   if Path(relative).parts[0] == parent}
        assert {p.name for p in (BACKUP / parent).iterdir()} == allowed

    paths = []
    for relative in relatives:
        old = BACKUP / relative
        live = TARGET / relative
        alias = Path("/data/axzt") / relative
        assert old.is_dir() and not old.is_symlink()
        assert old.resolve() == old and old.is_relative_to(BACKUP)
        assert old.stat().st_dev == BACKUP.stat().st_dev
        assert live.is_dir() and live.resolve() == live
        assert live.stat().st_dev == TARGET.stat().st_dev
        assert alias.is_symlink() and alias.resolve() == live
        paths.append(old)

    result = {"apply": args.apply, "removed": [], "targets": [str(p) for p in paths]}
    if args.apply:
        # shutil.rmtree does not follow child symlinks. All exact root targets
        # have been validated first; neither /data nor the live roots are removed.
        for path in paths:
            shutil.rmtree(path)
            result["removed"].append(str(path))
        (BACKUP / "models").rmdir()
        (BACKUP / ".cache").rmdir()
        BACKUP.rmdir()
        (REPORT / "cleanup.json").write_text(json.dumps(result, indent=2) + "\n")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
