#!/usr/bin/env node
// Offline UI regression: no real login, upload, reconstruction, or native recording.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { readFile, mkdtemp, writeFile } from "node:fs/promises";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { dirname, join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const cloud = process.env.CAPTURE_LAYOUT_APP === "cloud";
const androidGuideChoice = cloud && process.env.CAPTURE_LAYOUT_GUIDE_CHOICE === "1";
const iosGuideChoice = cloud && process.env.CAPTURE_LAYOUT_GUIDE_CHOICE === "ios";
const photoMinimum = cloud ? JSON.parse(await readFile(new URL(
  "../services/backend/src/gsplat_service/photo_requirements.json", import.meta.url
), "utf8")).new_reconstruction_minimum : 2;
const underfilledPhotoError = `(document.querySelector('.inline-error')?.textContent.match(/\\b\\d+\\b/g) || []).join(',') === '${photoMinimum},${photoMinimum - 1}'`;
async function photoArchive(count) {
  const { ZipWriter, Uint8ArrayWriter, Uint8ArrayReader } = await import("../apps/mobile/node_modules/@zip.js/zip.js/index.js");
  const writer = new ZipWriter(new Uint8ArrayWriter(), { useWebWorkers: false });
  const photo = Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAACklEQVR42mNgAAIAAAUAAXpeqz8AAAAASUVORK5CYII=", "base64");
  for (let i = 0; i < count; i++) await writer.add(`scene/frame_${i}.PNG`, new Uint8ArrayReader(photo), {level: 0});
  // Non-photos and macOS sidecars must not contribute to the threshold.
  for (const extra of ["scene/Thumbs.db", "__MACOSX/._frame.png", "scene/.ignored.png"]) {
    await writer.add(extra, new Uint8ArrayReader(new Uint8Array([1])), {level: 0});
  }
  return Buffer.from(await writer.close(undefined, { zip64: count === photoMinimum })).toString("base64");
}
const enoughPhotos = cloud ? await photoArchive(photoMinimum) : "";
const tooFewPhotos = cloud ? await photoArchive(photoMinimum - 1) : "";
const root = resolve(dirname(fileURLToPath(import.meta.url)), cloud ? "../apps/mobile/dist" : "../apps/mobile-local/dist");
const api = "http://47.100.214.203:7080/gsplat";
const sessionKey = cloud ? "splat-capture-platform-session-v2" : "gsplat-capture-session-v1";
const session = cloud
  ? { platformBaseUrl: "https://neux-omnidata.neuvision.cn/api", orchestratorBaseUrl: api, username: "layout-test", token: "not-a-real-token", platformApiMode: "platform", customerId: 9 }
  : { baseUrl: api, username: "layout-test", token: "not-a-real-token" };
const delay = ms => new Promise(resolve => setTimeout(resolve, ms));
const profile = await mkdtemp(join(tmpdir(), "splatcapture-layout-"));
const server = createServer(async (request, response) => {
  try {
    const pathname = new URL(request.url, "http://localhost").pathname;
    const file = resolve(root, `.${pathname === "/" ? "/index.html" : pathname}`);
    if (!file.startsWith(root + sep)) throw new Error("Invalid path");
    const type = file.endsWith(".js") ? "text/javascript" : file.endsWith(".css") ? "text/css" : "text/html";
    const body = await readFile(file);
    response.writeHead(200, { "Content-Type": type });
    response.end(body);
  } catch {
    response.writeHead(404);
    response.end();
  }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
// An optional deployed bundle is still tested with mock API data: no jobs are submitted.
const appUrl = process.env.CAPTURE_LAYOUT_URL || `http://127.0.0.1:${server.address().port}/`;
const chrome = spawn(process.env.CHROME || "/usr/bin/google-chrome", [
  "--headless=new", "--disable-gpu", "--no-proxy-server", "--disable-background-networking",
  "--disable-component-update", "--no-first-run", "--no-default-browser-check",
  "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank",
], { stdio: "ignore" });
let socket;
const pending = new Map();
let sequence = 0;
const command = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++sequence;
  pending.set(id, { resolve, reject });
  socket.send(JSON.stringify({ id, method, params }));
});
const evaluate = async expression => {
  const result = await command("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true });
  assert(!result.exceptionDetails, result.exceptionDetails?.text);
  return result.result.value;
};
async function waitFor(expression) {
  for (let attempt = 0; attempt < 100; attempt++) {
    if (await evaluate(expression)) return;
    await delay(50);
  }
  const diagnostic = await evaluate("JSON.stringify({text:document.body.innerText.slice(0,1200), deleteCalls:window.cloudDeleteCalls, error:document.querySelector('.inline-error')?.textContent})");
  throw new Error(`Timed out: ${expression} ${diagnostic}`);
}

try {
  let debugPort;
  for (let attempt = 0; attempt < 100; attempt++) {
    try { debugPort = (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; break; }
    catch { await delay(50); }
  }
  assert(debugPort, "Headless Chrome did not start");
  const pages = await (await fetch(`http://127.0.0.1:${debugPort}/json/list`)).json();
  socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
  await new Promise((resolve, reject) => { socket.onopen = resolve; socket.onerror = reject; });
  socket.onmessage = event => {
    const message = JSON.parse(event.data);
    if (!pending.has(message.id)) return;
    const { resolve, reject } = pending.get(message.id);
    pending.delete(message.id);
    if (message.error) reject(new Error(message.error.message));
    else resolve(message.result);
  };
  await command("Page.enable");
  await command("Runtime.enable");
  const reports = [];
  for (const platform of ["web", "android", "ios"]) {
    const native = platform !== "web";
    const { identifier } = await command("Page.addScriptToEvaluateOnNewDocument", { source: `
      localStorage.setItem(${JSON.stringify(sessionKey)}, JSON.stringify(${JSON.stringify(session)}));
      window.fetch = async () => new Response("[]", { headers: { "Content-Type": "application/json" } });
      window.captureCalls = [];
      window.guideModeCalls = [];
      HTMLInputElement.prototype.click = function() {
        window.captureCalls.push(this.getAttribute("capture") === "environment" ? "capture" : this.accept.includes(".zip") ? "archive" : this.multiple ? "images" : "video");
      };
      if (${native}) {
        if (${JSON.stringify(platform)} === "ios") window.webkit = { messageHandlers: { bridge: {} } };
        else window.androidBridge = {};
        window.Capacitor = {
          PluginHeaders: [
            { name: "GuidedCapture", methods: ["startCapture", "selectVideo", "selectImages", "selectImageArchive", "addListener", "removeListener"].map(name => ({ name, rtype: "promise" })) },
            { name: "CapacitorHttp", methods: [{ name: "request", rtype: "promise" }] }
          ],
          nativePromise: async (plugin, method, options) => {
            if (plugin === "CapacitorHttp") return { status: 200, data: [] };
            if (method === "addListener") return "test-listener";
            if (method === "removeListener") return;
            window.captureCalls.push(method);
            if (method === "startCapture") window.guideModeCalls.push(options?.guideMode ?? null);
            return { cancelled: true };
          }
        };
      }
    ` });
    await command("Page.navigate", { url: appUrl });
    await waitFor("document.querySelector('.capture-ring')?.tagName === 'BUTTON'");
    if (cloud) assert.equal(await evaluate("Boolean(document.querySelector('.task-chooser, .capture-panel select'))"), false, "Task naming/selection must no longer be a capture step");
    for (const width of [320, 390, 680]) {
      await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true });
      const layout = await evaluate(`(() => {
        const buttons = [...document.querySelectorAll('.capture-actions button')];
        const rects = buttons.map(button => {
          const r = button.getBoundingClientRect();
          return { x: r.x, y: r.y, width: r.width, height: r.height };
        });
        return { labels: buttons.map(button => button.textContent.trim()), disabled: buttons.map(button => button.disabled), rects,
          cameraY: document.querySelector('.capture-ring').getBoundingClientRect().bottom,
          overflow: document.documentElement.scrollWidth > innerWidth,
          cameraLabel: document.querySelector('.capture-ring').getAttribute('aria-label') };
      })()`);
      assert.deepEqual(layout.labels, ["Select video", "Select images"]);
      assert.deepEqual(layout.disabled, [false, false]);
      assert.equal(layout.cameraLabel, native ? "Guided capture" : "Shoot video");
      assert(!layout.overflow, `Horizontal overflow at ${width}px`);
      assert.equal(await evaluate("Boolean(document.querySelector('.quality-selector, [aria-label=\"Reconstruction Quality\"]'))"), false, "Standard-only capture must not show tier controls");
      assert.equal(await evaluate("[...document.querySelectorAll('.capture-panel button')].some(b => ['Quick', 'Fine'].includes(b.textContent.trim()))"), false);
      assert(layout.cameraY < layout.rects[0].y);
      assert(layout.rects[0].x < layout.rects[1].x);
      assert(Math.abs(layout.rects[0].y - layout.rects[1].y) < 1);
      for (const rect of layout.rects) assert(Math.abs(rect.width - rect.height) < 1);
      reports.push({ platform: native ? `${platform}-bridge-mock` : "web", width, ...layout });
      if (native && width === 390 && process.env.CAPTURE_LAYOUT_SCREENSHOT) {
        const screenshot = await command("Page.captureScreenshot", { format: "png" });
        await writeFile(process.env.CAPTURE_LAYOUT_SCREENSHOT, Buffer.from(screenshot.data, "base64"));
      }
      if (!native && width === 390 && process.env.CAPTURE_LAYOUT_WEB_SCREENSHOT) {
        const screenshot = await command("Page.captureScreenshot", { format: "png" });
        await writeFile(process.env.CAPTURE_LAYOUT_WEB_SCREENSHOT, Buffer.from(screenshot.data, "base64"));
      }
    }
    // No quality state survives in the capture page on any supported host.
    assert.equal(await evaluate("Boolean(document.querySelector('.quality-selector'))"), false);
    const guideChoice = (androidGuideChoice && platform === "android") || (iosGuideChoice && platform === "ios");
    assert.equal(await evaluate("Boolean(document.querySelector('.capture-mode-dialog'))"), guideChoice);
    if (guideChoice) {
      await command("Emulation.setDeviceMetricsOverride", { width: 320, height: 670, deviceScaleFactor: 1, mobile: true });
      await evaluate("document.querySelector('.capture-ring').click()");
      await waitFor("document.querySelector('.capture-mode-dialog').open");
      assert.deepEqual(await evaluate("[...document.querySelectorAll('.capture-mode-option strong')].map(el => el.textContent)"),
        ["Sweep Up and Down", "Scan Along the Walls"]);
      assert.deepEqual(await evaluate("[...document.querySelectorAll('.capture-guide summary')].map(el => el.textContent)"),
        ["Sweep Up and Down · 3 steps", "Scan Along the Walls · 5 steps"]);
      assert.equal(await evaluate("window.captureCalls.length"), 0, "Opening the guide picker must not start the camera");
      assert.equal(await evaluate("document.querySelector('.capture-mode-dialog').scrollWidth <= document.querySelector('.capture-mode-dialog').clientWidth"), true);
      if (process.env.CAPTURE_LAYOUT_GUIDE_SCREENSHOT) {
        const screenshot = await command("Page.captureScreenshot", { format: "png" });
        await writeFile(process.env.CAPTURE_LAYOUT_GUIDE_SCREENSHOT, Buffer.from(screenshot.data, "base64"));
      }
      await evaluate("document.querySelector('.capture-mode-dialog .image-source-cancel').click()");
      assert.equal(await evaluate("window.captureCalls.length"), 0, "Cancelling must not start the camera");
      for (const mode of ["wall_sweep", "multi_height"]) {
        await evaluate("document.querySelector('.capture-ring').click()");
        await waitFor("document.querySelector('.capture-mode-dialog').open");
        await evaluate(`document.querySelector('[data-guide-mode=${mode}]').click()`);
        await waitFor("!document.querySelector('.capture-mode-dialog').open && !document.querySelector('.capture-ring').disabled");
      }
      assert.deepEqual(await evaluate("window.guideModeCalls"), ["wall_sweep", "multi_height"]);
    }
    const selectors = [".capture-ring", ".capture-actions button:first-child", ".capture-actions button:last-child"];
    for (const selector of guideChoice ? selectors.slice(1) : selectors) {
      await evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
      if (selector === ".capture-actions button:last-child") {
        await waitFor("document.querySelector('#image-source-picker').open");
        await evaluate("document.querySelector('[data-image-source=images]').click()");
        await waitFor("!document.querySelector('#image-source-picker').open");
      }
      await waitFor("!document.querySelector('.capture-ring').disabled");
    }
    {
      await evaluate("document.querySelector('.capture-actions button:last-child').click()");
      await waitFor("document.querySelector('#image-source-picker').open");
      await evaluate("document.querySelector('[data-image-source=archive]').click()");
      await waitFor("!document.querySelector('#image-source-picker').open && !document.querySelector('.capture-ring').disabled");
    }
    assert.deepEqual(await evaluate("window.captureCalls"), native
      ? [...(guideChoice ? ["startCapture", "startCapture"] : ["startCapture"]), "selectVideo", "selectImages", "selectImageArchive"]
      : ["capture", "video", "images", "archive"]);
    assert.equal(await evaluate("Boolean(document.querySelector('.inline-error'))"), false);
    if (androidGuideChoice || iosGuideChoice) {
      await command("Page.removeScriptToEvaluateOnNewDocument", { identifier });
      continue;
    }
    if (!native) {
      async function selectPhotos(count) {
        await evaluate(`(async () => {
        const canvas = document.createElement("canvas");
        canvas.width = canvas.height = 16;
        canvas.getContext("2d").fillRect(0, 0, 16, 16);
        const photo = await new Promise(resolve => canvas.toBlob(resolve, "image/png"));
        const selected = new DataTransfer();
        for (let i = 0; i < ${count}; i++) {
          selected.items.add(new File([photo], String(i + 1).padStart(6, "0") + ".png", { type: "image/png" }));
        }
        const input = document.querySelector('input[type="file"][multiple]');
        input.files = selected.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
        })()`);
      }
      if (cloud) {
        await selectPhotos(photoMinimum - 1);
        await waitFor(`${underfilledPhotoError} && document.querySelector('.action-button').disabled && !document.querySelector('.video-card')`);
      }
      await selectPhotos(photoMinimum);
      await waitFor("document.querySelector('.video-card')?.textContent.includes('photos.zip') && !document.querySelector('.action-button').disabled");
      assert.equal(await evaluate("Boolean(document.querySelector('.inline-error'))"), false);
      await evaluate("document.querySelector('.close-button').click()");
      await waitFor("Boolean(document.querySelector('.capture-ring'))");
      // File providers often omit ZIP MIME types. Selecting an existing ZIP
      // must preserve its bytes and normalize the upload's type, not route it
      // through the photo packer or video picker.
      async function selectZip(base64) {
        await evaluate(`(() => {
        const selected = new DataTransfer();
        const bytes = Uint8Array.from(atob(${JSON.stringify(base64)}), x => x.charCodeAt(0));
        selected.items.add(new File([bytes], "scene.ZIP", { type: "" }));
        const input = document.querySelector('input[type=file][accept*=".zip"]');
        input.files = selected.files;
        input.dispatchEvent(new Event("change", { bubbles: true }));
        })()`);
      }
      if (cloud) {
        await selectZip(tooFewPhotos);
        await waitFor(`${underfilledPhotoError} && document.querySelector('.action-button').disabled && !document.querySelector('.video-card')`);
      }
      await selectZip(cloud ? enoughPhotos : btoa("ZIP selection fixture"));
      await waitFor("document.querySelector('.video-card')?.textContent.includes('scene.ZIP') && !document.querySelector('.action-button').disabled");
      assert.equal(await evaluate("Boolean(document.querySelector('.video-card video'))"), false);
      await evaluate("document.querySelector('.close-button').click()");
      await waitFor("Boolean(document.querySelector('.capture-ring'))");
      assert.equal(await evaluate("document.querySelector('input[type=file][accept*=\".zip\"]').value"), "", "The same archive can be selected again after removal");
      await evaluate("document.querySelector('.capture-actions button:last-child').click(); document.querySelector('.image-source-cancel').click()");
      assert.equal(await evaluate("document.querySelector('#image-source-picker').open"), false);
      assert.deepEqual(await evaluate("window.captureCalls"), ["capture", "video", "images", "archive"], "Cancel must not open a file picker");
    }
    if (!cloud && native) {
      for (const source of ["video", "images", "archive"]) {
        const sourceMethod = source === "video" ? "selectVideo" : source === "images" ? "selectImages" : "selectImageArchive";
        const filename = source === "video" ? "standard.mp4" : "standard.zip";
        await evaluate(`(() => {
          window.mockLocalCalls = [];
          window.mockLocalJob = null;
          // A removed tier preference must not leak into new submissions.
          localStorage.setItem('reconstruction-quality', 'high');
          const header = Capacitor.PluginHeaders.find(plugin => plugin.name === 'GuidedCapture');
          header.methods.push(...['uploadCapture', 'deleteCapture'].map(name => ({name, rtype:'promise'})));
          Capacitor.nativePromise = async (plugin, method, options) => {
            if (method === 'addListener') return 'test-listener';
            if (method === 'removeListener') return;
            window.mockLocalCalls.push({plugin, method, options});
            if (plugin === 'CapacitorHttp') {
              const path = new URL(options.url).pathname.replace('/gsplat', '');
              let data;
              if (path === '/api/v1/uploads' || path.endsWith('/complete')) {
                data = {id:'upload-fixture', status: path.endsWith('/complete') ? 'ready' : 'created', received_bytes:0,
                  tus_endpoint:'http://47.100.214.203:7080/gsplat/files/', tus_metadata:{}, size_bytes:2048};
              } else if (path === '/api/v1/jobs' && options.method === 'POST') {
                window.mockLocalJob = data = {id:'job-fixture', upload_id:'upload-fixture', preset:'reconstruction',
                  quality:options.data.quality, orientation:options.data.orientation, status:'queued', stage:'queued',
                  progress:0, stage_progress:0, artifacts:[], result_summary:null, cancel_requested:false,
                  created_at:'2026-10-12T00:00:00Z', started_at:null, completed_at:null,
                  input_name:${JSON.stringify(filename)}, input_kind:${JSON.stringify(source === "video" ? "video" : "images")}};
              } else if (path === '/api/v1/admin/jobs') data = window.mockLocalJob ? [window.mockLocalJob] : [];
              else throw new Error('Unexpected local API route: ' + path);
              return {status:200, data};
            }
            if (method === ${JSON.stringify(sourceMethod)}) return {cancelled:false, path:'/mock/' + ${JSON.stringify(filename)},
              filename:${JSON.stringify(filename)}, size:2048, lastModified:1,
              contentType:${JSON.stringify(source === "video" ? "video/mp4" : "application/zip")}};
            if (method === 'uploadCapture') return {sent:2048, total:2048};
            if (method === 'deleteCapture') return {deleted:true};
            throw new Error('Unexpected local native method: ' + method);
          };
        })()`);
        if (source === "video") await evaluate("document.querySelector('.capture-actions button:first-child').click()");
        else {
          await evaluate("document.querySelector('.capture-actions button:last-child').click()");
          await evaluate(`document.querySelector('[data-image-source=${source}]').click()`);
        }
        await waitFor("Boolean(document.querySelector('.video-card')) && !document.querySelector('.action-button').disabled");
        await evaluate("document.querySelector('.action-button').click()");
        await waitFor("Boolean(document.querySelector('.jobs-panel'))");
        const calls = await evaluate("window.mockLocalCalls");
        const submissions = calls.filter(call => call.plugin === "CapacitorHttp" && call.options.method === "POST" && call.options.url.endsWith("/api/v1/jobs"));
        assert.equal(submissions.length, 1);
        assert.deepEqual(submissions[0].options.data, {upload_id:"upload-fixture", orientation:"auto", quality:"balanced"});
        assert(calls.some(call => call.method === "uploadCapture"));
        assert.equal(await evaluate("Boolean(document.querySelector('.inline-error'))"), false);
        await evaluate("document.querySelector('.detail-backdrop').click(); document.querySelector('.bottom-nav button:first-child').click()");
        await waitFor("Boolean(document.querySelector('.capture-ring'))");
      }
    }
    if (cloud && native) {
      for (const source of ["video", "images", "archive"]) {
      const sourceMethod = source === "video" ? "selectVideo" : source === "images" ? "selectImages" : "selectImageArchive";
      const sourceFileName = source === "video" ? "demo.mp4" : "demo.zip";
      const sourceFormat = source === "video" ? "video_mp4" : "image_zip";
      await evaluate(`(() => {
        window.mockCloudCalls = [];
        window.prompt = () => { throw new Error("Manual task naming must not be used"); };
        window.mockCloudUploads = 0;
        window.mockUnderfilled = false;
        const header = Capacitor.PluginHeaders.find(plugin => plugin.name === "GuidedCapture");
        header.methods.push(...["hashCapture", "uploadCaptureMultipart", "deleteCapture", "readCaptureChunk"].map(name => ({ name, rtype: "promise" })));
        Capacitor.nativePromise = async (plugin, method, options) => {
          if (method === "addListener") return "test-listener";
          if (method === "removeListener") return;
          window.mockCloudCalls.push({ native: method, options });
          const archive = atob(window.mockUnderfilled ? ${JSON.stringify(tooFewPhotos)} : ${JSON.stringify(enoughPhotos)});
          if (method === ${JSON.stringify(sourceMethod)}) return { cancelled: false, path: "/mock/guided-captures/" + ${JSON.stringify(sourceFileName)}, filename: ${JSON.stringify(sourceFileName)}, size: ${source === "video" ? "2048" : "archive.length"}, contentType: ${JSON.stringify(source === "video" ? "video/mp4" : "application/zip")}, lastModified: 1 };
          if (method === "readCaptureChunk") {
            const {offset, length} = options;
            if (offset < 0 || length <= 0 || offset + length > archive.length) throw new Error("Invalid native range");
            return {base64: btoa(archive.slice(offset, offset + length)), bytes: length};
          }
          if (method === "hashCapture") return { md5: "00000000000000000000000000000000", size: 2048 };
          if (method === "uploadCaptureMultipart") {
            await new Promise(resolve => setTimeout(resolve, 150));
            if (++window.mockCloudUploads === 1) throw new Error("Mock upload interrupted");
            return { sent: 2048, total: 2048 };
          }
          if (method === "deleteCapture") return { deleted: true };
          throw new Error("Unexpected native method: " + method);
        };
        window.fetch = async (url, init = {}) => {
          const parsed = new URL(url);
          const path = parsed.pathname;
          if (parsed.origin !== "https://neux-omnidata.neuvision.cn") {
            throw new Error("Cloud must not depend on the unavailable public algorithm entry");
          }
          window.mockCloudCalls.push({ url: String(url), method: init.method || "GET", body: init.body });
          let body;
          if (path === "/api/projects") body = { list: [{ id: 77, customer_id: 9, name: "SplatCapture 3DGS" }] };
          else if (path === "/api/tasks" && init.method === "POST") body = { ...JSON.parse(init.body), id: 101, customer_id: 9 };
          else if (path === "/api/tasks/101") body = { id: 101, project_id: 77, customer_id: 9 };
          else if (path === "/api/datasets" && init.method === "POST") body = { ...JSON.parse(init.body), id: 201, customer_id: 9 };
          else if (path === "/api/files/multipart-init") body = { file_id: 301, upload_id: "offline-upload" };
          else if (path === "/api/datasets/201" || path === "/api/datasets/201/upload-complete") body = { id: 201, task_id: 101, source_type: "three_dgs", source_format: ${JSON.stringify(sourceFormat)}, customer_id: 9, name: "demo", created_at: "2026-10-08T00:00:00Z" };
          else if (path === "/api/files/301/download") body = { url: "https://example.invalid/demo.mp4" };
          else if (path === "/api/files") body = { list: [{ id: 301, dataset_id: 201, file_name: ${JSON.stringify(sourceFileName)}, file_size: 2048, upload_status: "uploaded" }] };
          else if (path === "/api/processing-jobs") body = { list: [{ id: 1, job_type: "3dgs_reconstruction", status: "running" }] };
          else if (path.endsWith("/3dgs-progress")) return new Response(JSON.stringify({ message: "Legacy progress fixture" }), { status: 404 });
          else if (path === "/api/tasks" || path === "/api/datasets") body = { list: [] };
          else throw new Error("Unexpected API route: " + path);
          return new Response(JSON.stringify(body), { headers: { "Content-Type": "application/json" } });
        };
      })()`);
      if (source === "archive") {
        await evaluate("window.mockUnderfilled = true; document.querySelector('.capture-actions button:last-child').click(); document.querySelector('[data-image-source=archive]').click()");
        await waitFor(`${underfilledPhotoError} && document.querySelector('.action-button').disabled`);
        assert.equal(await evaluate("window.mockCloudCalls.some(call => call.method === 'POST' || call.native === 'hashCapture')"), false);
        await evaluate("window.mockUnderfilled = false; window.mockCloudCalls = []");
      }
      if (source === "video") await evaluate("document.querySelector('.capture-actions button:first-child').click()");
      else {
        await evaluate("document.querySelector('.capture-actions button:last-child').click()");
        await evaluate(`document.querySelector('[data-image-source=${source}]').click()`);
      }
      await waitFor("Boolean(document.querySelector('.video-card'))");
      if (source === "images") assert.equal(await evaluate("window.mockCloudCalls.find(call => call.native === 'selectImages').options.minImages"), photoMinimum);
      assert.equal(await evaluate("Boolean(document.querySelector('.video-card video'))"), source === "video");
      assert.equal(await evaluate("Boolean(document.querySelector('.quality-selector'))"), false);
      assert.equal(await evaluate("Boolean(document.querySelector('.capture-quality-row'))"), false);
      await evaluate("document.querySelector('.action-button').click(); document.querySelector('.action-button').click()");
      await waitFor("document.querySelector('.action-button').disabled");
      assert.equal(await evaluate("Boolean(document.querySelector('.quality-selector'))"), false, "No tier controls may reappear while uploading");
      await waitFor("document.querySelector('.inline-error')?.textContent.includes('Mock upload interrupted') && !document.querySelector('.action-button').disabled");
      assert.equal(await evaluate("Boolean(localStorage.getItem('splat-capture-platform-pending-v2'))"), true);
      await evaluate("document.querySelector('.action-button').click()");
      await waitFor("Boolean(document.querySelector('.jobs-panel'))");
      const calls = await evaluate("window.mockCloudCalls");
      const reads = calls.filter(call => call.native === "readCaptureChunk");
      assert.equal(reads.length > 0, source !== "video");
      assert(reads.every(call => call.options.length > 0 && call.options.length <= 1024 * 1024));
      assert.deepEqual(calls.filter(call => call.native && call.native !== "readCaptureChunk").map(call => call.native), [
        sourceMethod, "hashCapture", "uploadCaptureMultipart", "uploadCaptureMultipart", "deleteCapture",
      ]);
      const upload = calls.find(call => call.native === "uploadCaptureMultipart").options;
      assert.equal(upload.path, "/mock/guided-captures/" + sourceFileName);
      assert.equal(upload.platformBaseUrl, "https://neux-omnidata.neuvision.cn/api");
      assert.equal(upload.fileId, 301);
      const dataset = calls.find(call => call.url?.endsWith("/api/datasets") && call.method === "POST");
      assert.equal(JSON.parse(dataset.body).source_format, sourceFormat);
      assert.equal(JSON.parse(dataset.body).files[0].file_type, source === "video" ? "mp4" : "zip");
      assert.equal(JSON.parse(dataset.body).files[0].file_name, sourceFileName);
      assert.equal(JSON.parse(dataset.body).files[0].content_md5, "00000000000000000000000000000000");
      const tasks = calls.filter(call => call.url?.endsWith("/api/tasks") && call.method === "POST");
      assert.equal(tasks.length, 1, "Double clicks and upload retries must not create duplicate tasks");
      assert.equal(JSON.parse(tasks[0].body).name, "demo", "Name the platform task automatically from the source file");
      assert.equal(calls.filter(call => call.url?.endsWith("/api/datasets") && call.method === "POST").length, 1, "Resume the existing dataset and upload");
      const dispatches = calls.filter(call => call.url?.endsWith("/upload-complete"));
      assert.equal(dispatches.length, 1, "The platform must dispatch once after the resumed upload");
      assert.deepEqual(JSON.parse(dispatches[0].body), {}, "All source types dispatch the documented standard default");
      assert.equal(calls.some(call => /\/api\/files\/\d+\/download$/.test(call.url ?? "")), false, "Source download is not a dispatch prerequisite");
      assert.equal(dispatches[0].url, "https://neux-omnidata.neuvision.cn/api/datasets/201/upload-complete");
      assert.equal(calls.some(call => call.url?.endsWith("/quality") || call.url?.endsWith("/processing-job")), false, "No public preregistration or legacy algorithm bridge");
      assert.equal(await evaluate("localStorage.getItem('splat-capture-platform-pending-v2')"), null);
      assert.equal(await evaluate("Boolean(document.querySelector('.inline-error'))"), false);
      await evaluate("document.querySelector('.bottom-nav button:first-child').click()");
      await waitFor("Boolean(document.querySelector('.capture-ring'))");
      }
    }
    if (cloud) {
      // Exercise real confirmation/deletion UI with a mock platform for each
      // browser/native bridge. Never delete real records or cloud objects.
      await evaluate(`(() => {
        window.cloudDeleteCalls = [];
        window.cloudDeletedIds = new Set();
        window.cloudDeleteDenied = true;
        window.cloudDeleteGate = null;
        window.cloudDeleteStale = false;
        const bodies = [5001, 5002, 5003, 5004].map((id, index) => ({ id, task_id: 99,
          customer_id: 9, source_type: "three_dgs", name: "deletion-fixture-" + id,
          created_at: "2026-10-08T00:00:00Z" }));
        window.fetch = async (value, init = {}) => {
          const url = new URL(String(value));
          if (url.origin !== "https://neux-omnidata.neuvision.cn") throw new Error("Unexpected host");
          const method = init.method || "GET", path = url.pathname;
          window.cloudDeleteCalls.push({ path, method });
          let body, status = 200;
          const match = /^\\/api\\/datasets\\/(\\d+)$/.exec(path);
          if (path === "/api/projects") body = { list: [{ id: 77, name: "SplatCapture 3DGS", customer_id: 9 }] };
          else if (path === "/api/datasets") body = { list: bodies.filter(d => window.cloudDeleteStale || !window.cloudDeletedIds.has(d.id)) };
          else if (path === "/api/tasks/99") body = { id: 99, project_id: 77, customer_id: 9 };
          else if (match) {
            const id = Number(match[1]);
            if (method === "DELETE") {
              if (id === 5002 && window.cloudDeleteDenied) { status = 403; body = { message: "Test: No permission to delete" }; }
              else {
                if (id === 5003) await new Promise(resolve => window.cloudDeleteGate = resolve);
                window.cloudDeletedIds.add(id); body = {};
              }
            } else if (window.cloudDeletedIds.has(id)) { status = 404; body = { message: "not found" }; }
            else body = bodies.find(d => d.id === id);
          } else if (path === "/api/files") {
            const id = Number(url.searchParams.get("dataset_id"));
            body = { list: [{ id: id + 100, dataset_id: id, file_name: "fixture.mp4", relative_path: "/fixture.mp4", uploaded_at: "2026-10-08T00:00:00Z", file_size: 123 }] };
          } else if (path === "/api/processing-jobs") {
            const id = Number(url.searchParams.get("dataset_id"));
            body = { list: id === 5001 ? [] : [{ id, job_type: "3dgs_reconstruction", status: ({5002:"failed",5003:"success",5004:"running"})[id] }] };
          } else if (path.endsWith("/3dgs-progress")) { status = 404; body = { message: "Legacy progress fixture" }; }
          else throw new Error("Unexpected mock delete route " + method + " " + path);
          return new Response(JSON.stringify(body), {status,headers:{"Content-Type":"application/json"}});
        };
        document.querySelector('.bottom-nav button:last-child').click();
      })()`);
      await waitFor("Boolean(document.querySelector('.jobs-heading button'))");
      await evaluate("document.querySelector('.jobs-heading button').click()");
      await waitFor("document.querySelectorAll('.job-delete').length === 4");
      for (const width of [320, 390, 680]) {
        await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true });
        assert.equal(await evaluate("document.documentElement.scrollWidth > innerWidth"), false);
        await evaluate("document.querySelector('[data-dataset-id=\"5001\"] .job-delete').click()");
        await waitFor("document.querySelector('.cloud-delete-dialog').open");
        assert.equal(await evaluate("Boolean(document.querySelector('.detail-sheet'))"), false, "Delete button must not open the model");
        assert.equal(await evaluate("['videos', 'photo sets', 'PLY', 'SOG'].every(part => document.querySelector('#cloud-delete-warning').textContent.includes(part))"), true);
        assert.equal(await evaluate("document.activeElement.classList.contains('cloud-delete-cancel')"), true, "Default keyboard action must preserve data");
        assert.equal(await evaluate("getComputedStyle(document.querySelector('.cloud-delete-dialog')).color"), "rgb(234, 245, 239)");
        await evaluate("document.querySelector('.cloud-delete-cancel').click()");
        await waitFor("!document.querySelector('.cloud-delete-dialog').open");
      }
      assert.equal(await evaluate("cloudDeleteCalls.filter(c => c.method === 'DELETE').length"), 0, "Cancel is non-destructive");
      await evaluate(`localStorage.setItem('splat-capture-platform-pending-v2', JSON.stringify({platformBaseUrl:'https://neux-omnidata.neuvision.cn/api', username:'layout-test', reservation:{dataset_id:5001}})); document.querySelector('[data-dataset-id="5001"] .job-delete').click();`);
      await waitFor("document.querySelector('.cloud-delete-dialog').open");
      await evaluate("document.querySelector('.cloud-delete-confirm').click()");
      await waitFor("!document.querySelector('[data-dataset-id=\"5001\"]') && !document.querySelector('.cloud-delete-dialog').open");
      assert.equal(await evaluate("localStorage.getItem('splat-capture-platform-pending-v2')"), null, "Discard only this dataset's upload-resume entry");
      await evaluate("document.querySelector('[data-dataset-id=\"5002\"] .job-delete').click()");
      await waitFor("document.querySelector('.cloud-delete-dialog').open");
      await evaluate("document.querySelector('.cloud-delete-confirm').click()");
      await waitFor("document.querySelector('.cloud-delete-dialog [role=alert]')?.textContent.includes('No permission to delete')");
      assert.equal(await evaluate("Boolean(document.querySelector('[data-dataset-id=\"5002\"]'))"), true, "Failure must not hide the record");
      await evaluate("window.cloudDeleteDenied=false; document.querySelector('.cloud-delete-confirm').click()");
      await waitFor("!document.querySelector('[data-dataset-id=\"5002\"]') && !document.querySelector('.cloud-delete-dialog').open");
      await evaluate("document.querySelector('[data-dataset-id=\"5003\"] .job-delete').click()");
      await waitFor("document.querySelector('.cloud-delete-dialog').open");
      await evaluate("document.querySelector('.cloud-delete-confirm').click(); document.querySelector('.cloud-delete-confirm').click()");
      await waitFor("Boolean(window.cloudDeleteGate)");
      assert.equal(await evaluate("cloudDeleteCalls.filter(c => c.path === '/api/datasets/5003' && c.method === 'DELETE').length"), 1);
      assert.equal(await evaluate("[...document.querySelectorAll('.cloud-delete-actions button')].every(b => b.disabled)"), true);
      await evaluate("window.cloudDeleteGate()");
      await waitFor("!document.querySelector('[data-dataset-id=\"5003\"]') && !document.querySelector('.cloud-delete-dialog').open");
      await evaluate("window.cloudDeleteStale=true; document.querySelector('.jobs-heading button').click()");
      await waitFor("!document.querySelector('.jobs-heading .spin')");
      assert.equal(await evaluate("document.querySelectorAll('.job-card').length"), 1, "Stale polling must not resurrect confirmed deletions");
      assert.equal(await evaluate("document.querySelector('.job-card').dataset.datasetId"), "5004", "Other tasks must remain");
    }
    await command("Page.removeScriptToEvaluateOnNewDocument", { identifier });
  }
  console.log(JSON.stringify({ status: "passed", app: cloud ? "cloud" : "local", bundle_url: appUrl, real_api_calls: 0,
    android_guide_picker_verified: androidGuideChoice, ios_guide_picker_verified: iosGuideChoice,
    mock_cloud_upload_verified: cloud && !androidGuideChoice && !iosGuideChoice,
    mock_cloud_deletion_verified: cloud && !androidGuideChoice && !iosGuideChoice, layouts: reports }, null, 2));
} finally {
  socket?.close();
  chrome.kill("SIGTERM");
  server.close();
}
