# Reconstruction scheduling policies

The planner is side-effect free. The opt-in Linux service entry point
`gsplat_service.phase_scheduling.runtime` connects it to real native commands
for the 600-frame / 250-view profile. Run the example from this directory with Python 3.10+:

```sh
PYTHONPATH=src python3 examples/schedule_phases.py
PYTHONPATH=src python3 -m pytest tests/test_phase*.py tests/test_cluster_planner.py
```

The example drains synthetic batches of 8, 16, 32, 48 and 64 jobs and compares two
node offers. Its fixed-duration waves test placement, **not throughput**.
The tests use the backend's development dependencies.

Recapture caching is off by default. Ordinary plans skip both
`recapture_anchor_matching` and `recapture_cache` before queue admission.
The legacy profiles remain available for explicit compatibility runs only.
Do not offer a recapture cache hit for a training-only map.

Use **Cluster V1** to choose a host for a whole job, then **U1** to place
ready stages on that host. The reference profiles below are for comparisons.
Cluster offers are not a production dispatcher. Existing HTTP and MQ jobs
share the durable node queue. The coordinator owns worker.lock and grants
leases only to peer-verified workers in its systemd cgroup.

### Running the U1 service

Use the portable worker environment and a dedicated cgroup v2 service with
KillMode=control-group, CPU, memory and IO accounting. Use Python 3.12.
Set GSPLAT_RECAPTURE_ENABLED=false in both API and worker configuration.
Set SPLAT_PHASE_OUTBOX to the local broker bridge outbox path, read-only.
Start the worker instead of the whole-job pool (never launch both):

```sh
python -m gsplat_service.phase_scheduling.runtime --repo "$RELEASE" --gpus 0,1,2,3
```

Provision a trusted on-demand UNIX stream socket per allowed physical GPU at
`/run/3dgs-u1-sm-INDEX.sock`, mode 0600 for the worker. A connection must
start the reviewed sm.cpp binary with a duration in seconds, visible only
to the corresponding inventory UUID, and return SM2 lines. Isolate elevated
CUPTI permissions to the counter process. Never give that capability to the
worker. Missing readings or foreign compute prevent GPU grants.

For isolated measurements add `--pressure manifest.json --output /absolute/new/run`
to the same command. Supply exactly two numeric IDs mapping to path and sha256.
The coordinator runs eight jobs per GPU, yields to production and validates all
15 stage leases, CPU reservations, outputs, disabled caches and resource traces.
Only advance after verified.json and terminal.json. No test results are published.

For new external jobs, release local assets after committed completion and
successful delivery. MQ requires the matching successful broker outbox record,
not just acceptance by the callback listener. This does not certify downstream
database ingestion. Pending markers survive restarts. Failed publications with
a recovery manifest retain their data for retry. Historical jobs without markers
and native-only jobs are not included in the sweep.

## U1: unified single-host video policy

Configure exactly 1, 2, 4, 6 or 8 physical NVIDIA GPUs per host, including mixed models.
This count applies to the configured pool, not the machine's installed GPU count
or a point-in-time number of free devices. Temporarily unavailable cards get no
new grants. Healthy members retain their original per-board policies.

| Configured GPUs | GPU rules | Main BA | Continuation | Training | Combined heavy ceiling |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | D7/M4 | 2 | 2 | 4 | 7 |
| 2 | D7/M4 | 4 | 4 | 8 | 14 |
| 4 | D7/M4 | 8 | 8 | 16 | 28 |
| 6 | D7/M4 | 12 | 12 | 24 | 42 |
| 8 | D7/M4 | 16 | 16 | 32 | 56 |

These are node-wide upper bounds for all GPU memory sizes. Individual
limits cannot all be reached at once. Resource and sensor gates still
apply. These are not job counts or throughput targets.

Supports heterogeneous RAM, CPU sets, SMT layouts and cgroup v2 quotas. This is
**not** a claim that the native pipeline or CUPTI supports every GPU architecture.
A server must pass native stage and counter checks. Never fall back to engine
busy when SM samples are missing. The controller does not poll MQ, start
workers, or acquire GPU locks. Do not run it alongside a whole-job dispatcher
on the same devices.

Run the read-only check on a deployment host (no GPU workload):

```sh
PYTHONPATH=src python3 -m gsplat_service.phase_scheduling.preflight --mode U1 --gpus 0
```

The administrator sets the physical-ID allowlist independently of the request.
The default and the current shared host allow only IDs 0–3. Use `--allow-gpus`
only from trusted deployment configuration on a separately authorized host.
Discovery is restricted to the requested subset and requires unique UUIDs.
On a new eight-board host the operator can set both lists to 0 through 7.
Verify GPU ownership, foreign processes, free storage, backend compatibility
and live SM counters before admission. No driver or CUDA installation is implied.

The ordinary 600/250 no-cache plan has exactly 15 logical queues, not 15
concurrent slots per board. See [the ordered plan](src/gsplat_service/phase_scheduling/hardware.py).
CPU-only work is preparation, image retrieval and geometric verification.
The other 12 roles use the existing GPU floors. No generic CPU fallback,
recapture work, optional rescue, or implicit conversion of unknown requests.

- U1 always accounts for host CPU and memory once using the M4 policy below.
  Reserve monitor cores within the permitted CPU set, using narrower sibling
  groups first. Require at least two worker CPUs and an effective quota of
  two cores. Apply the returned worker affinity and thread settings in the
  launcher. Do not use the legacy CPU slot count in U1.
- All five configurations use the same per-device GPU policy regardless
  of VRAM size: D7/M4 SM ceilings, the five-second 90th percentile, and up
  to four training grants within seven combined heavy grants. C3 is an
  explicit benchmark only. These are starting rules, not measured
  optima for new models. Device capabilities may be narrowed per stage.
  Never pool VRAM. A binding is local to one stage, not a running job.
- Reserve 4% of each device (512–2048 MiB) outside all leases. Learn a
  per-UUID, per-phase high-water reservation at 110% of validated ticket
  memory, capped at usable capacity, never below the profile floor.
  Do not credit another card or a prior lease. Observations must be sampled
  during execution. Estimates reset with the controller and do not guarantee
  freedom from OOM. An unschedulable role needs explicit operator attention.

### Queue order and initial budgets

The same table applies to 1, 2, 4, 6 and 8 configured boards, including mixed models.
CPU estimates below assume 140 effective worker CPUs and 24 SfM threads.
The SM ceiling tests current activity **before** a grant. The warmup charge
is added for five seconds **after** a grant when evaluating further work.
A charge of 100 does not require an idle card to start the stage.

| Order | Queue | CPU cores | VRAM floor MiB | Standard SM ceiling % | Warmup points |
| ---: | --- | ---: | ---: | ---: | ---: |
| 1 | `prepare` | 12 | - | - | - |
| 2 | `native_sift_extraction` | 11 | 2048 | 55 | 46 |
| 3 | `main_feature_matching` | 23 | 4096 | 55 | 98 |
| 4 | `main_mapping_ba` | 4 | 1536 | 60 | 97 |
| 5 | `cpu_retrieval` | 2 | - | - | - |
| 6 | `superpoint_extraction` | 5 | 2304 | 65 | 65 |
| 7 | `neural_feature_matching` | 2 | 3584 | 70 | 60 |
| 8 | `cpu_verification` | 44 | - | - | - |
| 9 | `known_pose_seed` | 3 | 4096 | 60 | 70 |
| 10 | `continuation_mapper` | 4 | 3072 | 65 | 80 |
| 11 | `final_triangulation` | 3 | 2304 | 70 | 65 |
| 12 | `final_ba` | 30 | 8192 | 50 | 100 |
| 13 | `training` | 2 | 4096 | 70 | 92 |
| 14 | `preview_export` | 4 | 2048 | 85 | 22 |
| 15 | `sog_conversion` | 2 | 2048 | 65 | 100 |

Scan ready queue heads from 15 down to 1. Use FIFO within each role. Recompute
availability immediately after each grant. A GPU stage still needs CPU capacity.
The preparation limit is the smaller of worker cores divided by 16 and effective
GiB divided by 8, rounded down and clamped to 1–8 per host. Each launch cost
is capped at 40% of effective worker cores. See the M4 CPU rules below.

For example, a card with 24,564 MiB total and 24,080 MiB free has a 983 MiB
guard. Four training and two continuation grants at their initial floors
reserve 22,528 MiB. Before those allocations become visible only 569 MiB
remains after the guard, so a 1,536 MiB main BA cannot start even though
there is a seventh heavy slot. This example isolates the VRAM check.

### Supervisor integration

Integrate [PhaseController](src/gsplat_service/phase_scheduling/controller.py)
into one serialized supervisor per machine:

1. Call `check_host("U1", ids, allowed=operator_ids)`, then use
   `PhaseController(layout.host, layout.inventory)`. Prime
   `HostMeter(layout.workers, layout.host)`. Refresh readings with one
   monotonic clock. Repeat preflight on topology or cgroup changes.
2. Call `start(attempt)` for a unique attempt. The first request is
   preparation. Call `request(attempt, role)` only when each next worker
   actually requests that phase. Use `Board(..., uuid=physical_uuid)`
   with fresh validated samples, eligible ownership and live ticket data.
3. Drain `pick` until it returns None. Apply `binding(grant)` to a new
   child's CUDA visibility. It returns an empty string for a CPU process.
   Recheck ownership and device identity before launching. Never change a
   live CUDA context. Keep the GPU UUID and local CUDA ordinal distinct.
4. On cancellation signal the returned active grant; call `release` once
   after confirmed exit and output checks (success false on launch error).
   After durable acknowledgement call `plan.forget(attempt)`.
   Preserve the supervisor's idle timeout and storage / production guards.
5. Priority is intentionally strict. A sustained backlog at every late
   stage can delay early queues. Do not interpret an independent snapshot
   as a wait-time measurement or a throughput prediction.

Offline checks:

```sh
PYTHONPATH=src python3 examples/schedule_phases.py
PYTHONPATH=src python3 examples/replay_unified.py /path/to/local/trialM4
PYTHONPATH=src python3 -m pytest tests/test_phase*.py tests/test_cluster_planner.py
```

The replay accepts the M4 1.1.0 recording format. At each sample it compares
one request per queue in competition against each queue in isolation, using
the recorded load as background. No raw job or device logs belong in Git.

## Reference node policies

Use [NodeScheduler](src/gsplat_service/phase_scheduling/node.py) with an
explicit ordered list of eligible physical IDs in the permitted 0–3 range.
For paired policies the first two IDs are pair 0 and the last two are pair 1.

| Mode | Boards | Placement | Per-board BA / continuation / training | Combined heavy limit |
| --- | ---: | --- | --- | ---: |
| C3 | 1 | Single-board control | 2 / 2 / 2 | 4 |
| D7 | 2 | Shared queues, contention-aware placement | 2 / 2 / 4 | 7 |
| M0 | 4 | Two independent D7 pairs | 2 / 2 / 4 | 7 |
| M1 | 4 | Drain feasible home grants before borrowing across pairs | 2 / 2 / 4 | 7 |
| M2 | 4 | One global node queue per role | 2 / 2 / 4 | 7 |
| M3 | 4 | M2 with weighted CPU admission | 2 / 2 / 4 | 7 |
| M4 | 1–4 | Per-host CPU capacity and burst-aware backfill | 2 / 2 / 4 | 7 |

C3 and D7 encode the benchmark admission rules. M0–M4 and Cluster V1 are
candidates, not validated production configurations. Keep the input plans,
engine, monitoring version and shared host budget constant when comparing them.

1. Use one serialized scheduler per node and batch. Submit each attempt once
   with its ordered phase names. Do not use priority rank as the dependency
   order. Include optional stages only when applicable. In M0/M1 supply a
   home pair for balanced comparisons; otherwise the shorter remaining
   stage backlog wins. The run plan is fixed at submission.
2. Pass monotonic timestamps from one clock. A Board must have a fresh memory
   reading and a recent sequence of validated CUPTI SM activity readings
   (timestamp, percent). Mark invalid observations with None, including bad
   counter counts; never use engine utilization as a substitute. Set eligible
   only after verifying device ownership, sensor health and the absence of
   foreign compute. Omit unavailable boards.
3. Call next_grant until it returns None. Each return immediately reserves
   capacity. A CPU-only grant has no GPU. Launch the stage in a new process
   with the selected binding. Never move a running CUDA context.
4. On cancel, signal the returned active grant if present. Call finish once
   after confirming exit and checking outputs, including on launch failure.
   Cancelling does not free capacity prematurely. A stale ticket cannot
   complete a different phase. Tickets are local to this planner instance.

### Admission and placement

[PROFILES](src/gsplat_service/phase_scheduling/policy.py) contains 17 GPU
roles ordered from low to high priority. Check feasible FIFO heads, highest
rank first. Prefer more residual SM headroom minus the penalty per concurrent
same-role stage, then raw headroom, fewer active stages, more spare memory
and lower GPU ID. CPU-only work does not occupy a board.

- C3 uses the maximum over 5.5 s, D7 and the four-board modes use the 90th
  percentile over 5 s. Require two valid readings and a latest age of at
  most 3 s. For the first 5 s add newly admitted reservations to the sampled
  busy percentage. The ceiling is a **maximum busy percentage**, not a
  minimum required idle percentage.
- Free VRAM must cover the new phase after reserving the unobserved part
  of each active budget. Attribute measured MiB by live grant ticket on the
  same board. Unverified usage earns no credit. These are admission
  estimates, not enforced GPU memory limits.
- Up to eight preparations per node, independent of CPU slots through M2.
  C3 uses six CPU-bound slots. D7 and M0–M2 share **one** host target of
  0, 6, 8, 10 or 12, with gradual recovery. Report host CPU busy percent
  and available GiB, not process RSS. Disk pressure is for measurement,
  not an additional admission threshold in these comparisons.

### M3 experiment: CPU demand in logical cores

Use `NodeScheduler("M3", ids, workers=len(layout.workers))`. M3 ignores the
legacy CPU slot count. Keep the M2 GPU thresholds, placement and heavy limits.
This trial targets a dedicated worker CPU set without an additional CPU quota.
Prime `WorkerMeter(layout.workers)` once, then pass its interval busy percentage
as `cpu_busy` and the monotonic reading time as `cpu_sample_at` for every
decision. Unknown, invalid or stale (>3 s) readings block new work only.
Meter every phase, including the initial `prepare` and GPU phases. Use
`cpu_retrieval` for candidate search and `cpu_verification` for geometric
verification. The default `cpu` conservatively uses the verification cost.

Each admission requires the new role's estimated cost to fit within
`ceiling - max(total active estimates, measured busy cores + startup holds)`.
The ceiling is 90% of the worker pool (126 out of 140 here). All grants
younger than three seconds at sampling time count toward startup holds.
Below 128 GiB available, halve the ceiling but allow room for the most
expensive single phase; below 64 GiB stop new admissions. No active
grant is preempted. Keep the eight-preparation cap. On smaller machines
preflight rejects a worker pool too small for the heaviest phase.

[Estimates](src/gsplat_service/phase_scheduling/cores.py) are initial
rounded weights informed by nonnegative regression on overlapping M2
snapshots. They are neither observed per-process peaks nor thread limits.
Validate them against live task samples and compare whole-batch elapsed time
and phase waits, not the count of additional eligible snapshots. The
benchmark's live process deltas exclude short-lived processes between
samples and separate containers. The broader CPU-set meter includes other
workloads on these CPUs; use cgroup counters for benchmark-wide accounting.

### M4 experiment: portable per-node admission

Run preflight in the same Linux cgroup v2 domain as the workers, before pinning
the monitor. Limit the IDs to the operator-approved subset of 0–3. Even on
one eligible device M4 uses D7 GPU rules, not the C3 control. The following
is a host check, not a GPU capability test or a production switch:

```sh
PYTHONPATH=src python3 -m gsplat_service.phase_scheduling.preflight --mode M4 --gpus 0,1,2,3
```

Use the layout's worker CPUs and thread count. If transporting a JSON layout,
reconstruct the nested HostCapacity object first. Instantiate a separate
scheduler per host. Never add together CPU or memory from different hosts.

```python
from gsplat_service.phase_scheduling.host import HostMeter
from gsplat_service.phase_scheduling.node import NodeScheduler
from gsplat_service.phase_scheduling.preflight import check_host

ids = [0, 1]
layout = check_host("M4", ids)
meter = HostMeter(layout.workers, layout.host)
planner = NodeScheduler("M4", ids, host=layout.host)

def decide(now, boards, sampled_at, reading, per_ticket):
    busy, free = reading
    return planner.next_grant(
        now, boards, cpu_busy=busy, available_gib=free,
        cpu_sample_at=sampled_at, observed_cores=per_ticket,
    )
```

Call `meter.read(sampled_at)` once per monitoring interval (1–2 s), not
per dispatch. The first reading primes the counters. Reuse that reading
and timestamp until the next interval. Pass a map of active grant tickets
to measured logical cores for the same interval, or an empty map. Do not
credit a sample spanning a lease change. Stop new grants on invalid sensors
or changed limits; repeat preflight before resuming with a new topology.
Check visibility of ancestor quotas when starting inside a container.

- CPU capacity is the smaller of worker width and visible ancestor quotas.
  Idle worker ticks and each quota's remaining headroom constrain dispatch.
  The memory floor is one eighth of effective RAM, clamped to 4–64 GiB.
  Below twice that floor the CPU budget drops linearly from 90% to 45%.
  Below the floor do not admit new work. These are scheduling estimates,
  not a guarantee that a reconstruction fits on a small machine.
- Use [adaptive.py](src/gsplat_service/phase_scheduling/adaptive.py) for
  launch costs. For 140 worker CPUs and 24 SfM threads, charge 23 cores for
  main matching, 44 for verification and 30 for final BA. Use measured
  demand only after the startup hold, on selected CPU-visible phases.
  Do not reduce estimates for verification, final BA or external containers.
- Later stages precede preparation. If a short verification or a GPU-ready
  final BA lacks CPU room, allow lower-priority backfill only up to the
  smaller of five cores and 5% of the CPU ceiling per grant. Never preempt
  an active lease. Keep the existing GPU, storage and production guards.
  Check the real per-host memory and disk requirements separately before a run.

This is a portable node policy, not a distributed execution service. Keep
per-host trial IDs, event logs, monitoring traces and artifact validation.
Compare first, median and final completion, not just the first result.

## Cluster V1

[ClusterPlanner](src/gsplat_service/phase_scheduling/cluster.py) assigns
whole jobs to hosts; only the selected host decides phase placement.
Use a stable request digest independent of expiring download URLs. Supply
job-specific offers including transfer, queue, execution and publication
estimates in seconds. Filter incompatible nodes before offering them.
Reject missing node IDs, future or stale reports (over six seconds by default)
and negative or non-finite forecasts. The ordinary no-cache path ignores
cache hints. Rank eligible hosts by the following cost, then by node ID:

```text
finish_after_s = fetch_s + wait_s + compute_s + publish_s + pending_s
```

Report the (job, generation) pairs already included in the waiting estimate.
For each other live assignment on that host, add its reserved compute time
to pending_s. For example, A forecasts 760 seconds but has 180 unreported
seconds, so B at 850 seconds wins by 90 seconds. This is a placement estimate,
not a sum of running GPU times. With no eligible offers, leave the job pending.
Only legacy callers with a verified compatible recapture cache may opt into
`prefer_recapture_cache=True` to rank cache hits ahead of completion cost.

Pass a unique attempt identifier to the selected host's U1 controller.
Keep working files on that node; a new GPU may be selected between stages,
not across hosts or during one stage. Renew the 30-second default lease
before expiry. A restarted job must use a new generation and isolated outputs.

The simulation rejects stale reports, conflicting digests, late owner
renewals and duplicate publication. Cancellation can arrive before the job.
Expiration alone cannot authorize reassignment. Only retire an old owner
after its execution and publication rights have been fenced. Keep output
paths separate per generation.

**Integration boundary:** this in-memory ledger is single-writer and does
not survive restarts. Before live use, implement transactional durable receipts,
leases and generation checks, a validated artifact commit and a result outbox.
Acknowledge MQ only after durable acceptance. Forward cancellation to the
owning supervisor and preserve cancellation records. Never run both the
whole-job worker and a phase controller on the same boards.

## Host sampler and image boundary (protocol SM2)

Use the same release for the controller and collector. The Python wheel
ships the sampler source, not a privileged executable or a bundled driver.
Run the host checks as the service user from the backend source directory:

```sh
PYTHONPATH=src python3 -m gsplat_service.phase_scheduling.preflight --mode M2 --gpus 0,1,2,3
PYTHONPATH=src python3 -m gsplat_service.phase_scheduling.preflight --mode M2 --gpus 0,1,2,3 --cuda /usr/local/cuda --build ./sm-new
```

This checks topology, RAM floor, selected IDs and compilation only.
Use a fresh target path. The host needs the CUDA Toolkit including CUPTI
PM sampling example headers, g++ and a compatible NVIDIA driver. Keep
performance counter privileges out of the API container. Verify the
binary digest and ownership. Before dispatching, acquire the real worker
locks, check production demand and foreign GPU users, resolve the permitted
UUIDs and run one collector per eligible GPU with only that UUID visible.
The executable takes a positive runtime in seconds. Require two good readings
on each requested GPU before starting a comparison. Never substitute NVML
engine busy for SM or use a process from a different monotonic clock domain.

- Lines are `SM2 start_ns end_ns count activity_pct`. Both times are from the
  producer's monotonic clock, not the logging interval or the drain time.
  Reject old protocol lines. Check 75–130% of expected samples at 10 ms
  cadence, windows of 0.5–2.5 s and a maximum age of 3 s.
- Use one Counter per board. Keep raw rows with receipt time and rejection
  reason. Use snapshot samples and mark a board eligible only with healthy
  telemetry, confirmed ownership and fresh free memory. A fault freezes new
  admissions on that device; do not kill active work. Require two consecutive
  valid windows to recover. On EOF replace the reader before reuse.
- For blocked work, use one StallGuard per cohort only when no work is
  executing or preparing and all remaining requests lack any healthy allowed
  device. Respect M0 pair restrictions. Fail explicitly after 180 seconds
  without a path forward. Production priority and foreign-process checks
  always take precedence.
- The worker and monitoring CPU sets must be disjoint and confined to the
  service's allowed CPU set. Apply the layout's CPU ceiling to NodeScheduler.
  Validate cgroup v2 IO, memory and CPU counters in the actual service unit;
  external container cgroups are not counted in those host metrics.
