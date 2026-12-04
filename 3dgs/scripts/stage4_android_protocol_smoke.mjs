// Emulator-only native ZIP upload regression. Requires picker selection and
// adb reverse + direct SSH control forwards on ports 18765 and 11080.
// Credentials are read into memory from the isolated service, never printed.
import { execFileSync } from "node:child_process";

const env = { ...process.env };
for (const name of ["HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy"]) delete env[name];
const credentials = JSON.parse(execFileSync("ssh", [
  "-o", "ControlPath=/tmp/developer-a100-benchmark-%C", "a100",
  "PYTHONPATH=/data/3dgs/projects/gsplat-ppisp-pipeline-stage4/services/backend/src /data/3dgs/conda_envs/gsplat-service/bin/python -c 'import json; from gsplat_service.config import Settings; s=Settings(_env_file=\"/data/3dgs/3dgs_stage4_validation_20260926/config/service.env\"); assert s.stage4_enabled and s.port==18765; print(json.dumps(dict(username=s.admin_username,password=s.admin_password)))'",
], { env, encoding: "utf8" }));
const pages = await (await fetch("http://127.0.0.1:19224/json")).json();
const page = pages.find(p => p.url === "http://localhost/");
if (!page) throw new Error("Local debug APK is not open");
const ws = new WebSocket(page.webSocketDebuggerUrl);
await new Promise((resolve, reject) => { ws.onopen = resolve; ws.onerror = reject; });
const expression = `(async () => {
  const file = window.stage4Picker;
  if (!file?.path?.endsWith('.zip') || file.contentType !== 'application/zip') throw new Error('select two test photos first');
  const native = (plugin, method, options) => Capacitor.nativePromise(plugin, method, options);
  const origin = 'http://127.0.0.1:18765';
  const request = async (path, data, token) => {
    const result = await native('CapacitorHttp','request',{
      url:origin + path, method:'POST', data,
      headers:{'Content-Type':'application/json', ...(token ? {Authorization:'Bearer '+token} : {})},
    });
    if(result.status<200 || result.status>=300) throw new Error('API status '+result.status);
    return typeof result.data === 'string' ? JSON.parse(result.data) : result.data;
  };
  const {access_token:token} = await request('/api/v1/auth/token',${JSON.stringify(credentials)});
  const upload = await request('/api/v1/uploads', {filename:file.filename,size_bytes:file.size,content_type:file.contentType},token);
  const sent = await native('GuidedCapture','uploadCapture',{
    path:file.path, endpoint:'http://127.0.0.1:11080/uploads/files/', token,
    uploadId:upload.id, filename:file.filename, contentType:file.contentType,
  });
  const completed = await request('/api/v1/uploads/'+upload.id+'/complete',{},token);
  return {upload_id:upload.id,sent:sent.sent,total:file.size,status:completed.status,
    sha256:completed.sha256,probe:completed.probe,job_submitted:false};
})()`;
const result = await new Promise((resolve, reject) => {
  const timeout = setTimeout(() => reject(new Error("native upload timed out")), 300000);
  ws.onmessage = event => {
    const message = JSON.parse(event.data);
    if (message.id !== 1) return;
    clearTimeout(timeout);
    if (message.error || message.result?.exceptionDetails) reject(new Error("Native smoke failed; inspect emulator privately"));
    else resolve(message.result.result.value);
  };
  ws.send(JSON.stringify({id:1, method:"Runtime.evaluate",params:{expression,awaitPromise:true,returnByValue:true}}));
});
ws.close();
if (result.status !== "ready" || result.sent !== result.total || result.probe?.image_count !== 2) throw new Error("native ZIP acceptance failed");
console.log(JSON.stringify(result, null, 2));
