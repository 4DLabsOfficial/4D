import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// Exercise the actual Cloud App API. No real login/upload/rerun/deletion.
const api = await loadCloudApi();
const savedFetch = globalThis.fetch;
const savedTimeout = globalThis.setTimeout;
const session = { platformBaseUrl: "https://platform.invalid/api", token: "FIXTURE_ONLY",
  username: "fixture", customerId: 9, platformApiMode: "platform" };
const contract = id => `3dgs_${id}_fixture`;
const native = id => `native-${id}`;
const snapshot = id => ({ job_id: contract(id), dataset_id: id, external_job_id: native(id),
  status: "completed", stage: "completed", progress: 100, stage_progress: 100, gpu_index: 0,
  quality: "balanced", processing_seconds: 200, timing: null, error_code: null, error_message: null });
let root, child, progress, rootStatus, childStatus, childFailure, calls, wrapped, cases = 0;
function reset() {
  root = { id: 300, task_id: 165, customer_id: 9, source_type: "three_dgs", recapture_root_dataset_id: null };
  child = { id: 304, task_id: 165, customer_id: 9, source_type: "three_dgs", recapture_root_dataset_id: 300 };
  progress = snapshot(304); rootStatus = "success"; childStatus = "success"; childFailure = null; calls = [];
}
function reply(body, status = 200) { return Response.json(wrapped ? {code: 0, data: body} : body, {status}); }
globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, "https://platform.invalid");
  assert.equal(init.method ?? "GET", "GET");
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer FIXTURE_ONLY");
  calls.push(url.pathname);
  if (url.pathname === "/api/projects") return reply({list: [{id: 77, customer_id: 9, name: "SplatCapture 3DGS"}]});
  if (url.pathname === "/api/datasets") return reply({list: [root, {id: 305, task_id: 166, customer_id: 9, source_type: "three_dgs"}]});
  if (url.pathname === "/api/datasets/304") {
    if (typeof childFailure === "number") return reply({message: "Fixture failure"}, childFailure);
    if (childFailure === "no-response") return new Promise(() => {});
    return reply(child);
  }
  if (url.pathname === "/api/tasks/165") return reply({id: 165, project_id: 77, customer_id: 9, datasets: [root, child]});
  if (url.pathname === "/api/files") {
    const id = Number(url.searchParams.get("dataset_id"));
    return reply({list: [{id: id * 10, dataset_id: id, file_name: "source.mp4", is_uploaded: true},
      {id: id * 10 + 1, dataset_id: id, file_name: "model.sog", role: "gaussian_sog", is_uploaded: true}]});
  }
  if (url.pathname === "/api/processing-jobs") {
    const id = Number(url.searchParams.get("dataset_id"));
    return reply({list: [{id: id + 500, dataset_id: id, job_type: "3dgs_reconstruction",
      status: id === 300 ? rootStatus : id === 304 ? childStatus : "success",
      params: {contract_job_id: contract(id), external_job_id: native(id)},
      metrics: {progress: id === 300 ? 33 : 100, stage: id === 300 ? "colmap" : "completed"}}]});
  }
  if (url.pathname === "/api/datasets/300/3dgs-progress") return reply(progress);
  if (url.pathname === "/api/datasets/304/3dgs-progress") return reply(snapshot(304));
  if (url.pathname === "/api/datasets/305/3dgs-progress") return reply(snapshot(305));
  throw new Error("Unexpected fixture request: " + url.pathname);
};
try {
  for (wrapped of [false, true]) for (const status of ["success", "running", "failed", "cancelled"]) {
    reset(); rootStatus = status;
    const rows = await api.listDatasets(session);
    assert.equal(rows.length, 2, "Legitimate recapture must not blank the entire history");
    const original = rows.find(row => row.dataset_id === 300);
    assert.equal(original.processing_status, status === "running" ? "processing" : status);
    assert.equal(original.progress, 33, "Do not attach child's 100% to its original");
    assert.equal(original.stage, "colmap");
    assert.equal(original.external_job_id, contract(300));
    assert.equal(original.sog_ready, true);
    assert.equal(original.latest_recapture.dataset_id, 304);
    assert.equal(original.latest_recapture.progress, 100);
    assert.equal(original.latest_recapture.external_job_id, native(304));
    assert.equal(original.recapture_lookup_error, undefined);
    assert.equal(rows.find(row => row.dataset_id === 305).progress, 100);
    cases++;
  }
  for (const mutate of [
    () => {child.customer_id = 8;}, () => {child.task_id = 166;},
    () => {child.recapture_root_dataset_id = 299;}, () => {child.id = 306;},
    () => {child.source_type = "other";}, () => {delete child.recapture_root_dataset_id;},
    () => {root.recapture_root_dataset_id = 299;}, () => {delete root.recapture_root_dataset_id;},
    () => {childFailure = 404;}, () => {childFailure = 500;},
  ]) {
    reset(); mutate(); await assert.rejects(api.listDatasets(session), /Progress/); cases++;
  }
  for (const status of [401, 403]) {
    reset(); childFailure = status;
    await assert.rejects(api.listDatasets(session), error => error.status === status); cases++;
  }
  reset(); childFailure = "no-response";
  globalThis.setTimeout = (fn, delay, ...args) => savedTimeout(fn, delay === 10_000 ? 5 : delay, ...args);
  await assert.rejects(api.listDatasets(session), /Progress/); cases++;
  globalThis.setTimeout = savedTimeout;
  reset(); progress = snapshot(300);
  let rows = await api.listDatasets(session);
  assert.equal(rows.find(row => row.dataset_id === 300).progress, 100); cases++;
  reset(); progress.job_id = "";
  await assert.rejects(api.listDatasets(session), /Progress/); cases++;
} finally { globalThis.fetch = savedFetch; globalThis.setTimeout = savedTimeout; }
console.log(JSON.stringify({result: "PASS", cases, production_300_to_304_regression: true,
  original_and_recapture_progress_isolated: true, cross_tenant_and_wrong_relations_rejected: true,
  bounded_native_ignores_abort: true, real_platform_writes: 0, model_work_dispatched: 0}));
