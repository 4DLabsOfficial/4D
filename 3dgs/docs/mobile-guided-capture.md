# Mobile guided capture

The Android capture flow provides live guidance for the production `stage`
reconstruction pipeline.  It is not a time-only recording tutorial: a view is
counted only when it is useful to the downstream multiview reconstruction.

## Product references

- Apple Object Capture uses a capture dial to expose missing angles and asks
  for overlapping passes at multiple elevations:
  <https://developer.apple.com/videos/play/wwdc2023/10191/>
- RealityScan exposes the live point cloud and camera/image connectivity so
  operators can return to areas with weak or missing coverage:
  <https://dev.epicgames.com/documentation/realityscan-mobile/realityscan-camera-view>
- Polycam Guided Mode recommends approximately 70–75% overlap and multiple
  elevations while showing live reconstruction feedback:
  <https://learn.poly.cam/hc/en-us/articles/27425185907348-How-to-Use-Object-Mode>
- Android CameraX provides lifecycle-aware preview, image analysis and video
  capture with device-specific compatibility fixes:
  <https://developer.android.com/media/camera/camerax>

The implementation borrows the interaction principles, not their proprietary
reconstruction algorithms.

## Relationship to the server algorithm

The production server decodes the complete video at 8 FPS for COLMAP 4.2 and
feeds continuous, overlapping 1 FPS windows to WorldMirror before the final
distributed gsplat optimization.  The capture UI therefore measures:

| Signal | Capture rule | Why it matters downstream |
| --- | --- | --- |
| Tracking | At least 32 reliable local image features must remain visible | Avoids feature-poor input and disconnected COLMAP components |
| Adjacent overlap | Sparse patch tracks must preserve at least 58% measured overlap; the UI continues to target about 70% | Preserves feature correspondences at the server's 8 FPS decode rate |
| Novel view | The local optical flow or gyroscope must show a non-duplicate viewpoint | Stationary duplicates add runtime but not geometry |
| Parallax | A feature becomes green only after at least 3 useful observations with accumulated non-rotational flow | Rotation-only capture cannot constrain depth |
| Speed | Warn above 1.05 m/s or 78 degrees/s | Limits motion blur and adjacent-frame matching loss |
| Image quality | Reject dark, clipped, or low-sharpness observations | Prevents unusable views from appearing as completed coverage |
| Continuity | At least 16 seconds and 12 effective views before finish | Guarantees one complete 16-frame WorldMirror window |

## Coverage display

- **Red:** unseen or only one usable observation; scan this area.
- **Amber:** observed repeatedly but still lacks useful parallax; shift the
  phone sideways rather than only turning in place.
- **Green:** at least three useful views with sufficient baseline.

Coverage is attached to visual feature tracks, not elapsed time. The global
progress value is the share of all discovered tracks that reached green, so
revealing a new surface introduces red coverage instead of falsely increasing
completion. Returning to a recently scanned region restores the surviving
tracks; newly exposed surfaces start red.

CameraX, the sparse tracker and the gyroscope-based speed check are bundled in
the APK. The capture flow neither checks nor installs Google Play Services for
AR, which makes it usable on Android distributions without Google Play. The
native recorder writes to app cache and uploads the path through resumable 10
MiB TUS chunks, avoiding a second in-memory copy of long videos. The server
continues to treat the RGB video as the authoritative reconstruction input.
