"""Exercise Python SQLite / native COLMAP WAL handoff on the actual data volume."""
from contextlib import closing
import gc
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile


def check_handles(path):
    # Do not depend on cyclic GC to release a connection during verification.
    for fd in Path("/proc/self/fd").iterdir():
        try:
            target = os.readlink(fd)
        except FileNotFoundError:
            continue
        if target.startswith(str(path)):
            raise RuntimeError(f"SQLite handle held across native SfM handoff: {target}")


def verify(root):
    import numpy as np
    import pycolmap
    from ooosplat_plain_sfm_worker import verify_once, restore_names
    from ooosplat_sp_candidates import main_pairs
    from plain_performance import reuse_verified

    path = root / "learned.db"
    pairs = root / "pairs.txt"
    pairs.write_text("sp_a.jpg sp_b.jpg\n")
    camera = pycolmap.Camera.create_from_model_name(1, "SIMPLE_RADIAL", 80, 100, 80)
    with pycolmap.Database.open(path) as native:
        native.write_camera(camera, use_camera_id=True)
        for i, name in enumerate(("sp_a.jpg", "sp_b.jpg"), 1):
            native.write_image(pycolmap.Image(name=name, camera_id=1, image_id=i), use_image_id=True)
            native.write_keypoints(i, np.array([[40, 30], [42, 32]], dtype=np.float32))
        native.write_matches(1, 2, np.array([[0, 0], [1, 1]], dtype=np.uint32))

    with closing(sqlite3.connect(path)) as db:
        if db.execute("PRAGMA journal_mode=WAL").fetchone() != ("wal",):
            raise RuntimeError("SQLite WAL is unavailable on the deployment data volume")

    class Verifier:
        @staticmethod
        def verify_matches(*args, **kwargs):
            check_handles(path)
            pycolmap.verify_matches(*args, **kwargs)

    receipt = verify_once(path, pairs, camera, root, Verifier)
    check_handles(path)
    reuse_verified(path, receipt, 42)
    check_handles(path)
    restore_names(path, {"a.jpg": "sp_a.jpg", "b.jpg": "sp_b.jpg"})
    check_handles(path)
    main_pairs(path, {"a.jpg", "b.jpg"})
    check_handles(path)
    subprocess.run([sys.executable, "-B", "-c",
                    "import pycolmap,sys; db=pycolmap.Database.open(sys.argv[1]); db.close()",
                    str(path)], check=True, timeout=6)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        names = list(db.execute("SELECT name FROM images ORDER BY image_id"))
        if names != [("a.jpg",), ("b.jpg",)] or db.execute("PRAGMA quick_check").fetchone() != ("ok",):
            raise RuntimeError("SQLite audit failed after native SfM handoff")
    check_handles(path)


if __name__ == "__main__":
    if len(sys.argv) == 2:
        from ooosplat_plain_sfm import PYTHON

        # Use the same interpreter and loader configuration as the native worker.
        env = dict(os.environ, CUDA_VISIBLE_DEVICES="", OPENBLAS_NUM_THREADS="1")
        for key in ("LD_LIBRARY_PATH", "LD_PRELOAD"):
            env.pop(key, None)
        os.execve(PYTHON, [PYTHON, "-B", __file__, sys.argv[1], "--native"], env)
    if len(sys.argv) != 3 or sys.argv[2] != "--native":
        raise SystemExit("Usage: verify_sfm_sqlite.py DATA_ROOT")
    gc.disable()
    with tempfile.TemporaryDirectory(prefix="sfm-check-", dir=sys.argv[1]) as directory:
        verify(Path(directory).resolve())
    print("SfM SQLite handoff verified", flush=True)
