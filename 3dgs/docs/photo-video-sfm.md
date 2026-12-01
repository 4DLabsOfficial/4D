# Photos and video use the same SfM route

For ordinary reconstruction, photos are already-decoded frames. They do not
pass through the video decoder or the video dynamic frame manifest. Both input
types use the pinned Sharp Frames focus score and Best-N selector. For photos,
Best-N uses natural filename order and limits its minimum spacing to what the
input count allows, so a set of at most 1200 photos retains all of its views.
Larger sets retain at most 1200. Photo files and any alpha channels are not
re-encoded by selection.

Use filenames that reflect capture order, particularly for paths through
multiple rooms. Lexical ordering inside the uploaded ZIP is not capture order.

After selection, sets of at most 500 prepared images (photos or video frames)
use native COLMAP with GPU SIFT exhaustive matching and no learned continuation.
Sets above 500 use a bounded exhaustive main map, followed by SuperPoint/LightGlue
matching on a temporal/main-map/retrieval candidate graph. The main map may use
fewer than 500 images: the cap is not a required count. The Brush recipe and
preview output remain shared. Selection does not guarantee registration; only
registered views are used by Brush.

Same-size photos retain shared intrinsics by default. Mixed sizes use
per-image intrinsics; the learned database preserves native image, camera and
rig IDs, candidate geometry uses the corresponding camera, and the separate
SIFT reshoot cache retains the final photo calibrations. Existing video and
recapture submission contracts are not changed.
