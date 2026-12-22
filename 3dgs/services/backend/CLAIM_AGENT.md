# Demand-driven RocketMQ claim agent

This is an opt-in alternative to task push and to centrally assigning a node.
Run **one** Python bridge in agent mode per GPU host, with the existing Java
Remoting sidecar, the local HTTP backend and one [U1 worker](PHASE_SCHEDULING.md).
There is no separate task submit API, gateway or cross-host GPU execution.
RocketMQ assigns queues to members. Each host runs its accepted jobs locally. The
platform sends the existing job, source ticket and cancellation envelopes.

## Admission and ownership

1. The non-benchmark U1 loop atomically publishes a short-lived local offer.
   A missing, stale (>6 s), future or wrong-node offer blocks pulls. Between
   batches, only one initial job is admitted, with an idle physical GPU, no
   foreign process on that GPU and space for the largest regular stage plus
   the device guard. During a batch U1 uses fresh measured SM activity,
   device-local reservations, free VRAM and the first extraction stage budget.
   A waiting preparation, drain or conflicting legacy worker stops new intake.
2. Limit additional jobs by available boards, CPU preparation cost and slots,
   remaining RAM above the host floor (4 GiB per offer), free disk above
   100 GiB (8 GiB per offer) and the existing eight jobs per configured GPU.
   These are admission estimates, not limits on a job's total storage or RAM.
   Count unreflected local claims, including downloads. U1 still gates each
   stage separately. Capacity becomes available without a completion RPC.
   During a batch, a separate thread reads host counters every second.
   Missing or stale samples block new grants until recovery; a slow GPU
   query must not turn a sample gap into a worker-wide restart.
3. With credit, poll one assigned queue for one task at most twice per
   second. The Java sidecar uses the RocketMQ clustering group and checks
   the assignment again before local delivery and offset commit. No assigned
   queues means no pull. Never fall back to scanning the entire topic.
4. Keep existing local SQLite receipts and result retries. Only advance the
   broker offset after the local receipt is durable. Failed delivery, missing
   offsets and malformed queue heads do not advance the cursor. Cancellation
   broadcasts stay active at zero credit. No shared registry or lease service
   is required.
5. This is **queue-level balancing**, not global work stealing. A full member
   retains its assigned queues until a rebalance. An idle member cannot pull
   from them. Check the number of topic queues before scaling out: excess
   members will have no assignment.

## Rollout (staging first)

Keep the [existing Remoting configuration](ROCKETMQ_REMOTING.md), including
the same task topic and consumer group on all hosts and unique SDK instance
names. Confirm ACLs for pull, offset reads and synchronous commits.

| Process | Additional setting | Example / rule |
| --- | --- | --- |
| U1 and Python | `GSPLAT_AGENT_NODE` | Unique stable name such as `gpu-host-01` |
| U1 and Python | `GSPLAT_AGENT_CAPACITY_FILE` | `/run/3dgs-agent/offer.json`, same mount, private parent (0700) |
| Python only | `GSPLAT_MQ_TRANSPORT` | `remoting` |
| Python and Java | `GSPLAT_MQ_CLAIM_AGENT` | `1` for demand, unset or `0` for legacy |
| Java only | `GSPLAT_MQ_AGENT_FROM_MIN` | Omit by default. Only set `true` to authorize reading a new group's uninitialized partitions from the earliest retained offset. |

1. Drain the old task consumers and stop every old offset writer. Verify all
   former partitions have the intended committed offsets. Never reset an
   existing group's offsets just to start the agent.
2. Preserve each host's private durable `GSPLAT_MQ_DB`, callback key, local
   API database and work volume. Do not clone another host's database.
   `SPLAT_PHASE_OUTBOX` on U1 must point to this same host's SQLite file.
   Compile both Java sources with the RocketMQ 5.5.1 distribution. The
   portable supervisor (`remoting/run_remoting.py`) expects the classes in
   `remoting/classes/` next to the script, verifies the SDK and TLS routes,
   and forwards the agent switch to both processes. For manual deployment
   start the API, U1 and `gsplat-mq-bridge`
   before the matching Java sidecar. Verify fresh local offers.
3. Confirm different members serve disjoint queues after group convergence,
   saturated hosts stop pulling, and completion or cancellation restores
   admission. Stop one test consumer and verify reassignment of **unconsumed**
   messages. Check output objects and platform result ingestion separately.
4. To roll back, drain, stop task consumers and revert both mode flags
   together. Retain each host's data and the group's offsets.

## Delivery boundaries

RocketMQ delivery is at least once. A lost acknowledgement, rebalance or
separate message carrying the same job ID can repeat work on another host.
Local receipts suppress duplicate jobs only on their own host. A lost
SEND_OK can also repeat publication. A host that misses a cancellation
broadcast cannot recover it from a peer.

Rebalancing transfers pending messages, not accepted reconstructions. After
a crash, recover accepted work using that host's private outbox and volumes.
If the host is lost, verify its execution and publication have stopped before
requesting a platform retry.

## Regression checks

Run from this directory with the backend and optional RocketMQ dependencies:

```sh
PYTHONPATH=src python -m pytest \
  tests/test_claim_agent.py tests/test_phase*.py tests/test_cluster_planner.py \
  tests/test_rocketmq*.py tests/test_shared_mq_backend.py
```

The two-physical-server GPU acceptance run is separate from these tests.
