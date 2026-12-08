# Stage4 Photo WorldMirror Alignment Compatibility Fix

On2026-09-27 full testing found image manifests with input_kind=images and
source_fps=null, while align_worldmirror_gaussians.py unconditionally converted
float(source_fps) before same-name camera pairing. Existing shell recovery
treated TypeError as unsuccessful alignment and used pure SfM. Completed jobs
of this type do not demonstrate WorldMirror geometric rejection.

Only input semantics change, not gates/budgets:

- Photos match original image identities by name, without requiring/inventing
  FPS. No corresponding camera means no pair.
- No nearest-video-time or offset search for photos. Report null FPS and
  matching_basis=image-identity.
- Videos retain same-name priority, nearest timestamps, and offset search;
  invalid video FPS errors explicitly.
- Sim(3),RANSAC,inlier/error gates,and full Gaussian transform remain unchanged.

## Verification

```bash
PYTEST_DISABLE_PLUGIN_AUTOLOAD=1 python -m pytest -q -c /dev/null scripts/tests/test_align_worldmirror_images.py
```

Requires NumPy/pytest. COLMAP loading is fixtured; real NumPy Sim(3),full main,
binary PLY IO,and Gaussian transforms execute. Two key cases fail on old code;
13 pass after the fix, including old video behavior.12 backend/shell entry
regressions pass; shell entry was not changed.

Isolated CPU replay used four real saved A100 camera sets/full WorldMirror PLYs,
with no online job/model changes. Original gates:position RANSAC8%,median
center8%,rotation6degrees,min6 inliers.

| Scene | Same-name cameras | Inliers | Median center/radius | Median rotation | Full Gaussians |
| --- | ---: | ---: | ---: | ---: | ---: |
| Activity long | 52 | 42 | 5.205% | 1.273deg | 4,902,748 |
| Classroom long | 53 | 33 | 5.123% | 1.132deg | 4,902,533 |
| Kokko long | 54 | 21 | 4.461% | 1.090deg | 4,901,680 |
| Olohuone long | 58 | 44 | 4.944% | 1.398deg | 4,900,175 |

All exited0 and exported complete aligned models in3-4seconds; source PLY
size/mtime stayed unchanged. This proves alignment/export, not final gsplat
visual acceptance. Remote isolation:
/data/3dgs/3dgs_experiments/benchmark_expansion_20260926/image-fps-alignment-replay-20260927.
Local /home/developer/stage4_online_benchmark_20260926/ contains
image-alignment-fps-failures.json and image-alignment-fps-replay-results.json.

## Release and Retest

At this note's creation the fix was not applied to production; isolated scripts
are not deployed fixes. Do not alter queued fixed-SHA entries or interrupt
mapping/training. Retain original failures/pure-SfM artifacts, switch safely,
then resubmit affected inputs to the queue tail with version/original-job links.
Distinguish TypeError fallback from genuine geometric rejection; the whole batch
is not a single-version controlled experiment.
