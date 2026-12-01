# Cloud iOS development and validation

Build only the cloud App, Bundle ID `com.guanzhen.splatcapture.cloud`. Platform login, uploads, progress, reprocessing, and cloud artifact APIs retain existing cloud behavior, without depending on local-edition server entry points or changing A100 algorithms.

## Current version: 1.7.21 / build40 (2026-11-23)

Indoor capture uses native Apple ARKit world tracking: **panorama → middle-height lap → high lap → low lap → optional fill-in**. Panorama creates16-72 directions from actual field of view, presenting one target ring at a time and allowing stationary rotation. At middle height, hold the phone level near the chest and walk slowly around the perimeter. Middle/high/low each retain24 directions and use real position, height, and motion. Only actually encoded camera frames with valid tracking update records; timers never fill coverage. Guidance is not burned into video. Initial video encoding remains required; this is neither every system-camera capability nor lossless RAW recording.

Capture UI, native help, live prompts, and recapture dialogs share revised guidance: chest-level baseline; high near eye level looking down about45 degrees; middle level at chest; low near knees looking up about45 degrees. Walk along walls facing inward, then fill missing areas.45 degrees is composition guidance, not a new precise-angle/knee-measurement gate. Existing height/motion/localization math and recording code remain unchanged. Help covers all five stages. Cross doorways continuously with overlap, and enter missing areas from already-clear areas. Rings/previews do not guarantee coverage of every surface.

Recording specification moved from top-right to beside the top timer, leaving room for the system camera privacy indicator. Layout handles no-safe-area and asymmetric left/right notch insets without hiding system indicators or changing camera output, orientation, or resolution.

Cloud UI retains progress identity checks, reprocessing, recapture version viewing/deletion/processing as a new dataset, and collapsed detailed timing. Actual total processing remains visible, excluding queues. Live phases use timing labels; failures show friendly messages/codes only. See [public progress and errors](3dgs-public-progress-and-errors.md). A100 reconstruction parameters are unchanged.

The indoor inset uses bundled Core ML depth from the same Depth Anything V2 Small weights as Android, fixed336 x252 input and FP16. It carries only recorded-frame RGB and ARKit intrinsics/poses, estimates/aligns depth in background, and accumulates voxels up to22,000 visible points. It does not use ARKit sparse points or platform depth for the inset. The recording writer, upload, and five-stage guidance remain unchanged.

This version compiled/signed on M1 Air / Xcode27.2 and installed in place on iPhone12, with build40 read back. Earlier Mac Core ML comparison for the same model had p95 relative error1.9%; six native inset simulator tests passed. An existing pause/resume test previously failed because the simulator encoder rejected frames; long recording/4K were not accepted. See [build40/history](../installers/ios/README.md). Development signing is limited to registered devices/validity, not TestFlight or App Store distribution.

## Mac build

Install full Xcode/iOS Simulator, complete first-launch components/license acceptance, and install Node.js24 LTS. Repository `models/mobile-depth/ios/RoomDepth.mlpackage` is direct build input; the script validates/precompiles it, with no separate weights download. From repository root:

```bash
bash scripts/verify_ios_cloud_macos.sh
```

Default two build jobs suit an8GB M1. The script synchronizes only `apps/mobile`, builds the simulator, runs native tests, launch-screenshot checks and cloud API contracts, and builds unsigned iPhone Release. Cloud includes matching progress, metrics, and image-packaging components; local App installation/build is unnecessary.

Output: `artifacts/ios-cloud-verification/`. Do not commit logs, screenshots, build caches, login data, private keys, or separate signing files. Historically delivered IPAs are documented in [installers/ios](../installers/ios/README.md); packages contain required runtime signatures/development profiles but no signing private keys. Public migration excludes installer binaries.

## Physical-device installation

Open `apps/mobile/ios/App/App.xcodeproj` in Xcode and select your Team under Signing & Capabilities. Connect/trust the Mac, enable Developer Mode as prompted, select the iPhone, and run. Never put Apple passwords, certificates, or platform tokens in source.

Alternatively build only development-signed cloud edition (no local build or automatic installation):

```bash
export IOS_TEAM_ID='<your Apple Developer Team ID>'
bash scripts/build_ios_cloud_device.sh
```

Default two jobs; `IOS_OUTPUT_DIR` can name a nonexistent output directory. Outputs are development-signed `App.app`, `SplatCapture-Cloud.app.zip`, and standard `Payload/App.app`-structured `SplatCapture-Cloud.ipa`, not universal installers. If first launch requires trust, personally trust the developer in Settings → General → VPN & Device Management. Signature errors cannot be fixed by bypassing trust. For SSH `errSecInternalComponent`, unlock the signing keychain personally on the Mac and retry with the same valid identity; never store keychain passwords in scripts.

Unsigned `.app`/IPA is not an installable release. Signing/installation, camera permission, orientation/clarity, Photos saving, video/image/ZIP upload, progress, and model/MP4 previews all require device acceptance. Simulators cannot validate AR cameras.

## Historical fix: stable guidance rings (1.7.6/build25)

Users reported rings disappearing due to low light/features. Indoor code additionally gated ring visibility, direction hits, and inset sampling with custom brightness/gradient thresholds, potentially hiding rings despite normal ARKit tracking. These custom indoor filters were removed, retaining native tracking state, actual encoded frames, and visibility checks. Object prototype logic and original recording remain unchanged.

Normal ARKit tracking displays measured direction rings. Limited tracking freezes the previous screen position and fades it, without projecting unreliable poses or counting faded rings as captured. Before first localization, show only a fixed center dot, never fabricate3D targets. Truly out-of-view targets are not moved artificially onscreen. Wall/fill-in stages already hide panorama rings. Restore real projection when tracking recovers. Text follows ARKit initialization, excessive motion, insufficient features, and relocalization, without custom indoor darkness thresholds.

All59 native tests passed: original56 plus freeze/fade, nonfabricated targets, and stage hiding. Bridge/indoor/object/scope checks passed. Preserve1.7.5 landscape/button fixes, native ARKit, same camera buffer/writer. DEBUG adds at most32 pure-state events for taps, start rejection, recording start, first frame, and confirmed retake; no images, poses, accounts, or tokens. Signed in-place installation/launch on iPhone12 verified1.7.6/build25 without uninstall/data clearing. Real new recording still awaited user confirmation; automated tests are not complete scan acceptance.

## Landscape and recording-start fixes (1.7.5/build24)

Fault-device diagnostics showed844 x390 viewfinder but portrait camera orientation and no recording. This applied a portrait transform and kept the old landscapeRight-only start condition false. Old simulator tests checked known matrices but missed the lifecycle state where view dimensions had rotated before scene orientation.

Use iOS16+ `windowScene.effectiveGeometry` to synchronize size/orientation during layout, appearance, rotation completion, foreground return, native scene geometry changes, and start taps; send both to the serial ARSession queue. If landscape size still has stale portrait orientation, resolve from requested landscape orientation; support both landscape sides. Preview and direction-ring projection share UI orientation. Inset colors still sample original YUV sensor coordinates, unaffected by UI flips. Video locks existing orientation metadata at recording start without changing pixels/writer.

The start button is no longer silently disabled by stale cache. On tap, inspect the latest frame and native tracking state; missing frames, orientation transitions, and tracking-not-ready receive short prompts, **without bypassing ARKit tracking requirements**. DEBUG includes tap count, start rejection, real encoding state, and duration, limited to dimensions/state rather than images, poses, or accounts.

Localization has always used Apple `ARSession + ARWorldTrackingConfiguration`. This fix explicitly uses gravity alignment while retaining horizontal/vertical planes and camera formats. Native ARKit visual-inertial odometry fuses cameras/inertial sensors; no custom SLAM or coverage-UI geometry is substituted for localization. References: [Apple World Tracking](https://developer.apple.com/documentation/arkit/understanding-world-tracking), [scene geometry requests](https://developer.apple.com/documentation/uikit/uiwindowscene/requestgeometryupdate(_:errorhandler:)).

All56 native tests passed (original51 plus five cases for real failure geometry, both landscapes, transitions, start conditions, and hit areas), plus nine cloud mocks and bridge/indoor/object/scope checks. Signed in-place installation/launch verified iPhone12 version1.7.5/build24 without clearing data. Real viewfinder direction, start/timer, and saving still require device/user acceptance; simulator tests do not prove indoor scanning. Android, A100 algorithms, platform contracts, main, and release repository unchanged.

## UI development: learning from Remy indoor UI (1.7.4/build23, unaccepted)

On the evening of2026-10-27, the user explicitly requested continued study of Remy guidance/UI. Changes on an isolated cloud-iOS branch used saved consecutive public playback from the same [official indoor demo](https://www.bilibili.com/video/BV13HwHzvE37/). Lack of a public complete indoor SDK is not a reason to avoid studying visible UI; these style changes are not a full private-algorithm reproduction.

- Scale controls by landscape height: small timer/adjacent red dot, slim left status bar, top-right resolution, bottom-left outlined transparent retake, bottom-right white capsule action. Visible buttons shrink, but hit targets remain at least44pt.
- Remove the invented three-segment progress bar. Left status reflects only this project's ready/recording/paused states, not whole-room coverage. Original fine text was unreadable and is not claimed as a verbatim reproduction.
- Retain fixed solid white dot and one hollow target ring; hide aiming rings during wall/fill-in. Inset is top-right during panorama and bottom-center in later stages, with lightweight stage transitions respecting Reduce Motion.0.28 seconds is this project's duration, not an asserted original parameter.
- Normal panorama prompts have no large color block; wall/fill-in/errors use compact translucent rounded backgrounds. Layout avoids notch/bottom safe areas and shows real recording duration while paused.

`RoomHUDLayout` centralizes layout; `RoomChromeButton` separates appearance and hit targets. Only HUD, controller prompt styling, and stage relocation animation change. World tracking, target decisions, sparse-point data, platform APIs, and writer stay unchanged, especially the confirmed1.7.2 orientation files/matrices. Original object code remains.

All51 native simulator tests passed (original47 plus four for safe areas/hits, prompt style, real pause status, and stage reordering), alongside cloud mocks and10 offline web-layout cases. Three-stage attachments are synthetic UI on solid backgrounds, not iPhone photos or Remy-equivalence evidence. Signed build/deep/strict validation passed. After explicit in-place-install authorization, iPhone12 launch/readback verified1.7.4/build23 with same Bundle ID and no data clearing. Appearance and real scanning still awaited user acceptance.

Outstanding independent work: original inset content/coverage rules, specific missing-area guidance in wall/fill-in, and pause/finish interactions without complete reference. The inset still shows this project's measured sparse features; black areas cannot directly mean uncaptured space, and closer UI does not establish identical end-to-end guidance.

## Historical development build: three-stage indoor scan (1.7.3/build22, rejected, not Remy-aligned)

**Acceptance on2026-10-27: requirements not met.** The user required Remy's indoor appearance/functionality and explicitly rejected this build. This is an implementation record, not an accepted specification.47 automated tests, synthetic screenshots, and installation do not establish equivalence. Do not claim alignment by adding a few controls or a custom sparse inset. Preserve camera orientation/recording pipeline.

Largest gap: the inset stores measured XYZ/RGB, without verified original view-coverage states or missing-area policies. Panorama uses project-defined angular thresholds; wall/fill-in mostly generic text. These are not validated reproductions. The public KIRI repository initially yielded Android camera/display SDK and cloud API documentation, not an integrable Remy indoor-iOS guidance module; calling cloud reconstruction does not satisfy this requirement.

Follow-up correction: upstream does have [`SDK/iOS`](https://github.com/Kiri-Innovation/KIRI-ENGINE-SDK-API/tree/main/SDK/iOS); it is incorrect to say Android-only. Public full-use documentation covers ordinary/advanced cameras, model display, and recording. SwiftPM `ios` points to binary1.1.4, but documented APIs did not expose indoor coverage guidance. At this point the binary had not been downloaded/integrated; do not infer unpublished capabilities or replace ARKit recording with ordinary camera SDK functionality.

Later on2026-10-27, read-only inspection of public1.1.4 binary confirmed397954 bytes, exact upstream SwiftPM SHA-256, and ZIP integrity. Its complete public Swift interface exported no indoor-coverage guidance, and the framework did not directly depend on ARKit. It was not installed/executed, and project/device dependencies were unchanged. This public route cannot supply original Remy indoor guidance; ordinary recording controllers are not substitutes. No conclusion is drawn about private vendor components.

Physical1.7.1 feedback: portrait-oriented camera inside landscape UI and unsuitable guidance.36 geometry/layout tests and a working homepage do not establish camera or Remy-effect acceptance.

1.7.2 replaced indoor `ARSCNView` auto-orientation with `AVSampleBufferDisplayLayer`, directly displaying original `ARFrame.capturedImage` and explicitly applying `ARFrame.displayTransform(for:viewportSize:)` orientation/aspect-fill. Guidance projection shares actual orientation/viewport. Transform display only, not saved pixels/resolution/encoding. Keep only the latest pending buffer, without accumulating ARFrames. Object mode retains SceneKit. The user confirmed restored preview orientation;1.7.3 preserves this display path/writer.

1.7.3 corrected previously inferred controls using consecutive public playback of the same official tutorial: fixed solid aiming dot, independent hollow target, one target advanced on hit, slim left status bar, white Next button, and stage-positioned rounded inset. **Controls, synthetic screenshots, and passing tests do not mean complete Remy acceptance.** Inset algorithms, precise sizing/animation, and coverage rules lack public source; distinguish verifiable appearance from independent implementation below.

Based on the capture flow actually visible in normal public playback of the [official Remy indoor tutorial](https://www.bilibili.com/video/BV13HwHzvE37/), the default App entry became landscape with three continuous stages, not a renamed object trajectory sphere.

1. **Panorama**: turn slowly near room center, moving the single hollow target onto the fixed solid white dot. Advance only after a valid recorded-frame hit; no historical checkmarks. Targets indicate direction, not fabricated measured wall points. Stationary turning is useful here. Inset top-right.
2. **Wall scan**: tap bottom-right Next, then walk slowly around the perimeter, scanning walls/furniture vertically. Panorama does not mean the whole room is captured; real translation/parallax remains necessary.
3. **Fill-in**: tap Next again and change position to capture corners, occlusions, and details. Bottom-right becomes Finish Capture. Top-left Close always opens finish/continue/discard confirmation. Wall/fill-in hide panorama aiming rings, with bottom-center inset and a short prompt above.

Top timer, left stage hint, bottom-right Next/Finish, and white direction ring follow that visible layout. Old1.7.0 cyan/orange coverage/top-down UI is not mounted, though prototype/object code remains. Users explicitly switch stages; no timed completion or full-direction requirement to finish, no whole-room100% or stage-as-quality-certification claims.

Direction records require successfully encoded, normally tracked, valid camera frames and survive reference-anchor relocalization. Actual field of view generates sequential rightward targets with3D sightline alignment, not nearest-unrecorded-direction jumping or same-azimuth hits at wrong pitch. Spacing, tolerance, and feedback duration are project-defined, not published Remy numbers. Stage switching remains manual without a full-direction gate.

Inset displays **ARKit sparse features and original-frame colors from actually recorded frames**: approximately8cm-grid deduplication, at most12,000 points,600 per update, about2Hz. Invalid tracking, preview, and pause add nothing; unknown areas are black. This independent feedback is **not a verified Remy algorithm or dense reconstruction**. Black does not directly mean uncaptured. Left stage bar is not whole-room completeness. Retake clears video/points only after explicit second confirmation.

All three stages share one ARSession, writer, and pause timeline; Next resets neither video nor coordinates. Encode original `ARFrame.capturedImage` with existing camera format/H26416Mbps; choose MP4 orientation metadata from actual orientation without rotating/scaling pixels. Indoor is landscape; retained object mode portrait; exit restores platform portrait and existing safe-area/390px layout. Cloud APIs/login/upload/processing, Android, and A100 unchanged.

**Explicit gaps**: original rounded-inset content/update algorithms are unconfirmed; current measured sparse points do not fabricate dense clouds. Low-resolution tutorials cannot guarantee identical fonts/animation sizing, left-bar semantics, private coverage, or cross-platform localization. Edited tutorials cannot establish real dwell thresholds. This reproduces verified visible controls, not private Remy source. Installation and real walking/saving acceptance follow private reports, not compile success.

`RoomCaptureTests` covers single-target advance, pitch rejection, FOV adaptation, no record updates without encoding/during pause/bad tracking, stage/inset changes, anchor correction, landscape transforms, and small-screen HUD. `RoomPreviewTests` covers sampling gates, coordinate correction/deduplication, and colors. Retained object/timeline/indoor prototype tests bring the total to47 passing native tests. Solid-background attachments are synthetic UI, not phone-camera screenshots. Independent `CaptureDeviceChecks` still requires the user personally authorizing iPhone UI Automation; never bypass passcodes or count unrun device cases as passed.

## Retained indoor prototype: 1.7.0/build19 (not App default)

**Historical prototype, not current App behavior.** The user later required Remy-equivalent indoor guidance; this independent1.7.0 approach failed that requirement and was replaced by the three-stage flow above. Do not release it as aligned. Prototype source/tests remain and server is unchanged. References/unconfirmed points are in private `3dgs_api_tests/20261026_remy_reference/room-guidance-observed.json`, excluded from Git. Do not conflate the March indoor demo and October tutorial with outdoor footage into one version's complete specification.

App explicitly uses `GuidedCaptureController(mode: .indoorScene)`, no longer requiring orbit around one object. Native projects can still create `GuidedCaptureController(mode: .object)`; original geometry, target ring, trajectory sphere, and regressions remain, but App exposes no object-mode button.

Indoor flow first walks continuously across the room, then fills walls, furniture, corners, and heights from different positions. Actual ARKit poses/visible3D features are grouped into approximately45cm local regions. Light markers mean discovered but unrecorded, orange means one valid capture position needing another angle, and cyan/check means at least two recorded positions with sufficient positional/angular difference. Stationary rotation/waiting never counts as complete capture.

Bottom shows a top-down sketch of measured regions/capture path instead of an object sphere. A lit path does not mean every adjacent surface was captured. Region changes require no manual targeting; historical regions persist and ARAnchor corrections update map coordinates. Tracking loss pauses coverage; recovered location continues. Only explicit relocalization clears old coordinates, after the user chooses save/discard for existing video.

Update observations only for the same successfully encoded, tracked, valid frame, never by time. Display at most24 markers with at least45px spacing; cap map at6,000 measured regions and path at1,800 samples. On non-LiDAR iPhone12, white walls, occluded and unseen areas remain unknown: **no fabricated complete walls, whole-room100%, or guaranteed reconstruction quality**. These regions/thresholds are project heuristics, not unpublished Remy algorithms.

This changes only cloud-iOS guidance, not original pixels, encoding configuration, Photos saving, pause/resume, platform upload/progress/artifacts, or A100 reconstruction. Android unchanged. Device installation/movement acceptance is recorded privately; a source version number is not installation proof.

Validation: `node scripts/test_ios_indoor.mjs` checks default entry and retained object code. Swift `IndoorCaptureTests` covers no preview/rotation false fill, lateral parallax, revisits, localization corrections, lost tracking/pause, and small screens. Solid-background test screenshots are synthetic, not measured interiors. Separate `CaptureDeviceChecks` XCUITest runs only after personal UI Automation authorization, never guessing/bypassing lock-screen passcodes.

## Retained object-scanning code and historical Remy references

iOS uses native ARKit world tracking, camera images, and bundled depth models. Guidance needs no additional authorization, model downloads, or LiDAR.1.6.9/build18 adds direction hints, pause/resume, and interruptions to1.6.8/build17 target ring/sphere. Installation/device acceptance follows verification records, not changed version numbers. UI references public Remy demos: white spatial target ring, bottom translucent sphere, pink record/stop, top timer, removing full-screen colored dots. Only visible interaction is referenced; no branding/private code or claims of identical algorithms/localization/animation pixels.

Targets come from ARKit plane raycasts or actual nearby3D features and use `ARAnchor`. Without measurement, request relocalization rather than inventing a fixed-distance anchor. Start locates the current target; screen taps/bottom-left locator switch areas, and selecting an existing nearby target preserves its coverage.

The sphere records real camera-relative directions (9 elevation bands x24 azimuths), increasing only with encoded video, usable tracking/image, target in view, and valid translation. Bright dots mean recorded directions, dark unrecorded, solid ring current direction, dashed ring nearby suggestion. Rotation/waiting/preview never fills by time. This heuristic is **not whole-room surface completeness or reconstruction quality**, nor a hard finish gate. Records remain per target; one completed object does not mean the room is covered.

Guidance is not burned into video. Recorder receives `ARFrame.capturedImage`, encodes MP4 at actual ARKit dimensions, and saves to Photos; top-right shows actual resolution. Encoding is necessary, not lossless/system-camera-equivalent or every system resolution. Ordinary fill-in prompts disappear briefly; errors/out-of-view receive short prompts while the sphere guides direction. Pixels, encoding parameters, cloud APIs, and A100 algorithms remain unchanged. Pauses omit frames; resumed timestamps remove waits, so the entire writer cannot be described as byte-for-byte unchanged.

## Historical retained-object reference table (2026-10-26)

Implemented means project code and automated coverage exist, not demonstrated Remy-equivalent localization/quality in the same scene. Do not infer undisclosed rules as official behavior.

| Item | Verifiable Remy reference | Project implementation/validation | Boundary |
| --- | --- | --- | --- |
| Full-screen viewfinder, target, record/stop, timer | Website demo11-18s | White world ring, pink record, actual timer; small-screen/notch HUD tests | Implemented; dynamic device comparison still needed |
| Coverage sphere | HarmonyOS SDK description; sphere visible in community-video thumbnail | Real camera/ARAnchor directions; dark unrecorded dots, solid current ring, dashed suggested ring/arrows | Implemented; private partition/fill/animation unknown, no pixel-equivalence claim |
| Fill-in direction hints | SDK explicitly describes pose-driven missing-area prompts | Unrecorded/orbit direction drives left/right/height; distance is a project heuristic | Geometry tests pass; not whole-room surface completeness |
| Prevent stationary rotation from filling | Public thresholds undisclosed | Count only encoded/tracked/in-view frames with displacement; no rotation/wait/preview fill | Project safeguard, not official Remy threshold |
| Area switching/revisit | Public indoor tutorial shows different areas, not automatic stage implementation | Taps/locator switch measured targets; revisits retain directions | Multitarget geometry tests pass; no automatic room partition/route planning |
| Localization correction/recovery | Remy strategy unpublished; Apple ARKit guidance used | Anchor translation/rotation corrects coverage; pause/relocalize, then explicit save/relocalize on failure | Transform tests pass; real occlusion/call recovery awaits iPhone |
| Stop confirmation, continue, preserve video | No complete reference proving original three-button flow | Finish/use, continue, discard; pause excluded, no long still frame after resume; delete only on explicit discard | Timeline/synthetic MP4 tests pass; device Photos path pending |
| Background protection | Remy unpublished | Finalize MP4 within OS grace, deliver on return; retain uploadable file if Photos fails | No recovery guarantee after OS kill; device lifecycle pending |
| Immediate dense spatial preview | SDK explicitly mentions dense preview | At this historical stage, recorded-video review/cloud previews only | **Not aligned**; sparse ARKit features are not dense preview; iPhone12 has no LiDAR |
| Pose-assisted cloud reconstruction/scale | SDK mentions pose-assisted reconstruction | ARKit poses used only for local guidance; upload/A100 unchanged | **Not aligned**; do not silently change cloud algorithm here |

References: [Remy website](https://www.remy3d.cn/), [demo](https://www.remy3d.cn/video/demo.mp4), [HarmonyOS SDK description](https://www.cnblogs.com/HarmonyOSSDK/p/19419681), [official indoor tutorial](https://www.bilibili.com/video/BV13HwHzvE37/), [Apple relocalization](https://developer.apple.com/documentation/arkit/arsessionobserver/sessionshouldattemptrelocalization(_:)). Website object demo downloaded/inspected. Indoor tutorial initially provided only metadata/thumbnails; later normal public playback verified core three stages, but no complete high-resolution native interaction recording was obtained. This historical object table is not the current indoor specification; community video is not official specification.

Device acceptance sequence: move/lock target → record orbit → verify rotation alone adds no direction → change height as guided → switch/revisit target → stop/continue → recover after occlusion/brief interruption → save/Photos playback/orientation. Real movement is required; simulators/synthetic MP4s cannot replace these checks.

1.6.7/build16 addresses iPhone auto-zoom risk from login inputs below16px and bounds page width, long titles, and landscape safe areas, only on native iOS. Android/web unchanged. Offline layout regression: after build run `node scripts/test_ios_viewport.mjs` (Chrome required; browser simulation, not device acceptance). Debug writes pure dimensions to App `Library/Caches/ios-viewport.json`, without accounts, tokens, or page text.
