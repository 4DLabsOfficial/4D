import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

const api = await loadCloudApi();
const base = "https://platform.example.invalid/api";
let calls = [];
let project = null;
let nextTask = 90;
let dataset = null;
let uploaded = false;
let status = "pending";
let genericFileSchema = false;
let jobMetrics = {};
let jobProgress;
let jobStage;
let jobParams = {};

function response(data, code = 200) {
  return new Response(JSON.stringify({ data }), { status: code, headers: { "Content-Type": "application/json" } });
}

globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, new URL(base).origin, "The Cloud App must never contact the algorithm host");
  const method = init.method ?? "GET";
  const body = init.body ? JSON.parse(init.body) : null;
  const headers = new Headers(init.headers);
  calls.push({ path: url.pathname, method, body, query: url.searchParams });
  if (url.pathname === "/api/auth/login") return response({ accessToken: "unit-test-token" }, 201);
  assert.equal(headers.get("Authorization"), "Bearer unit-test-token");
  assert(!url.pathname.startsWith("/api/app/"), "The formal contract defines no App-specific routes");
  if (url.pathname === "/api/auth/profile") return response({ customer_id: 9, role: "customer_admin" });
  if (url.pathname === "/api/projects" && method === "GET") return response({ list: project ? [project] : [], total: project ? 1 : 0 });
  if (url.pathname === "/api/projects" && method === "POST") {
    assert.deepEqual(Object.keys(body).sort(), ["description", "name"]);
    project = { id: 77, customer_id: 9, name: body.name };
    return response(project, 201);
  }
  if (url.pathname === "/api/tasks" && method === "POST") {
    assert.equal(body.project_id, 77);
    assert.equal(body.collect_data, false);
    assert.equal(body.robot_id, undefined);
    return response({ ...body, id: nextTask++, customer_id: 9, completed_rounds: 0, status: "pending" }, 201);
  }
  if (url.pathname === "/api/tasks" && method === "GET") {
    assert.equal(url.searchParams.get("project_id"), "77");
    return response({ list: [{ id: 90, project_id: 77, name: "3DGS", total_rounds: 999 }, { id: 91, project_id: 88, name: "unrelated" }] });
  }
  if (url.pathname === "/api/tasks/90") return response({ id: 90, project_id: 77, customer_id: 9 });
  if (url.pathname === "/api/tasks/999") return response({ id: 999, project_id: 88, customer_id: 9 });
  if (url.pathname === "/api/datasets" && method === "POST") {
    assert.equal(body.source_type, "three_dgs");
    assert.equal(body.source_format, "video_mp4");
    assert.equal(body.files.length, 1);
    assert.equal(body.files[0].file_type, "mp4");
    dataset = { ...body, id: 140, customer_id: 9, created_at: "2026-09-29T00:00:00Z" };
    return response(dataset, 201);
  }
  if (url.pathname === "/api/files/multipart-init") {
    assert.equal(body.dataset_id, 140);
    assert.equal(body.content_md5, "a".repeat(32));
    return response({ file_id: 501, upload_id: "unit-upload-id" }, 201);
  }
  if (url.pathname === "/api/datasets" && method === "GET") {
    assert.equal(url.searchParams.get("source_type"), null);
    assert.equal(url.searchParams.get("project_id"), "77");
    return response({ list: [dataset, { id: 141, source_type: "ego_headset", task_id: 90 }] });
  }
  if (url.pathname === "/api/datasets/140" && method === "GET") return response(dataset);
  if (url.pathname === "/api/datasets/140/upload-complete") {
    assert.equal(method, "POST");
    assert(["fast", "balanced", "high"].includes(body.quality ?? "balanced"));
    assert.deepEqual(Object.keys(body), body.quality ? ["quality"] : []);
    uploaded = true;
    status = "running";
    return response(dataset, 201);
  }
  if (url.pathname === "/api/files") {
    assert.equal(url.searchParams.get("dataset_id"), "140");
    const files = [{ id: 501, dataset_id: 140, file_size: "1024", file_name: "model.mp4", relative_path: "/model.mp4", upload_status: uploaded ? "uploaded" : "pending" }];
    if (status === "success") files.push(...["model.ply", "model.sog", "model.mp4"].map((name, index) => ({ id: 600 + index, dataset_id: 140, file_size: String(2048 + index), file_name: name, relative_path: "/3dgs/" + name, upload_status: "uploaded" })));
    if (genericFileSchema) {
      return response({ list: files.map((file) => ({
        file_name: file.file_name,
        id: file.id,
        dataset_id: file.dataset_id,
        file_size: file.file_size,
        storage_path: file.relative_path.startsWith("/3dgs/")
          ? "customers/9/derived/datasets/140/3dgs/" + file.file_name
          : "/" + file.file_name,
        uploaded_at: file.upload_status === "uploaded" ? "2026-09-29T03:10:00Z" : null,
      })) });
    }
    return response({ list: files });
  }
  if (url.pathname === "/api/processing-jobs") return response({ list: [{ id: 12, job_type: "3dgs_reconstruction", status, metrics: jobMetrics, progress: jobProgress, stage: jobStage, params: jobParams }] });
  if (/^\/api\/datasets\/\d+\/3dgs-progress$/.test(url.pathname)) return response({ message: "Legacy record has no progress snapshot" }, 404);
  if (url.pathname === "/api/files/601/download") return response({ url: "https://storage.example.invalid/model.sog" });
  throw new Error("Unexpected request " + method + " " + url.pathname);
};

const session = await api.login(base, "test-user", "not-a-real-password");
assert.equal("orchestratorBaseUrl" in session, false);
assert.equal(session.platformApiMode, "platform");
assert.equal(session.customerId, 9);
assert.deepEqual(await api.listTasks(session), []);
assert.deepEqual(await api.listDatasets(session), []);
assert.equal(calls.filter((call) => call.method === "POST" && call.path === "/api/projects").length, 0, "Browsing must not create a project");

const created = await api.createTask(session, "3DGS test");
assert.equal(created.task_id, 90);
await api.createTask(session, "second task");
assert.equal(calls.filter((call) => call.method === "POST" && call.path === "/api/projects").length, 1, "Reuse the dedicated tenant project");
assert.equal((await api.listTasks(session)).length, 1, "Never include unrelated projects");

const input = { name: "scene", fileName: "model.mp4", fileSize: 1024, contentMd5: "a".repeat(32) };
const reservation = await api.createDataset(session, 90, input);
assert.equal(reservation.dataset_id, 140);
assert.equal(reservation.file_id, 501);
assert.equal(reservation.upload_id, "unit-upload-id");
const before = calls.filter((call) => call.path === "/api/datasets" && call.method === "POST").length;
await assert.rejects(api.createDataset(session, 999, input), /Collecting tasks/);
assert.equal(calls.filter((call) => call.path === "/api/datasets" && call.method === "POST").length, before);

let rows = await api.listDatasets(session);
assert.equal(rows.length, 1, "Do not show non-3DGS datasets");
assert.equal(rows[0].source_video_uploaded, false);
assert.equal(rows[0].preview_video_ready, false);
assert.equal((await api.startProcessing(session, 140, "balanced")).accepted, true);
assert.equal(calls.filter((call) => call.path.endsWith("/quality")).length, 0, "No public quality preregistration");
for (const quality of ["fast", "high"]) {
  assert.equal((await api.startProcessing(session, 140, quality)).accepted, true);
}
assert.deepEqual(calls.filter(call => call.path.endsWith("/upload-complete")).map(call => call.body),
  ["balanced", "fast", "high"].map(quality => quality === "balanced" ? {} : { quality }));
const beforeInvalid = calls.length;
await assert.rejects(api.startProcessing(session, 140, "unknown-tier"), /Invalid reconstruction quality./);
assert.equal(calls.length, beforeInvalid, "Invalid values must not reach the platform");
assert.equal(calls.filter((call) => call.path.endsWith("/processing-job")).length, 0, "The platform must dispatch once, not through a second A100 bridge");
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_status, "processing");
assert.equal(rows[0].source_video_uploaded, true);
assert.equal(rows[0].preview_video_ready, false, "A source named model.mp4 is not a rendered preview");
status = "success";
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_status, "success");
assert.equal(rows[0].ply_ready, true);
assert.equal(rows[0].sog_ready, true);
assert.equal(rows[0].preview_video_ready, true);
assert.deepEqual(rows[0].files.map(file => [file.kind, file.file_id, file.size_bytes]), [["preview_video", 602, 2050], ["mobile_sog", 601, 2049], ["source_ply", 600, 2048], ["source_video", 501, 1024]]);
assert.equal((await api.getFileDownload(session, 601)).url, "https://storage.example.invalid/model.sog");
assert.deepEqual(await api.getDatasetResultFiles(session, 140), rows[0].files);
assert.equal(rows[0].progress, null, "Do not fabricate progress when the platform supplies none");
jobMetrics = { gaussian_count: 1500000, input_frame_count: 152, duration_sec: 1800 };
rows = await api.listDatasets(session);
assert.equal(rows[0].metrics.gaussians, 1500000);
assert.equal(rows[0].metrics.training_views, null, "Input frame count is not necessarily the number of registered training views");
assert.equal(rows[0].metrics.input_frames, 152);
assert.equal(rows[0].metrics.psnr, null, "Do not invent quality scores");
assert.equal(rows[0].processing_seconds, null, "Callback wall time is not actual processing time");
assert.equal(rows[0].timing, null, "Absent ledger must stay absent, like the local API");
jobMetrics.processing_seconds = 600;
jobProgress = 75;
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_seconds, null, "Unversioned completed scalars may include queue time");
assert.deepEqual(rows[0].timing, { processing_seconds: null, legacy_unverified: true });
assert.equal(rows[0].progress, 75);
jobProgress = false;
rows = await api.listDatasets(session);
assert.equal(rows[0].progress, null);
jobProgress = undefined;
status = "running";
jobParams = { external_job_id: "a".repeat(32), quality: "balanced" };
jobMetrics = { status: "queued", stage: "queued", progress: 0, stage_progress: null,
  gpu_index: null, timing: { basis: "stage_interval_union", processing_seconds: 0 } };
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_status, "pending", "Dispatch alone does not mean GPU work has started");
assert.equal(rows[0].progress, 0);
assert.equal(rows[0].stage, "queued");
assert.equal(rows[0].processing_seconds, 0);
assert.equal(rows[0].external_job_id, "a".repeat(32));
assert.equal(rows[0].processing_job_id, 12);
assert.equal(rows[0].quality, "balanced");
jobMetrics = { status: "running", stage: "training", progress: 68.25,
  stage_progress: 25, gpu_index: 0, processing_seconds: 123.5, duration_sec: 9999 };
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_status, "processing");
assert.equal(rows[0].progress, 68.25);
assert.equal(rows[0].stage, "training");
assert.equal(rows[0].stage_progress, 25);
assert.equal(rows[0].gpu_index, 0, "GPU zero is a valid assigned GPU");
assert.equal(rows[0].processing_seconds, 123.5, "Use measured work, not platform wall time");
jobProgress = 82;
jobStage = "exporting";
rows = await api.listDatasets(session);
assert.equal(rows[0].progress, 82);
assert.equal(rows[0].stage, "exporting", "Explicit current fields override legacy metrics");
jobProgress = undefined;
jobStage = undefined;
jobMetrics = { progress: 150, stage_progress: false, gpu_index: -1, status: "failed" };
rows = await api.listDatasets(session);
assert.equal(rows[0].progress, null);
assert.equal(rows[0].stage_progress, null);
assert.equal(rows[0].gpu_index, null);
assert.equal(rows[0].processing_status, "failed");
status = "success";
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_status, "success", "Final platform callback takes precedence over an older snapshot");
jobParams = {};
jobMetrics = {
  algorithm_path: "worldmirror_sfm", validation_scope: "real_sfm_views",
  gaussian_count: 1500000, input_frame_count: 152, input_images: 152, training_views: 138,
  sfm_registered_images: 140, sfm_registration_ratio: 140 / 152, alignment_inliers: 28,
  psnr: 29.123, ssim: .9234, lpips: .121, processing_seconds: 210, duration_sec: 9999,
  timing: { schema_version: 2, basis: "stage_interval_union", processing_seconds: 210 },
};
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_seconds, 210);
assert.deepEqual(rows[0].metrics, {
  algorithm_path: "worldmirror_sfm", validation_scope: "real_sfm_views",
  algorithm: null,
  gaussians: 1500000, input_frames: 152, input_images: 152, training_views: 138,
  sfm_registered_images: 140, sfm_registration_ratio: 140 / 152, alignment_inliers: 28,
  psnr: 29.123, ssim: .9234, lpips: .121,
});
jobMetrics = {
  algorithm_path: "made-up-path", validation_scope: "made-up-scope",
  gaussian_count: 1.5, input_frame_count: true, training_views: -2,
  sfm_registration_ratio: 1.5, psnr: "NaN", ssim: "Infinity", lpips: false,
};
rows = await api.listDatasets(session);
for (const value of Object.values(rows[0].metrics)) assert.equal(value, null, "Invalid measurements must not be shown");
jobMetrics = { psnr: 0, ssim: 0, lpips: 0, gaussian_count: 0, sfm_registration_ratio: 0 };
rows = await api.listDatasets(session);
assert.equal(rows[0].metrics.psnr, 0);
assert.equal(rows[0].metrics.ssim, 0);
assert.equal(rows[0].metrics.lpips, 0);
assert.equal(rows[0].metrics.gaussians, 0);
assert.equal(rows[0].metrics.sfm_registration_ratio, 0);

jobMetrics = { duration_sec: 9999, timing: { basis: "unavailable", processing_seconds: null } };
rows = await api.listDatasets(session);
assert.deepEqual(rows[0].timing, { processing_seconds: null }, "Preserve audited incomplete timing for the shared local component");
assert.equal(rows[0].processing_seconds, null);
jobMetrics = { timing: { schema_version: 2, basis: "stage_interval_union", processing_seconds: 0 } };
rows = await api.listDatasets(session);
assert.deepEqual(rows[0].timing, { processing_seconds: 0, schema_version: 2 }, "Nested versioned measured zero is valid timing");
assert.equal(rows[0].processing_seconds, 0);
jobMetrics = { duration_sec: 9999, timing: { basis: "made-up", processing_seconds: "Infinity" } };
rows = await api.listDatasets(session);
assert.equal(rows[0].timing, null, "Malformed timing must not fabricate an incomplete ledger");
assert.equal(rows[0].processing_seconds, null);

genericFileSchema = true;
status = "running";
rows = await api.listDatasets(session);
assert.equal(rows[0].source_video_uploaded, true, "The deployed API records source completion using uploaded_at");
assert.equal(rows[0].preview_video_ready, false, "A raw model.mp4 must not masquerade as an artifact");
status = "success";
rows = await api.listDatasets(session);
assert.equal(rows[0].ply_ready, true);
assert.equal(rows[0].sog_ready, true);
assert.equal(rows[0].preview_video_ready, true);
uploaded = false;
rows = await api.listDatasets(session);
assert.equal(rows[0].source_video_uploaded, false, "The derived model.mp4 must not masquerade as an uploaded source video");
assert.equal(rows[0].preview_video_ready, true);
status = "pending";
rows = await api.listDatasets(session);
assert.equal(rows[0].source_video_uploaded, false, "A reserved file with uploaded_at=null is not complete");

for (const code of [401, 403, 500]) {
  const seen = [];
  globalThis.fetch = async (value) => {
    const path = new URL(String(value)).pathname;
    seen.push(path);
    return path === "/api/auth/login" ? response({ accessToken: "unit-test-token" }, 201) : response({ message: "denied" }, code);
  };
  await assert.rejects(api.login(base, "test-user", "not-a-real-password"), (error) => error.status === code);
  assert.deepEqual(seen, ["/api/auth/login", "/api/auth/profile"], "Do not route around authentication or permission errors");
}

globalThis.fetch = async (value) => {
  const path = new URL(String(value)).pathname;
  if (path === "/api/auth/login") return response({ accessToken: "unit-test-token" }, 201);
  if (path === "/api/auth/profile") return response({ customer_id: null, role: "admin" });
  throw new Error("An unscoped admin must not call generic mutation APIs");
};
await assert.rejects(api.login(base, "test-user", "not-a-real-password"), /Tenant account number/);

const original = [];
globalThis.fetch = async (value, init = {}) => {
  const path = new URL(String(value)).pathname;
  original.push(path);
  if (path === "/api/auth/profile") return response({ customer_id: 9 });
  if (path === "/api/projects") return response({ list: [{ id: 77, name: "SplatCapture 3DGS", customer_id: 9 }] });
  if (path === "/api/datasets") return response({ list: [{ id: 500, task_id: 90, source_type: "three_dgs", customer_id: 9 }] });
  if (path === "/api/files") return response({ list: [] });
  if (path === "/api/processing-jobs") return response({ list: [{ id: 1, job_type: "3dgs_reconstruction", status: "running", metrics: { psnr: "29.123", algorithm_path: "sfm_only", sfm_registration_ratio: "0.95" } }] });
  if (/^\/api\/datasets\/\d+\/3dgs-progress$/.test(path)) return response({ message: "Legacy record has no progress snapshot" }, 404);
  throw new Error("Persisted sessions must use the formal generic APIs");
};
const official = { ...session, platformApiMode: "app", customerId: 99 };
const [officialRows] = await Promise.all([api.listDatasets(official), api.listDatasets(official)]);
assert.equal(official.platformApiMode, "platform");
assert.equal(official.customerId, 9);
assert.equal(original.filter(path => path === "/api/auth/profile").length, 1, "Concurrent calls share session migration");
assert.equal(officialRows[0].metrics.psnr, 29.123);
assert.equal(officialRows[0].metrics.algorithm_path, "sfm_only");
assert.equal(officialRows[0].metrics.sfm_registration_ratio, .95);
assert.equal(original.some(path => path.startsWith("/api/app/")), false);
console.log("Cloud platform API regression passed: documented standard default and explicit fast/high quality, platform-only dispatch, no public preregistration, invalid-tier safety, tenant isolation, source/preview distinction, denied-auth safety, persisted-session migration.");
