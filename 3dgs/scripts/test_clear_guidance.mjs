// Source and bridge contracts. This does not substitute for Android camera hardware tests.
import assert from 'node:assert/strict';
import { readFile, readdir } from 'node:fs/promises';

const root = new URL('../', import.meta.url);
const load = async path => readFile(new URL(path, root), 'utf8');
const module = 'apps/android-guidance/';
const guidance = module + 'src/main/java/com/guanzhen/splatcapture/guidance/';
const activity = await load(guidance + 'ClearGuideActivity.kt');
const producer = await load(guidance + 'RoomPreviewCapture.kt');
const geometry = await load(guidance + 'RoomPreviewGeometry.kt');
const metric = await load(guidance + 'BundledRoomMetricModel.kt');
const worker = await load(guidance + 'RoomMetricWorker.kt');
const service = await load(guidance + 'RoomMetricDepthService.kt');
const view = await load(guidance + 'SharedCameraGuideView.kt');
const recorder = await load(guidance + 'SharedCameraVideo.kt');
const manifest = await load(module + 'src/main/AndroidManifest.xml');
const bridge = await load('apps/mobile/android/app/src/main/java/com/guanzhen/splatcapture/GuidedCapturePlugin.java');
const requirements = await load(module + 'build.gradle');
const tracker = await load(guidance + 'RoomGuideTracker.kt');

for (const forbidden of ['com.nianticspatial', 'BundledGuidanceModel', 'GuidanceAuthorizationStore',
  'NSDKSession', 'ACCESS_TOKEN', 'SPLAT_GUIDANCE_MODEL_FILE', 'isAuthorized']) {
  for (const source of [requirements, manifest, activity, view, producer, geometry, bridge]) {
    assert(!source.includes(forbidden), forbidden);
  }
}
assert(!manifest.includes('android.permission.INTERNET'));
assert(requirements.includes("onnxruntime-android:1.22.0"));
assert(!manifest.includes('android.permission.ACCESS_FINE_LOCATION'));
assert(manifest.includes('android:value="optional"'));
assert(manifest.includes('android:exported="false"'));
const javaRoots = await readdir(new URL(module + 'src/main/java/com/', root), { recursive: true });
assert(!javaRoots.some(file => file.startsWith('nianticspatial/') && /\.(kt|java)$/.test(file)));
assert(!/Runtime\.getRuntime|HttpURLConnection|OkHttp|java\.net\./.test(producer));
assert(producer.includes('frame.acquireCameraImage()'));
assert(producer.includes('frame.camera.pose'));
const projection = await load(guidance + 'RoomMetricGeometry.kt');
for (const source of [view, recorder, producer, geometry, projection]) {
  for (const forbidden of ['acquireRawDepth', 'acquireDepthImage', 'acquirePointCloud', 'RAW_DEPTH_ONLY',
    'RoomStereoPreview', 'RoomDepthCoverage']) assert(!source.includes(forbidden), forbidden);
}
assert.match(producer, /val depth = metric\.infer\(input\)[\s\S]*scan\.geometry\.project\(depth\)/);
assert(producer.includes('AI Preview not available'));
assert(metric.includes('assets.openFd("room-metric-depth/room-depth-v2.onnx")'));
assert(metric.includes('setIntraOpNumThreads(2)'));
assert(!/HttpURLConnection|OkHttp|java\.net\./.test(metric));
assert(metric.includes('try { session.close() } finally { options.close() }'));
assert(manifest.includes('android:process=":room_depth"'));
assert(service.includes('BundledRoomMetricModel(applicationContext)'));
assert(!producer.includes('BundledRoomMetricModel'));
assert(!worker.includes('ai.onnxruntime'));
assert(worker.includes('onServiceDisconnected'));
assert(worker.includes('withTimeoutOrNull(7_000)'));
assert(producer.includes('RoomPreviewCloud.from(it.positions, it.colors, scan.liveLimit).prepareDrawing()'));
assert(geometry.includes('val normals: FloatArray'));
assert(geometry.includes('val voxelSize: Float'));
assert(activity.includes('if (accepting) capture.offer(frame)'));
assert(activity.includes('cloud = capture.cloud'));
assert(activity.includes('previewMessage = capture.previewMessage'));
assert(bridge.includes('BuildConfig.LOCAL_FRAME_STAGE && !"multi_height".equals(call.getString("guideMode"))'));
assert(bridge.includes('putExtra("wallSweepGuide", wallSweep)'));
assert(bridge.includes('putExtra("matchWallPanorama", BuildConfig.LOCAL_FRAME_STAGE)'));
const roomHud = await load(guidance + 'RoomGuideHud.kt');
assert(roomHud.includes('tracker.aiming') && roomHud.includes('RoomWallSweep.Arrow.UP') && roomHud.includes('RoomWallSweep.Arrow.DOWN'));
assert(tracker.includes('workflow.wallScreenTarget()'));
assert(tracker.includes('introduceSteps = matchWallPanorama') && tracker.includes('if (stepIntro != null) return'));
assert(roomHud.includes('RoomGuideMotionCue.forIntro(stepIntro.stage, wallGuide)') && roomHud.includes('delay(STEP_DEMO_MS.toLong())'));
assert(roomHud.includes('tracker.target ?: if (styledReticle && !wallStage)'));
assert(activity.includes('GuidancePermissionFlow.next(permitted, permissionRequested, permissionPending)'));
assert(activity.includes('SCREEN_ORIENTATION_LOCKED'));
assert(activity.includes('OrientedScanVideo.prepare(original'));
assert(activity.includes('val original = videoRecorder.finish()'));
assert(activity.includes('putExtra("captureVideoSource", "camera2")'));
assert(!activity.includes('MediaProjection'));
assert(activity.includes('putExtra("captureGuidanceEngine", "arcore_room_guide")'));
assert(activity.includes('onComplete = { showExit = false; complete() }'));
assert(activity.includes('capture.stop(); videoRecorder.discard()'));
assert(!tracker.slice(tracker.indexOf('fun close()'), tracker.indexOf('fun onFrame(')).includes('.detach()'));
assert(tracker.includes('retiredAnchor?.let { it.detach() }'));
assert(recorder.includes('Config.DepthMode.DISABLED'));
assert(view.includes('Config.DepthMode.DISABLED'));
assert(view.includes('onSessionCreated = video::attach'));
assert(view.includes('sessionFeatures = setOf(Session.Feature.SHARED_CAMERA)'));
assert(bridge.includes('VideoGalleryStore.publish'));
assert(bridge.includes('checkedCaptureFile'));
const appRoot = 'apps/mobile/android/app/';
const lab = await load(appRoot + 'src/roomguideDebug/java/com/guanzhen/splatcapture/OfflineGuideLabActivity.java');
assert(lab.includes('guidance.ClearGuideActivity.class'));
assert(lab.includes('VideoGalleryStore.publish'));
assert(lab.includes('Compatible guide shooting (video only, no preview)'));
assert((await load(appRoot + 'src/roomguideDebug/AndroidManifest.xml')).includes('OfflineGuideLabActivity'));
assert(!(await load(appRoot + 'src/main/AndroidManifest.xml')).includes('OfflineGuideLabActivity'));
console.log('PASS: model-only offline preview, disabled ARCore Depth, private inference, original recording and gallery handoff');
