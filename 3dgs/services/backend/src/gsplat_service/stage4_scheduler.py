"""Durable, oldest-job-first stage scheduling with atomic gang GPU leases.

This is the scheduling core, not a Celery worker. The process supervisor must
hold matching OS GPU locks and verify process death before calling finish/reap.
GPU UUIDs are opaque keys; never infer availability from utilization==0.
"""

from __future__ import annotations

import json
import sqlite3
import time
import uuid
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from .stage4_policy import EXCLUDED_GPU_KEYS


@dataclass(frozen=True)
class StageSpec:
    name: str
    pool: str
    gpu_count: int
    depends_on: tuple[str, ...] = ()
    min_gpu_count: int | None = None


# SfM is split at resource boundaries. Matching waits for seed intrinsics.
SCENE_STAGES = (
    StageSpec("prepare", "cpu", 0),
    StageSpec("worldmirror", "worldmirror", 2, ("prepare",)),
    StageSpec("features", "sfm", 2, ("prepare",), min_gpu_count=1),
    StageSpec("matching", "sfm", 2, ("worldmirror", "features"), min_gpu_count=1),
    StageSpec("mapping", "sfm", 1, ("matching",)),
    StageSpec("training", "gsplat", 4, ("mapping",)),
    StageSpec("merge", "cpu", 0, ("training",)),
    StageSpec("render", "render", 1, ("merge",)),
    StageSpec("compress", "render", 1, ("render",)),
    StageSpec("publish", "io", 0, ("compress",)),
)

STAGE5_STAGES = tuple(
    StageSpec("worldmirror", "worldmirror", 1, ("prepare",))
    if stage.name == "worldmirror" else stage
    for stage in SCENE_STAGES
)


class SchedulerStore:
    def __init__(
        self, path: Path, pools: dict[str, tuple[str, ...]], max_cpu: int = 2, max_io: int = 2,
        excluded_gpus: frozenset[str] = frozenset(),
    ):
        self.path = path
        self.pools = pools
        self.excluded_gpus = excluded_gpus | EXCLUDED_GPU_KEYS
        self.limits = {"cpu": max_cpu, "io": max_io}
        base = [gpu for pool, gpus in pools.items() if pool != "render" for gpu in gpus]
        ownership: dict[str, set[str]] = {}
        for pool, gpus in pools.items():
            if len(set(gpus)) != len(gpus):
                raise ValueError("duplicate device inside a GPU pool")
            if pool != "render":
                for gpu in gpus:
                    ownership.setdefault(gpu, set()).add(pool)
        if any(len(owners) > 1 and not owners <= {"worldmirror", "sfm"}
               for owners in ownership.values()):
            raise ValueError("only WorldMirror and SfM may share an upstream pool")
        if not set(pools.get("render", ())) <= set(base):
            raise ValueError("render pool must borrow from managed GPUs only")
        path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db:
            db.executescript("""
                PRAGMA journal_mode=WAL;
                CREATE TABLE IF NOT EXISTS queue_jobs (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    job_id TEXT NOT NULL UNIQUE, created REAL NOT NULL,
                    cancel_requested INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS stage_runs (
                    job_id TEXT NOT NULL, stage TEXT NOT NULL, ordinal INTEGER NOT NULL,
                    pool TEXT NOT NULL, gpu_count INTEGER NOT NULL, dependencies TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'waiting', attempt INTEGER NOT NULL DEFAULT 0,
                    token TEXT, gpus TEXT, started REAL, finished REAL, heartbeat REAL,
                    process_identity TEXT, output_manifest TEXT, error TEXT,
                    PRIMARY KEY(job_id,stage)
                );
                CREATE TABLE IF NOT EXISTS gpu_leases (
                    gpu TEXT PRIMARY KEY, job_id TEXT NOT NULL, stage TEXT NOT NULL,
                    token TEXT NOT NULL
                );
            """)
            columns = {r[1] for r in db.execute("PRAGMA table_info(stage_runs)")}
            if "min_gpu_count" not in columns:
                db.execute("ALTER TABLE stage_runs ADD COLUMN min_gpu_count INTEGER")
            db.commit()

    def connect(self):
        db = sqlite3.connect(self.path, timeout=30)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA busy_timeout=30000")
        return db

    @contextmanager
    def transaction(self):
        db = self.connect()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except BaseException:
            db.rollback()
            raise
        finally:
            db.close()

    def submit(self, job_id: str, stages=SCENE_STAGES, *, queue_sequence: int | None = None):
        if queue_sequence is not None and queue_sequence < 1:
            raise ValueError("queue sequence must be positive")
        seen = set()
        for stage in stages:
            if stage.name in seen or not set(stage.depends_on) <= seen:
                raise ValueError("stages must form an ordered acyclic graph")
            if stage.gpu_count < 0:
                raise ValueError("invalid GPU count")
            if stage.min_gpu_count is not None and not 1 <= stage.min_gpu_count <= stage.gpu_count:
                raise ValueError("invalid elastic GPU range")
            if stage.gpu_count > len(self.pools.get(stage.pool, ())):
                raise ValueError(f"pool cannot fulfill stage {stage.name}")
            if not stage.gpu_count and stage.pool not in self.limits:
                raise ValueError("zero-GPU stages require cpu/io pool")
            seen.add(stage.name)
        with self.transaction() as db:
            existing = db.execute(
                "SELECT sequence FROM queue_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if existing:
                if queue_sequence is not None and existing[0] != queue_sequence:
                    raise ValueError("job acceptance sequence cannot change")
                return existing[0]
            cursor = db.execute(
                "INSERT INTO queue_jobs(sequence,job_id,created) VALUES(?,?,?)",
                (queue_sequence, job_id, time.time()),
            )
            for ordinal, stage in enumerate(stages):
                db.execute(
                    """INSERT INTO stage_runs
                        (job_id,stage,ordinal,pool,gpu_count,dependencies,min_gpu_count)
                              VALUES(?,?,?,?,?,?,?)""",
                    (
                        job_id,
                        stage.name,
                        ordinal,
                        stage.pool,
                        stage.gpu_count,
                        json.dumps(stage.depends_on),
                        stage.min_gpu_count,
                    ),
                )
            return cursor.lastrowid

    def claim(self, unavailable: set[str] | None = None, blocked_runs: set[tuple] | None = None):
        """Atomically claim one ready stage, honoring older blocked gang requests.

        unavailable must include devices with foreign processes or insufficient
        headroom. A blocked older stage reserves intent, not partial leases.
        """
        with self.transaction() as db:
            leased = {r[0] for r in db.execute("SELECT gpu FROM gpu_leases")}
            unavailable = leased | self.excluded_gpus | (unavailable or set())
            # Reserve against younger jobs, not independent work from the same
            # oldest job. E.g. WM needs both 4/5, but its feature extraction can
            # use free GPU4 while an older mapping stage still owns GPU5.
            reserved: dict[str, str] = {}
            rows = db.execute("""SELECT s.*,j.sequence FROM stage_runs s JOIN queue_jobs j
                ON j.job_id=s.job_id WHERE j.cancel_requested=0 AND s.status='waiting'
                ORDER BY j.sequence,s.ordinal""").fetchall()
            for row in rows:
                if (row["job_id"], row["stage"]) in (blocked_runs or set()):
                    continue
                stages = {
                    r[0]: r[1]
                    for r in db.execute(
                        "SELECT stage,status FROM stage_runs WHERE job_id=?", (row["job_id"],)
                    )
                }
                if any(stages.get(dep) != "completed" for dep in json.loads(row["dependencies"])):
                    continue
                pool = row["pool"]
                count = row["gpu_count"]
                candidates = self.pools.get(pool, ())
                free = [gpu for gpu in candidates if gpu not in unavailable
                        and reserved.get(gpu, row["job_id"]) == row["job_id"]]
                required = row["min_gpu_count"] or count
                if count and len(free) < required:
                    for gpu in candidates:
                        reserved.setdefault(gpu, row["job_id"])
                    continue
                if count:
                    count = min(count, len(free))
                if not count:
                    running = db.execute(
                        """SELECT count(*) FROM stage_runs
                        WHERE pool=? AND status IN ('running','suspect')""",
                        (pool,),
                    ).fetchone()[0]
                    if running >= self.limits[pool]:
                        continue
                allocated = free[:count]
                token = uuid.uuid4().hex
                now = time.time()
                db.execute(
                    """UPDATE stage_runs SET status='running',attempt=attempt+1,token=?,
                    gpus=?,started=?,heartbeat=?,finished=NULL,error=NULL
                    WHERE job_id=? AND stage=?""",
                    (token, json.dumps(allocated), now, now, row["job_id"], row["stage"]),
                )
                for gpu in allocated:
                    db.execute(
                        "INSERT INTO gpu_leases VALUES(?,?,?,?)",
                        (gpu, row["job_id"], row["stage"], token),
                    )
                return dict(
                    job_id=row["job_id"],
                    stage=row["stage"],
                    token=token,
                    attempt=row["attempt"] + 1,
                    gpus=allocated,
                    sequence=row["sequence"],
                )
        return None

    def heartbeat(self, job_id, stage, token, process_identity=None):
        with self.transaction() as db:
            changed = db.execute(
                """UPDATE stage_runs SET heartbeat=?,process_identity=
                COALESCE(?,process_identity) WHERE job_id=? AND stage=? AND token=?
                AND status='running'""",
                (
                    time.time(),
                    json.dumps(process_identity) if process_identity is not None else None,
                    job_id,
                    stage,
                    token,
                ),
            ).rowcount
            return bool(changed)

    def mark_stale(self, before: float):
        # Deliberately keep leases. Only the supervisor can establish process death.
        with self.transaction() as db:
            return db.execute(
                """UPDATE stage_runs SET status='suspect'
                WHERE status='running' AND heartbeat<?""",
                (before,),
            ).rowcount

    def finish(
        self,
        job_id,
        stage,
        token,
        *,
        process_exited: bool,
        output_manifest: dict | None = None,
        error: str | None = None,
    ):
        if not process_exited:
            raise ValueError("cannot release GPU leases before process exit is verified")
        with self.transaction() as db:
            row = db.execute(
                "SELECT * FROM stage_runs WHERE job_id=? AND stage=?", (job_id, stage)
            ).fetchone()
            if not row or row["token"] != token or row["status"] not in ("running", "suspect"):
                return False  # Late/duplicate attempt must not alter a new generation.
            cancelled = db.execute(
                "SELECT cancel_requested FROM queue_jobs WHERE job_id=?", (job_id,)
            ).fetchone()[0]
            status = "cancelled" if cancelled else "failed" if error else "completed"
            if status == "completed" and output_manifest is None:
                raise ValueError("successful stage requires a validated output manifest")
            db.execute(
                """UPDATE stage_runs SET status=?,finished=?,output_manifest=?,error=?
                WHERE job_id=? AND stage=? AND token=?""",
                (
                    status,
                    time.time(),
                    json.dumps(output_manifest) if output_manifest is not None else None,
                    error,
                    job_id,
                    stage,
                    token,
                ),
            )
            db.execute("DELETE FROM gpu_leases WHERE token=?", (token,))
            return True

    def cancel(self, job_id):
        with self.transaction() as db:
            db.execute("UPDATE queue_jobs SET cancel_requested=1 WHERE job_id=?", (job_id,))
            db.execute(
                """UPDATE stage_runs SET status='cancelled',finished=?
                WHERE job_id=? AND status='waiting'""",
                (time.time(), job_id),
            )
            # Running children still hold leases until supervisor acknowledges exit.

    def retry(self, job_id, stage):
        with self.transaction() as db:
            cancelled = db.execute(
                "SELECT cancel_requested FROM queue_jobs WHERE job_id=?", (job_id,)
            ).fetchone()
            if not cancelled or cancelled[0]:
                return False
            return bool(
                db.execute(
                    """UPDATE stage_runs SET status='waiting',token=NULL,
                process_identity=NULL WHERE job_id=? AND stage=? AND status='failed'""",
                    (job_id, stage),
                ).rowcount
            )

    def snapshot(self):
        with closing(self.connect()) as db:
            return {
                "jobs": [dict(r) for r in db.execute("SELECT * FROM queue_jobs ORDER BY sequence")],
                "stages": [dict(r) for r in db.execute("SELECT * FROM stage_runs")],
                "leases": [dict(r) for r in db.execute("SELECT * FROM gpu_leases")],
            }
