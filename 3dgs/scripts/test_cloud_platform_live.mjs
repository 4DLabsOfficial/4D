import assert from "node:assert/strict";
import { createHash, randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
import { basename } from "node:path";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// One explicitly requested integration test: real platform/OBS upload and its
// existing automatic algorithm dispatch. Credentials are read without echo,
// stay in memory, and are never written into the App, logs or test fixtures.
const videoPath = process.argv[2];
if (!videoPath) throw new Error("Usage: node scripts/test_cloud_platform_live.mjs /path/to/video.mp4");
const resume = process.argv[3] === "--resume";
const requireMetrics = process.argv.includes("--require-metrics");
const reuseTaskArgument = process.argv.find(value => value.startsWith("--task-id="));
const reuseTaskId = reuseTaskArgument ? Number(reuseTaskArgument.slice("--task-id=".length)) : null;
if (reuseTaskId !== null && (!Number.isSafeInteger(reuseTaskId) || reuseTaskId <= 0 || resume)) {
  throw new Error("--task-id requires a positive existing test Task and cannot be combined with --resume");
}
const resumeDatasetId = Number(process.argv[4]);
const resumeTaskId = Number(process.argv[5]);
if (resume && (!Number.isSafeInteger(resumeDatasetId) || resumeDatasetId <= 0 || !Number.isSafeInteger(resumeTaskId) || resumeTaskId <= 0)) {
  throw new Error("Usage: node scripts/test_cloud_platform_live.mjs /path/to/video.mp4 --resume DATASET_ID TASK_ID");
}
const api = await loadCloudApi();
let phase = "login";
const created = {};
const realFetch = globalThis.fetch;
let previousFileSummary = "";
globalThis.fetch = async (value, init = {}) => {
  const response = await realFetch(value, init);
  const url = new URL(String(value));
  const method = init.method ?? "GET";
  if (url.hostname === "neux-omnidata.neuvision.cn" && method === "POST" && url.pathname !== "/api/auth/login") {
    const raw = await response.clone().json().catch(() => ({}));
    const data = raw.data ?? raw;
    const summary = { method, path: url.pathname, status: response.status, data_keys: Object.keys(data) };
    for (const key of ["id", "task_id", "project_id", "dataset_id", "file_id", "customer_id", "source_type", "upload_status"]) {
      if (data[key] !== undefined) summary[key] = data[key];
    }
    if (url.pathname === "/api/projects" && data.id) created.project_id = data.id;
    if (url.pathname === "/api/tasks" && data.id) created.task_id = data.id;
    if (url.pathname === "/api/datasets" && data.id) created.dataset_id = data.id;
    if (url.pathname === "/api/files/multipart-init" && data.file_id) created.file_id = data.file_id;
    console.log(JSON.stringify(summary));
  }
  if (url.hostname === "neux-omnidata.neuvision.cn" && method === "GET" && url.pathname === "/api/files") {
    const raw = await response.clone().json().catch(() => ({}));
    const data = raw.data ?? raw;
    const files = Array.isArray(data) ? data : data.list ?? data.items ?? [];
    const summary = JSON.stringify({ dataset_files: files.map((file) => ({
      id: file.id, file_name: file.file_name, keys: Object.keys(file),
      uploaded_at: file.uploaded_at, upload_status: file.upload_status,
      is_derived: /\/(derived|processed)\//.test(String(file.storage_path ?? file.object_key ?? "")),
    })) });
    if (summary !== previousFileSummary) { console.log(summary); previousFileSummary = summary; }
  }
  return response;
};

async function credentialsFromStdin() {
  if (!process.stdin.isTTY) throw new Error("Use an interactive terminal so credentials can be entered without echo");
  process.stdin.setRawMode(true);
  process.stdin.resume();
  console.log("READY_FOR_CREDENTIALS");
  return new Promise((resolve, reject) => {
    let buffer = "";
    const onData = (chunk) => {
      buffer += chunk.toString();
      if (!/[\r\n]/.test(buffer)) return;
      process.stdin.off("data", onData);
      process.stdin.setRawMode(false);
      process.stdin.pause();
      try { resolve(JSON.parse(buffer.trim())); } catch { reject(new Error("Invalid credential input")); }
      buffer = "";
    };
    process.stdin.on("data", onData);
  });
}

try {
  const credentials = await credentialsFromStdin();
  const session = await api.login("https://neux-omnidata.neuvision.cn/api", credentials.username, credentials.password);
  credentials.password = "";
  console.log(JSON.stringify({ login: "ok", mode: session.platformApiMode, customer_id: session.customerId }));
  const video = await readFile(videoPath);
  const md5 = createHash("md5").update(video).digest("hex");
  let task;
  let reservation;
  if (resume) {
    task = { task_id: resumeTaskId };
    reservation = { dataset_id: resumeDatasetId };
    created.task_id = resumeTaskId;
    created.dataset_id = resumeDatasetId;
    console.log(JSON.stringify({ resume_monitor_only: true, ...created }));
    const datasets = await api.listDatasets(session, task.task_id);
    if (!datasets.some((item) => item.dataset_id === reservation.dataset_id && item.task_id === task.task_id)) {
      throw new Error("The resumed Dataset is not in this account's App task list");
    }
    const response = await fetch(api.platformUrl(session.platformBaseUrl, "/api/files?dataset_id=" + resumeDatasetId), {
      headers: { Authorization: "Bearer " + session.token },
    });
    if (!response.ok) throw new Error("Resume source lookup rejected: " + response.status);
    const raw = await response.json();
    const data = raw.data ?? raw;
    const files = Array.isArray(data) ? data : data.list ?? data.items ?? [];
    const original = files.find((file) => file.file_name === basename(videoPath)
      && Number(file.dataset_id) === resumeDatasetId
      && !/\/(derived|processed)\//.test(String(file.storage_path ?? "")));
    if (!original || !Number.isSafeInteger(Number(original.id)) || Number(original.id) <= 0) {
      throw new Error("The resumed Dataset does not contain the expected source video");
    }
    reservation.file_id = Number(original.id);
    created.file_id = reservation.file_id;
  } else {
    const marker = randomUUID().slice(0, 8);
    phase = "create_task";
    task = reuseTaskId === null ? await api.createTask(session, "SplatCapture Cloud End Linking " + marker)
      : (await api.listTasks(session)).find(item => item.task_id === reuseTaskId);
    if (!task) throw new Error("The reused test Task does not belong to this account's App project");
    created.task_id = task.task_id;
    console.log(JSON.stringify({ task_id: task.task_id }));
    phase = "reserve_dataset";
    reservation = await api.createDataset(session, task.task_id, {
      name: "splatcapture_api_check_" + marker,
      fileName: basename(videoPath),
      fileSize: video.length,
      contentMd5: md5,
    });
    console.log(JSON.stringify({ dataset_id: reservation.dataset_id, file_id: reservation.file_id, bytes: video.length }));
    phase = "upload_source";
    const state = await api.getMultipartStatus(session, reservation);
    const parts = [...(state.completed_parts ?? [])];
    const partSize = 5 * 1024 * 1024;
    const total = Math.ceil(video.length / partSize);
    for (let number = 1; number <= total; number++) {
      if (parts.some((part) => part.PartNumber === number)) continue;
      const descriptor = await api.getMultipartPartUrl(session, reservation, number);
      const host = new URL(descriptor.upload_url).hostname;
      const response = await fetch(descriptor.upload_url, {
        method: "PUT",
        headers: descriptor.headers,
        body: video.subarray((number - 1) * partSize, Math.min(video.length, number * partSize)),
      });
      if (!response.ok) throw new Error("Cloud part upload rejected: " + response.status);
      const etag = response.headers.get("ETag");
      if (!etag) throw new Error("Cloud upload response is missing ETag");
      parts.push({ PartNumber: number, ETag: etag });
      console.log(JSON.stringify({ source_upload_part: number, total_parts: total, storage_host: host, status: response.status }));
    }
    await api.completeMultipart(session, reservation, parts.sort((a, b) => a.PartNumber - b.PartNumber));
  }
  phase = "verify_cloud_source";
  const download = await api.getVideoDownload(session, reservation.file_id);
  const source = await fetch(download.url);
  if (!source.ok) throw new Error("Cloud source download rejected: " + source.status);
  const downloaded = Buffer.from(await source.arrayBuffer());
  assert.equal(downloaded.length, video.length);
  assert.equal(createHash("md5").update(downloaded).digest("hex"), md5);
  console.log(JSON.stringify({ cloud_source_verified: true, bytes: downloaded.length, md5_match: true, storage_host: new URL(download.url).hostname }));
  if (!resume) {
    phase = "dispatch";
    const started = await api.startProcessing(session, reservation.dataset_id);
    if (!started.accepted) throw new Error(started.message ?? "Platform dispatch rejected");
    console.log(JSON.stringify({ platform_dispatch_accepted: true, dataset_id: reservation.dataset_id }));
  }
  phase = "wait_for_cloud_results";
  const deadline = Date.now() + 30 * 60 * 1000;
  let previous = "";
  while (Date.now() < deadline) {
    const datasets = await api.listDatasets(session, task.task_id);
    const dataset = datasets.find((item) => item.dataset_id === reservation.dataset_id);
    if (!dataset) throw new Error("The uploaded dataset is missing from the App task list");
    const state = JSON.stringify(dataset);
    if (state !== previous) { console.log(state); previous = state; }
    if (dataset.processing_status === "failed" || dataset.processing_status === "cancelled") {
      throw new Error("Platform processing ended with " + dataset.processing_status);
    }
    if (dataset.processing_status === "success" && dataset.ply_ready && dataset.sog_ready && dataset.preview_video_ready) {
      if (requireMetrics) {
        assert(dataset.processing_seconds > 0, "The platform must retain actual interval-union processing time");
        assert(dataset.metrics?.algorithm_path, "The measured algorithm path is missing");
        assert(dataset.metrics.validation_scope, "The measured evaluation scope is missing");
        assert(Number.isFinite(dataset.metrics.psnr), "The real PSNR is missing");
        assert(Number.isFinite(dataset.metrics.ssim), "The real SSIM is missing");
        assert(dataset.metrics.gaussians > 0, "The real Gaussian count is missing");
        assert(dataset.metrics.training_views > 0, "The real training-view count is missing");
        assert(dataset.metrics.input_images > 0, "The real input-image count is missing");
        console.log(JSON.stringify({ cloud_detailed_metrics_verified: true, processing_seconds: dataset.processing_seconds, metrics: dataset.metrics }));
      }
      phase = "verify_cloud_artifacts";
      const response = await fetch(api.platformUrl(session.platformBaseUrl, "/api/files?dataset_id=" + reservation.dataset_id), {
        headers: { Authorization: "Bearer " + session.token },
      });
      if (!response.ok) throw new Error("Result file lookup rejected: " + response.status);
      const raw = await response.json();
      const data = raw.data ?? raw;
      const files = Array.isArray(data) ? data : data.list ?? data.items ?? [];
      for (const name of ["model.ply", "model.sog", "model.mp4"]) {
        const file = files.find((item) => item.file_name === name && /\/(derived|processed)\//.test(String(item.storage_path ?? "")));
        if (!file || Number(file.file_size) <= 0) throw new Error("Missing nonempty cloud artifact: " + name);
        const descriptor = await api.getVideoDownload(session, Number(file.id));
        const artifact = await fetch(descriptor.url, { headers: { Range: "bytes=0-63" } });
        if (!artifact.ok) throw new Error("Cloud artifact download rejected: " + name + " " + artifact.status);
        const reader = artifact.body.getReader();
        const first = await reader.read();
        await reader.cancel();
        if (first.done || !first.value?.length) throw new Error("Cloud artifact is empty: " + name);
        const prefix = Buffer.from(first.value).subarray(0, 64);
        if (name.endsWith(".ply")) assert.equal(prefix.subarray(0, 3).toString(), "ply");
        if (name.endsWith(".sog")) assert.equal(prefix.subarray(0, 2).toString(), "PK");
        if (name.endsWith(".mp4")) assert.ok(prefix.includes(Buffer.from("ftyp")));
        console.log(JSON.stringify({ cloud_artifact_verified: name, file_id: file.id,
          bytes: Number(file.file_size), status: artifact.status, header_valid: true,
          storage_host: new URL(descriptor.url).hostname }));
      }
      console.log(JSON.stringify({ E2E_RESULT: "PASS", ...created, bytes: video.length, source_md5_verified: true, cloud_ply: true, cloud_sog: true, cloud_model_mp4: true, detailed_metrics_verified: requireMetrics }));
      session.token = "";
      process.exit(0);
    }
    await new Promise((resolve) => setTimeout(resolve, 15_000));
  }
  throw new Error("Timed out waiting for platform reconstruction outputs; the job was not cancelled");
} catch (error) {
  console.error(JSON.stringify({ E2E_RESULT: "FAIL", phase, ...created, error: error instanceof Error ? error.message : "Unknown error" }));
  process.exitCode = 1;
}
