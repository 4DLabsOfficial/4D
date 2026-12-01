import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// Actual Cloud API module; fixtures only. No login, upload, dispatch or A100.
const api = await loadCloudApi();
const savedFetch = globalThis.fetch;
const savedTimeout = globalThis.setTimeout;
let base, wrapped, native, failure, job, files, calls, sourceFormat;
let cases = 0;
const session = () => ({ platformBaseUrl: base, token: "PLATFORM_FIXTURE_ONLY", username: "fixture",
  platformApiMode: "platform", customerId: 9 });
const reply = (value, status = 200) => new Response(JSON.stringify(wrapped ? { data: value } : value), {
  status, headers: { "Content-Type": "application/json" },
});
function snapshot(status = "running", stage = "colmap", progress = 48) {
  return { job_id: "3dgs_202_fixture", dataset_id: 202, external_job_id: "fixture-native-202",
    status, stage, progress, stage_progress: 12, gpu_index: 0, quality: "balanced",
    processing_seconds: 123.5, timing: { processing_seconds: 123.5, waiting_seconds: 500,
      total_seconds: 623.5, basis: "stage_interval_union" }, error_code: null, error_message: null };
}
function reset() {
  native = snapshot(); failure = null; sourceFormat = "video_mp4"; calls = [];
  job = { id: 100, job_type: "3dgs_reconstruction", status: "running",
    params: { external_job_id: "fixture-native-202", quality: "high" },
    progress: 0, stage: "queued", stage_progress: 99, gpu_index: 3,
    metrics: { psnr: 29.123, gaussian_count: 508745, sfm_registered_images: 90, input_images: 90,
      processing_seconds: 45, actual_processing_seconds: 45 } };
  files = [{ id: 501, dataset_id: 202, file_name: "source.mp4", relative_path: "source.mp4",
    is_uploaded: true, file_size: 100 }];
}
globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, "https://platform.example.invalid", "Only the platform is contacted");
  assert(!url.pathname.includes("/api/api/"));
  assert.equal(init.method ?? "GET", "GET", "History loading must not mutate any data");
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer PLATFORM_FIXTURE_ONLY");
  calls.push(url.pathname);
  if (url.pathname === "/api/projects") return reply({ list: [{ id: 77, name: "SplatCapture 3DGS", customer_id: 9 }] });
  if (url.pathname === "/api/datasets") return reply({ list: [
    { id: 202, task_id: 90, source_type: "three_dgs", source_format: sourceFormat, customer_id: 9 },
    { id: 203, task_id: 90, source_type: "other", customer_id: 9 },
    { id: 204, task_id: 90, source_type: "three_dgs", customer_id: 8 },
  ] });
  if (url.pathname === "/api/files") return reply({ list: files });
  if (url.pathname === "/api/processing-jobs") return reply({ list: job ? [job] : [] });
  if (url.pathname === "/api/datasets/202/3dgs-progress") {
    assert.equal(init.body, undefined, "The progress GET has no request body");
    assert(init.signal instanceof AbortSignal, "Slow progress requests must be bounded");
    if (failure === "timeout") return new Promise((_, reject) => init.signal.addEventListener("abort",
      () => reject(new DOMException("Progress timeout", "AbortError")), { once: true }));
    if (failure === "native-ignores-abort") return new Promise(() => {});
    if (failure === "invalid-json") return new Response("not-json");
    if (failure instanceof Error) throw failure;
    if (typeof failure === "number") return reply({ message: "Progress unavailable" }, failure);
    return reply(native);
  }
  throw new Error("Unexpected fixture request: " + url.pathname);
};
async function result() {
  const rows = await api.listDatasets(session(), 90);
  assert.equal(rows.length, 1, "No cross-tenant or non-3DGS history");
  assert.equal(rows[0].dataset_id, 202);
  assert.equal(rows[0].metrics.psnr, job ? 29.123 : null, "Keep callback quality metrics");
  assert.equal(rows[0].metrics.gaussians, job ? 508745 : null);
  cases++;
  return rows[0];
}
try {
  for (const suffix of ["", "/api/"]) for (const envelope of [false, true]) {
    base = "https://platform.example.invalid" + suffix; wrapped = envelope;
    for (const [status, stage, progress, expected] of [
      ["queued", "queued", 0, "pending"], ["running", "colmap", 48, "processing"],
      ["running", "training", 72, "processing"], ["running", "exporting", 95, "processing"],
      ["completed", "completed", 100, "processing"], ["failed", "failed", 48, "failed"],
      ["cancelled", "cancelled", 48, "cancelled"],
    ]) {
      reset(); native = snapshot(status, stage, progress);
      if (status === "queued") {
        native.gpu_index = null; native.stage_progress = null; native.processing_seconds = 0;
        native.timing.processing_seconds = 0; native.timing.total_seconds = 500;
      }
      if (status === "failed") {
        native.error_code = "SFM_FAILED"; native.error_display_code = "411"; native.error_retryable = true;
        native.error_message = "Traceback: /data/private/job.py";
      }
      const row = await result();
      assert.equal(row.processing_status, expected);
      assert.equal(row.progress, progress);
      assert.equal(row.stage, stage);
      assert.equal(row.stage_progress, native.stage_progress);
      assert.equal(row.gpu_index, native.gpu_index, "Preserve GPU0 and explicit nulls");
      assert.equal(row.processing_seconds, native.processing_seconds, "Never count queue time");
      assert.equal(row.quality, "balanced", "The actual native tier overrides stale parameters");
      assert.equal(row.external_job_id, native.external_job_id);
      assert.equal(row.error_message, null);
      if (status === "failed") {
        assert.equal(row.error_code, "SFM_FAILED");
        assert.equal(row.error_display_code, "411");
        assert.equal(row.error_retryable, true);
        assert(!JSON.stringify(row).includes("/data/private"));
      }
      assert.equal(calls.filter(p => p.endsWith("/3dgs-progress")).length, 1);
    }
    for (const status of ["success", "failed", "cancelled"]) {
      reset(); job.status = status;
      assert.equal((await result()).processing_status, status, "The final platform callback remains authoritative");
    }
    for (const quality of ["fast", "balanced", "high"]) {
      reset(); native.quality = quality; assert.equal((await result()).quality, quality);
    }
    reset(); native.processing_seconds = null; native.timing = { processing_seconds: null,
      waiting_seconds: null, total_seconds: 1000, basis: "unavailable" };
    assert.equal((await result()).processing_seconds, null, "Do not resurrect stale timing");
    reset(); sourceFormat = "image_zip"; files[0].file_name = files[0].relative_path = "photos.zip";
    assert.equal((await result()).source_format, "image_zip");
  }
  base = "https://platform.example.invalid/api"; wrapped = false;
  for (const status of [404, 408, 429, 500, 502, 503, 504]) {
    reset(); failure = status;
    const row = await result();
    assert.equal(row.processing_status, "processing");
    assert.equal(row.processing_seconds, 45, "Preserve measured legacy metrics, never invent time");
  }
  for (const status of [401, 403]) {
    reset(); failure = status;
    await assert.rejects(api.listDatasets(session()), error => error.status === status);
    cases++;
  }
  for (const error of [new TypeError("Network unavailable"), "invalid-json", "timeout", "native-ignores-abort"]) {
    reset(); failure = error;
    globalThis.setTimeout = (callback, delay, ...args) => savedTimeout(callback, delay === 10_000 ? 5 : delay, ...args);
    assert.equal((await result()).processing_status, "processing");
    globalThis.setTimeout = savedTimeout;
  }
  // A valid old snapshot for the SAME dataset is ignored during rerun dispatch.
  reset(); job.params = { contract_job_id: "fixture-native-new-202", quality: "balanced" };
  native.status = "completed"; native.stage = "completed"; native.progress = 100;
  let row = await result();
  assert.equal(row.processing_status, "processing");
  assert.equal(row.external_job_id, "fixture-native-new-202");
  assert.equal(row.progress, 0); assert.equal(row.stage, "queued");
  reset(); native.external_job_id = "another-job";
  row = await result(); assert.equal(row.external_job_id, "fixture-native-202"); assert.equal(row.progress, 0);
  reset(); job.status = "failed"; job.params = { contract_job_id: "fixture-native-new-202" }; job.error_message = "dispatch failed";
  native.status = "completed"; native.progress = 100;
  row = await result(); assert.equal(row.processing_status, "failed"); assert.equal(row.error_message, null);
  for (const change of [s => { s.dataset_id = 999; }, s => { s.external_job_id = "invalid/id"; },
    s => { delete s.stage_progress; }, s => { s.progress = 101; }, s => { s.stage = ""; },
    s => { s.quality = "standard"; }]) {
    reset(); change(native);
    await assert.rejects(api.listDatasets(session()), /Progress/);
    cases++;
  }
  for (const uploaded of [false, true]) {
    reset(); job = null; files[0].is_uploaded = uploaded;
    assert.equal((await result()).processing_status, uploaded ? "pending" : "awaiting_upload");
    assert.equal(calls.some(path => path.endsWith("/3dgs-progress")), false);
  }
} finally {
  globalThis.fetch = savedFetch;
  globalThis.setTimeout = savedTimeout;
}
console.log(JSON.stringify({ result: "PASS", cases, real_cloud_client: true, platform_progress_endpoint: true,
  completed_requires_callback: true, queue_excluded: true, auth_and_tenant_isolation: true,
  timeout_and_legacy_records: true, uploads: 0, dispatches: 0, physical_phone_tested: false }));
