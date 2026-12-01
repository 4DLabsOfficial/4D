# Five-Stage Indoor Capture Guidance

## Current Instruction Revision (2026-11-16)

Production Android60/1.6.20-standard and iOS36/1.7.17 unify capture UI, live
prompts, help, and recapture instructions. Establish chest-height baseline;
middle at chest level, high at eye level pointing about45 degrees down, low
near knees pointing about45 degrees up. Walk the perimeter facing inward,
then fill occlusions/doorways/gaps from other positions. Recapture starts in
clear original regions before entering missing areas, preserving real overlap.

Old waist/slightly-up and frontend three-stage prompts are removed from current
paths. Expandable help covers safe routes, avoiding floor/ceiling-only views,
continuous doorway transitions, and original gallery video. Direction records
and previews are not complete-surface coverage. Cross-platform tests cover
Android/iOS/Cloud/Local instructions.

Recording resolution1080P/4K and timer sit top-center, avoiding the top-right
camera-privacy indicator. Fullscreen-landscape safe area may be zero; safe-area
insets alone are insufficient. Preserve system indicators,48dp resolution touch
target, and recording size policy.

Only instructions/layout changed, not height/tilt/motion/direction criteria,
camera encoding, or reconstruction. Passed72 Android guidance +8 App tests,
four emulator UI cases (both landscapes, before/after recording,4K),63 iOS
XCTests, and browser help/recapture regressions. Installed/launched on iPhone12;
complete real-scene capture still requires user acceptance. Older versions,
branches, and waist guidance below are historical, not current delivery.

## Ordered Single-Target Panorama (2026-11-15)

Android55/1.6.15 and iOS source1.7.12/build31 restore prior ARKit ordered targets:
solid center reticle, one fixed pending direction, advance only while actually
recording with valid tracking and horizontal/vertical alignment. No12cm
translation requirement, heading-based target reselection, or timer-based
completion. Camera horizontal FOV determines16-72 directions:90deg gives32,
60deg gives55. Completion prompts the high stage; manual skip/back remain.

High/middle/low/gap stages retain24 directions, relative height/tilt/movement
checks. Five stages do not interrupt recording; limited tracking fades/freezes
guidance. Camera/encoding/resolution/model/auth/upload remain unchanged. This
iOS update synchronized source/resources only because the user's Mac was
unavailable; no Xcode/signing/install claim. Historical starting branch was
feature/room-guide-five-pass, preserving feature/android-remy-room-guide, based
on delivered Android1.6.8/code48 commit1489742 rather than old main/iOS prototype.

## Historical Version and Rollback

- Backup branch backup/android-before-remy-20261113; tag android-pre-remy-20261113
  points to1489742.
- Test package com.guanzhen.splatcapture.cloud.roomguide,1.6.10-roomguide-test/code50,
  launcher SplatCapture Room Guide Test, coexists with production.
- Only roomguide flavor enables BuildConfig.REMY_ROOM_GUIDE=true through the
  native plugin/Activity. Production, old recapture-test, and local packages
  originally defaulted off; this is not a web-controlled switch.
- Source rollback rebuilds from the tag in another worktree. Users can open
  original production without downgrading, deleting login data, or server rollback.
- No A100/algorithm/API/platform-token/production-package replacement and no
  4D/HyperX publication at that stage. iOS source only, awaiting Mac build.

## Reference and Limits

Based on observable [Remy indoor demo](https://www.bilibili.com/video/BV13HwHzvE37/)
and [HarmonyOS SDK description](https://www.cnblogs.com/HarmonyOSSDK/p/19419681).
This independently implements observable guidance, not the closed Remy SDK or
algorithm. Low-resolution reference and absence of current full native recording
prevent pixel/hidden-threshold equivalence claims. No Remy branding/proprietary
icons/private APIs/extracted code are used.

| Observable interaction | Implementation |
| --- | --- |
| Fullscreen landscape | SENSOR_LANDSCAPE; lock recording start orientation after fresh tracking/geometry validation |
| Panorama, middle, high, low, optional gaps | Chest-level after panorama; manual stages/back/skip without recording interruption or forced completion |
| Solid reticle + hollow target | Display-oriented pose/view/projection from the same ARCore session, not fake screen-fixed targets |
| Darkness/tracking loss | Keep/fade last target, stop unreliable coverage; do not discard low-texture recordings |
| Stages/timer/retake/end | Five-step sidebar, next-stage name, back/help, real elapsed time, retake confirmation, finish/continue/discard |
| Layered directions | FOV-based ordered panorama without translation; independent24-direction other layers |
| Movable spatial preview | Top-right, not low/foreground; Android drag/enlarge/rotate/zoom |
| Local spatial preview | Bundled metric depth and ARCore poses generate colored points; not randomly densified sparse features or scaled camera video |
| Clean camera background | No old full-screen red/green stripes; no burned-in coverage |

Unknown/not claimed: proprietary dense reconstruction/coverage, automatic finish
thresholds, all animations, HarmonyOS AR Engine internals, Remy cloud/pose
protocols.24 directions/speed/downsampling are project experiment parameters,
not official constants. Panorama is not whole-room coverage. Without reliable depth, show a waiting/unavailable message rather than fabricated points.

## Historical Capture Steps and Criteria

Hold landscape at chest height and calibrate on start without entering body
height. Panorama: rotate slowly, align reticle with hollow target, wait for
confirmation; walking optional. Historical sequence then high at eye level
slightly downward, middle at chest, low at waist slightly upward, then gap fill.
The current revision above supersedes waist and ordering instructions.

Face inward from the perimeter, retaining furniture/corners/doorframes instead
of close blank walls. Change height slowly while recording. Back retains layer
directions; skip does not mark complete; confirmed retake discards recording and
clears all guidance. Complete each room before continuously crossing doorways.

Panorama uses FOV targets and two-axis confirmation only during real recording,
not the following movement gates. Other-stage experimental gates: high/low at
least0.18m from baseline, middle +/-0.15m; high tilt-60 to approximately+6deg,
low approximately-6 to+60deg, middle+/-45deg; successive valid translation>=0.12m.
Speed>2m/s or rotation>1.2rad/s prompts slower motion without credit. Tracking
loss, gaps>2s, or jumps break continuous paths but preserve directions. At least
4m path/12 directions/return within0.6m only prompts Returned to start, never
auto-advances or declares room completion. Tune after device tests; not standards.

Direction records are not surface coverage or quality percentages. Lit directions
do not prove hidden/occluded surfaces complete; preview is not layer completion.
These checks affect guidance only, not recorded video or server SfM ground truth.
See [Postshot capture](https://www.jawset.com/docs/d/Postshot%2BUser%2BGuide/Capturing%2BGuidelines).
The requested five-stage design is not a pixel-perfect Remy claim.

## Historical iOS Source Synchronization

apps/ios-native default room entry shares stages, independent records,
height/tilt/movement prompts, and manual navigation. ARKit
ARWorldTrackingConfiguration/VIO remains. Both Android and iOS now use bundled metric depth
and platform-specific camera poses to generate accumulated point clouds.
Object guidance remains outside room entry.
ARFrame pixels were encoded unchanged in orientation/dimensions/bitrate.
Prepared1.7.7/build26; Linux checked source/bridge only. Mac/iPhone build,
signing, install, and real ARKit/orientation/recording awaited availability;
the branch had no new iOS package then.

## Camera and Privacy

Retain Camera2 SharedCamera -> independent MediaRecorder surface, resolution,
bitrate,FPS,transport, and supported1080P/4K/8K without silent downgrade.
ARScene exclusively owns the session; Tracker only consumes it. Original video
has no UI and is saved through native gallery flow before existing upload.
Images/history/reprocessing/recapture/task-identity validation remain.

Cloud login is for platform tasks/uploads; guidance does not read platform tokens.
Android still needs camera permission and compatible ARCore system components;
initial ARCore installation is separate from offline spatial preview.
Projection uses [ARCore display orientation](https://developers.google.com/ar/reference/java/com/google/ar/core/Camera),
not guessed sensor orientation.

## Build and Acceptance

Run `3dgs/scripts/build_room_guide_android.sh` with Java21/AndroidSDK, Node dependencies,
and verified offline models in `models/mobile-depth/`. Never commit tokens or signing private keys.
Tests cover flow, invalid/duplicate/unrecorded frames, projection, memory,
native-camera policy, and upload. A non-exported debug-only layout fixture checks
Compose stages/navigation, not camera/VIO/depth/color/coverage/image quality;
it is absent from production flavor/release library.

Device checklist: permissions/login, both landscapes,1080P/supported higher
resolutions, start, low-texture recovery, continuous stages/height separation,
real preview, retake/back/background interruptions, gallery orientation/quality,
native upload, existing tasks. On2026-11-15 the user authorized production
promotion; automated/build success does not replace real movement/camera acceptance.

# Production Cloud and Recapture Versions (2026-11-15)

- com.guanzhen.splatcapture.cloud1.6.15-standard/code55 enables five stages and
  same-signature upgrades; roomguide test is no longer the production entry.
- Existing tracking/recording/platform auth/model behavior remains; no complete
  closed-source Remy claim.
- Expanded cards show recapture versions, not duplicate Original. Each uses its
  dataset name plus Recapture #DatasetID even with equal names. No default-preview
  badge/status suffix. Main card still opens original; associations unchanged.
- Process as new dataset copies only that recapture MP4/ZIP, balanced, not merged
  model. Persist UUID/request for retries; after new_dataset_id, open new task
  without reuploading.
- Delete uses dedicated root/child endpoints, confirmation, and platform cancel
  for running jobs. Original/siblings remain. Deleting current preview returns
  to original, clears matching native/Blob caches, and rejects late callbacks.
- Permissions files:update/files:delete; platform login token only, no algorithm
  key/developer token.
- scripts/build_cloud_android.sh builds production; historical private models
  arrived via environment with SHA verification. iOS shares frontend/ARKit stages
  but signing needs separate Mac validation.
