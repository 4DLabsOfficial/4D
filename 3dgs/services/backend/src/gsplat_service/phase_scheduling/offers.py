"""Private U1-to-agent heartbeat. No scheduler credentials or source URLs."""

import json
import logging
import math
import os
import shutil
import tempfile
import time
from pathlib import Path

from .adaptive import estimates
from .hardware import GPU_STAGES, U1_COUNTS
from .host import HostMeter
from .policy import PROFILES, Load, capacity

LOG = logging.getLogger(__name__)
MAX_AGE = 6.0


class Offers:
    """Estimate *additional* work only; U1 still grants every actual phase."""

    def __init__(self, path, layout, data_root):
        self.path = Path(path)
        if not self.path.is_absolute() or self.path.parent.stat().st_mode & 0o077:
            raise ValueError("Use an absolute capacity path in a private directory")
        self.host = layout.host
        self.devices = layout.inventory.devices
        self.meter = HostMeter(tuple(layout.workers), self.host)
        self.root = data_root
        self.prepare = estimates(self.host)["prepare"]

    def emit(self, emit, *args):
        try:
            emit(*args)
        except Exception as error:
            # Never stop in-flight work because the admission feed went down.
            LOG.warning("Agent capacity unavailable: %s", type(error).__name__)
            # The last successful record expires even if the disk is unavailable.

    def _write(self, cores, ram, boards, jobs, preparing):
        # A phase need not occupy a card for the lifetime of a video.
        disk = shutil.disk_usage(self.root).free / 2**30
        credits = max(
            0,
            min(
                boards,
                self.host.preparations - preparing,
                int(cores / self.prepare),
                int((ram - self.host.ram_floor) / 4),
                int((disk - 100) / 8),
                8 * len(self.devices) - len(jobs),
            ),
        )
        snapshot = dict(
            at=time.time(),
            node=os.environ["GSPLAT_AGENT_NODE"],
            credits=credits,
            jobs=sorted(jobs),
            cards=len(self.devices),
        )
        with tempfile.NamedTemporaryFile(mode="w", dir=self.path.parent, delete=False) as file:
            json.dump(snapshot, file)
        try:
            os.replace(file.name, self.path)
        finally:
            Path(file.name).unlink(missing_ok=True)

    def idle(self, smi, draining):
        # No CUPTI sessions exist between batches. Only bootstrap a single job
        # on an idle, identified GPU without another compute process.
        now = time.monotonic()
        busy, ram = self.meter.read(now)
        cores = 0 if busy is None else self.host.cores * (0.90 - busy / 100)
        ids = [str(d.index) for d in self.devices]
        info = smi(ids, "--query-gpu=index,uuid,memory.free,utilization.gpu")
        occupied = {r[0] for r in smi(ids, "--query-compute-apps=gpu_uuid")}
        free = {
            (idx, uid): int(mib)
            for idx, uid, mib, util in info
            if uid not in occupied and int(util) == 0
        }
        # A fresh batch must have room for the largest ordinary GPU stage.
        peak = max(PROFILES[role].mib for role in GPU_STAGES)
        ready = not draining and any(
            free.get((str(d.index), d.uuid), 0) >= peak + d.guard_mib for d in self.devices
        )
        self._write(cores, ram, int(ready), {}, 0)

    def active(self, cards, jobs, active, waiting, preparing, policy, budget, draining, plan):
        boards = 0
        now = time.monotonic()
        for gpu, card in cards.items():
            if card.get("blocked") or card["fault"] or not 0 <= now - card["sampled_at"] <= 3:
                continue
            device = plan.node.gpu_budgets[int(gpu)]
            loads = [
                Load(
                    t["role"],
                    now - t["begin"],
                    card["observed"].get(t["job"], 0),
                    device.mib[t["role"]],
                )
                for t in active.values()
                if t["gpu"] == gpu
            ]
            room = capacity(card["total"], card["free"], card["admission_sm"], loads)
            role = "native_sift_extraction"
            if (
                room
                and device.supports(role)
                and room.fits(
                    role, single=False, required_mib=device.mib[role] + device.card.guard_mib
                )
            ):
                boards += 1
        # Never grow a backlog of videos waiting for their first preparation.
        queued = sum(t["role"] == "prepare" for t in waiting.values())
        cores = policy["free"] if policy["ready"] and not draining and not queued else 0
        self._write(cores, budget["free_gib"], boards, jobs, len(preparing))


def read_offer(path, node):
    data = Path(path).read_bytes()
    if len(data) > 65536:
        raise ValueError("Invalid capacity record")
    offer = json.loads(data)
    age = time.time() - offer["at"]
    if not (
        math.isfinite(age)
        and 0 <= age <= MAX_AGE
        and offer["node"] == node
        and type(offer["cards"]) is int
        and offer["cards"] in U1_COUNTS
        and type(offer["credits"]) is int
        and 0 <= offer["credits"] <= offer["cards"]
        and isinstance(offer["jobs"], list)
        and all(isinstance(j, str) for j in offer["jobs"])
    ):
        raise ValueError("Stale or mismatched U1 capacity record")
    return offer
