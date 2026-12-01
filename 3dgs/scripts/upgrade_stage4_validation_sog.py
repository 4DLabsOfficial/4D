"""Audited validation-only export migration; preserves completed GPU algorithms.

Pause the validation coordinator (not its independent stage units), sync code,
then run once. Never operates on production or on an active GPU export.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import time
from pathlib import Path

from gsplat_service.stage4_policy import SIX_GPU_POOLS
from gsplat_service.stage4_process import SystemdStages, write_json
from gsplat_service.stage4_scheduler import SchedulerStore


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, required=True)
    args = parser.parse_args()
    root = args.root.resolve()
    if root.parent != Path("/data/axzt") or not root.name.startswith("3dgs_stage4_validation_"):
        raise SystemExit("only isolated validation roots may be migrated")
    state = subprocess.run(["systemctl", "--user", "is-active", "gsplat-stage4-validation-worker"],
                           check=False, capture_output=True)
    if state.returncode == 0:
        raise SystemExit("pause the validation coordinator first")
    stage_root = root / "stage4"
    store = SchedulerStore(stage_root / "queue.db", SIX_GPU_POOLS)
    processes = SystemdStages(stage_root / "attempts", stage_root / "gpu-locks")
    backup = stage_root / "sog-migration"
    backup.mkdir(mode=0o700, exist_ok=True)
    snapshot = store.snapshot()
    if not (backup / "before.json").exists():
        write_json(backup / "before.json", snapshot)
    for row in snapshot["stages"]:
        if row["stage"] != "publish" or row["status"] == "completed":
            continue
        if row["status"] not in {"waiting", "running"} or json.loads(row["gpus"] or "[]"):
            raise SystemExit("unexpected publication state; inspect manually")
        job_id = row["job_id"]
        plan_path = stage_root / "plans" / f"{job_id}.json"
        plan = json.loads(plan_path.read_text())
        if plan["schema_version"] >= 2 and any(
            s["job_id"] == job_id and s["stage"] == "compress" for s in snapshot["stages"]
        ):
            continue
        if row["status"] == "running":
            identity = json.loads(row["process_identity"])
            processes.cancel(identity)
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                observed = processes.inspect(identity)
                if observed.get("exited"):
                    break
                time.sleep(0.5)
            else:
                raise RuntimeError("CPU export child still alive; no plan mutation allowed")
        if not (backup / f"{job_id}.plan.json").exists():
            write_json(backup / f"{job_id}.plan.json", plan)
        sog = root / "jobs" / job_id / "output/model.sog"
        if sog.exists():
            sog.rename(sog.with_name("model.cpu-attempt.sog"))
        plan["schema_version"] = 2
        plan["environment"]["GSPLAT_SPLAT_TRANSFORM_GPU"] = "0"
        write_json(plan_path, plan)
        with store.transaction() as db:
            db.execute("""INSERT INTO stage_runs(job_id,stage,ordinal,pool,gpu_count,dependencies)
                          VALUES(?, 'compress',8,'render',1,'["render"]')""", (job_id,))
            db.execute("""UPDATE stage_runs SET status='waiting',ordinal=9,
                          dependencies='["compress"]',token=NULL,process_identity=NULL,
                          gpus=NULL,finished=NULL,error=NULL WHERE job_id=? AND stage='publish'""", (job_id,))
        write_json(backup / f"{job_id}.migrated.json", {
            "job_id": job_id, "training_preserved": True, "gpu_sog_stage_added": True,
        })
        print(f"Preserved reconstruction, scheduled leased GPU SOG: {job_id}")


if __name__ == "__main__":
    main()
