# 4DLabs Remoting transport

This optional adapter follows the 4DLabs integration document at
`b9884208caf05c361f538172afc5a598d46489e6`. It does not replace the legacy
HTTP API or change reconstruction, source-ticket download, or OSS publication.
The existing gRPC mode remains the default.

For resource-driven task pulls on multiple GPU hosts, see the
[claim agent runbook](CLAIM_AGENT.md). Enable it on both sides of the
loopback connection instead of using the task push consumer described below.

## Process boundaries

- The Java RocketMQ SDK consumes task messages in clustering mode. It returns
  consumption success only after the local Python bridge persists the task.
- A separate Java consumer uses broadcasting for cancellation. The Python bridge
  persists the cancellation before acknowledging local receipt, suppresses late
  task redelivery and unpublished terminal result delivery, and retries the
  scoped cancellation request to the existing job worker. A broadcast is still
  best effort; a site that misses it cannot infer that a running job has stopped.
- Python owns the durable outbox. It marks a result as sent only after the Java
  adapter confirms RocketMQ `SEND_OK`. A retry uses the original job ID and body.
- The authenticated `POST /v1/3dgs/mq-cancellations/{job_id}` finds only the exact
  4DLabs job and triggers the ordinary worker cancellation path. It does not
  accept legacy HTTP or App credentials and cannot cancel a legacy job.
- Both adapter endpoints listen on IPv4 loopback, use a dedicated shared
  secret, and should never be included in the public reverse proxy.

## Staging configuration

Build the adapter with a platform-approved JDK 17 and Apache RocketMQ Remoting
5.5.1 libraries. The build does not require a broker connection:

```sh
javac --release 17 -cp "$ROCKETMQ_HOME/lib/*" -d "$ADAPTER_CLASSES" remoting/RemotingAdapter.java remoting/AdapterRouteProbe.java
java -cp "$ADAPTER_CLASSES:$ROCKETMQ_HOME/lib/*" RemotingAdapter
```

Keep the existing Python bridge configuration and add the following values to
the corresponding service environment. Values in angle brackets are supplied
through private service configuration, never in repository files or App builds.

| Setting | Value or purpose |
| --- | --- |
| `GSPLAT_MQ_TRANSPORT` | Set `remoting` for the Python bridge only after validation |
| `GSPLAT_MQ_REMOTING_ENDPOINT` | Platform-confirmed reachable Remoting Proxy address, planned TCP 54876 |
| `GSPLAT_MQ_REMOTING_TLS` | `true` for a verified remote TLS connection, or `false` only through an approved private loopback path or isolated lab |
| `GSPLAT_MQ_REMOTING_INSTANCE` | Unique, stable executor identity |
| `GSPLAT_MQ_REMOTING_PRODUCER_GROUP` | Platform-approved result producer group |
| `GSPLAT_MQ_REMOTING_PORT` | Separate unused localhost port for the adapter result endpoint |
| `GSPLAT_MQ_REMOTING_TOKEN` | Separate random secret of at least 32 characters, shared by the two local processes |
| `GSPLAT_MQ_CALLBACK_PORT` | Existing Python bridge port |
| `GSPLAT_MQ_USERNAME`, `GSPLAT_MQ_PASSWORD` | Scoped platform-managed ACL credentials |
| `GSPLAT_MQ_TASK_TOPIC`, `GSPLAT_MQ_TASK_GROUP` | `4DLABS_3DGS_TASKS`, `4DLABS_3DGS_WORKERS` |
| `GSPLAT_MQ_RESULT_TOPIC` | `4DLABS_3DGS_RESULTS` |
| `GSPLAT_MQ_CANCEL_TOPIC`, `GSPLAT_MQ_CANCEL_GROUP` | `4DLABS_3DGS_CANCEL`, `4DLABS_3DGS_CANCEL_3DGS` |

For TLS, configure the RocketMQ SDK with test mode disabled, server
authentication enabled, and the platform-issued trust certificate using
`tls.test.mode.enable`, `tls.client.authServer` and
`tls.client.trustCertPath`. Confirm the settings are effective for the chosen
SDK and that all advertised broker routes use authorized reachable addresses.
The adapter rejects public plaintext connections; if the platform offers only a
plaintext TCP listener, agree on a protected transport before using real
credentials or jobs.

Grant task group/topic subscription, result topic publication, and
cancellation group/topic subscription to the 3DGS account. Enable
`consumeBroadcastEnable` on the cancellation group. Do not run a second
production consumer for this task group during cutover. Keep the same private
SQLite outbox and callback key when changing transports, and preserve in-flight
legacy HTTP jobs and their callbacks.

## Acceptance before cutover

1. Verify the production proxy route and TLS or protected transport from A100,
   then verify ACL 2.0 permissions using isolated topics and groups.
2. Run one ticket-format reconstruction, verify all three OSS objects, and
   confirm platform database persistence and result consumption for the same
   job ID. Check that a restarted bridge can replay the same result safely.
3. Start another reconstruction and cancel it after an owned GPU phase starts.
   Match the cancellation ID to the native job, verify the target process and
   lease end, and verify an unrelated job is unaffected. Repeat a cancellation
   and test a cancellation sent before task admission.
4. Confirm the existing HTTP transport and its authorization behavior without
   forwarding legacy jobs onto the new queue.
