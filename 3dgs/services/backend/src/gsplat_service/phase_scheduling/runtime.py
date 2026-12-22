"""Run queued production work or an isolated pressure cohort through one U1 loop."""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import re
import select
import shutil
import socket
import struct
import subprocess as sp
import sys
import threading
import time
import uuid
from contextlib import ExitStack
from dataclasses import asdict
from itertools import count
from pathlib import Path
from tempfile import TemporaryDirectory

from ..database import create_database_engine, create_session_factory
from ..models import Job
from ..ooosplat_experiment import ExperimentQueue, experiment_settings, online_busy, queue_directory
from ..ooosplat_pool import TERMINAL, mark_interrupted
from ..publication_cleanup import sweep
from .adaptive import estimates
from .dispatch import Dispatch
from .hardware import DEFAULT_ALLOWED, VIDEO_STAGES
from .meter import Meter
from .offers import Offers
from .preflight import check_host
from .process_accounting import account
from .resource_v1 import PERIOD, VERSION, Sampler
from .telemetry import Counter


def lock(stack, path):
    file = stack.enter_context(path.open("a"))
    fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def cgroup(pid):
    return (Path("/proc") / str(pid) / "cgroup").read_text().split("::", 1)[1].strip()


def job_status(factory, job):
    with factory() as db:
        item = db.get(Job, job)
        return item.status if item else "cancelled"


def eligible(queue, factory, live):
    for row in queue.pending():
        job = row["job_id"]
        if job not in live and re.fullmatch("[0-9a-f]{32}", job):
            state = job_status(factory, job)
            if state == "queued":
                yield job
            elif state not in TERMINAL:
                mark_interrupted(factory, queue, job, "Worker exited without publication")


def reader(card, tracker, trace, stop):
    try:
        with socket.socket(socket.AF_UNIX) as client:
            client.settimeout(10)
            client.connect(f"/run/3dgs-u1-sm-{card}.sock")
            with client.makefile("r") as lines, trace.open("a", buffering=1) as output:
                for line in lines:
                    if stop.is_set():
                        break
                    now = time.monotonic()
                    error = tracker.ingest(line, now)
                    print(
                        json.dumps(dict(received=now, line=line.strip()[:160], error=error)),
                        file=output,
                    )
    finally:
        tracker.close()


def smi(gpus, query):
    output = sp.check_output(
        ["nvidia-smi", "-i", ",".join(gpus), query, "--format=csv,noheader,nounits"],
        text=True,
        timeout=6,
    )
    return [s.split(", ") for s in output.splitlines() if s]


def observed(cards, jobs, roots_on_disk, group):
    gpus = list(cards)
    cg = Path("/sys/fs/cgroup") / group.lstrip("/")
    byid = {v["uuid"]: g for g, v in cards.items()}
    roots = {p.pid: name for name, p in jobs.items() if p.returncode is None}
    apps = smi(gpus, "--query-compute-apps=gpu_uuid,pid,used_memory")
    pending_owners = {}
    containers = set()
    for uid, pid, mib in apps:
        g = byid[uid]
        try:
            scope = cgroup(pid)
        except (FileNotFoundError, ProcessLookupError):
            continue
        except PermissionError:
            scope = group if pid in (cg / "cgroup.procs").read_text().split() else ""
        if scope == group:
            account(cards[g], pid, mib, roots)
            continue
        ids = re.findall("[0-9a-f]{64}", scope) if "docker" in scope else []
        owner = ids[0] if ids else None
        pending_owners[uid, pid] = owner
        if owner:
            containers.add(owner)
    allowed = set()
    if containers:
        report = sp.run(
            [
                "sudo",
                "-n",
                "docker",
                "inspect",
                "-f",
                "{{.Id}} {{json .Mounts}}",
                *sorted(containers),
            ],
            text=True,
            capture_output=True,
            timeout=6,
        )
        for row in report.stdout.splitlines():
            ident, _, mounts = row.partition(" ")
            if ident in containers and any(
                any(Path(m["Source"]).is_relative_to(root) for root in roots_on_disk)
                for m in json.loads(mounts)
                if m.get("Source")
            ):
                allowed.add(ident)
    unverified = {key for key, val in pending_owners.items() if val not in allowed}
    if unverified:
        verified = unverified.intersection(
            map(tuple, smi(gpus, "--query-compute-apps=gpu_uuid,pid"))
        )
        for uid, _ in verified:
            cards[byid[uid]]["blocked"] = True


def run_batch(
    repo, settings, factory, queue, devices, out, stack, control, inputs=None, offers=None
):
    benchmark = bool(inputs)
    group = cgroup("self")
    cg = Path("/sys/fs/cgroup") / group.lstrip("/")
    sampler = Sampler(cg)
    layout = check_host(
        "U1",
        devices,
        allowed=tuple(
            map(
                int,
                os.getenv("SPLAT_PHASE_ALLOWED", ",".join(map(str, DEFAULT_ALLOWED))).split(","),
            )
        ),
    )
    affinity = os.sched_getaffinity(0)
    stack.callback(os.sched_setaffinity, 0, affinity)
    os.sched_setaffinity(0, set(layout.monitors))
    plan = Dispatch(layout)
    gpus = list(map(str, devices))
    inventory = {str(card.index): card.uuid for card in layout.inventory.devices}
    for g in gpus:
        lock(stack, settings.data_root / "stage5/gpu-locks" / f"gpu-{g}.lock")
    if benchmark and (has_work(factory) or smi(gpus, "--query-compute-apps=pid")):
        raise RuntimeError("Production queue or board busy")
    out.mkdir(mode=0o700, parents=True, exist_ok=False)
    sock = stack.enter_context(socket.socket(socket.AF_UNIX))
    sock.bind(control)
    sock.listen(128)
    tickets = count(1)
    events = stack.enter_context((out / "events.jsonl").open("x", buffering=1))
    stats = stack.enter_context((out / "resources.jsonl").open("x", buffering=1))
    history, readers, active, waiting, preparing, jobs, finished = {}, {}, {}, {}, {}, {}, {}
    stop = threading.Event()
    stack.callback(stop.set)

    def log(kind, **data):
        print(json.dumps(dict(at=time.time(), event=kind, **data)), file=events)

    def sensors(g):
        history[g] = Counter(time.monotonic())
        readers[g] = threading.Thread(
            target=reader, args=(g, history[g], out / f"sm-{g}.jsonl", stop), daemon=True
        )
        readers[g].start()

    def snapshot():
        sampled_at = time.monotonic()
        data = {
            g: dict(
                uuid=uid,
                total=int(total),
                free=int(free),
                util=int(util),
                watts=float(watts),
                sampled_at=sampled_at,
                observed={},
            )
            for g, uid, total, free, util, watts in smi(
                gpus, "--query-gpu=index,uuid,memory.total,memory.free,utilization.gpu,power.draw"
            )
        }
        if {g: d["uuid"] for g, d in data.items()} != inventory:
            raise RuntimeError("GPU inventory changed")
        observed(
            data,
            jobs,
            [out / name if benchmark else settings.jobs_dir / name for name in jobs],
            group,
        )
        for g, d in data.items():
            if (
                g not in readers
                or not readers[g].is_alive()
                and time.monotonic() - history[g].last_line > 8
            ):
                sensors(g)
            d.update(history[g].snapshot(time.monotonic()))
        return data

    def enqueue(key, name, role, pid):
        task = dict(job=name, role=role, pid=pid, ticket=next(tickets), queued_at=time.monotonic())
        plan.submit(task)
        waiting[key] = task
        log("queue", **task)

    def release(task):
        plan.release(task)
        log("release", **task, elapsed=time.monotonic() - task["begin"])

    def drop(conn):
        if conn in active:
            release(active.pop(conn))
        elif conn in waiting:
            plan.cancel(waiting.pop(conn))
        conn.close()

    def arrivals():
        clients = [c for c in waiting if not isinstance(c, str)]
        for conn in select.select([sock, *active, *clients], [], [], 0.12)[0]:
            if conn != sock:
                try:
                    reply = conn.recv(1)
                    if conn in active and reply == b"E":
                        release(active.pop(conn))
                        conn.sendall(b"K")
                except OSError:
                    pass
                finally:
                    drop(conn)
                continue
            c, _ = sock.accept()
            try:
                c.settimeout(5)
                peer, uid, _ = struct.unpack(
                    "3i", c.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
                )
                with c.makefile("rb") as incoming:
                    name, role, pid = json.loads(incoming.readline(256))
                if (
                    pid != peer
                    or uid != os.getuid()
                    or cgroup(pid) != group
                    or name not in jobs
                    or role not in VIDEO_STAGES[1:]
                    or name in finished
                ):
                    raise ValueError("Unverified phase client")
                if name in preparing:
                    release(preparing.pop(name))
                enqueue(c, name, role, pid)
            except (OSError, ValueError, TypeError):
                c.close()
                log("rejected")

    def dispatch(cards, budget):
        selected = plan.pick(time.monotonic(), cards, history, budget, active, waiting)
        if not selected:
            return False
        c, g = selected
        task = waiting.pop(c)
        task.update(gpu=g, begin=time.monotonic())
        log("grant", **task)
        if g != "cpu" and cards[g].get("blocked"):
            raise RuntimeError("Unexpected GPU conflict")
        if task["role"] == "prepare":
            preparing[c] = task
            try:
                jobs[c].stdin.write(b"G")
                jobs[c].stdin.close()
            except OSError:
                release(preparing.pop(c))
        else:
            active[c] = task
            try:
                c.sendall(g.encode())
            except OSError:
                drop(c)
        return True

    def launch(name, video=None):
        env = dict(
            os.environ,
            OOOSPLAT_BUILD_RECAPTURE_CACHE="0",
            GPU=gpus[0],
            CUDA_VISIBLE_DEVICES=gpus[0],
            CUDA_DEVICE_ORDER="PCI_BUS_ID",
            SPLAT_PHASE_SOCKET=control,
            SPLAT_PHASE_DEVICES=",".join(gpus),
            SPLAT_PHASE_JOB=name,
            SPLAT_RUNTIME_SFM_THREADS=str(layout.threads),
            OMP_NUM_THREADS="8",
            OPENBLAS_NUM_THREADS="1",
            PYTHONUNBUFFERED="1",
            STAGE4_ATTEMPT_TOKEN=uuid.uuid4().hex,
        )
        cmd = [sys.executable, "-m", "gsplat_service.phase_scheduling.worker", str(repo), name]
        stream = None
        if video:
            path = out / name
            path.mkdir()
            (path / "temp").mkdir()
            env.update(OOOSPLAT_QUALITY="balanced", TMPDIR=str(path / "temp"))
            cmd.extend([str(video), str(path)])
            stream = stack.enter_context((path / "console.log").open("xb"))
        env["OOOSPLAT_VIDEO_GEOMETRY_PYTHON"] = str(repo / ".venv/geometry/bin/python")
        env["SPLAT_PHASE_CPUS"] = ",".join(map(str, layout.workers))
        jobs[name] = sp.Popen(
            cmd, cwd=repo, stdin=sp.PIPE, env=env, stdout=stream, stderr=sp.STDOUT
        )
        log("start", job=name, pid=jobs[name].pid)
        enqueue(name, name, "prepare", jobs[name].pid)

    def reap():
        for name, p in list(jobs.items()):
            if name in finished or p.poll() is None:
                continue
            if name in preparing:
                release(preparing.pop(name))
            if name in waiting:
                plan.cancel(waiting.pop(name))
            if name in plan.live:
                continue
            log("exit", job=name, code=p.returncode, elapsed=time.monotonic() - begin)
            if benchmark and p.returncode:
                raise RuntimeError("Failed pressure job " + name)
            if not benchmark and job_status(factory, name) not in TERMINAL:
                mark_interrupted(factory, queue, name, "Unexpected phase worker exit")
            finished[name] = time.monotonic() - begin
            if not benchmark:
                del jobs[name]

    meter = Meter(layout.workers, cg, layout.host)
    meter.start(stack)
    log(
        "profile",
        policy="U1",
        recapture_cache_enabled=False,
        devices=gpus,
        host_capacity=asdict(layout.host),
        monitor=VERSION,
        threads=layout.threads,
        cpu_costs=estimates(layout.host),
        slots_per_gpu=dict(ba=2, continuation=2, training=4, heavy=7),
        cohort=len(inputs or {}),
        frames=600,
        main_views=250,
    )
    deadline = time.monotonic() + 50
    while True:
        cards = snapshot()
        ready = [not d["fault"] and not d.get("blocked") for d in cards.values()]
        if all(ready) if benchmark else any(ready):
            break
        if time.monotonic() > deadline:
            raise RuntimeError("No verified SM data or busy cards")
        time.sleep(0.7)
    sampler.prime(out, gpus)
    begin = time.monotonic()
    if benchmark:
        for name, video in inputs.items():
            launch(name, video)
    count_samples = errors = last = 0
    while True:
        arrivals()
        reap()
        now = time.monotonic()
        if now - last >= PERIOD:
            if not benchmark:
                if not online_busy(settings) and not (queue.root.parent / "draining.json").exists():
                    for name in eligible(queue, factory, jobs):
                        if len(jobs) >= 8 * len(gpus):
                            break
                        launch(name)
                sweep(settings, factory)
                if not jobs:
                    return
            elif has_work(factory):
                raise RuntimeError("Yielding to production")
            cards = snapshot()
            if benchmark and any(d.get("blocked") for d in cards.values()):
                raise RuntimeError("External GPU load")
            if benchmark and shutil.disk_usage(out).free < 100 * 2**30:
                raise RuntimeError("Storage floor")
            budget = meter.sample(jobs)
            visible = {t["job"]: t for t in (*preparing.values(), *active.values())}
            budget["live_job_cores"] = {
                j: v
                for j, v in budget["live_job_cores"].items()
                if j in visible and visible[j]["begin"] <= budget["at"] - budget["interval"]
            }
            sample = sampler.sample()
            policy = plan.describe(budget, visible, waiting)
            if offers:
                draining = (queue.root.parent / "draining.json").exists() or online_busy(settings)
                offers.emit(
                    offers.active, cards, jobs, active, waiting, preparing, policy, budget,
                    draining, plan,
                )
            count_samples += 1
            errors += int(bool(sample["sample_errors"]))
            print(
                json.dumps(
                    dict(
                        at=time.time(),
                        elapsed=time.monotonic() - begin,
                        cards=cards,
                        **sample,
                        active=list(active.values()),
                        waiting=list(waiting.values()),
                        completed=finished,
                        preparing=sorted(preparing),
                        pending_preparation=sum(t["role"] == "prepare" for t in waiting.values()),
                        host=budget,
                        cpu_policy=policy,
                    )
                ),
                file=stats,
            )
            last = now
        while dispatch(cards, budget):
            pass
        if benchmark and len(finished) == len(inputs):
            break
    elapsed = time.monotonic() - begin
    if waiting or active or plan.live or preparing:
        raise RuntimeError("Leaked leases")
    from .cache_guard import check_telemetry
    from .validate import validate

    check_telemetry(out, count_samples, errors)
    validate(out, devices, inputs, finished)
    result = dict(
        policy="U1",
        jobs=finished,
        cards=gpus,
        seconds=elapsed,
        throughput_per_gpu=len(jobs) * 3600 / elapsed / len(gpus),
        monitor_version=VERSION,
        resource_samples=count_samples,
        host_samples_with_errors=errors,
    )
    with (out / "terminal.json").open("x") as stream:
        json.dump(result, stream, indent=2)
    print(result, flush=True)


def has_work(factory):
    with factory() as session:
        return session.query(Job.id).filter(~Job.status.in_(TERMINAL)).first() is not None


def verify_sfm_handoff(repo, data_root):
    """Reject incomplete releases before reading any pending jobs."""
    sp.run(
        [sys.executable, "-B", str(repo / "scripts/verify_sfm_sqlite.py"), str(data_root)],
        check=True,
        timeout=45,
        env={**os.environ, "CUDA_VISIBLE_DEVICES": "", "OPENBLAS_NUM_THREADS": "1"},
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", type=Path, required=True)
    parser.add_argument("--gpus", required=True)
    parser.add_argument("--pressure", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    devices = list(map(int, args.gpus.split(",")))
    layout = check_host(
        "U1",
        devices,
        allowed=tuple(map(int, os.getenv("SPLAT_PHASE_ALLOWED", "0,1,2,3").split(","))),
    )
    settings = experiment_settings(args.repo, devices[0], online=True)
    if settings.recapture_enabled:
        raise RuntimeError("U1 requires recapture disabled")
    verify_sfm_handoff(args.repo, settings.data_root)
    factory = create_session_factory(create_database_engine(settings))
    queue = ExperimentQueue(queue_directory(settings))
    inputs = None
    if args.pressure:
        from .validate import cohort

        inputs = cohort(args.pressure, len(devices))
        if not args.output or not args.output.is_absolute() or args.output.exists():
            raise ValueError("Expected an absolute new cohort directory")
    print(
        "Unified U1 phase scheduler",
        devices,
        "cores",
        layout.host.cores,
        "threads",
        layout.threads,
        flush=True,
    )
    with ExitStack() as lifetime:
        offers = None
        if not inputs:
            lock(lifetime, queue.root.parent / "worker.lock")
            if path := os.getenv("GSPLAT_AGENT_CAPACITY_FILE"):
                offers = Offers(path, layout, settings.data_root)
            for path in (queue.root.parent / "claims").glob("*.json"):
                if not json.loads(path.read_text()).get("settled"):
                    raise RuntimeError("Active whole-job worker")
        while True:
            if not inputs:
                sweep(settings, factory)
                if not next(eligible(queue, factory, {}), None):
                    if offers:
                        offers.emit(
                            offers.idle, smi,
                            online_busy(settings) or (queue.root.parent / "draining.json").exists(),
                        )
                    time.sleep(2)
                    continue
            out = args.output if inputs else settings.data_root / "phase-monitor" / uuid.uuid4().hex
            with ExitStack() as stack:
                tmp = stack.enter_context(TemporaryDirectory(prefix="gs-u1-", dir="/tmp"))
                try:
                    lock(stack, queue.root.parent / "phase.lock")
                except BlockingIOError:
                    if inputs:
                        raise
                    time.sleep(1)
                    continue
                run_batch(
                    args.repo,
                    settings,
                    factory,
                    queue,
                    devices,
                    out,
                    stack,
                    tmp + "/control",
                    inputs,
                    offers,
                )
            if inputs:
                break


if __name__ == "__main__":
    main()
