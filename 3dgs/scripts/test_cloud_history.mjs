#!/usr/bin/env node
// UI/media regression. --live DATASET_ID TASK_ID is READ ONLY: no upload,
// dispatch, cancellation or cloud deletion. Credentials never enter Chrome.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFile, mkdtemp, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { loadCloudApi } from "./cloud_api_loader.mjs";

const live = process.argv[2] === "--live";
const progressOnly = process.argv.includes("--progress-only");
// The discontinued local edition is not built for Cloud releases.
const checkLocalParity = process.argv.includes("--legacy-local-parity");
const imageInput = process.env.CLOUD_HISTORY_INPUT === "images";
assert(!live || !imageInput, "Image fixture mode must not alter a live dataset");
assert(!live || !progressOnly, "Progress-only verification uses offline fixtures.");
const nativePlatform = process.env.CLOUD_HISTORY_PLATFORM || "android";
assert(["android", "ios"].includes(nativePlatform), "Choose android or ios for the native bridge mock");
const datasetId = live ? Number(process.argv[3]) : 136;
const taskId = live ? Number(process.argv[4]) : 31;
assert(Number.isSafeInteger(datasetId) && datasetId > 0 && Number.isSafeInteger(taskId) && taskId > 0);
const platformBaseUrl = "https://platform.example.invalid/api";
const orchestratorBaseUrl = "http://192.0.2.10:7080/gsplat";
const api = await loadCloudApi();
let cloudSession;
let completed;
const localVideo = process.env.SPLAT_UI_TEST_VIDEO || "/home/developer/a6bf004242c799699d1fc70075304e88.mp4";
const localSog = process.env.SPLAT_UI_TEST_SOG || "/home/developer/f65aeb_nomirror_sfm10k_20260924/output/model.sog";
if (live) {
  assert(process.stdin.isTTY, "Use a terminal for non-echoing credential input");
  process.stdin.setRawMode(true); process.stdin.resume(); console.log("READY_FOR_CREDENTIALS");
  const credentials = await new Promise((resolve, reject) => {
    let buffer = "";
    const onData = chunk => {
      buffer += chunk.toString(); if (!/[\r\n]/.test(buffer)) return;
      process.stdin.off("data", onData); process.stdin.setRawMode(false); process.stdin.pause();
      try { resolve(JSON.parse(buffer.trim())); } catch { reject(new Error("Invalid credential input")); }
      buffer = "";
    };
    process.stdin.on("data", onData);
  });
  cloudSession = await api.login(platformBaseUrl, credentials.username, credentials.password);
  credentials.password = "";
  completed = (await api.listDatasets(cloudSession, taskId)).find(row => row.dataset_id === datasetId);
  assert(completed && completed.processing_status === "success" && completed.sog_ready && completed.preview_video_ready, "Select a completed dataset owned by this account");
} else {
  completed = { dataset_id: datasetId, task_id: taskId, name: "Indoor scanning.mp4", source_video_uploaded: true, processing_status: "success", sog_ready: true, ply_ready: true, preview_video_ready: true, created_at: "2026-09-29T03:10:10Z", files: [
    { file_id: 1, kind: "source_video", file_name: "Indoor scanning.mp4", size_bytes: 1 },
    { file_id: 2, kind: "mobile_sog", file_name: "model.sog", size_bytes: (await readFile(localSog)).length },
    { file_id: 3, kind: "source_ply", file_name: "model.ply", size_bytes: 100 },
    { file_id: 4, kind: "preview_video", file_name: "model.mp4", size_bytes: 1 },
  ] };
  completed.processing_seconds = 210;
  completed.metrics = { algorithm_path: "worldmirror_sfm", validation_scope: "real_sfm_views",
    gaussians: 1500000, training_views: 138, input_images: 152, input_frames: 152,
    sfm_registered_images: 140, sfm_registration_ratio: 140 / 152, alignment_inliers: 28,
    psnr: 29.123, ssim: .9234, lpips: .121 };
  if (imageInput) {
    completed.name = "photos.zip";
    completed.source_format = "image_zip";
    completed.files[0] = { file_id: 1, kind: "source_images_archive", file_name: "photos.zip", size_bytes: 100 };
  }
}
const modelFile = completed.files.find(file => file.kind === "mobile_sog");
const previewFile = completed.files.find(file => file.kind === "preview_video");
const sourceFile = imageInput ? previewFile : completed.files.find(file => file.kind === "source_video");
assert(modelFile && sourceFile && previewFile);
// Only safe dataset metadata is supplied to the mock API; URLs/tokens stay in
// this process. Local media routes simulate the phone's native cache bridge.
completed = { ...completed, cover_url: null };
const active = { ...completed, dataset_id: datasetId + 1000, processing_status: "processing", sog_ready: false, ply_ready: false, preview_video_ready: false, progress: null, files: [] };
const failed = { ...active, dataset_id: datasetId + 1001, processing_status: "failed", error_code: "SFM_FAILED",
  error_display_code: "411", error_message: "Traceback: /data/private/job.py" };
const cancelled = { ...active, dataset_id: datasetId + 1002, processing_status: "cancelled" };
const rows = [completed, active, failed, cancelled];
const urlCache = new Map();
const root = resolve(dirname(fileURLToPath(import.meta.url)), "../apps/mobile/dist");
const localRoot = resolve(dirname(fileURLToPath(import.meta.url)), "../apps/mobile-local/dist");
let modelBuffer;
async function media(file) {
  if (!live) return readFile(file.kind === "mobile_sog" ? localSog : localVideo);
  const descriptor = await api.getFileDownload(cloudSession, file.file_id);
  const response = await fetch(descriptor.url);
  assert(response.ok, "Cloud media read failed: " + response.status);
  const buffer = Buffer.from(await response.arrayBuffer());
  assert.equal(buffer.length, file.size_bytes);
  return buffer;
}
// Simulate MediaMetadataRetriever's small JPEG return, including HEVC inputs.
// The Android decoder itself is covered by compilation/lint, not this mock.
async function sourceJpeg() {
  const input = await media(sourceFile);
  return new Promise((resolve, reject) => {
    const decoder = spawn("ffmpeg", ["-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-frames:v", "1", "-vf", "scale=256:-2", "-f", "image2pipe", "-vcodec", "mjpeg", "pipe:1"], { stdio: ["pipe", "pipe", "ignore"] });
    const chunks = [];
    decoder.stdout.on("data", chunk => chunks.push(chunk));
    decoder.on("error", reject);
    decoder.stdin.on("error", () => {});
    decoder.on("exit", code => code === 0 ? resolve("data:image/jpeg;base64," + Buffer.concat(chunks).toString("base64")) : reject(new Error("Source frame decoding failed")));
    decoder.stdin.end(input);
  });
}
const thumbnailData = await sourceJpeg();
const server = createServer(async (request, response) => {
  try {
    const pathname = new URL(request.url, "http://localhost").pathname;
    if (pathname.startsWith("/fixtures/")) {
      const fileId = Number(pathname.split("/").at(-1).split(".")[0]);
      const file = completed.files.find(file => file.file_id === fileId);
      assert(file && ["source_video", "mobile_sog", "preview_video"].includes(file.kind));
      if (file.kind === "mobile_sog") {
        modelBuffer ??= await media(file);
        response.writeHead(200, { "Content-Type": "application/octet-stream", "Content-Length": modelBuffer.length }); response.end(modelBuffer); return;
      }
      if (live) {
        if (!urlCache.has(fileId)) urlCache.set(fileId, (await api.getFileDownload(cloudSession, fileId)).url);
        const remote = await fetch(urlCache.get(fileId), { headers: request.headers.range ? { Range: request.headers.range } : {} });
        response.writeHead(remote.status, Object.fromEntries(["content-type", "content-length", "content-range", "accept-ranges"].map(name => [name, remote.headers.get(name)]).filter(([, value]) => value)));
        const reader = remote.body.getReader();
        try { while (!response.destroyed) { const { value, done } = await reader.read(); if (done) break; response.write(value); } }
        finally { await reader.cancel(); }
        response.end(); return;
      }
      const buffer = await media(file);
      const range = /^bytes=(\d+)-(\d*)$/.exec(request.headers.range || "");
      const start = range ? Number(range[1]) : 0;
      const end = range?.[2] ? Math.min(Number(range[2]), buffer.length - 1) : buffer.length - 1;
      response.writeHead(range ? 206 : 200, { "Content-Type": "video/mp4", "Content-Length": end - start + 1, "Accept-Ranges": "bytes", ...(range ? { "Content-Range": `bytes ${start}-${end}/${buffer.length}` } : {}) });
      response.end(buffer.subarray(start, end + 1)); return;
    }
    const localApp = pathname.startsWith("/local-app/");
    const selectedRoot = localApp ? localRoot : root;
    const relativePath = localApp ? pathname.slice("/local-app".length) : pathname;
    const path = resolve(selectedRoot, `.${relativePath === "/" ? "/index.html" : relativePath}`);
    assert(path.startsWith(selectedRoot + sep));
    const body = await readFile(path);
    response.writeHead(200, { "Content-Type": path.endsWith(".js") ? "text/javascript" : path.endsWith(".css") ? "text/css" : "text/html" }); response.end(body);
  } catch { if (!response.headersSent) response.writeHead(404); response.end(); }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const profile = await mkdtemp(join(tmpdir(), "splatcapture-cloud-history-"));
const chrome = spawn(process.env.CHROME || "/usr/bin/google-chrome", ["--headless=new", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--no-proxy-server", "--disable-background-networking", "--disable-component-update", "--no-first-run", "--no-default-browser-check", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
let socket;
const pending = new Map(); let sequence = 0;
const command = (method, params = {}) => new Promise((resolve, reject) => { const id = ++sequence; pending.set(id, { resolve, reject }); socket.send(JSON.stringify({ id, method, params })); });
const evaluate = async expression => { const result = await command("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true, userGesture: true }); assert(!result.exceptionDetails, result.exceptionDetails?.exception?.description ?? result.exceptionDetails?.text); return result.result.value; };
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
async function waitFor(expression, seconds = 12) {
  const deadline = Date.now() + seconds * 1000;
  while (Date.now() < deadline) { if (await evaluate(expression)) return; await delay(100); }
  const mediaState = await evaluate("[...document.querySelectorAll('video')].map(video => ({ready: video.readyState, network: video.networkState, seeking: video.seeking, time: video.currentTime, duration: video.duration, width: video.videoWidth, error: video.error?.message, seekable: [...Array(video.seekable.length)].map((_, i) => [video.seekable.start(i), video.seekable.end(i)]), buffered: [...Array(video.buffered.length)].map((_, i) => [video.buffered.start(i), video.buffered.end(i)])}))");
  throw new Error("Timed out: " + expression + " " + JSON.stringify(mediaState));
}
try {
  let port;
  for (let attempt = 0; attempt < 100; attempt++) { try { port = (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; break; } catch { await delay(50); } }
  assert(port, "Chrome did not start");
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  socket.onmessage = event => { const message = JSON.parse(event.data); const item = pending.get(message.id); if (!item) return; pending.delete(message.id); if (message.error) item.reject(new Error(message.error.message)); else item.resolve(message.result); };
  await command("Page.enable"); await command("Runtime.enable");
  await command("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await command("Page.addScriptToEvaluateOnNewDocument", { source: `
    localStorage.setItem("splat-capture-platform-session-v2", JSON.stringify(${JSON.stringify({ platformBaseUrl, orchestratorBaseUrl, username: "ui-test", token: "not-a-real-token", platformApiMode: "app" })}));
    const rows = ${JSON.stringify(rows)};
    window.historyTestRows = rows;
    window.testCalls = []; window.nativeCalls = []; window.modelListeners = new Map();
    const originalFetch = window.fetch.bind(window);
    window.fetch = async (url, init = {}) => {
      if (String(url).startsWith(${JSON.stringify(origin)})) return originalFetch(url, init);
      const path = new URL(url).pathname; window.testCalls.push(path);
      const reply = data => new Response(JSON.stringify({code: 0, data, message: "success"}), {headers: {"Content-Type": "application/json"}});
      if (path === "/api/auth/profile") return reply({customer_id: 9});
      if (path === "/api/projects") return reply({list: [{id: 77, name: "SplatCapture 3DGS", customer_id: 9}]});
      if (path === "/api/datasets") return reply({list: rows.map(row => ({id: row.dataset_id, task_id: row.task_id, name: row.name,
        customer_id: 9, source_type: "three_dgs", source_format: row.source_format ?? "video_mp4", created_at: row.created_at, cover_url: row.cover_url}))});
      const row = rows.find(row => row.dataset_id === Number(new URL(url).searchParams.get("dataset_id")));
      if (path === "/api/files") return reply({list: (row?.files ?? []).map(file => ({id: file.file_id,
        dataset_id: row.dataset_id, file_name: file.file_name, file_size: file.size_bytes, content_md5: file.content_md5,
        uploaded_at: "2026-10-09T00:00:00Z", relative_path: ["source_video", "source_images_archive"].includes(file.kind)
          ? file.file_name : "3dgs/" + file.file_name}))});
      if (path === "/api/processing-jobs") return reply({list: row ? [{id: row.dataset_id, job_type: "3dgs_reconstruction",
        status: row.processing_status, progress: row.progress, stage: row.stage, gpu_index: row.gpu_index,
        params: {external_job_id: row.external_job_id}, error_message: row.error_message,
        error_code: row.error_code, error_display_code: row.error_display_code,
        metrics: {...row.metrics, timing: row.timing, processing_seconds: row.processing_seconds}}] : []});
      const progressMatch = /^\\/api\\/datasets\\/(\\d+)\\/3dgs-progress$/.exec(path);
      if (progressMatch) {
        const observed = rows.find(row => row.dataset_id === Number(progressMatch[1]));
        if (!observed || observed.progress === null || observed.progress === undefined || !observed.external_job_id)
          return new Response(JSON.stringify({message: "No progress snapshot yet"}), {status: 404});
        return reply({job_id: "ui-contract-" + observed.dataset_id, dataset_id: observed.dataset_id,
          external_job_id: observed.external_job_id,
          status: observed.stage === "queued" ? "queued" : observed.processing_status === "pending" ? "queued"
            : observed.processing_status === "processing" ? "running" : observed.processing_status === "success" ? "completed" : observed.processing_status,
          stage: observed.stage, stage_label: observed.stage_label,
          progress: observed.progress, stage_progress: observed.stage_progress ?? null,
          gpu_index: observed.gpu_index ?? null, quality: observed.quality ?? "balanced",
          processing_seconds: observed.processing_seconds ?? null,
          timing: observed.timing ?? null, error_code: null, error_message: observed.error_message ?? null});
      }
      const fileMatch = /^\\/api\\/files\\/(\\d+)\\/download$/.exec(path);
      if (fileMatch) return new Response(JSON.stringify({ url: ${JSON.stringify(origin)} + "/fixtures/" + fileMatch[1] + (Number(fileMatch[1]) === ${modelFile.file_id} ? ".sog" : ".mp4") }), { headers: { "Content-Type": "application/json" } });
      throw new Error("Unexpected request: " + path);
    };
    if (${JSON.stringify(nativePlatform)} === "ios") window.webkit = { messageHandlers: { bridge: {} } };
    else window.androidBridge = {};
    window.Capacitor = {
      convertFileSrc: path => path,
      PluginHeaders: [{ name: "CloudResults", methods: ["prepareModel", "cancelModel", "openDownload", "thumbnail", "removeListener"].map(name => ({ name, rtype: "promise" })).concat([{ name: "addListener", rtype: "callback" }]) }],
      nativeCallback: (plugin, method, options, callback) => { window.modelListeners.set(options.eventName, callback); return Promise.resolve("mock-listener"); },
      nativePromise: async (plugin, method, options) => {
        window.nativeCalls.push({ method, options });
        if (method === "thumbnail") return { dataUrl: ${JSON.stringify(thumbnailData)} };
        if (method === "prepareModel") {
          window.modelListeners.get("modelDownloadProgress")?.({ requestId: options.requestId, loadedBytes: options.expectedBytes / 2, totalBytes: options.expectedBytes, percent: 50 });
          return new Promise((resolve, reject) => { window.finishModel = () => resolve({ path: options.url }); window.abortModel = reject; });
        }
        if (method === "cancelModel") window.abortModel?.(new Error("Download cancelled"));
        if (method === "removeListener") window.modelListeners.delete(options.eventName);
        return {};
      }
    };
  ` });
  await command("Page.navigate", { url: origin + "/" });
  await waitFor("Boolean(document.querySelector('.capture-ring'))");
  assert.equal(await evaluate("Boolean(document.querySelector('.task-chooser'))"), false);
  await evaluate("document.querySelector('.bottom-nav button:last-child').click()");
  await waitFor("document.querySelectorAll('.job-card').length === 4");
  assert.equal(await evaluate("document.querySelectorAll('.job-thumbnail').length"), 1, "Only completed reconstructions have a source thumbnail");
  await waitFor("document.querySelector('.job-thumbnail img')?.naturalWidth > 0");
  if (imageInput) {
    assert.equal(await evaluate("window.testCalls.includes('/api/files/1/download')"), false, "Never decode the ZIP as a video thumbnail");
    assert.equal(await evaluate("document.querySelector('.job-card small').textContent"), "photos.zip");
    assert(await evaluate("window.testCalls.includes('/api/files/4/download')"), "Use rendered model.mp4 for the image dataset's cover");
  }
  assert.equal(await evaluate("Boolean(document.querySelector('.source-thumbnail-video'))"), false, "Native HEVC thumbnails must not depend on browser video decoding");
  await delay(100);
  assert.equal(await evaluate(`document.querySelector('[data-dataset-id="${active.dataset_id}"] .job-percent').textContent`), "Processing", "Absent progress must not be invented");
  const progressSnapshot = () => evaluate(`({
    value: document.querySelector('.detail-progress [role="progressbar"]').getAttribute('aria-valuenow'),
    label: document.querySelector('.detail-progress > span').textContent,
    percent: document.querySelector('.detail-progress > b')?.textContent ?? null,
    barWidth: document.querySelector('.detail-progress i').style.width,
    unknown: Boolean(document.querySelector('.detail-progress .indeterminate')),
    timing: document.querySelector('.processing-time-summary')?.textContent ?? document.querySelector('.result-summary')?.textContent ?? null
  })`);
  const progressCases = [];
  await evaluate(`document.querySelector('[data-dataset-id="${active.dataset_id}"] .job-card-open').click()`);
  await waitFor("Boolean(document.querySelector('.detail-progress'))");
  assert.equal((await progressSnapshot()).value, null);
  assert.equal((await progressSnapshot()).percent, null);
  assert.equal((await progressSnapshot()).unknown, true);
  assert(await evaluate("document.querySelector('.detail-progress').textContent.includes('Waiting for service-end progress')"));
  await evaluate("document.querySelector('[aria-label=\"Close Details\"]').click()");
  if (!live) {
    for (const [stage, value, status, seconds, label, phase, serverLabel] of [
      ['queued', 0, 'pending', 0, 'Wait. GPU'],
      ['colmap', 42.5, 'processing', 45, 'Camera Rebuild (includes features, matching andBA)'],
      ['colmap', 48, 'processing', 53, 'Main Map Building  and BA', 'main_mapping_ba'],
      ['training', 68.25, 'processing', 90, '3DGSTraining'],
      ['exporting', 94, 'processing', 123, 'Model export and preview rendering'],
      ['exporting', 97, 'processing', 132, 'Cell phone.SOGModel compression', null, 'Cell phone.SOGModel compression'],
    ]) {
      const timing = phase ? {basis: "stage_interval_union", schema_version: 2, processing_seconds: seconds,
        current_phase: {stage: phase, label}, stages: [{stage: phase, label, processing_seconds: seconds}]} : null;
      await evaluate(`Object.assign(window.historyTestRows[1], {stage:${JSON.stringify(stage)}, stage_label:${JSON.stringify(serverLabel ?? null)}, timing:${JSON.stringify(timing)}, progress:${value}, processing_status:${JSON.stringify(status)}, processing_seconds:${seconds}, gpu_index:0, external_job_id:'progress-real-id'}); document.querySelector('.jobs-heading button').click()`);
      await waitFor(`document.querySelector('[data-dataset-id="${active.dataset_id}"] .job-copy b').textContent === ${JSON.stringify(label)}`);
      assert.equal(await evaluate(`document.querySelector('[data-dataset-id="${active.dataset_id}"] .job-percent').textContent`), Math.round(value) + '%');
      assert(await evaluate(`document.querySelector('[data-dataset-id="${active.dataset_id}"]').textContent.includes('A100 GPU 0')`));
      assert.equal(await evaluate(`document.querySelector('[data-dataset-id="${active.dataset_id}"] .job-id').textContent`), 'Task number progress-real-id');
      await evaluate(`document.querySelector('[data-dataset-id="${active.dataset_id}"] .job-card-open').click()`);
      await waitFor(`document.querySelector('.detail-progress > span')?.textContent === ${JSON.stringify(label)}`);
      const snapshot = await progressSnapshot();
      assert(await evaluate(`window.testCalls.includes('/api/datasets/${active.dataset_id}/3dgs-progress')`),
        "Rendered progress must query the new authenticated platform endpoint");
      assert.equal(snapshot.value, String(value));
      assert.equal(snapshot.percent, Math.round(value) + '%');
      assert.equal(snapshot.barWidth, value + '%');
      assert.equal(snapshot.unknown, false);
      progressCases.push({stage,value,status,seconds,snapshot,timing,stage_label:serverLabel});
      if (progressOnly && phase) {
        await evaluate("document.querySelector('.processing-times-toggle').click()");
        await waitFor("Boolean(document.querySelector('.processing-stage-times dt'))");
        assert.equal(await evaluate("document.querySelector('.processing-stage-times dt').textContent"), label);
      }
      if (stage === 'training' && process.env.CLOUD_PROGRESS_SCREENSHOT) {
        const shot = await command('Page.captureScreenshot', {format:'png'});
        await writeFile(process.env.CLOUD_PROGRESS_SCREENSHOT, Buffer.from(shot.data, 'base64'));
      }
      await evaluate("document.querySelector('[aria-label=\"Close Details\"]').click()");
    }
    await evaluate("Object.assign(window.historyTestRows[1], {stage:null,progress:null,processing_status:'processing'}); document.querySelector('.jobs-heading button').click()");
  }
  if (progressOnly) {
    const fine = progressCases.find(item => item.timing?.current_phase?.stage === "main_mapping_ba");
    assert(fine, "Missing the measured fine-stage fixture");
    await evaluate(`document.querySelector('[data-dataset-id="${failed.dataset_id}"] .job-card-open').click()`);
    await waitFor("document.querySelector('.detail-progress p')?.textContent.includes('Error code 411')");
    assert(await evaluate("document.querySelector('.detail-progress p')?.textContent.includes('Could not determine enough camera positions.')"));
    assert.equal(await evaluate("document.querySelector('.detail-sheet').textContent.includes('Traceback')"), false);
    if (checkLocalParity) {
    const local = { id: "local-safe-test", input_name: "phase.mp4", input_kind: "video", upload_id: "ui-fixture",
      preset: "reconstruction", orientation: "auto", status: "running", stage: "colmap", progress: fine.value,
      stage_progress: null, gpu_index: 0, cancel_requested: false, created_at: completed.created_at,
      error_code: null, error_message: null, artifacts: [], result_summary: null, timing: fine.timing, source: "local" };
    const localFailed = { ...local, id: "local-failed", status: "failed", stage: "failed",
      error_code: "SFM_FAILED", error_message: "Traceback: /data/private/job.py" };
    await command("Page.addScriptToEvaluateOnNewDocument", { source: `
      delete window.androidBridge; delete window.webkit; delete window.Capacitor;
      localStorage.setItem('gsplat-capture-session-v1', JSON.stringify({ baseUrl: ${JSON.stringify(orchestratorBaseUrl)}, username:'parity-test', token:'test-only' }));
      window.fetch = async url => {
        if (new URL(url).pathname === '/gsplat/api/v1/admin/jobs') return new Response(JSON.stringify(${JSON.stringify([local, localFailed])}), { headers: { 'Content-Type': 'application/json' } });
        throw new Error('Unexpected local progress request');
      };
    ` });
    await command("Page.navigate", { url: origin + "/local-app/" });
    await waitFor("Boolean(document.querySelector('.capture-ring'))");
    await evaluate("document.querySelector('.bottom-nav button:last-child').click()");
    await waitFor("document.querySelectorAll('.job-card').length === 2");
    const openLocal = text => evaluate(`[...document.querySelectorAll('.job-card')].find(node => node.textContent.includes(${JSON.stringify(text)})).querySelector('.job-card-open').click()`);
    await openLocal("local-safe-test");
    await waitFor("document.querySelector('.detail-progress > span')?.textContent === 'Main Map Building  and BA'");
    await evaluate("document.querySelector('.detail-sheet header button').click()");
    await openLocal("local-failed");
    await waitFor("document.querySelector('.detail-progress p')?.textContent.includes('Error Code 411')");
    assert.equal(await evaluate("document.querySelector('.detail-sheet').textContent.includes('Traceback')"), false);
    }
    console.log(JSON.stringify({status:"PASS",scenarios:progressCases.length,
      shared_timing_label:true,card_matches_detail:true,safe_failure_cloud:true,
      legacy_local_parity:checkLocalParity,cloud_mutations:0}));
  } else {
  assert.equal(await evaluate("document.querySelectorAll('.job-delete').length"), 4, "Preserve existing platform-managed deletion after session migration");
  assert.equal(await evaluate("window.testCalls.some(path => path.startsWith('/api/app/'))"), false, "History must use the formal generic APIs");
  for (const width of [320, 390, 680]) { await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true }); assert.equal(await evaluate("document.documentElement.scrollWidth > innerWidth"), false); }
  await command("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  if (process.env.CLOUD_HISTORY_SCREENSHOT) { const shot = await command("Page.captureScreenshot", { format: "png" }); await writeFile(process.env.CLOUD_HISTORY_SCREENSHOT, Buffer.from(shot.data, "base64")); }
  await evaluate(`document.querySelector('[data-dataset-id="${datasetId}"] .job-card-open').click()`);
  await waitFor("document.querySelector('.viewer-download progress')?.value === 50");
  const metricValue = label => evaluate(`[...document.querySelectorAll('.metric-grid div')].find(row => row.querySelector('span')?.textContent === ${JSON.stringify(label)})?.querySelector('b')?.textContent`);
  const metricLabels = () => evaluate("[...document.querySelectorAll('.metric-grid div > span')].map(node => node.textContent)");
  for (const extra of ["LPIPS", "Enter frame number", "SfM Register Images", "Quitting inside."]) assert.equal(await metricValue(extra), undefined, "Cloud must not add fields absent from the local App: " + extra);
  const summarySnapshot = () => evaluate(`([...document.querySelectorAll('.result-summary')].map(section => ({
    html: section.innerHTML,
    styles: [section, ...section.querySelectorAll('*')].map(node => {
      const style = getComputedStyle(node);
      return Object.fromEntries(['display', 'fontSize', 'fontWeight', 'fontFamily', 'color',
        'backgroundColor', 'border', 'borderRadius', 'padding', 'margin', 'gap',
        'gridTemplateColumns', 'overflowWrap', 'fontVariantNumeric'].map(key => [key, style[key]]));
    })
  })))`);
  const parityCases = [];
  const rememberParity = async name => {
    const snapshots = {};
    for (const width of [320, 390, 680]) {
      await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true });
      snapshots[width] = await summarySnapshot();
    }
    await command("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
    parityCases.push({ name, dataset: await evaluate("JSON.parse(JSON.stringify(window.historyTestRows[0]))"), snapshots });
  };
  const expectedMetricLabels = completed.timing || completed.processing_seconds != null ? ["Processing time"] : [];
  if (completed.metrics?.algorithm_path && completed.metrics?.validation_scope) {
    for (const [key, label] of [["psnr", "PSNR"], ["ssim", "SSIM"], ["gaussians", "Number of Gaussians"], ["training_views", "Training perspective"], ["sfm_registration_ratio", "SfM Enrolment rate"]]) {
      if (completed.metrics[key] != null) expectedMetricLabels.push(label);
    }
    assert.equal(await evaluate("document.querySelector('.algorithm-result span').textContent"), "This time it’s adopted.");
  }
  assert.deepEqual(await metricLabels(), expectedMetricLabels, "Metric fields and order must exactly match local");
  if (!live) {
    assert.equal(await metricValue("Processing time"), "3m 30s");
    assert.equal(await metricValue("PSNR"), "29.12 dB");
    assert.equal(await metricValue("SSIM"), "0.9234");
    assert.equal(await metricValue("Number of Gaussians"), "150Man.");
    assert.equal(await metricValue("Training perspective"), "138 / 152");
    assert.equal(await metricValue("SfM Enrolment rate"), "92.1%");
    assert.equal(await evaluate("document.querySelector('.algorithm-result b').textContent"), "Full WorldMirror Goss. + SfM Real camera.");
    assert.equal(await evaluate("document.querySelectorAll('.result-summary')[1].querySelector('small').textContent"), "PSNR/SSIM Based on reality. SfM Keep your eyes open.");
  } else if (completed.metrics?.psnr == null) {
    assert.equal(await metricValue("PSNR"), undefined, "Missing metrics must be hidden, exactly as in local");
  }
  for (const width of [320, 390, 680]) {
    await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true });
    assert.equal(await evaluate("document.querySelector('.detail-sheet').scrollWidth > document.querySelector('.detail-sheet').clientWidth"), false, "Metrics must fit narrow phones");
    if (expectedMetricLabels.length) assert.equal(await evaluate("getComputedStyle(document.querySelector('.metric-grid')).gridTemplateColumns.split(' ').length"), width <= 420 ? 2 : 3, "Use the same responsive metric columns as the local App");
  }
  await command("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await rememberParity("completed");
  if (process.env.CLOUD_METRICS_SCREENSHOT) { const shot = await command("Page.captureScreenshot", { format: "png" }); await writeFile(process.env.CLOUD_METRICS_SCREENSHOT, Buffer.from(shot.data, "base64")); }
  const countModelTickets = () => evaluate(`window.testCalls.filter(path => path === '/api/files/${modelFile.file_id}/download').length`);
  assert.equal(await countModelTickets(), 1);
  await evaluate("document.querySelector('.jobs-heading button').click()");
  await waitFor("window.testCalls.filter(path => path === '/api/datasets').length >= 2"); await delay(200);
  assert.equal(await countModelTickets(), 1, "Polling must not restart a model download");
  await evaluate("[...document.querySelectorAll('.result-tabs button')].find(button => button.textContent.includes('Preview video')).click()");
  await waitFor("document.querySelector('.result-video')?.readyState >= 2", live ? 45 : 12);
  assert.equal(await evaluate("document.querySelector('.result-video').playbackRate"), 1);
  await evaluate("document.querySelector('.result-video').play()"); await delay(1100);
  assert((await evaluate("document.querySelector('.result-video').currentTime")) > 0.5, "Preview must actually play");
  const ticketsBeforeRetry = await evaluate(`window.testCalls.filter(path => path === '/api/files/${previewFile.file_id}/download').length`);
  await evaluate("document.querySelector('.result-video').dispatchEvent(new Event('error'))");
  await waitFor("Boolean(document.querySelector('.retry-message button'))");
  await evaluate("document.querySelector('.retry-message button').click()");
  await waitFor("document.querySelector('.result-video')?.readyState >= 2", live ? 45 : 12);
  assert.equal(await evaluate(`window.testCalls.filter(path => path === '/api/files/${previewFile.file_id}/download').length`), ticketsBeforeRetry + 1, "Renew expired playback URLs on retry");
  await evaluate("[...document.querySelectorAll('.result-tabs button')].find(button => button.textContent.includes('Interactive model')).click()");
  await waitFor("document.querySelector('.viewer-download progress')?.value === 50");
  await evaluate("window.finishModel()");
  await waitFor("Boolean(document.querySelector('.gaussian-viewer canvas')) && !document.querySelector('.viewer-download')", 60);
  assert.equal(await evaluate("Boolean(document.querySelector('.inline-error, .error-message'))"), false);
  await evaluate("[...document.querySelectorAll('.artifact-actions button')].find(button => button.textContent.includes('Full PLY')).click()");
  await waitFor("window.nativeCalls.some(call => call.method === 'openDownload')");
  if (!live) {
    const beforeMetricUpdates = await countModelTickets();
    for (const [path, expected] of [["sfm_only", "Pure SfM Real Reconstruction"], ["native_worldmirror", "Native WorldMirror Continuous reconstruction"]]) {
      await evaluate(`window.historyTestRows[0].metrics.algorithm_path = ${JSON.stringify(path)};
        window.historyTestRows[0].metrics.validation_scope = ${JSON.stringify(path === "native_worldmirror" ? "worldmirror_views" : "real_sfm_views")};
        document.querySelector('.jobs-heading button').click()`);
      await waitFor(`document.querySelector('.algorithm-result b')?.textContent === ${JSON.stringify(expected)}`);
      await rememberParity(path);
    }
    await evaluate("window.historyTestRows[0].metrics = { algorithm_path: 'sfm_only', validation_scope: 'real_sfm_views', psnr: 0, ssim: 0, lpips: 0, gaussians: 0, training_views: 0, input_images: 0, sfm_registration_ratio: 0 }; window.historyTestRows[0].processing_seconds = 0; document.querySelector('.jobs-heading button').click()");
    await waitFor("[...document.querySelectorAll('.metric-grid div')].some(row => row.querySelector('span')?.textContent === 'PSNR' && row.querySelector('b')?.textContent === '0.00 dB')");
    assert.equal(await metricValue("SSIM"), "0.0000");
    assert.equal(await metricValue("Number of Gaussians"), "0");
    assert.equal(await metricValue("Training perspective"), "0 / 0");
    assert.equal(await metricValue("SfM Enrolment rate"), "0.0%");
    assert.equal(await metricValue("Processing time"), "0s");
    await rememberParity("valid_zero_values");
    await evaluate("window.historyTestRows[0].metrics = { algorithm_path: 'worldmirror_sfm', validation_scope: 'real_sfm_views', gaussians: 1733580, training_views: 7, input_frames: 100 }; delete window.historyTestRows[0].processing_seconds; document.querySelector('.jobs-heading button').click()");
    await waitFor("[...document.querySelectorAll('.metric-grid div')].some(row => row.querySelector('span')?.textContent === 'Number of Gaussians' && row.querySelector('b')?.textContent === '173.36Man.')");
    assert.deepEqual(await metricLabels(), ["Number of Gaussians", "Training perspective"]);
    assert.equal(await metricValue("Training perspective"), "7", "Legacy input_frame_count must not be invented as prepared input_images");
    assert.equal(await metricValue("Processing time"), undefined, "No timing record means no timing box, exactly as local");
    await rememberParity("partial_metrics_and_number_precision");
    await evaluate("window.historyTestRows[0].metrics = {}; delete window.historyTestRows[0].processing_seconds; document.querySelector('.jobs-heading button').click()");
    await waitFor("!document.querySelector('.result-summary')");
    assert.deepEqual(await metricLabels(), []);
    await rememberParity("missing_legacy_metrics");
    await evaluate("window.historyTestRows[0].timing = { processing_seconds: null, basis: 'unavailable' }; document.querySelector('.jobs-heading button').click()");
    await waitFor("[...document.querySelectorAll('.metric-grid div')].some(row => row.querySelector('span')?.textContent === 'Processing time' && row.querySelector('b')?.textContent === 'Timing records are incomplete')");
    assert.deepEqual(await metricLabels(), ["Processing time"]);
    await rememberParity("incomplete_audited_timing");
    assert.equal(await countModelTickets(), beforeMetricUpdates, "Metric-only updates must not restart the viewer download");
  }
  await evaluate("document.querySelector('[aria-label=\"Close Details\"]').click()");
  await evaluate(`document.querySelector('[data-dataset-id="${failed.dataset_id}"] .job-card-open').click()`);
  await waitFor("document.querySelector('.detail-progress p')?.textContent.includes('Error code 411')");
  assert.equal(await evaluate("Boolean(document.querySelector('.detail-sheet .result-video, .detail-sheet .gaussian-viewer'))"), false);

  // Render the LOCAL App with the same data and compare actual DOM + computed
  // styles, not just similar labels. No local/algorithm API request is sent.
  if (checkLocalParity) {
  const localJobs = parityCases.map(({ dataset }, index) => {
    const metrics = dataset.metrics;
    const result = metrics?.algorithm_path && metrics.validation_scope ? {
      algorithm_path: metrics.algorithm_path, validation_scope: metrics.validation_scope,
      psnr: metrics.psnr ?? null, ssim: metrics.ssim ?? null,
      gaussians: metrics.gaussians ?? null, training_views: metrics.training_views ?? null,
      input_images: metrics.input_images ?? null, sfm_registration_ratio: metrics.sfm_registration_ratio ?? null,
    } : null;
    const rawTiming = dataset.timing ?? metrics?.timing;
    const seconds = dataset.processing_seconds ?? metrics?.processing_seconds ?? rawTiming?.processing_seconds;
    const timing = seconds != null ? { processing_seconds: seconds } : rawTiming ?? null;
    return { id: "parity-" + index, input_name: dataset.name, input_kind: "video", upload_id: "ui-fixture", retry_of_job_id: null, preset: "reconstruction", orientation: "auto", status: "completed", stage: "completed", progress: 100, stage_progress: 100, gpu_index: null, cancel_requested: false, error_code: null, error_message: null, warning_message: null, created_at: dataset.created_at, started_at: null, completed_at: dataset.created_at, artifacts: [], result_summary: result, timing, source: "local" };
  });
  for (const item of progressCases) localJobs.push({
    id: 'progress-real-id', input_name: 'progress.mp4', input_kind:'video', upload_id:'ui-fixture',
    preset:'reconstruction', orientation:'auto', status:item.status === 'pending' ? 'queued' : 'running',
    stage:item.stage, stage_label:item.stage_label, progress:item.value, stage_progress:null, gpu_index:0, cancel_requested:false,
    created_at:completed.created_at, error_code:null, error_message:null, artifacts:[], result_summary:null,
    timing:item.timing ?? {processing_seconds:item.seconds}, source:'platform',
  });
  await command("Page.addScriptToEvaluateOnNewDocument", { source: `
    delete window.androidBridge; delete window.webkit; delete window.Capacitor;
    localStorage.setItem('gsplat-capture-session-v1', JSON.stringify({ baseUrl: ${JSON.stringify(orchestratorBaseUrl)}, username: 'parity-test', token: 'not-a-real-token' }));
    const jobs = ${JSON.stringify(localJobs)};
    window.fetch = async url => {
      const path = new URL(url).pathname;
      if (path === '/gsplat/api/v1/admin/jobs') return new Response(JSON.stringify(jobs), { headers: { 'Content-Type': 'application/json' } });
      if (path.endsWith('/thumbnail/access')) return new Response(JSON.stringify({ url: ${JSON.stringify(thumbnailData)} }), { headers: { 'Content-Type': 'application/json' } });
      throw new Error('Unexpected local parity request: ' + path);
    };
  ` });
  await command("Page.navigate", { url: origin + "/local-app/" });
  await waitFor("Boolean(document.querySelector('.capture-ring'))");
  await evaluate("document.querySelector('.bottom-nav button:last-child').click()");
  await waitFor(`document.querySelectorAll('.job-card').length === ${localJobs.length}`);
  for (const [index, item] of parityCases.entries()) {
    await evaluate(`document.querySelectorAll('.job-card-open')[${index}].click()`);
    await waitFor("Boolean(document.querySelector('.detail-sheet'))");
    for (const width of [320, 390, 680]) {
      await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true });
      assert.deepEqual(await summarySnapshot(), item.snapshots[width], "Cloud and local summary DOM/styles must be identical: " + item.name + " width=" + width);
    }
    await command("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
    await evaluate("document.querySelector('.detail-sheet header button').click()");
    await waitFor("!document.querySelector('.detail-sheet')");
  }
  for (const [index, item] of progressCases.entries()) {
    await evaluate(`document.querySelectorAll('.job-card-open')[${parityCases.length + index}].click()`);
    await waitFor("Boolean(document.querySelector('.detail-progress'))");
    assert.deepEqual(await progressSnapshot(), item.snapshot, "Progress must match Local: " + item.stage);
    await evaluate("document.querySelector('.detail-sheet header button').click()");
  }
  }
  console.log(JSON.stringify({ status: "PASS", live_read_only: live, dataset_id: datasetId, source_first_frame: true, legacy_local_parity: checkLocalParity, exact_local_summary_dom_and_styles: checkLocalParity ? parityCases.map(item => item.name) : undefined, exact_local_progress_stages: checkLocalParity ? progressCases.map(item => item.stage) : undefined, exact_local_summary_widths: checkLocalParity ? [320, 390, 680] : undefined, no_manual_task_naming: true, no_fabricated_progress: true, preview_playback_1x: true, preview_retry: true, model_progress: true, model_poll_stable: true, sog_loaded_in_renderer: true, ply_link: true, cloud_mutations: 0 }));
  }
} finally { socket?.close(); chrome.kill("SIGTERM"); server.closeAllConnections(); server.close(); if (cloudSession) cloudSession.token = ""; }
