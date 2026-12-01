import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

// Production TypeScript client, mocked platform only. No credentials, source
// upload, external job, reconstruction or public A100 request.
const api = await loadCloudApi();
const origin = "https://platform.example.invalid";
const session = { platformBaseUrl: origin + "/api", token: "TEST_ONLY", username: "fixture",
  platformApiMode: "platform", customerId: 9 };
let requests, sourceFormat, quality, failure;
const response = (data, status = 200) => new Response(JSON.stringify({ data }), {
  status, headers: { "Content-Type": "application/json" },
});

function reset(format, selected = "balanced", error = null) {
  requests = []; sourceFormat = format; quality = selected; failure = error;
  globalThis.fetch = async (value, init = {}) => {
    const url = new URL(String(value));
    assert.equal(url.origin, origin, "Never contact A100/public preregistration");
    assert.equal(new Headers(init.headers).get("Authorization"), "Bearer TEST_ONLY");
    const dataset = { id: 202, task_id: 90, customer_id: 9, source_type: "three_dgs", source_format: sourceFormat };
    if (url.pathname === "/api/projects") return response({ list: [{ id: 77, name: "SplatCapture 3DGS", customer_id: 9 }] });
    if (url.pathname === "/api/tasks/90") return response({ id: 90, project_id: 77 });
    if (url.pathname === "/api/datasets/202") return response(dataset);
    if (url.pathname === "/api/datasets/202/upload-complete") {
      assert.equal(init.method, "POST");
      const body = JSON.parse(init.body);
      requests.push(body);
      if (failure) {
        if (failure instanceof Error) throw failure;
        return new Response(JSON.stringify({ message: failure.message }), { status: failure.status,
          headers: { "Content-Type": "application/json" } });
      }
      assert.deepEqual(body, quality === "balanced" ? {} : { quality });
      return response(dataset, 201);
    }
    if (url.pathname === "/api/files") return response({ list: [] });
    if (url.pathname === "/api/processing-jobs") return response({ list: [{
      id: 10, job_type: "3dgs_reconstruction", status: "running",
    }] });
    if (/^\/api\/datasets\/\d+\/3dgs-progress$/.test(url.pathname)) return response({ message: "No progress snapshot yet" }, 404);
    throw new Error("Unexpected route: " + url.pathname);
  };
}

let cases = 0;
for (const format of ["video_mp4", "image_zip"]) {
  for (const selected of ["fast", "balanced", "high"]) {
    reset(format, selected);
    assert((await api.startProcessing(session, 202, selected)).accepted);
    assert.deepEqual(requests, [selected === "balanced" ? {} : { quality: selected }]);
    cases++;
  }
  reset(format);
  assert((await api.startProcessing(session, 202)).accepted);
  assert.deepEqual(requests, [{}]);
  cases++;
  for (const selected of ["fast", "balanced", "high"]) {
    reset(format, selected, { status: 400, message: "property quality should not exist" });
    await assert.rejects(api.startProcessing(session, 202, selected), /property quality should not exist/);
    assert.deepEqual(requests, [selected === "balanced" ? {} : { quality: selected }], "Do not silently downgrade or replay the dispatch");
    cases++;
  }
  for (const selected of ["fast", "balanced", "high"]) {
    for (const error of [
      { status: 400, message: "source invalid" },
      { status: 401, message: "expired" },
      { status: 403, message: "denied" },
      { status: 409, message: "already dispatched" },
      { status: 422, message: "invalid quality" },
      { status: 500, message: "server failed" },
      new Error("network interrupted"),
    ]) {
      reset(format, selected, error);
      await assert.rejects(api.startProcessing(session, 202, selected));
      assert.equal(requests.length, 1, "Never replay a potentially accepted dispatch or bypass permissions");
      cases++;
    }
  }
}
reset("video_mp4");
await assert.rejects(api.startProcessing(session, 202, "unknown-tier"), /Invalid reconstruction quality./);
assert.equal(requests.length, 0);
cases++;
console.log(JSON.stringify({ result: "PASS", cases, scope: "mock platform / real Cloud client",
  request: "existing upload-complete: documented standard default or explicit fast/high quality", new_endpoints: 0,
  public_a100_calls: 0, live_platform_acceptance: false }));
