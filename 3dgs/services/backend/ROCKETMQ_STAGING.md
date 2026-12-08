# Isolated RocketMQ integration

This adapter implements the task and terminal-result contract in `data-platform/docs/3dgs-rocketmq-integration.md`. It is opt-in. A plain `POST /v1/3dgs/jobs` still uses HTTP callbacks and does not require the RocketMQ SDK. An MQ task omits `callback`, sets `result_transport` to `rocketmq`, and uses its `job_id` as its only message key. The bridge stores the task in SQLite before acknowledging it, then submits it to an isolated local reconstruction API. The loopback callback is an internal implementation detail; the platform receives the terminal result only on the result topic.

The same job ID is never dispatched to the legacy platform as a fallback. Duplicate tasks with different source metadata are not acknowledged. The original result stays in the bridge outbox until the broker confirms the send. The platform's result consumer verifies all objects and commits its receipt before acknowledging the result. Separate upload receipts let the worker renew expired tickets using the same manifest and skip previously confirmed PUTs. None of these receipts include presigned URLs or credentials.

## Staging settings

Use the platform dispatch branch with its optional external dispatch topic configured. Retain an independent backend process, platform database, reconstruction database, data root, queue, topics, consumer groups, and credentials. Do not point the bridge at the production reconstruction API or both platforms at the same staged dataset cache. Use an external account allowed only to consume the specified task topic/group and publish on the specified result topic. The platform account needs the complementary permissions. Keep all credentials and signing keys in restricted service configuration, not in this repository.

Install `gsplat-mobile-service[rocketmq]` in the staging environment. Start the existing reconstruction API and workers with `GSPLAT_EXTERNAL_INTEGRATION_ENABLED=true` and a staging-only `GSPLAT_EXTERNAL_API_TOKEN`. Run `gsplat-mq-bridge` separately on that Linux host. The bridge uses UTC for RocketMQ signatures without changing the host time zone. Configure:

| Name | Value |
| --- | --- |
| `GSPLAT_MQ_ENDPOINT` | Staging broker `host:port`. TLS is required for non-loopback connections. |
| `GSPLAT_MQ_TASK_TOPIC`, `GSPLAT_MQ_RESULT_TOPIC`, `GSPLAT_MQ_TASK_GROUP` | Provisioned staging task/result topics and algorithm consumer group. |
| `GSPLAT_MQ_USERNAME`, `GSPLAT_MQ_PASSWORD` | Staging broker credentials, injected through restricted service configuration. |
| `GSPLAT_MQ_DB` | SQLite file under a directory readable only by the service owner. Keep it on persistent disk. |
| `GSPLAT_MQ_BACKEND` | Separate reconstruction API bound to `http://127.0.0.1:<port>`. |
| `GSPLAT_MQ_BACKEND_TOKEN` | Token from the staging reconstruction API. |
| `GSPLAT_MQ_CALLBACK_PORT`, `GSPLAT_MQ_CALLBACK_KEY` | Separate loopback listener port and stable per-environment secret of at least 32 characters. |
| `GSPLAT_MQ_INPUT_ORIGINS`, `GSPLAT_MQ_UPLOAD_ORIGINS` | Space-separated exact HTTPS origins for the signed source URL and platform output-ticket endpoint, respectively. URLs, credentials, and paths are not configuration values here. |

Deploy only one bridge process against a given outbox. The staging workflow currently uses the documented terminal messages, not broker-driven progress or cancellation. Existing HTTP progress and cancellation remain unchanged. Do not enable dispatch on a production platform before it has established its own MQ progress/cancellation policy and verified old-client compatibility.

## Acceptance

Provide a dedicated platform staging upload entry, test account, and synthetic input. Submit one job and correlate the platform contract ID, admitted reconstruction ID, all three PUTs, and the platform's accepted result receipt. Repeat with a withheld object or incorrect checksum, an expired ticket, and an ambiguous result acknowledgement. Do not count a broker authorization response as a task receipt.

The `data-platform/tests/test_mq_algorithm_bridge_live.py` test exercises real local RocketMQ gRPC, source verification, the real storage and result APIs with local storage, and the real algorithm admission and output publication code with fixture outputs. A local pass does not prove public TLS/ACL access, actual OSS upload, or GPU reconstruction on A100. The optional test only runs with `GSPLAT_TEST_MQ_ENDPOINT` set to a loopback broker and expects three isolated test topics whose names start with `GSPLAT_INT_`.
