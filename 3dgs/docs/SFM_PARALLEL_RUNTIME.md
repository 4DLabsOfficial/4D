# Automatic SfM Threads and Detailed Timing

## Unchanged Behavior

Keep the 1,200 training-image ceiling, 500-image main map, all exhaustive
main-map pairs, temporal/loop candidates, feature counts, geometric thresholds,
GPU local/global BA, and standard Brush 15K/1M budget. Each job leases one GPU,
avoids external compute processes, and never stops another project's programs.

## CPU Threads

New jobs use `GSPLAT_RUNTIME_SFM_THREADS=auto`. COLMAP extraction, matching, and
mapping use `num_threads=-1` and their own hardware configuration. Remove fixed
outer `OMP_NUM_THREADS`/`OMP_THREAD_LIMIT` ceilings. Explicit positive values
support old frozen releases; 12 threads is no longer the default. SfM slots
remain independent from GPU leases.

Inner BLAS stays single-threaded to avoid a second thread pool per outer worker.
This does not restrict outer COLMAP/FAISS to one thread.

## Safe Parallel Retrieval

The packaged COLMAP 4.2.1 static BLAS showed memory corruption with automatic
FAISS threads; simply deleting serial settings is unsafe. Automatic mode routes
pure vocabulary retrieval and native matching commands that need vocabulary
indexing to a checksum-pinned thread-safe COLMAP 4.2 build.
`ooosplat_retrieval_runtime.py` records the actual command and binary identity.
Exhaustive main-map SIFT, extraction, mapping, and GPU BA retain the existing
4.2.1 build; SuperPoint/LightGlue and Brush are unchanged. Main-map execution
enters its existing adapter before selecting the index executor, rather than
switching the whole SfM engine.

Source: [packaged vocabulary-tree implementation](https://github.com/ooolabdev/ooosplat-colmap/blob/bd1fcf654d2dd8fefa1466999c190a246f83f4b9/src/colmap/exe/vocab_tree.cc).
Before deployment, verify candidate sets/order and registration/training on all
1,200 images. Small-scale success is not full-pipeline acceptance.

## Timing

Main-map selection, exhaustive matching, weak-match enhancement, main-map BA,
loop retrieval, and neural matching write actual boundaries directly into the
job SQLite ledger, not log markers filtered by the native CLI. The API reads
these intervals and subdivides existing wait-excluded processing intervals.
Overlaps count once; substages sum to processing time. GPU/CPU waits remain
separate and terminal timing freezes.

Do not invent missing end times after owners exit or backfill old timing using
new configuration. Apps display returned labels without a new package.
