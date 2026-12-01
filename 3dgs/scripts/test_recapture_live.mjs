// Explicit opt-in real cloud test. Credentials stay in this process's memory.
import assert from "node:assert/strict";
import { readFile, writeFile, mkdir } from "node:fs/promises";
import { basename, resolve } from "node:path";
import { stripTypeScriptTypes } from "node:module";
const [input, outputArgument] = process.argv.slice(2);
assert(input && outputArgument && process.stdin.isTTY, "Supply a small real image ZIP and report folder; enter credentials through a terminal");
const output = resolve(outputArgument); await mkdir(output, { recursive: true });
process.stdin.setRawMode(true); process.stdin.resume(); console.log("READY_FOR_CREDENTIALS");
let credentials = await new Promise((resolve, reject) => {
  let text = "";
  const onData = chunk => { text += chunk.toString(); if (/[\r\n]/.test(text)) { process.stdin.off("data", onData); try { resolve(JSON.parse(text.trim())); } catch { reject(Error("Invalid credentials")); } } };
  process.stdin.on("data", onData);
});
process.stdin.setRawMode(false); process.stdin.pause();
const login = await fetch("https://neux-omnidata.neuvision.cn/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(credentials) });
credentials = undefined;
assert(login.ok, `Platform login ${login.status}`);
const envelope = await login.json(), auth = envelope.data ?? envelope;
const session = { platformBaseUrl: "https://neux-omnidata.neuvision.cn/api", token: auth.accessToken, username: "recapture-live-test" };
let code = stripTypeScriptTypes(await readFile(new URL("../apps/mobile/src/recapture.ts", import.meta.url), "utf8"), { mode: "strip" });
code = code.replaceAll("import.meta.env.VITE_RECAPTURE_TEST", '"1"').replaceAll("import.meta.env.VITE_RECAPTURE_API_BASE_URL", '"http://127.0.0.1:18771"');
const api = await import("data:text/javascript;base64," + Buffer.from(code).toString("base64"));
const store = new Map(); globalThis.localStorage = { getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v) };
const sources = await api.recaptureRequest(session, "/sources");
assert(sources.sources.some(s => s.source_id === "task300-initial-scan"));
const bytes = await readFile(input);
assert(bytes.length < 16 * 1024 * 1024, "This smoke tool intentionally accepts only small inputs");
const file = new File([bytes], basename(input), { type: "application/zip", lastModified: 1 });
const upload_id = await api.uploadRecapture(session, file, p => console.log(`upload ${p.toFixed(1)}%`), new AbortController().signal);
const job_id = `cloud-app-live-${Date.now()}`;
const body = { job_id, source_id: "task300-initial-scan", upload_id, model_condition: "good", camera_relation: "same" };
await writeFile(output + "/request.json", JSON.stringify(body, null, 2));
await api.recaptureRequest(session, "/jobs", { method: "POST", body: JSON.stringify(body) });
let last;
for (;;) {
  const state = await api.recaptureRequest(session, `/jobs/${job_id}`);
  await writeFile(output + "/status.json", JSON.stringify(state, null, 2));
  const summary = JSON.stringify({ status: state.status, stage: state.stage, progress: state.progress, seconds: Math.round(state.processing_seconds) });
  if (state.stage !== last) { console.log(summary); last = state.stage; }
  if (["completed", "failed", "cancelled", "interrupted"].includes(state.status)) {
    assert.equal(state.status, "completed", "Inspect retained real failure diagnostics; never call this a passed GPU test");
    assert(state.source_unchanged);
    console.log("Real cloud application API / native 15K workflow completed");
    break;
  }
  await new Promise(r => setTimeout(r, 5000));
}
