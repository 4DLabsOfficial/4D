#!/usr/bin/env node

import { readFileSync } from "node:fs";

const devtoolsPort = process.env.DEVTOOLS_PORT || "9222";
const appUrl = process.env.APP_URL || "http://localhost:5173";
const apiBase = process.env.APP_API_BASE || "http://47.100.214.203:7080/gsplat";
const username = process.env.APP_USERNAME || "admin";
const token = process.env.APP_TOKEN;
const expectedJobId = process.env.EXPECTED_JOB_ID;
const smokeVideoPath = process.env.SMOKE_VIDEO;

if (!token || !expectedJobId) {
  console.error("APP_TOKEN and EXPECTED_JOB_ID are required.");
  process.exit(2);
}

const delay = (milliseconds) => new Promise((resolve) => setTimeout(resolve, milliseconds));

async function findPageTarget() {
  for (let attempt = 0; attempt < 50; attempt += 1) {
    try {
      const response = await fetch(`http://127.0.0.1:${devtoolsPort}/json/list`);
      const targets = await response.json();
      const target = targets.find((item) => item.type === "page");
      if (target?.webSocketDebuggerUrl) return target;
    } catch {
      // Chrome may still be starting.
    }
    await delay(100);
  }
  throw new Error("Chrome DevTools endpoint did not become ready");
}

const target = await findPageTarget();
const socket = new WebSocket(target.webSocketDebuggerUrl);
await new Promise((resolve, reject) => {
  socket.addEventListener("open", resolve, { once: true });
  socket.addEventListener("error", () => reject(new Error("DevTools WebSocket failed")), {
    once: true,
  });
});

let sequence = 0;
const pending = new Map();
socket.addEventListener("message", (event) => {
  const message = JSON.parse(String(event.data));
  if (!message.id || !pending.has(message.id)) return;
  const { resolve, reject } = pending.get(message.id);
  pending.delete(message.id);
  if (message.error) reject(new Error(message.error.message));
  else resolve(message.result);
});

function command(method, params = {}) {
  sequence += 1;
  const id = sequence;
  socket.send(JSON.stringify({ id, method, params }));
  return new Promise((resolve, reject) => pending.set(id, { resolve, reject }));
}

async function evaluate(expression) {
  const response = await command("Runtime.evaluate", {
    expression,
    awaitPromise: true,
    returnByValue: true,
  });
  if (response.exceptionDetails) {
    const description = response.exceptionDetails.exception?.description
      || response.exceptionDetails.text
      || "unknown JavaScript exception";
    throw new Error(`Browser evaluation failed: ${description.split("\n", 1)[0]}`);
  }
  return response.result.value;
}

async function waitFor(expression, timeoutMilliseconds = 15_000) {
  const deadline = Date.now() + timeoutMilliseconds;
  while (Date.now() < deadline) {
    if (await evaluate(expression)) return;
    await delay(100);
  }
  throw new Error("Browser condition timed out");
}

await command("Page.enable");
await command("Runtime.enable");
await command("Page.navigate", { url: appUrl });
await waitFor("document.readyState === 'complete' && Boolean(document.querySelector('.login-form'))");

const loginFormCheck = await evaluate(`(() => {
  const inputs = [...document.querySelectorAll('.login-form input')];
  return {
    inputCount: inputs.length,
    username: inputs[0]?.value || '',
    passwordType: inputs[1]?.type || '',
    exposesServerAddress: document.querySelector('.login-form')?.textContent.includes('Server Address') || false,
  };
})()`);
if (
  loginFormCheck.inputCount !== 2
  || loginFormCheck.username !== username
  || loginFormCheck.passwordType !== "password"
  || loginFormCheck.exposesServerAddress
) {
  throw new Error("Login form does not match the hidden-server-address design");
}

const session = JSON.stringify({ baseUrl: apiBase, token, username });
await evaluate(
  `localStorage.setItem('gsplat-capture-session-v1', ${JSON.stringify(session)}); location.reload(); true`,
);
await waitFor("Boolean(document.querySelector('.app-shell'))");
await waitFor("!document.querySelector('.topbar small')?.textContent.includes('undefined')");
const activeBase = await evaluate(
  "JSON.parse(localStorage.getItem('gsplat-capture-session-v1')).baseUrl",
);
if (activeBase !== apiBase) throw new Error("Bundled API base URL is incorrect");

const browserCheck = await evaluate(`(async () => {
  const session = JSON.parse(localStorage.getItem('gsplat-capture-session-v1'));
  const headers = { Authorization: 'Bearer ' + session.token };
  const jobsResponse = await fetch(session.baseUrl + '/api/v1/jobs', { headers });
  const jobs = await jobsResponse.json();
  const index = jobs.findIndex((job) => job.id === ${JSON.stringify(expectedJobId)});
  if (!jobsResponse.ok || index < 0) return { ok: false, jobsStatus: jobsResponse.status, index };
  const job = jobs[index];
  const artifact = job.artifacts.find((item) => item.kind === 'mobile_sog');
  if (!artifact) return { ok: false, missingArtifact: true, index };
  const accessResponse = await fetch(session.baseUrl + '/api/v1/artifacts/' + artifact.id + '/access', {
    method: 'POST', headers,
  });
  const access = await accessResponse.json();
  if (!accessResponse.ok) return { ok: false, accessStatus: accessResponse.status, index };
  const rangeResponse = await fetch(access.url, { headers: { Range: 'bytes=0-15' } });
  const bytes = (await rangeResponse.arrayBuffer()).byteLength;
  return {
    ok: rangeResponse.status === 206 && bytes === 16,
    jobCount: jobs.length,
    index,
    rangeStatus: rangeResponse.status,
    bytes,
    urlPrefixOk: access.url.startsWith(session.baseUrl + '/api/v1/artifacts/'),
  };
})()`);

if (!browserCheck.ok) throw new Error("Browser API or artifact check failed");

let uploadCheck = null;
if (smokeVideoPath) {
  const videoBase64 = readFileSync(smokeVideoPath).toString("base64");
  uploadCheck = await evaluate(`(async () => {
    const session = JSON.parse(localStorage.getItem('gsplat-capture-session-v1'));
    const auth = { Authorization: 'Bearer ' + session.token };
    const binary = atob(${JSON.stringify(videoBase64)});
    const bytes = Uint8Array.from(binary, (character) => character.charCodeAt(0));
    const filename = 'browser-smoke-' + Date.now() + '.mp4';
    let uploadId = null;
    let location = null;
    let deleted = false;
    let stage = 'reservation';
    try {
      const reservationResponse = await fetch(session.baseUrl + '/api/v1/uploads', {
        method: 'POST',
        headers: { ...auth, 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename, size_bytes: bytes.byteLength, content_type: 'video/mp4' }),
      });
      const reservation = await reservationResponse.json();
      uploadId = reservation.id;
      if (reservationResponse.status !== 201) throw new Error('reservation_' + reservationResponse.status);

      stage = 'tus-create';
      const encode = (value) => btoa(value);
      const metadata = 'uploadId ' + encode(uploadId) + ',filename ' + encode(filename)
        + ',filetype ' + encode('video/mp4');
      const createResponse = await fetch(reservation.tus_endpoint, {
        method: 'POST',
        headers: {
          ...auth,
          'Tus-Resumable': '1.0.0',
          'Upload-Length': String(bytes.byteLength),
          'Upload-Metadata': metadata,
        },
      });
      location = createResponse.headers.get('Location');
      if (createResponse.status !== 201 || !location) throw new Error('tus_create_' + createResponse.status);

      stage = 'tus-patch';
      const patchResponse = await fetch(location, {
        method: 'PATCH',
        headers: {
          ...auth,
          'Tus-Resumable': '1.0.0',
          'Upload-Offset': '0',
          'Content-Type': 'application/offset+octet-stream',
        },
        body: bytes,
      });
      if (patchResponse.status !== 204) throw new Error('tus_patch_' + patchResponse.status);

      stage = 'validation';
      let completeStatus = 0;
      let complete = null;
      for (let attempt = 0; attempt < 30; attempt += 1) {
        const response = await fetch(session.baseUrl + '/api/v1/uploads/' + uploadId + '/complete', {
          method: 'POST', headers: auth,
        });
        completeStatus = response.status;
        if (response.status === 200) {
          complete = await response.json();
          break;
        }
        if (response.status !== 409) throw new Error('validation_' + response.status);
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      if (!complete || complete.status !== 'ready') throw new Error('validation_' + completeStatus);

      stage = 'termination';
      const deleteResponse = await fetch(location, {
        method: 'DELETE', headers: { ...auth, 'Tus-Resumable': '1.0.0' },
      });
      if (deleteResponse.status !== 204) throw new Error('termination_' + deleteResponse.status);
      deleted = true;
      let finalStatus = '';
      for (let attempt = 0; attempt < 30; attempt += 1) {
        const response = await fetch(session.baseUrl + '/api/v1/uploads/' + uploadId, { headers: auth });
        const upload = await response.json();
        finalStatus = upload.status;
        if (finalStatus === 'terminated') break;
        await new Promise((resolve) => setTimeout(resolve, 100));
      }
      return {
        ok: finalStatus === 'terminated', uploadId, bytes: bytes.byteLength,
        createStatus: createResponse.status, patchStatus: patchResponse.status,
        completeStatus, deleteStatus: deleteResponse.status, finalStatus,
      };
    } catch (error) {
      if (location && !deleted) {
        try {
          await fetch(location, {
            method: 'DELETE', headers: { ...auth, 'Tus-Resumable': '1.0.0' },
          });
        } catch {
          // The caller reports the failed stage; cleanup is best effort.
        }
      }
      return { ok: false, stage, uploadId, error: String(error).slice(0, 120) };
    }
  })()`);
  if (!uploadCheck.ok) {
    throw new Error(`Browser upload check failed at ${uploadCheck.stage}: ${uploadCheck.error}`);
  }
}

await evaluate(
  "[...document.querySelectorAll('.bottom-nav button')].find((button) => button.textContent.includes('Jobs')).click(); true",
);
await waitFor(`document.querySelectorAll('.job-card').length >= ${browserCheck.jobCount}`);
await evaluate(`document.querySelectorAll('.job-card')[${browserCheck.index}].click(); true`);
await waitFor(
  `document.querySelector('.detail-sheet header span')?.textContent === ${JSON.stringify(`Task number ${expectedJobId}`)}`,
);
await evaluate("document.querySelector('.detail-sheet header button').click(); true");

console.log("BROWSER_APP_SHELL=yes DEFAULT_API=yes API_ADDRESS_HIDDEN=yes SESSION_RESTORED=yes");
console.log(
  `BROWSER_JOB_COUNT=${browserCheck.jobCount} EXPECTED_JOB=yes MOBILE_SOG_RANGE=${browserCheck.rangeStatus} RANGE_BYTES=${browserCheck.bytes} URL_PREFIX=${browserCheck.urlPrefixOk ? "yes" : "no"}`,
);
if (uploadCheck) {
  console.log(
    `BROWSER_UPLOAD_ID=${uploadCheck.uploadId} BYTES=${uploadCheck.bytes} POST=${uploadCheck.createStatus} PATCH=${uploadCheck.patchStatus} COMPLETE=${uploadCheck.completeStatus} DELETE=${uploadCheck.deleteStatus} FINAL=${uploadCheck.finalStatus}`,
  );
}
socket.close();
