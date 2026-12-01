# GPU Phase Admission and Feature-Extraction Acceptance

Each job still exclusively leases one GPU from cards 0-7. Frame selection,
feature/matching parameters, BA, 15K training, and Gaussian budgets are unchanged.

## Diagnosis: 2026-11-16

Jobs 307/312 acquired GPUs 2/1, then spent several minutes decoding/selecting
frames on CPU. Other projects started compute processes in that interval, each
occupying approximately 40 GB. COLMAP CUDA initialization reported
`cudaSetDevice: out of memory`, followed by per-image failures. SiftGPU still
exited with status 0: 1200/1200 counted processed attempts, not successes. The
database contained zero images/features; downstream matching only later reported
`matching requires at least two prepared COLMAP images`.

## Fix

- Recheck at actual GPU phases in addition to job/subservice admission. Main-map,
  extension, training, and joint recapture paths are covered. External compute
  PIDs receive no exemption by name, VRAM allocation, or utilization.
- Identify owned processes only through this supervisor token and the exact
  systemd cgroup. Legitimate parent-held tensors are not external occupation.
  Do not trust a whole-user cgroup, unreadable information, or failed probes.
- Wait for external occupation to clear; never terminate external programs.
  Record waits in the same timing database, deduct them from processing, and
  close records on cancellation. Feature-extraction waits do not hold SfM CPU slots.
- Validate actual image, keypoint, and descriptor records after SIFT, not merely
  progress/exit status. On CUDA error stop only this extraction subprocess,
  archive the failed database/WAL and original logs, restore the pre-extraction
  baseline, and retry identical images/GPU/parameters up to three times. Do not
  mix partial failed features or fall back to CPU.
- Do not blindly retry non-CUDA input errors. Missing valid features fail at
  extraction rather than falsely reporting success.

## Boundary

Other projects that ignore these locks can still claim a card after phase
admission. Rechecks reduce the race window and CUDA recovery handles residual
races. Global exclusion requires server-wide scheduling or a shared GPU lock
used by every project. A lease is not a guarantee against external occupation.

Existing in-flight jobs keep their frozen source. New release directories affect
only new jobs. Preserve failure logs and old successful artifacts.
