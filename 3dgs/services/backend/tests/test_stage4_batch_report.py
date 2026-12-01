import importlib.util
import json
import sqlite3
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "scripts" / "stage4_batch_report.py"
spec = importlib.util.spec_from_file_location("stage4_batch_report", SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture_files(tmp_path, job_id="a" * 32):
    queue = tmp_path / "queue.db"
    with sqlite3.connect(queue) as db:
        db.executescript("""
            CREATE TABLE queue_jobs(job_id TEXT, sequence INTEGER, created REAL);
            CREATE TABLE stage_runs(job_id TEXT,stage TEXT,dependencies TEXT,status TEXT,
                attempt INTEGER,gpus TEXT,started REAL,finished REAL,ordinal INTEGER);
        """)
        db.execute("INSERT INTO queue_jobs VALUES(?,1,100)", (job_id,))
        db.execute(
            "INSERT INTO stage_runs VALUES(?, 'prepare','[]','completed',1,'[]',110,120,0)",
            (job_id,),
        )
        db.execute(
            "INSERT INTO stage_runs VALUES(?, 'worldmirror','[\"prepare\"]','completed',"
            "1,'[\"4\",\"5\"]',125,150,1)", (job_id,),
        )
    status = tmp_path / "status.json"
    status.write_text(json.dumps({"updated": 180, "jobs": [{
        "id": job_id, "source": "scene.mp4", "input_kind": "video", "status": "completed",
        "stage": "completed", "progress": 100, "created_at": "1970-01-01T00:01:40Z",
        "completed_at": "1970-01-01T00:03:00Z", "artifacts": [{
            "id": "model", "kind": "model", "filename": "model.ply", "size_bytes": 1048576,
            "download_url": "https://private/?token=SECRET", "sha256": "0" * 64,
        }], "error_message": "SECRET not to publish",
    }]}))
    jobs = tmp_path / "jobs"
    jobs.mkdir()
    return status, queue, jobs


def test_report_read_only_timings_and_secret_allowlist(tmp_path):
    status, queue, jobs = fixture_files(tmp_path)
    job_root = jobs / ("a" * 32)
    job_root.mkdir()
    (job_root / "summary.json").write_text(json.dumps({
        "registered_images": 30, "candidate_images": 32,
        "validation": {"psnr": 28.5, "ssim": .9}, "private_token": "SECRET",
    }))
    before = queue.read_bytes()
    report = module.collect(status, queue, jobs)
    assert queue.read_bytes() == before
    row = report["jobs"][0]
    assert row["api_wall_seconds"] == 80
    assert [s["ready_wait_seconds"] for s in row["stages"]] == [10, 5]
    assert [s["execution_seconds"] for s in row["stages"]] == [10, 25]
    assert row["summary"]["metrics"]["lpips"] is None
    assert "SECRET" not in json.dumps(report)
    module.write_report(report, tmp_path / "report")
    assert "28.5" in (tmp_path / "report/report.csv").read_text()


def test_missing_summary_is_not_zero_metrics(tmp_path):
    args = fixture_files(tmp_path)
    report = module.collect(*args)
    assert report["jobs"][0]["summary"]["metrics"]["psnr"] is None


def test_reject_workspace_symlink(tmp_path):
    status, queue, jobs = fixture_files(tmp_path)
    (jobs / ("a" * 32)).symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="escapes"):
        module.collect(status, queue, jobs)


def test_watch_never_submits_and_exits_after_terminal_snapshot(tmp_path, monkeypatch):
    status, queue, jobs = fixture_files(tmp_path)
    audit = tmp_path / "batch.json"
    audit.write_text(json.dumps({"submissions": [{"job_id": "a" * 32}]}))
    corpus = tmp_path / "corpus.json"
    corpus.write_text("{}")
    moved = tmp_path / "batch-status.json"
    status.rename(moved)
    calls = []
    monkeypatch.setattr(module.subprocess, "run", lambda command, **kw: calls.append(command))
    monkeypatch.setattr(module.sys, "argv", [
        "report", "--watch", "--status", str(moved), "--queue", str(queue),
        "--jobs-root", str(jobs), "--output", str(tmp_path / "report"),
        "--audit", str(audit), "--corpus", str(corpus),
    ])
    module.main()
    assert len(calls) == 1
    assert "--submit" not in calls[0]
