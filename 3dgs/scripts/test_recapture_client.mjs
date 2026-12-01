import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";

let source = stripTypeScriptTypes(await readFile(new URL("../apps/mobile/src/recapture.ts", import.meta.url), "utf8"), { mode: "strip" });
source = source.replaceAll("import.meta.env.VITE_RECAPTURE_TEST", '"1"')
  .replaceAll("import.meta.env.VITE_RECAPTURE_PLATFORM", '"0"')
  .replaceAll("import.meta.env.VITE_RECAPTURE_API_BASE_URL", '"http://fixture.invalid"');
const api = await import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));
const store = new Map();
globalThis.localStorage = { getItem: key => store.get(key) ?? null, setItem: (key, value) => store.set(key, value) };
const session = { platformBaseUrl: "https://neux-omnidata.neuvision.cn/api", token: "fixture-platform-token", customerId: 9, username: "owner" };
let received = 0, reserved = 0, completed = 0, posts = 0;
let loseReply = true;
const file = new File([new Uint8Array(7 * 1024 * 1024)], "new.mp4", { type: "video/mp4", lastModified: 1 });
globalThis.fetch = async (url, init = {}) => {
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer fixture-platform-token");
  const path = new URL(url).pathname;
  const json = body => new Response(JSON.stringify(body), { status: 200 });
  if (path.endsWith("/uploads") && init.method === "POST") {
    reserved++;
    assert.deepEqual(JSON.parse(init.body), { filename: "new.mp4", bytes: file.size });
    return json({ upload_id: "a".repeat(32), received, complete: false, bytes: file.size });
  }
  if (path.includes("/chunks/")) {
    posts++;
    assert(init.body instanceof File, "Capacitor requires a File rather than unsupported plain Blob");
    assert(init.body.size <= 5 * 1024 * 1024);
    assert.equal(Number(path.split("/").at(-1)), received);
    received += init.body.size;
    if (loseReply) { loseReply = false; throw new Error("simulated reply lost after server accepted bytes"); }
    return json({ received });
  }
  if (path.endsWith("/complete")) { completed++; assert.equal(received, file.size); return json({ complete: true }); }
  return json({ upload_id: "a".repeat(32), received, complete: received === file.size, bytes: file.size });
};
const progress = [];
const id = await api.uploadRecapture(session, file, p => progress.push(p), new AbortController().signal);
assert.equal(id, "a".repeat(32));
assert.equal(reserved, 1); assert.equal(posts, 2); assert.equal(completed, 1);
assert.equal(progress.at(-1), 100);
assert(progress.every((value, i) => i === 0 || value >= progress[i - 1]));
await api.uploadRecapture(session, file, () => {}, new AbortController().signal);
assert.equal(reserved, 1); assert.equal(posts, 2);
await assert.rejects(() => api.recaptureRequest(session, "//attacker.invalid"));
assert.equal(api.recaptureStage("selecting"), "Picked by-censor.");
const bindings=[{source_id:'a',name:'same',dataset_id:300,external_job_id:'revision-a'},
  {source_id:'b',name:'same',dataset_id:301}];
assert.equal(api.sourceForDataset(bindings,{dataset_id:300,external_job_id:'revision-a'}).source_id,'a');
assert.equal(api.sourceForDataset(bindings,{dataset_id:300,external_job_id:'revision-b'}),undefined);
assert.equal(api.sourceForDataset(bindings,{dataset_id:302}),undefined);
assert.equal(api.sourceForDataset([...bindings,{...bindings[0],source_id:'ambiguous'}],{dataset_id:300,external_job_id:'revision-a'}),undefined);
// Simulate native fetch completing a chunk despite AbortSignal; it must never
// complete/upload more chunks or go on to dispatch a reconstruction.
store.clear(); received = 0;
const cancel = new AbortController(), previousCompleteCount = completed;
const nativeFetchIgnoringSignal = globalThis.fetch;
globalThis.fetch = async (...args) => {
  const reply = await nativeFetchIgnoringSignal(...args);
  if (String(args[0]).includes("/chunks/")) cancel.abort();
  return reply;
};
await assert.rejects(() => api.uploadRecapture(session, file, () => {}, cancel.signal));
assert.equal(completed, previousCompleteCount);
assert.equal(received, 5 * 1024 * 1024);
// Native videos are file-like bounded readers, not fetched/decoded wholesale.
store.clear(); received=0;
globalThis.fetch=nativeFetchIgnoringSignal;
const reads=[];
const native={name:file.name,size:file.size,lastModified:2,async slice(start,end){reads.push([start,end]);return file.slice(start,end);}};
await api.uploadRecapture(session,native,()=>{},new AbortController().signal);
assert.deepEqual(reads,[[0,5*1024*1024],[5*1024*1024,file.size]]);
store.clear(); received=0;
await assert.rejects(()=>api.uploadRecapture(session,{...native,lastModified:3,slice:async()=>new Blob(['short'])},()=>{},new AbortController().signal),/Material reading incomplete/);
console.log(JSON.stringify({ passed: true, checks: ["5MiB bounded chunks", "lost-ack resume", "completed-upload reuse", "platform authorization", "monotonic progress", "no off-origin paths"] }));
