# 4DLabs source download tickets

The 4DLabs RocketMQ ingress accepts both source formats. Existing
`presigned_get_files` jobs still use their original URL and top-level
`expires_at`. New `job_download_ticket` jobs contain the file declaration and
an opaque job-scoped `input.token`, without a source URL or a top-level expiry.
The legacy HTTP API continues to accept direct links only.

The worker asks
`GET https://pipeaas.tokenfair.cn/4d/internal/3dgs/jobs/{job_id}/inputs/source-ticket`
when it has a download slot. Only the ticket request receives the job's bearer
credential. The platform is responsible for its seven-day expiry and job-state
validation. The worker uses the returned OSS link, headers and expiry, and
checks the ticket's size and MD5 against the queued declaration. OSS URLs must
use HTTPS and match the explicit `GSPLAT_MQ_TICKET_OSS_ORIGINS` allowlist, whose
default is `https://pipeaas.oss-cn-hangzhou.aliyuncs.com`.

A broken transfer resumes using the written prefix length and
`Range: bytes=<offset>-`. A stale link or an OSS 401/403 triggers renewal
without discarding that prefix. A range mismatch, a full response to a
nonzero range, or a bad final size/MD5 cannot publish an input. The ticket
issuer's 401 and 404 are terminal for the current grant:
`SOURCE_GRANT_EXPIRED` and `SOURCE_UNAVAILABLE`, respectively.

For cutover, update the MQ adapter and the shared API/worker before 4DLabs
switches the publisher. Use a fresh test job to validate ticket issuance, OSS
download and resume, and all three output objects plus result persistence. An
existing direct-link task remains on its original contract; this change does
not rerun it or replace its authorization.
