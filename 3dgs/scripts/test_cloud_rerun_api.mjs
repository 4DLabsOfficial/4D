import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// The production client is called against an in-memory platform. Never mutate
// a real completed dataset: rerun deliberately replaces its old artifacts.
const api = await loadCloudApi();
const source = stripTypeScriptTypes(await readFile(new URL("../apps/mobile/src/rerun.ts", import.meta.url), "utf8"), { mode: "strip" });
const state = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));
const session = { platformBaseUrl: "https://platform.invalid/api", token: "FIXTURE_ONLY", username: "fixture",
  platformApiMode: "platform", customerId: 9 };
const json = (data, status = 200) => new Response(JSON.stringify({ code: 0, data }), { status, headers: { "Content-Type": "application/json" } });
let calls, dataset, project, parent, job, failure;
function reset(format = "video_mp4", quality = "balanced") {
  calls = []; failure = null;
  dataset = { id: 110, task_id: 90, customer_id: 9, source_type: "three_dgs", source_format: format };
  project = { id: 77, customer_id: 9, name: "SplatCapture 3DGS" };
  parent = { id: 90, project_id: 77, customer_id: 9 };
  job = { id: 321, dataset_id: 110, job_type: "3dgs_reconstruction", status: "running",
    params: { contract_job_id: "3dgs_110_fixture_new", quality, training_steps: { fast: 8000, balanced: 15000, high: 30000 }[quality] } };
}
globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, "https://platform.invalid", "Do not call algorithm, storage or upload endpoints");
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer FIXTURE_ONLY");
  calls.push({ path: url.pathname, method: init.method || "GET", body: init.body });
  if (url.pathname === "/api/projects") return json({ list: project ? [project] : [] });
  if (url.pathname === "/api/datasets/110") return json(dataset);
  if (url.pathname === "/api/tasks/90") return json(parent);
  if (url.pathname === "/api/datasets/110/3dgs/rerun") {
    assert.equal(init.method, "POST");
    assert.equal(new Headers(init.headers).get("Content-Type"), "application/json");
    if (failure instanceof Error) throw failure;
    if (failure) return new Response(JSON.stringify({ code: failure.status, message: failure.message }), { status: failure.status });
    return json(job, 201);
  }
  throw new Error("Unexpected request " + url.pathname);
};
const posts = () => calls.filter(call => call.method === "POST");
let cases = 0;
for (const format of ["video_mp4", "image_zip"]) {
  for (const quality of ["fast", "balanced", "high"]) {
    reset(format, quality);
    assert.deepEqual(await api.rerunProcessing(session, 110, quality), job);
    assert.deepEqual(posts().map(call => JSON.parse(call.body)), [{ quality }]); cases++;
  }
  reset(format);
  assert.equal((await api.rerunProcessing(session, 110)).params.quality, "balanced");
  assert.deepEqual(posts().map(call => JSON.parse(call.body)), [{ quality: "balanced" }]); cases++;
}
for (const number of [0, -1, NaN, Infinity, 1.5, "110"]) {
  reset(); await assert.rejects(api.rerunProcessing(session, number), /Invalid data set/);
  assert.equal(calls.length, 0); cases++;
}
for (const quality of ["standard", "Standard", 15000, "unknown", null]) {
  reset(); await assert.rejects(api.rerunProcessing(session, 110, quality), /Invalid reconstruction quality./);
  assert.equal(calls.length, 0); cases++;
}
reset(); await assert.rejects(api.rerunProcessing({ ...session, canUpdateFiles: false }, 110), error => error.status === 403);
assert.equal(calls.length, 0); cases++;
for (const change of [() => dataset.id = 111, () => dataset.customer_id = 10, () => dataset.source_type = "other",
  () => parent.customer_id = 10, () => parent.project_id = 88, () => project = null, () => project.customer_id = 10]) {
  reset(); change(); await assert.rejects(api.rerunProcessing(session, 110));
  assert.equal(posts().length, 0); cases++;
}
for (const status of [400, 401, 403, 404, 409, 502]) {
  reset(); failure = { status, message: `server-message-${status}` };
  await assert.rejects(api.rerunProcessing(session, 110), error => error.status === status && error.message === failure.message);
  assert.equal(posts().length, 1, "No automatic replay, even when the result is ambiguous"); cases++;
}
reset(); failure = new TypeError("Connection lost after POST");
await assert.rejects(api.rerunProcessing(session, 110), /Connection lost/);
assert.equal(posts().length, 1); cases++;
for (const change of [() => job.dataset_id = 111, () => job.id = 0, () => job.job_type = "other",
  () => job.status = "success", () => job.params.quality = "high", () => job.params.training_steps = 1,
  () => job.params.contract_job_id = "invalid/id"]) {
  reset(); change(); await assert.rejects(api.rerunProcessing(session, 110));
  assert.equal(posts().length, 1); cases++;
}
// Only successful, source-backed rows expose the UI entry. A failed rerun
// still displays its error; it does not broaden the owner's completed-only UI.
const complete = { dataset_id: 110, processing_status: "success", source_video_uploaded: true, processing_job_id: 300,
  progress: 100, stage: "completed", processing_seconds: 999, timing: { processing_seconds: 999 }, metrics: { psnr: 99 },
  files: [{ kind: "source_video" }, { kind: "mobile_sog" }], sog_ready: true, ply_ready: true, preview_video_ready: true };
assert(state.canRerunDataset(session, complete)); cases++;
for (const status of ["pending", "processing", "failed", "cancelled", "awaiting_upload"]) {
  assert(!state.canRerunDataset(session, { ...complete, processing_status: status })); cases++;
}
assert(!state.canRerunDataset(session, { ...complete, source_video_uploaded: false })); cases++;
assert(!state.canRerunDataset({ ...session, canUpdateFiles: false }, complete)); cases++;
reset();
const pending = { previousJobId: 300, job };
const waiting = state.reconcileRerunDataset(complete, pending);
assert.equal(waiting.processing_status, "pending");
assert.equal(waiting.external_job_id, job.params.contract_job_id);
assert.equal(waiting.processing_job_id, job.id);
assert.equal(waiting.progress, null); assert.equal(waiting.timing, null); assert.equal(waiting.metrics, undefined);
assert.equal(waiting.files.length, 1); assert.equal(waiting.sog_ready, false); cases++;
for (const status of ["pending", "processing", "success", "failed", "cancelled"]) {
  const fresh = { ...complete, processing_job_id: 321, processing_status: status };
  assert.equal(state.reconcileRerunDataset(fresh, pending), fresh); cases++;
}
assert.equal(state.reconcileRerunDataset(complete, { previousJobId: 300 }).processing_status, "pending"); cases++;
const conflictFresh = { ...complete, processing_status: "processing", processing_job_id: 301 };
assert.equal(state.reconcileRerunDataset(conflictFresh, { previousJobId: 300 }), conflictFresh); cases++;
// A native preflight that ignores cancellation must not post later, after the
// user has already been told submission timed out.
reset();
const savedFetch = globalThis.fetch, savedTimeout = globalThis.setTimeout;
let releaseProject;
globalThis.fetch = (url, init) => new URL(url).pathname === "/api/projects"
  ? new Promise(resolve => { releaseProject = resolve; }) : savedFetch(url, init);
globalThis.setTimeout = (callback, delay, ...args) => savedTimeout(callback, delay === 30_000 ? 5 : delay, ...args);
try {
  await assert.rejects(api.rerunProcessing(session, 110), error => error.status === 408 && error.message.includes("Refresh Tasks"));
  releaseProject(json({ list: [project] }));
  await new Promise(resolve => savedTimeout(resolve, 15));
  assert.equal(posts().length, 0, "No ghost POST after an ignored native cancellation"); cases++;
} finally { globalThis.fetch = savedFetch; globalThis.setTimeout = savedTimeout; }
console.log(JSON.stringify({ result: "PASS", cases, real_platform_writes: 0, official_rerun_payload: true,
  completed_only: true, stale_completion_ignored: true, no_upload_or_algorithm_dispatch: true }));
