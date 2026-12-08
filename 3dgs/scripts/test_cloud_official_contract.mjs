import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { loadCloudApi, loadCloudUpload } from "./cloud_api_loader.mjs";

// Formal 2026-10-09 32_3DGS_APP_API.md. Real client/hash/browser uploader with
// strict in-memory HTTP/storage fixtures: no account, cloud file or A100 job.
const api = await loadCloudApi(), uploader = await loadCloudUpload();
const PART = 5 * 1024 * 1024;
const bytes = Buffer.alloc(PART * 2 + 113, 37);
const contentMd5 = createHash("md5").update(bytes).digest("hex");
const platform = "https://platform.example.invalid";
let cases = 0;
const savedFetch = globalThis.fetch;
try {
  for (const suffix of ["", "/api/"]) for (const sourceFormat of ["video_mp4", "image_zip"]) {
    for (const quality of ["fast", "balanced", "high"]) {
      const fileType = sourceFormat === "image_zip" ? "zip" : "mp4";
      const fileName = "capture." + fileType;
      const input = { name: "fixture", fileName, fileSize: bytes.length, contentMd5, sourceFormat };
      const dataset = { id: 202, task_id: 90, customer_id: 9, source_type: "three_dgs", source_format: sourceFormat };
      const calls = [], puts = [], progress = [];
      let merged = false, dispatches = 0;
      const reply = data => new Response(JSON.stringify({ code: 0, data, message: "success", timestamp: "2026-10-09T08:00:00Z" }),
        { headers: { "Content-Type": "application/json" } });
      const signedUrl = number => `http://storage.example.invalid:9000/bucket/${fileName}?uploadId=a%2Fb%2Bc&partNumber=${number}&signature=TEST%2FONLY`;
      globalThis.fetch = async (value, init = {}) => {
        const raw = String(value), url = new URL(raw), headers = new Headers(init.headers);
        if (url.origin === "http://storage.example.invalid:9000") {
          const number = Number(url.searchParams.get("partNumber"));
          assert.equal(raw, signedUrl(number), "Do not rewrite signed URLs");
          assert.equal(init.method, "PUT");
          assert.deepEqual([...headers.entries()], [["x-signed-test", "fixture"]], "No unsigned Content-Type or platform Authorization");
          assert.equal(init.body.type, "", "Do not infer a MIME header on a storage part");
          const part = Buffer.from(await init.body.arrayBuffer());
          assert.equal(part.length, number === 2 ? PART : 113);
          assert.deepEqual(part, bytes.subarray((number - 1) * PART, number * PART));
          puts.push(number);
          return new Response(null, {headers: {ETag: `"actual-etag-${number}"`}});
        }
        assert.equal(url.origin, platform, "No algorithm gateway or other server");
        assert(!url.pathname.startsWith("/api/api/") && !url.pathname.startsWith("/api/app/"));
        const method = init.method ?? "GET", body = init.body ? JSON.parse(init.body) : null;
        calls.push({method, path: url.pathname, body});
        if (url.pathname === "/api/auth/login") {
          assert.deepEqual(body, {username: "fixture", password: "TEST_ONLY"});
          return reply({accessToken: "FIXTURE_ACCESS", refreshToken: "FIXTURE_REFRESH"});
        }
        assert.equal(headers.get("Authorization"), "Bearer FIXTURE_ACCESS");
        if (body) assert.equal(headers.get("Content-Type"), "application/json");
        if (url.pathname === "/api/auth/profile") return reply({customer_id: 9});
        if (url.pathname === "/api/projects") return reply({list: [{id: 77, name: "SplatCapture 3DGS", customer_id: 9}]});
        if (url.pathname === "/api/tasks/90") return reply({id: 90, project_id: 77, customer_id: 9});
        if (url.pathname === "/api/datasets") {
          assert.equal(method, "POST");
          assert.deepEqual(body, {task_id: 90, name: input.name, source_type: "three_dgs", source_format: sourceFormat,
            files: [{file_name: fileName, file_type: fileType, file_size: bytes.length, relative_path: fileName, content_md5: contentMd5}]});
          assert(!("cover_data" in body), "No ZIP/video preprocessing is required to create a Dataset");
          return reply(dataset);
        }
        if (url.pathname === "/api/files/multipart-init") {
          assert.deepEqual(body, {file_name: fileName, file_type: fileType, file_size: bytes.length, content_md5: contentMd5, dataset_id: 202});
          return reply({file_id: 501, upload_id: "fixture/a+b"});
        }
        if (url.pathname === "/api/files/501/upload-status") {
          assert.equal(url.searchParams.get("upload_id"), "fixture/a+b");
          return reply({completed_parts: [{PartNumber: 1, ETag: '"actual-etag-1"', Size: PART, LastModified: "2026-10-09T08:00:00Z"}]});
        }
        if (url.pathname === "/api/files/multipart-part-url") {
          assert.deepEqual(body, {file_id: 501, upload_id: "fixture/a+b", part_number: body.part_number});
          assert([2, 3].includes(body.part_number), "Skip the already uploaded part");
          return reply({part_number: body.part_number, upload_url: signedUrl(body.part_number), headers: {"x-signed-test": "fixture"}});
        }
        if (url.pathname === "/api/files/multipart-complete") {
          assert.deepEqual(puts, [2, 3]);
          assert.deepEqual(body, {file_id: 501, upload_id: "fixture/a+b", parts: [1, 2, 3].map(PartNumber => ({PartNumber, ETag: `"actual-etag-${PartNumber}"`}))});
          merged = true;
          return reply({completed: true});
        }
        if (url.pathname === "/api/datasets/202") return reply(dataset);
        if (url.pathname === "/api/datasets/202/upload-complete") {
          assert(merged, "Notify the platform only after multipart-complete succeeds");
          assert.equal(method, "POST");
          assert.deepEqual(body, quality === "balanced" ? {} : {quality}, "Section8.1 permits {} default balanced; other tiers stay explicit without downgrade");
          dispatches++;
          return reply(dataset);
        }
        if (url.pathname === "/api/files") return reply({list: []});
        if (url.pathname === "/api/processing-jobs") return reply({list: [{id: 1, job_type: "3dgs_reconstruction", status: "running"}]});
        if (/^\/api\/datasets\/\d+\/3dgs-progress$/.test(url.pathname)) return new Response(JSON.stringify({message: "No progress snapshot yet"}), {status: 404});
        throw new Error("Unexpected request " + method + " " + url.pathname);
      };
      const session = await api.login(platform + suffix, "fixture", "TEST_ONLY");
      const video = {kind: "browser", file: new File([bytes], fileName, {type: fileType === "zip" ? "application/zip" : "video/mp4"})};
      assert.equal(await uploader.md5Video(video), contentMd5, "Whole-file MD5, not multipart ETag");
      const reservation = await api.createDataset(session, 90, input);
      await uploader.uploadVideo(session, reservation, video, event => progress.push(event)).promise;
      assert.equal(progress.at(-1).percent, 100);
      assert.equal(progress.at(-1).sent, bytes.length);
      assert((await api.startProcessing(session, 202, quality)).accepted);
      assert.equal(dispatches, 1);
      assert.equal(calls.some(call => call.path.endsWith("/download")), false, "No source GET is needed to dispatch");
      cases++;
    }
  }
} finally {
  globalThis.fetch = savedFetch;
}
console.log(JSON.stringify({result: "PASS", cases, contract: "2026-10-09 32_3DGS_APP_API.md",
  real_client_and_browser_upload: true, part_size_bytes: PART, resumed_parts: true,
  real_platform_writes: 0, a100_calls: 0, physical_phone_tested: false}));
