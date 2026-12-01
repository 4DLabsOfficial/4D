# 5,000-Image Main Map / Five-Million Standard Gaussian Comparison

Enable only through these two explicit overrides; pinned OOOSplat source and
default presets remain unchanged:

```sh
export OOOSPLAT_MAIN_MAP_IMAGES=5000
export OOOSPLAT_BALANCED_MAX_SPLATS=5000000
```

Up to5,000 images use original incremental SfM; larger inputs retain two-level
SfM. Matching keeps its500-image threshold. Videos retain sequential/loop
matching rather than full all-pairs.

Standard training remains15,000 steps, original resolution, and existing
densification/pruning/3D-filter settings. Only the densification ceiling rises
from1M to5M; actual counts may be lower and VRAM/time require measurement.
Each job freezes and labels its override without altering existing jobs/results.

An independent API/queue can start with these variables; the scheduler passes
both into actual systemd jobs. Without overrides defaults remain500/1M. Use only
GPUs0-5 for this experiment.

For manual App-upload tests, the existing online worker's systemd drop-in can
set the two overrides. Restart only the scheduler; API/upload contracts stay
unchanged. Both Apps still submit standard without experimental variables or new
tier selectors. Already-started jobs retain their configuration.
