import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// Actual App adapter; all network responses are fixtures. Never dispatch a job.
const api = await loadCloudApi();
const originalFetch = globalThis.fetch;
const contractId = "3dgs_234_1791947044644";
const nativeId = "54b2e265c99e4cd7868b558d67a3f0a9";
let wrapped = false, base = "https://platform.invalid/api", job, native, calls, cases = 0;
const reply = body => new Response(JSON.stringify(wrapped ? { code: 0, data: body } : body),
  { headers: { "Content-Type": "application/json" } });
function reset() {
  calls = [];
  job = { id: 572, dataset_id: 234, job_type: "3dgs_reconstruction", status: "running",
    params: { contract_job_id: contractId, external_job_id: nativeId, quality: "balanced" } };
  native = { job_id: contractId, dataset_id: 234, external_job_id: nativeId, status: "running",
    stage: "training", progress: 78.25, stage_progress: 40.5, gpu_index: 0, quality: "balanced",
    processing_seconds: 123, timing: {processing_seconds: 123, waiting_seconds: 45,
      total_seconds: 168, basis: "stage_interval_union"}, error_code: null, error_message: null };
}
globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, "https://platform.invalid");
  assert.equal(init.method ?? "GET", "GET");
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer FIXTURE_ONLY");
  calls.push(url.pathname);
  if (url.pathname === "/api/projects") return reply({list:[{id:77,name:"SplatCapture 3DGS",customer_id:9}]});
  if (url.pathname === "/api/datasets") return reply({list:[
    {id:234,task_id:90,customer_id:9,source_type:"three_dgs",source_format:"video_mp4"}]});
  if (url.pathname === "/api/files") return reply({list:[
    {id:501,dataset_id:234,file_name:"source.mp4",relative_path:"source.mp4",is_uploaded:true,file_size:100}]});
  if (url.pathname === "/api/processing-jobs") return reply({list:[job]});
  if (url.pathname === "/api/datasets/234/3dgs-progress") return reply(native);
  throw new Error("Unexpected fixture request");
};
async function result() {
  const rows = await api.listDatasets({platformBaseUrl:base,token:"FIXTURE_ONLY",username:"fixture",
    platformApiMode:"platform",customerId:9},90);
  assert.equal(rows.length,1); assert.equal(rows[0].dataset_id,234);
  assert.equal(calls.filter(p=>p.endsWith("/3dgs-progress")).length,1);
  cases++; return rows[0];
}
const identities = [
  () => {},
  () => {delete job.params.external_job_id;}, // freshly dispatched rerun: only contract ID known
  () => {delete job.params.contract_job_id;},
  () => {job.external_job_id=nativeId;},
  () => {job.external_job_id=contractId;}, // legacy top-level field may carry the platform ID
  () => {job.params={quality:"balanced"};job.external_job_id=nativeId;},
  () => {job.params={quality:"balanced"};job.external_job_id=contractId;},
  () => {job.params={quality:"balanced"};}, // older record without either expected ID
];
try {
  for (const suffix of ["","/api/"]) for (const envelope of [false,true]) {
    base="https://platform.invalid"+suffix; wrapped=envelope;
    for (const identity of identities) for (const [status,stage,progress] of [
      ["queued","queued",0],["running","colmap",42.5],["running","training",78.25],["completed","completed",100],
    ]) {
      reset(); identity(); Object.assign(native,{status,stage,progress});
      if (status==="queued") {native.gpu_index=null;native.stage_progress=null;}
      const row=await result();
      assert.equal(row.progress,progress,"Never discard a valid progress snapshot by mixing ID namespaces");
      assert.equal(row.stage,stage);assert.equal(row.gpu_index,native.gpu_index);
      assert.equal(row.external_job_id,nativeId);assert.equal(row.processing_seconds,123);
    }
  }
  base="https://platform.invalid/api";wrapped=true;
  for (const mutate of [
    () => {job.params.contract_job_id="3dgs_234_new";},
    () => {job.params.external_job_id="new-native-id";},
    () => {job.external_job_id="unrelated-id";},
    () => {native.job_id="3dgs_234_previous";},
    () => {native.external_job_id="previous-native-id";},
  ]) {
    reset();mutate();native.progress=100;native.status="completed";native.stage="completed";
    const row=await result();assert.equal(row.progress,null,"Do not revive stale rerun progress");
    assert.equal(row.processing_status,"processing");
  }
  for (const mutate of [
    () => {native.dataset_id=235;}, () => {native.external_job_id="invalid/id";},
    () => {native.job_id="";}, () => {delete native.job_id;},
  ]) {
    reset();mutate();
    await assert.rejects(api.listDatasets({platformBaseUrl:base,token:"FIXTURE_ONLY",username:"fixture",
      platformApiMode:"platform",customerId:9},90),/Progress/);cases++;
  }
  // Production-shaped 234 response captured before the fix: HTTP 200 / 100%
  // was previously mapped to null because params.contract_job_id won precedence.
  reset();job.status="success";native.status="completed";native.stage="completed";native.progress=100;
  const row=await result();assert.equal(row.processing_status,"success");assert.equal(row.progress,100);
} finally {globalThis.fetch=originalFetch;}
console.log(JSON.stringify({result:"PASS",cases,platform_and_native_ids_separated:true,
  stale_rerun_snapshots_ignored:true,cross_dataset_rejected:true,production_234_regression:true,
  platform_uploads:0,algorithm_dispatches:0,physical_phone_tested:false}));
