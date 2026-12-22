"""Opt-in, demand-driven Remoting consumer for one U1 host."""

from __future__ import annotations

import fcntl
import os
import threading
import time
from pathlib import Path

import httpx

from .phase_scheduling.offers import read_offer
from .rocketmq_bridge import JOB_ID, Bridge, InvalidMessage, RemotingBroker, parse_job


class Agent(Bridge):
    def __init__(self, config, broker, *, node, capacity, transport=None):
        if not isinstance(broker, RemotingBroker) or not JOB_ID.fullmatch(node):
            raise ValueError("The claim agent requires a stable node ID and Remoting")
        super().__init__(config, broker, transport=transport)
        self.node = node
        self.capacity = Path(capacity)
        self.serial = threading.Lock()
        self.state = threading.Lock()
        self.ticket = None
        self.last_poll = -1.0

    def available(self):
        offer = read_offer(self.capacity, self.node)
        if not offer["credits"]:
            return False
        local_jobs = set(offer["jobs"])
        # Includes accepted inputs downloading from OSS before U1 sees them.
        with self.store.open() as db:
            pending = sum(
                row["external_id"] not in local_jobs
                for row in db.execute(
                    """SELECT j.external_id FROM jobs j
                       LEFT JOIN cancellations c USING(id)
                       WHERE c.id IS NULL AND j.sent=0"""
                )
            )
        return offer["credits"] > pending and len(local_jobs) + pending < 8 * offer["cards"]

    def consume(self):
        if not self.serial.acquire(blocking=False):
            return
        try:
            now = time.monotonic()
            if now - self.last_poll < 0.5:
                return
            self.last_poll = now
            if not self.available():
                return
            with self.state:
                self.ticket = time.monotonic() + 5
            try:
                with httpx.Client(
                    transport=self.broker.transport, trust_env=False, timeout=10
                ) as client:
                    reply = client.post(
                        self.broker.endpoint + "/pull",
                        headers={"Authorization": "Bearer " + self.broker.token},
                    )
                    reply.raise_for_status()
                    if reply.status_code not in (200, 204):
                        raise InvalidMessage("Unexpected pull receipt")
            finally:
                with self.state:
                    self.ticket = None
        finally:
            self.serial.release()

    def accept_task(self, key, body):
        # The adapter must deliver at most one envelope per explicit poll.
        request, digest = parse_job(self.config, key, body)
        with self.state:
            if self.ticket is None or time.monotonic() >= self.ticket:
                raise InvalidMessage("No pending pull")
            self.ticket = None
        if not self.available():
            raise InvalidMessage("No remaining capacity")
        self.store.accept(request, digest)
        return request


def from_env(config, broker):
    node = os.environ["GSPLAT_AGENT_NODE"]
    path = Path(os.environ["GSPLAT_AGENT_CAPACITY_FILE"])
    if not path.is_absolute() or path.parent.stat().st_mode & 0o077:
        raise ValueError("Use a private local capacity file")
    agent = Agent(config, broker, node=node, capacity=path)
    # Keep the lock open for the lifetime of the service.
    lock = config.database.with_suffix(".agent.lock")
    agent.lock = lock.open("a")
    fcntl.flock(agent.lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return agent
