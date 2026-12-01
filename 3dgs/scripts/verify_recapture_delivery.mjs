// Verify the real completed test via the App API. No secret is written to disk.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { createWriteStream } from "node:fs";
import { readFile, writeFile } from "node:fs/promises";
import { Readable, Transform } from "node:stream";
import { pipeline } from "node:stream/promises";
const root = process.argv[2];
assert(root && process.stdin.isTTY, "Supply existing live-test report directory");
let ready = false;
for (let attempt = 0; attempt < 15; attempt++) {
  try { ready = (await fetch("http://127.0.0.1:18771/health")).ok; } catch { /* Wait only for the isolated test service. */ }
  if (ready) break;
  await new Promise(resolve => setTimeout(resolve, 1000));
}
assert(ready, "Test gateway is not ready; do not resubmit the completed algorithm job");
process.stdin.setRawMode(true); process.stdin.resume(); console.log("READY_FOR_CREDENTIALS");
const credentials = await new Promise(resolve => { let b=""; const receive=c=>{b+=c.toString();if(/[\r\n]/.test(b)){process.stdin.off('data',receive);resolve(JSON.parse(b.trim()));}};process.stdin.on('data',receive); });
process.stdin.setRawMode(false); process.stdin.pause();
const login = await fetch("https://neux-omnidata.neuvision.cn/api/auth/login", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(credentials) });
credentials.password = ""; assert(login.ok);
const envelope = await login.json(), auth=envelope.data??envelope;
const base="http://127.0.0.1:18771";
const request = async(path,method="GET")=>{const response=await fetch(base+"/api/v1/recapture"+path,{method,headers:{Authorization:"Bearer "+auth.accessToken}});assert(response.ok,`API ${response.status}`);return response.json();};
const {job_id}=JSON.parse(await readFile(root+"/request.json","utf8"));
const state=await request(`/jobs/${job_id}`);
assert.equal(state.status,"completed");assert.equal(state.registered_new_images,2);assert.equal(state.registered_total_images,1202);assert(state.source_unchanged);
assert.equal(state.actual_plan.reconstruction,"incremental");assert.equal(state.actual_plan.training,"warm");
const sources=await request('/sources');assert(sources.sources.some(x=>x.source_id===state.derived_source_id));
const original=await request('/sources/task300-initial-scan/model-ticket','POST');
const originalHead=await fetch(base+original.path,{headers:{Range:'bytes=0-2'}});assert.equal(originalHead.status,206);assert.equal(await originalHead.text(),'ply');
const ticket=await request(`/jobs/${job_id}/model-ticket`,'POST');
const head=await fetch(base+ticket.path,{headers:{Range:'bytes=0-2'}});assert.equal(head.status,206);assert.equal(await head.text(),'ply');
const response=await fetch(base+ticket.path);assert.equal(response.status,200);
let count=0;const sha=createHash('sha256');
await pipeline(Readable.fromWeb(response.body),new Transform({transform(chunk,_,next){count+=chunk.length;sha.update(chunk);next(null,chunk);}}),createWriteStream(root+'/model.ply',{flags:'wx'}));
const expected=state.artifacts.find(x=>x.role==='gaussian_ply');
const digest=sha.digest('hex');assert.equal(count,expected.bytes);assert.equal(digest,expected.sha256);
await writeFile(root+'/delivery-verification.json',JSON.stringify({passed:true,job_id,registered_new:state.registered_new_images,registered_total:state.registered_total_images,gaussians:state.gaussians,normal_parameters_version:state.normal_parameters_version,processing_seconds:state.processing_seconds,source_unchanged:true,derived_source_available:true,original_model_range_206:true,new_model_range_206:true,download_bytes:count,sha256:digest,token_persisted:false,physical_phone_verified:false,visual_quality_verified:false},null,2));
console.log(JSON.stringify({passed:true,job_id,model_bytes:count,sha256:digest}));
