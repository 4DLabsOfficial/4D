import importlib
import io
import sqlite3
from contextlib import nullcontext
from pathlib import Path

import pytest


@pytest.fixture
def extraction(monkeypatch):
    monkeypatch.syspath_prepend(str(Path(__file__).parents[3] / "scripts"))
    module = importlib.import_module("ooosplat_extraction")
    monkeypatch.setattr(module, "gpu_sfm_slot", lambda env: nullcontext())
    monkeypatch.setattr(module.time, "sleep", lambda _: None)
    return module


def database(path, n=0):
    with sqlite3.connect(path) as db:
        db.executescript("CREATE TABLE IF NOT EXISTS images(image_id INTEGER PRIMARY KEY,name TEXT);"
            "CREATE TABLE IF NOT EXISTS keypoints(image_id INTEGER PRIMARY KEY,rows INTEGER);"
            "CREATE TABLE IF NOT EXISTS descriptors(image_id INTEGER PRIMARY KEY,rows INTEGER);")
        for i in range(n):
            db.execute("INSERT OR REPLACE INTO images VALUES (?,?)", (i, str(i)))
            db.execute("INSERT OR REPLACE INTO keypoints VALUES (?,?)", (i, 100))
            db.execute("INSERT OR REPLACE INTO descriptors VALUES (?,?)", (i, 100))


def run_fake(extraction, monkeypatch, tmp_path, outcomes):
    images = tmp_path / "images"
    images.mkdir()
    db = tmp_path / "database.db"
    calls = []
    class Process:
        def __init__(self, command, **kwargs):
            calls.append((command, kwargs))
            count, output, self.code = outcomes[len(calls) - 1]
            database(db, count)
            self.stdout = io.StringIO(output)
            self.stopped = False
        def terminate(self):
            self.stopped = True
        def kill(self):
            self.stopped = True
        def wait(self, **kw):
            return self.code
        def poll(self):
            return self.code
    monkeypatch.setattr(extraction.subprocess, "Popen", Process)
    command = ["pinned-colmap", "feature_extractor", "--database_path", str(db),
               "--image_path", str(images), "--FeatureExtraction.gpu_index", "0",
               "--FeatureExtraction.max_image_size", "1600", "--SiftExtraction.max_num_features", "8192"]
    return command, calls, db


def test_zero_exit_and_processed_counter_cannot_masquerade_as_success(extraction, monkeypatch, tmp_path):
    command, calls, _ = run_fake(extraction, monkeypatch, tmp_path, [(0, "Processed file [1200/1200]\n", 0)])
    with pytest.raises(RuntimeError, match="0 valid images"):
        extraction.extract(command, {"GPU": "2"})
    assert len(calls) == 1


def test_cuda_error_zero_exit_retries_clean_and_identical(extraction, monkeypatch, tmp_path):
    command, calls, db = run_fake(extraction, monkeypatch, tmp_path, [
        (7, "cudaSetDevice\n: out of memory\n", 0), (3, "Processed file [3/3]\n", 0)])
    result = extraction.extract(command, {"GPU": "2"})
    assert result == {"images": 3, "complete_feature_images": 3}  # No seven invalid rows leaked.
    assert len(calls) == 2 and calls[0] == calls[1]
    archived = list(tmp_path.glob("splatcapture-extraction-*/failed-1/database.db"))
    assert len(archived) == 1 and extraction.inventory(archived[0])["images"] == 7
    assert extraction.inventory(db)["images"] == 3


def test_preexisting_baseline_restored_before_retry(extraction, monkeypatch, tmp_path):
    command, calls, db = run_fake(extraction, monkeypatch, tmp_path, [
        (7, "an illegal memory access was encountered\n", 1), (3, "done\n", 0)])
    database(db, 2)
    assert extraction.extract(command, {"GPU": "1"})["images"] == 3
    assert len(calls) == 2


def test_genuine_cuda_fault_has_bounded_retries(extraction, monkeypatch, tmp_path):
    command, calls, _ = run_fake(extraction, monkeypatch, tmp_path, [(0, "out of memory\n", 0)] * 3)
    with pytest.raises(RuntimeError, match="CUDA failure=True"):
        extraction.extract(command, {"GPU": "2"})
    assert len(calls) == 3


def test_missing_descriptors_is_not_success(extraction, monkeypatch, tmp_path):
    command, calls, db = run_fake(extraction, monkeypatch, tmp_path, [(0, "done\n", 0)])
    database(db, 4)
    with sqlite3.connect(db) as conn:
        conn.execute("DELETE FROM descriptors")
    with pytest.raises(RuntimeError, match="0 valid images"):
        extraction.extract(command, {"GPU": "2"})


def test_valid_success_is_not_repeated(extraction, monkeypatch, tmp_path):
    command, calls, _ = run_fake(extraction, monkeypatch, tmp_path, [(3, "done\n", 0)])
    assert extraction.extract(command, {"GPU": "2"})["complete_feature_images"] == 3
    assert len(calls) == 1


def test_does_not_overwrite_symlink_database(extraction, tmp_path):
    images = tmp_path / "images"
    images.mkdir()
    original = tmp_path / "original.db"
    database(original, 2)
    link = tmp_path / "linked.db"
    link.symlink_to(original)
    with pytest.raises(ValueError, match="symbolic"):
        extraction.extract(["colmap", "feature_extractor", "--database_path", str(link),
                            "--image_path", str(images)], {"GPU": "2"})
    assert extraction.inventory(original)["images"] == 2
