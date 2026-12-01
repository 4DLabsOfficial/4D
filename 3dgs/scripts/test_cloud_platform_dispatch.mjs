import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// Explicit opt-in integration check for one already uploaded, pending Dataset.
// Does not create/upload/delete data or replay an already dispatched job.
// Use a TTY; credentials stay in memory and input is never echoed.
const datasetId = Number(process.argv[2]);
const taskId = Number(process.argv[3]);
assert(Number.isSafeInteger(datasetId) && datasetId > 0 && Number.isSafeInteger(taskId) && taskId > 0,
  "Usage: node scripts/test_cloud_platform_dispatch.mjs DATASET_ID TASK_ID");
assert(process.stdin.isTTY, "Credentials require a terminal with echo disabled");
const base = "https://neux-omnidata.neuvision.cn/api";
const origin = new URL(base).origin;
const api = await loadCloudApi();
const actualFetch = globalThis.fetch;
const calls = [];
globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, origin, "The Cloud App must never contact the algorithm entry");
  const method = init.method ?? "GET";
  if (method !== "GET") {
    assert(method === "POST" && (url.pathname === "/api/auth/login"
      || url.pathname === `/api/datasets/${datasetId}/upload-complete`), "Unexpected mutation");
  }
  const response = await actualFetch(value, {
    ...init, signal: AbortSignal.timeout(30_000),
  });
  calls.push({ path: url.pathname, method, status: response.status });
  return response;
};

async function credentials() {
  process.stdin.setRawMode(true);
  process.stdin.resume();
  console.log("READY_FOR_CREDENTIALS");
  return new Promise((resolve, reject) => {
    let buffer = "";
    const onData = value => {
      buffer += value.toString();
      if (!/[\r\n]/.test(buffer)) return;
      process.stdin.off("data", onData);
      process.stdin.setRawMode(false);
      process.stdin.pause();
      try { resolve(JSON.parse(buffer.trim())); }
      catch { reject(new Error("Invalid credential input")); }
      buffer = "";
    };
    process.stdin.on("data", onData);
  });
}

let session;
try {
  const login = await credentials();
  session = await api.login(base, login.username, login.password);
  login.password = "";
  assert.equal(session.platformApiMode, "platform");
  const datasets = await api.listDatasets(session, taskId);
  const dataset = datasets.find(item => item.dataset_id === datasetId && item.task_id === taskId);
  assert(dataset, "The Dataset does not belong to this account's App task");
  assert.equal(dataset.source_video_uploaded, true, "Source upload has not completed");
  assert.equal(dataset.processing_status, "pending", "Refusing to replay a previously dispatched Dataset");
  const started = await api.startProcessing(session, datasetId, "balanced");
  assert.equal(started.accepted, true, "The platform did not accept reconstruction");
  assert.equal(calls.filter(call => call.path.endsWith("/upload-complete")).length, 1);
  console.log(JSON.stringify({ result: "platform_dispatch_accepted", dataset_id: datasetId,
    task_id: taskId, quality: "balanced", algorithm_public_requests: 0, calls }));
} catch (error) {
  console.error(JSON.stringify({ result: "failed", dataset_id: datasetId, task_id: taskId,
    error: error instanceof Error ? error.message : "Unknown error", calls }));
  process.exitCode = 1;
} finally {
  if (session) session.token = "";
}
