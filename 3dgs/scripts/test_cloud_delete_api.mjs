import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// Offline only. No user datasets or cloud storage objects are deleted.
const api = await loadCloudApi();
const base = "https://platform.example.invalid/api";
const session = { platformBaseUrl: base, token: "unit-token", username: "test",
  platformApiMode: "platform", customerId: 9 };
let calls, dataset, project, parent, deleted, deleteCode, readCode, delayed, transportLost;
function reset() {
  calls = []; deleted = false; deleteCode = 200; readCode = 200; delayed = false; transportLost = false;
  dataset = { id: 140, customer_id: 9, task_id: 35, source_type: "three_dgs" };
  project = { id: 77, customer_id: 9, name: "SplatCapture 3DGS" };
  parent = { id: 35, customer_id: 9, project_id: 77 };
}
const response = (body, status = 200) => status === 204 ? new Response(null, { status })
  : new Response(JSON.stringify({ data: body }), { status, headers: { "Content-Type": "application/json" } });
globalThis.fetch = async (url, init = {}) => {
  const parsed = new URL(url), method = init.method || "GET";
  assert.equal(parsed.origin, new URL(base).origin, "Never contact the algorithm or storage host");
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer unit-token");
  calls.push({ method, path: parsed.pathname });
  if (method === "GET" && parsed.pathname === "/api/projects") return response({ list: project ? [project] : [] });
  if (method === "GET" && parsed.pathname === "/api/datasets/140") {
    return deleted ? response({}, 404) : readCode === 200 ? response(dataset) : response({ message: "denied" }, readCode);
  }
  if (method === "GET" && parsed.pathname === "/api/tasks/35") return response(parent);
  if (method === "DELETE" && parsed.pathname === "/api/datasets/140") {
    if ([200, 202, 204].includes(deleteCode) && !delayed) deleted = true;
    if (transportLost) throw new Error("Connection interrupted after deletion");
    return response({ message: "test deletion response" }, deleteCode);
  }
  throw new Error("Unexpected or out-of-scope request " + method + " " + parsed.pathname);
};
const mutations = () => calls.filter(c => c.method !== "GET");
let tested = 0;
for (const code of [200, 204]) {
  reset(); deleteCode = code;
  await api.deleteDataset(session, 140);
  assert.deepEqual(mutations(), [{ method: "DELETE", path: "/api/datasets/140" }]);
  assert(deleted); tested++;
}
for (const value of [0, -1, NaN, Infinity, 1.5, "140"]) {
  reset(); await assert.rejects(api.deleteDataset(session, value), /Invalid data set/);
  assert.equal(calls.length, 0); tested++;
}
for (const change of [() => dataset.customer_id = 10, () => dataset.source_type = "ego_headset",
  () => dataset.id = 141, () => parent.project_id = 88, () => parent.customer_id = 10,
  () => project.customer_id = 10, () => project = null]) {
  reset(); change(); await assert.rejects(api.deleteDataset(session, 140));
  assert.equal(mutations().length, 0); assert(!deleted); tested++;
}
for (const code of [401, 403, 500]) {
  reset(); readCode = code;
  await assert.rejects(api.deleteDataset(session, 140), error => error.status === code);
  assert.equal(mutations().length, 0); tested++;
  reset(); deleteCode = code;
  await assert.rejects(api.deleteDataset(session, 140), error => error.status === code);
  assert(!deleted); tested++;
}
reset(); deleted = true;
await api.deleteDataset(session, 140);
assert.equal(mutations().length, 0, "Retry an already deleted Dataset without another DELETE"); tested++;
reset(); delayed = true; deleteCode = 202;
await assert.rejects(api.deleteDataset(session, 140), /Not completed for deletion/);
assert(!deleted); tested++;
reset(); deleteCode = 404;
await assert.rejects(api.deleteDataset(session, 140), /Not completed for deletion/);
assert(!deleted); tested++;
reset(); transportLost = true;
await assert.rejects(api.deleteDataset(session, 140), /Connection interrupted/);
assert(deleted); transportLost = false;
await api.deleteDataset(session, 140);
assert.equal(mutations().length, 1, "A transport retry must not delete anything else"); tested++;
reset();
const previousFetch = globalThis.fetch;
globalThis.fetch = async (url, init) => {
  if (new URL(url).pathname === "/api/auth/profile") return response({ message: "denied" }, 403);
  return previousFetch(url, init);
};
await assert.rejects(api.deleteDataset({ ...session, platformApiMode: "app" }, 140), error => error.status === 403);
assert.equal(calls.length, 0, "Session migration must preserve permission errors before deletion"); tested++;
console.log(JSON.stringify({ result: "PASS", cases: tested, real_deletions: 0,
  scoped_dataset_only: true, verified_removal: true, permission_errors_preserved: true,
  transport_retry_idempotent: true, no_algorithm_public_entry: true }));
