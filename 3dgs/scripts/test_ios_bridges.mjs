import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";

const root = new URL("../", import.meta.url);
const read = path => readFile(new URL(path, root), "utf8");
const moduleUrl = source => "data:text/javascript;base64," + Buffer.from(source).toString("base64");
let serial = 0;
const cloudOnly = process.argv.includes("--cloud-only");
const applications = cloudOnly ? ["mobile"] : ["mobile", "mobile-local"];

async function loadBridge(path, state) {
  const name = `__iosMock${++serial}`;
  globalThis[name] = state;
  const mock = moduleUrl(`
    const state = globalThis[${JSON.stringify(name)}];
    export const Capacitor = {
      getPlatform: () => state.platform,
      isNativePlatform: () => state.platform !== "web",
      isPluginAvailable: name => !!state.plugins[name],
      convertFileSrc: path => "capacitor://localhost/_capacitor_file_/" + (path.startsWith("file://") ? path.slice(7) : path)
    };
    export const registerPlugin = name => state.plugins[name];
  `);
  const api = moduleUrl(`export const getFileDownload = async () => ({url: globalThis[${JSON.stringify(name)}].downloadUrl}); export const platformUrl = (base, path) => base + path;`);
  let source = stripTypeScriptTypes(await read(path), { mode: "strip" });
  source = source.replaceAll('"@capacitor/core"', JSON.stringify(mock)).replaceAll('"./api"', JSON.stringify(api));
  return import(moduleUrl(source));
}

for (const app of applications) {
  const calls = [];
  let removed = 0;
  let failure = false;
  const result = { cancelled: false, path: "/private/captures/video.mp4", filename: "video.mp4", size: 1024,
    durationMs: 17000, coverage: 70, effectiveViews: 15, lastModified: 0, contentType: "video/mp4" };
  const plugin = {
    startCapture: async () => result,
    selectVideo: async () => result,
    selectImages: async () => ({ ...result, path: "/private/captures/images.zip", filename: "images.zip", contentType: "application/zip" }),
    selectImageArchive: async () => ({ ...result, path: "/private/captures/archive.zip", filename: "archive.zip", contentType: "application/zip" }),
    addListener: async (name, listener) => {
      calls.push({ method: "listener", name });
      listener(name === "imagePackProgress" ? {percent: 100} : {sent: 512, total: 1024, percent: 50});
      return { remove: async () => { removed++; } };
    },
    uploadCapture: async options => { calls.push({method: "tus", options}); if (failure) throw new Error("interrupted"); return {sent: 1024, total: 1024}; },
    uploadCaptureMultipart: async options => { calls.push({method: "multipart", options}); if (failure) throw new Error("interrupted"); return {sent: 1024, total: 1024}; },
    hashCapture: async options => { calls.push({method: "hash", options}); return {md5: "a".repeat(32), size: 1024}; },
    pauseUpload: async () => calls.push({method: "pause"}),
    deleteCapture: async options => { calls.push({method: "delete", options}); return {deleted: true}; },
  };
  const state = {platform: "ios", plugins: {GuidedCapture: plugin}};
  const bridge = await loadBridge(`apps/${app}/src/guidedCapture.ts`, state);
  {
    const zip = bridge.browserVideoSource(new File(["zip fixture"], "scene.ZIP"));
    assert.equal(zip.type, "application/zip", "ZIPs without a provider MIME must not become videos");
    bridge.releaseVideoSource(zip);
  }
  assert(bridge.guidedCaptureHostAvailable());
  assert(bridge.guidedCapturePluginRegistered());
  const capture = await bridge.startGuidedCapture();
  assert.equal(capture.status, "captured");
  assert.equal(capture.video.path, result.path);
  assert.equal(capture.video.guided, true);
  assert.equal(capture.video.effectiveViews, 15);
  assert(capture.video.previewUrl.startsWith("capacitor://localhost/"));
  assert.equal((await bridge.selectNativeVideo()).video.guided, false);
  const packed = [];
  assert.equal((await bridge.selectNativeVideo("images", value => packed.push(value))).video.type, "application/zip");
  assert.deepEqual(packed, [100]);
  assert.equal((await bridge.selectNativeVideo("archive")).video.name, "archive.zip");
  const progress = [];
  const session = {token: "unit-test-only", platformBaseUrl: "https://platform.invalid/api"};
  if (app === "mobile") {
    assert.equal(await bridge.hashNativeCapture(result.path), "a".repeat(32));
    const reservation = {file_id: 7, upload_id: "upload-7"};
    await bridge.uploadNativeCaptureMultipart(session, reservation, capture.video, 5 * 1024 * 1024, event => progress.push(event));
    assert.equal(calls.find(call => call.method === "multipart").options.fileId, 7);
    failure = true;
    await assert.rejects(bridge.uploadNativeCaptureMultipart(session, reservation, capture.video, 5 * 1024 * 1024, () => {}), /interrupted/);
  } else {
    assert.equal((await bridge.selectNativeVideo("images", value => progress.push(value))).video.type, "application/zip");
    assert.equal((await bridge.selectNativeVideo("archive")).video.type, "application/zip");
    const reservation = {id: "123", tus_endpoint: "http://local.invalid/files/"};
    await bridge.uploadNativeCapture(session, reservation, capture.video, event => progress.push(event));
    assert.equal(calls.find(call => call.method === "tus").options.endpoint, reservation.tus_endpoint);
    failure = true;
    await assert.rejects(bridge.uploadNativeCapture(session, reservation, capture.video, () => {}), /interrupted/);
  }
  assert(progress.some(event => event?.percent === 50));
  assert.equal(removed, app === "mobile" ? 3 : 4);
  await bridge.pauseNativeUpload();
  await bridge.deleteNativeCapture(result.path);
  assert(calls.find(call => call.method === "delete"));
  state.platform = "android";
  assert(bridge.guidedCapturePluginRegistered());
  state.platform = "web";
  assert.equal(bridge.guidedCaptureHostAvailable(), false);
  console.log(`${app}: iOS bridge contracts, native selection, progress, pause and error cleanup PASS`);
}

for (const app of applications) {
  const id = app === "mobile" ? "cloud" : "local";
  const configuration = JSON.parse(await read(`apps/${app}/ios/App/App/capacitor.config.json`));
  assert.equal(configuration.appId, `com.guanzhen.splatcapture.${id}`);
  assert.equal(configuration.server.url, undefined, "Release must bundle the UI, not depend on a dev web server");
  for (const plugin of ["GuidedCapturePlugin", "PreviewCachePlugin", "CloudResultsPlugin"]) assert(configuration.packageClassList.includes(plugin));
  const plist = await read(`apps/${app}/ios/App/App/Info.plist`);
  for (const key of ["NSCameraUsageDescription", "NSPhotoLibraryAddUsageDescription", "NSLocalNetworkUsageDescription"]) assert(plist.includes(`<key>${key}</key>`));
  const packageSwift = await read(`apps/${app}/ios/App/CapApp-SPM/Package.swift`);
  assert(packageSwift.includes('.product(name: "SplatCaptureNative"'));
  const bundle = await read(`apps/${app}/ios/App/App.xcodeproj/project.pbxproj`);
  assert(bundle.includes(`PRODUCT_BUNDLE_IDENTIFIER = com.guanzhen.splatcapture.${id};`));
}

console.log(`${cloudOnly ? "Cloud iOS target" : "Two independent iOS targets"}, bundled UI, permission declarations and native plugin registration PASS`);

{
  const swift = await read("apps/ios-native/ios/Sources/SplatCaptureNative/GuidedCapturePlugin.swift");
  assert(swift.includes('CAPPluginMethod(name: "selectImages"'));
  assert(swift.includes('CAPPluginMethod(name: "selectImageArchive"'));
  assert(!swift.includes("Image dataset upload is not available in this build."), "Cloud image selectors must not reject their own bundle ID");
  if (!cloudOnly) {
    const android = await read("apps/mobile/android/app/src/main/java/com/guanzhen/splatcapture/GuidedCapturePlugin.java");
    for (const method of ["selectImages", "selectImageArchive", "archiveSelected", "imagesSelected"]) {
      assert(android.includes(`void ${method}(`), "Cloud Android must implement " + method);
    }
  }
}

{
  let listener;
  let removed = 0;
  let cancelPending;
  let nativeCalls = [];
  const file = {file_id: 5, kind: "mobile_sog", size_bytes: 1024, content_md5: "a".repeat(32)};
  const state = {platform: "ios", downloadUrl: "https://storage.invalid/model.sog", plugins: {CloudResults: {
    addListener: async (_, callback) => { listener = callback; return {remove: async () => removed++}; },
    prepareModel: async options => {
      nativeCalls.push(options);
      listener({requestId: "unrelated", loadedBytes: 50, totalBytes: 100, percent: 50});
      listener({requestId: options.requestId, loadedBytes: 512, totalBytes: 1024, percent: 50});
      return {path: "file:///private/models/test.sog"};
    },
    cancelModel: async options => { nativeCalls.push({cancel: options}); cancelPending?.(new Error("cancelled")); },
    thumbnail: async () => ({dataUrl: "data:image/jpeg;base64,test"}),
    openDownload: async options => nativeCalls.push({open: options}),
  }}};
  const media = await loadBridge("apps/mobile/src/cloudMedia.ts", state);
  const progress = [];
  const url = await media.requestCloudModel({}, file, {signal: new AbortController().signal, refresh: false, onProgress: value => progress.push(value)});
  assert(url.startsWith("capacitor://localhost/"));
  assert.equal(progress.length, 1, "Unrelated downloads must not affect this progress bar");
  assert.equal(progress[0].loadedBytes, 512);
  assert.equal(nativeCalls[0].expectedBytes, 1024);
  assert.equal(removed, 1);
  const thumbnail = await media.requestCloudThumbnail({}, {...file, kind: "source_video"});
  assert.equal(thumbnail.video, false);
  assert(thumbnail.url.startsWith("data:image/jpeg"));
  await media.openCloudDownload({}, file);
  assert(nativeCalls.find(call => call.open));
  const controller = new AbortController();
  state.plugins.CloudResults.prepareModel = async () => new Promise((_, reject) => {
    cancelPending = reject;
    queueMicrotask(() => controller.abort());
  });
  await assert.rejects(media.requestCloudModel({}, file, {signal: controller.signal, refresh: true, onProgress: () => {}}), /cancelled/);
  assert.equal(removed, 2, "Cancelled requests must remove progress listeners");
  assert(nativeCalls.find(call => call.cancel));
  state.downloadUrl = "file:///unsafe";
  await assert.rejects(media.requestCloudModel({}, file, {signal: new AbortController().signal, refresh: false, onProgress: () => {}}),
    /Invalid file address returned by platform/);
  console.log("iOS cloud media contract: signed URL checks, cache bridge, per-request progress, thumbnails and cancellation PASS");
}

console.log("These are Linux contract/static checks, NOT Xcode compilation or iPhone tests.");
