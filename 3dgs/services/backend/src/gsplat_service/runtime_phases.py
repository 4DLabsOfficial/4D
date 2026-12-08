"""Durable native phase spans; independent of the CLI's lossy log forwarding."""
from __future__ import annotations

import os
import sqlite3
import sys
import time
import uuid
from contextlib import contextmanager

from .processing_phases import PHASES
from .runtime_resources import process_start


class PhaseRecorder:
    def __init__(self, environment=None):
        self.environment = os.environ if environment is None else environment
        self.database = self.environment.get("SPLAT_RUNTIME_TIMING_DB")
        self.job = self.environment.get("JOB_ID")
        self.token = None

    def switch(self, phase):
        if phase is not None and phase not in PHASES:
            raise ValueError("unknown measured native phase")
        self.close()
        if phase is None or not self.database or not self.job:
            return
        token = uuid.uuid4().hex
        try:
            with sqlite3.connect(self.database, timeout=20) as db:
                db.execute("BEGIN IMMEDIATE")
                db.execute(
                    "CREATE TABLE IF NOT EXISTS runtime_phases (token TEXT PRIMARY KEY, "
                    "job_id TEXT NOT NULL, phase TEXT NOT NULL, started REAL NOT NULL, "
                    "finished REAL, owner_pid INTEGER, owner_start TEXT)"
                )
                db.execute("CREATE INDEX IF NOT EXISTS runtime_phases_job ON runtime_phases(job_id)")
                db.execute("INSERT INTO runtime_phases VALUES (?,?,?,?,NULL,?,?)",
                           (token, self.job, phase, time.time(), os.getpid(), process_start(os.getpid())))
            self.token = token
        except (OSError, sqlite3.Error):
            print("[SplatCapture timing] native phase record unavailable", file=sys.stderr, flush=True)

    def close(self):
        if self.token is None:
            return
        token, self.token = self.token, None
        try:
            with sqlite3.connect(self.database, timeout=20) as db:
                db.execute("UPDATE runtime_phases SET finished=? WHERE token=? AND job_id=? AND finished IS NULL",
                           (time.time(), token, self.job))
        except (OSError, sqlite3.Error):
            print("[SplatCapture timing] native phase ending unavailable", file=sys.stderr, flush=True)


@contextmanager
def measure(phase, environment=None):
    recorder = PhaseRecorder(environment)
    recorder.switch(phase)
    try:
        yield
    finally:
        recorder.close()
