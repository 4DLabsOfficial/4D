# Original-Input Reuse and Stage Resource Budgets

This layer does not change selection, candidate pairs, features, camera
optimization, or Brush budgets. Algorithm changes belong to separate experiments.

- `GSPLAT_SOURCE_REUSE_ENABLED=true`: reprocessing the same platform dataset can
  reuse an original video from a completed job. Recheck full size/MD5 on copying
  and record SHA256; index hits also check stored SHA256. New requests still
  authenticate, validate descriptors, and check expiry. The index stores no
  video copy or temporary URL credentials and does not block original-job
  deletion. Invalid/missing/corrupt entries use normal download. No SfM/model reuse.
- `GSPLAT_RUNTIME_RESOURCE_LIMITS_ENABLED=true`: cross-process FIFO download/SfM
  admission. `GSPLAT_RUNTIME_DOWNLOAD_SLOTS` and `GSPLAT_RUNTIME_SFM_SLOTS` each
  range1-6. This limits CPU/IO, never borrows another job's GPU. Original0-5
  exclusive leases and systemd cancellation semantics remain. Persist waits
  separately and deduct them from processing; process-exit file locks cannot
  permanently deadlock work.
- `OOOSPLAT_FEATURE_REUSE_PROFILE=gpu-lru-exact-v1`: cache SuperPoint GPU tensors
  within one job with identical official LightGlue, parameters, float32 inputs,
  and HLOC outputs. No feature/threshold reductions. Budget is30% of initial
  free VRAM capped at12GiB; LRU evicts old entries. Do not copy all image pixels
  to GPU. One persistent HDF5 writer propagates disk errors and bounds pending
  outputs. Process exit releases cache.

All switches default off; old/in-flight jobs without explicit settings retain
their behavior. Require regression, real CUDA per-pair equivalence, and complete
pipeline acceptance before deployment. Defaults are not optimal-throughput
claims: measure batch throughput and first-job latency.
