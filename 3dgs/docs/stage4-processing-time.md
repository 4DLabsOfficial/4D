# Stage4 Actual Processing Time

List/detail timing uses scheduler stage started/finished records, not cross-stage
wall time from summary.json.

- processing_seconds: execution-interval union, counting overlaps once,
  including CPU preparation, model work, publication, and in-stage IO; not pure
  GPU kernel time.
- waiting_seconds: submission-to-end/current elapsed minus that union, including
  initial/stage waits and scheduling. Any active stage makes its interval processing.
- total_seconds: actual submission-to-end/current wall time.
- basis=stage_interval_union requires complete records. Missing/suspect/retried
  stages that overwrite old attempts yield null processing/wait and unavailable.
  Only durable proof that old attempts never launched permits zero execution:
  timing_never_launched records evidence SHA256 by job/stage/attempt. Every
  overwritten attempt needs evidence. Keep attempt counts; missing records of
  real execution are not zero.

Queries use one read-only SQLite snapshot without changing queue/timestamps/
training. Running intervals extend to now; processing freezes between stages;
terminal timing freezes at completion.

For installed clients, result_summary.elapsed_seconds also returns actual
processing. Legacy jobs without ledgers retain historical numbers explicitly
labeled Historical pipeline time. Original summary/PLY/SOG/MP4/checksums are
unchanged; downloaded summary retains old timing. Use API timing for new semantics.

Only API/hosted web resources hot-update; workers/algorithms/models/scheduling/
training stay unchanged. Old APKs receive corrected timing through compatibility;
new web UI also separates processing/wait/total without retraining.

## Android Packaging (2026-09-27)

Local APK bundles web assets, so server updates do not replace its UI.
1.3.1-stage4/code16 bundles detailed timing; old APKs still receive corrected
elapsed through compatibility. /home/developer/SplatCapture-stage4-1.3.1.apk SHA256:
4bd4a4604ee9d169408f962b4033156b5e9c3576d5273fc0a67ad4d4161aabbc.
Keep1.3.0; same signing supports upgrades.

Build,six unit tests,lint,signature,emulator install passed. GuidedCapture loaded;
native multi-image picker opened/cancelled. Bundled timing/images/public API
were verified without localhost:8765. No new reconstruction was submitted for
this packaging check: not a new real-device large-upload acceptance.54 online
records confirmed processing+wait=total,compatible elapsed,new hosted assets;
running mapping/training continued without server-task restarts.
