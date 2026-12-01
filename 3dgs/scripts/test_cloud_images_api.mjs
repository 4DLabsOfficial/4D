import assert from "node:assert/strict";
import { loadCloudApi } from "./cloud_api_loader.mjs";

const api = await loadCloudApi();
const base = "http://platform.example.invalid:3000/api";
const session = { platformBaseUrl: base, token: "TEST_ONLY", username: "fixture",
  platformApiMode: "platform", customerId: 9 };
const input = { name: "photos", fileName: "3dgs-image.zip", fileSize: 136374321,
  contentMd5: "0123456789abcdef0123456789abcdef", sourceFormat: "image_zip" };
let calls = [], uploaded = false, status = "pending", responseFormat = "image_zip";
let dataset;
const response = (data, code = 200) => new Response(JSON.stringify({ data }), {
  status: code, headers: { "Content-Type": "application/json" },
});
globalThis.fetch = async (value, init = {}) => {
  const url = new URL(String(value));
  assert.equal(url.origin, new URL(base).origin, "No call to 47/public algorithm entry");
  assert.equal(new Headers(init.headers).get("Authorization"), "Bearer TEST_ONLY");
  const method = init.method ?? "GET", body = init.body ? JSON.parse(init.body) : null;
  calls.push({ path: url.pathname, method, body });
  if (url.pathname === "/api/projects") return response({ list: [{ id: 77, name: "SplatCapture 3DGS", customer_id: 9 }] });
  if (url.pathname === "/api/tasks/90") return response({ id: 90, project_id: 77, customer_id: 9 });
  if (url.pathname === "/api/datasets" && method === "POST") {
    assert.equal(body.source_type, "three_dgs");
    assert.equal(body.source_format, "image_zip");
    assert.equal(body.files.length, 1);
    assert.deepEqual(body.files[0], { file_name: input.fileName, file_type: "zip",
      file_size: input.fileSize, relative_path: input.fileName, content_md5: input.contentMd5 });
    dataset = { ...body, id: 202, source_format: responseFormat, customer_id: 9 };
    return response(dataset, 201);
  }
  if (url.pathname === "/api/files/multipart-init") {
    assert.deepEqual(body, { file_name: input.fileName, file_type: "zip", file_size: input.fileSize,
      content_md5: input.contentMd5, dataset_id: 202 });
    return response({ file_id: 501, upload_id: "fixture-zip-upload" }, 201);
  }
  if (url.pathname === "/api/files/501/upload-status") return response({ completed_parts: [] });
  if (url.pathname === "/api/files/multipart-part-url") return response({
    part_number: 1, upload_url: "http://storage.example.invalid:9000/photos.zip?signature=TEST_ONLY", headers: {},
  });
  if (url.pathname === "/api/files/multipart-complete") {
    uploaded = true; return response({ completed: true });
  }
  if (url.pathname === "/api/files/501/download") return response({
    url: "http://storage.example.invalid:9000/photos.zip?signature=TEST_ONLY",
  });
  if (url.pathname === "/api/datasets/202/upload-complete") {
    assert.deepEqual(body, {}, "Formal section 8.1 permits the identical balanced15K default");
    assert(uploaded, "Do not dispatch before ZIP multipart completion");
    status = "running"; return response(dataset, 201);
  }
  if (url.pathname === "/api/datasets/202") return response(dataset);
  if (url.pathname === "/api/datasets" && method === "GET") return response({ list: [dataset] });
  if (url.pathname === "/api/files") return response({ list: [
    { id: 501, dataset_id: 202, file_name: input.fileName, file_size: String(input.fileSize),
      content_md5: input.contentMd5, storage_path: "customers/9/raw/photos.zip",
      uploaded_at: uploaded ? "2026-10-08T09:00:00Z" : null },
    ...(status === "success" ? [
      { id: 601, file_name: "model.ply", file_size: "2048", role: "gaussian_ply" },
      { id: 602, file_name: "model.sog", file_size: "2048", role: "gaussian_sog" },
      { id: 603, file_name: "model.mp4", file_size: "2048", role: "preview_video" },
    ].map(file => ({ ...file, dataset_id: 202, uploaded_at: "2026-10-08T09:15:00Z",
      storage_path: "customers/9/derived/3dgs/" + file.file_name })) : []),
  ] });
  if (url.pathname === "/api/processing-jobs") return response({ list: [{
    id: 100, job_type: "3dgs_reconstruction", status, progress: status === "running" ? 42 : 100,
    metrics: { gaussian_count: 500000, input_images: 90, sfm_registered_images: 90 },
  }] });
  if (/^\/api\/datasets\/\d+\/3dgs-progress$/.test(url.pathname)) return response({ message: "Legacy image fixture" }, 404);
  throw new Error("Unexpected " + method + " " + url.pathname);
};

const reservation = await api.createDataset(session, 90, input);
assert.equal(reservation.file_type, "zip");
assert.equal(reservation.file_size, 136374321);
let rows = await api.listDatasets(session);
assert.equal(rows[0].source_format, "image_zip");
assert.equal(rows[0].source_video_uploaded, false, "Legacy source-upload field also tracks ZIP");
assert.equal(rows[0].files.length, 0, "Incomplete source not ready");
await api.getMultipartStatus(session, reservation);
assert((await api.getMultipartPartUrl(session, reservation, 1)).upload_url.startsWith("http://"));
await api.completeMultipart(session, reservation, [{ PartNumber: 1, ETag: "test-etag" }]);
assert((await api.getFileDownload(session, 501)).url.startsWith("http://"));
assert((await api.startProcessing(session, 202)).accepted);
rows = await api.listDatasets(session);
assert.equal(rows[0].source_video_uploaded, true);
assert.equal(rows[0].processing_status, "processing");
assert.equal(rows[0].progress, 42);
assert.equal(rows[0].files[0].kind, "source_images_archive");
status = "success";
rows = await api.listDatasets(session);
assert.equal(rows[0].processing_status, "success");
assert(rows[0].sog_ready && rows[0].ply_ready && rows[0].preview_video_ready);
assert.deepEqual(new Set(rows[0].files.map(file => file.kind)), new Set([
  "source_images_archive", "source_ply", "mobile_sog", "preview_video",
]));
assert.equal(rows[0].metrics.input_images, 90);
assert.equal(calls.filter(call => call.path.endsWith("/upload-complete")).length, 1);
assert.equal(calls.some(call => call.path.endsWith("/quality") || call.path.endsWith("/processing-job")), false);

for (const wrong of ["video_mp4", undefined]) {
  responseFormat = wrong;
  const before = calls.filter(call => call.path.endsWith("/multipart-init")).length;
  await assert.rejects(api.createDataset(session, 90, input), /Material Type/);
  assert.equal(calls.filter(call => call.path.endsWith("/multipart-init")).length, before);
}
for (const fileName of ["photos.rar", "../photos.zip", "folder/photos.zip"]) {
  await assert.rejects(api.createDataset(session, 90, { ...input, fileName }), /Without Paths/);
}

// Old persisted App-mode sessions migrate to the same generic ZIP contract.
const previousFetch = globalThis.fetch;
responseFormat = "image_zip";
const documented = { ...session, platformApiMode: "app", customerId: 99 };
let profileCalls = 0;
globalThis.fetch = async (url, init) => {
  const path = new URL(url).pathname;
  assert(!path.startsWith("/api/app/"));
  if (path === "/api/auth/profile") { profileCalls++; return response({ customer_id: 9 }); }
  return previousFetch(url, init);
};
assert.equal((await api.createDataset(documented, 90, input)).file_type, "zip");
assert.equal(documented.customerId, 9);
assert.equal(documented.platformApiMode, "platform");
assert.equal(profileCalls, 1);
console.log("Cloud image ZIP API: reservation, multipart HTTP URLs, single platform dispatch, progress, source/result separation and MP4 deliverable PASS; all requests mocked.");
