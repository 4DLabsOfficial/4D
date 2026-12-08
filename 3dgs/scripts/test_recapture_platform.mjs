import assert from 'node:assert/strict';
import {loadCloudApi} from './cloud_api_loader.mjs';

// Real production helpers, mocked platform only; never a service API key in App.
const api=await loadCloudApi();
const session={platformBaseUrl:'https://platform.example.invalid/api',token:'MOCK_USER_TOKEN',
  customerId:9,platformApiMode:'platform'};
const calls=[];
let unavailable=false;
globalThis.fetch=async (input,init={})=>{
  const url=new URL(String(input));
  assert.equal(url.origin,'https://platform.example.invalid');
  assert.equal(new Headers(init.headers).get('Authorization'),'Bearer MOCK_USER_TOKEN');
  const body=init.body ? JSON.parse(init.body):null;
  calls.push({path:url.pathname,method:init.method||'GET',body});
  if(unavailable)return new Response(JSON.stringify({detail:'not implemented'}),{status:404});
  if(url.pathname==='/api/datasets/300/recapture-source')return Response.json({data:{available:true,dataset_id:300,source_job_id:'seed'}});
  if(url.pathname==='/api/datasets/301/3dgs-recapture')return Response.json({accepted:true,external_job_id:'new'});
  throw Error('Unexpected platform request '+url.pathname);
};
assert.equal((await api.getPlatformRecaptureSource(session,300)).source_job_id,'seed');
const request={source_dataset_id:300,source_job_id:'seed',model_condition:'good',camera_relation:'unsure'};
assert.equal((await api.startPlatformRecapture(session,301,request)).accepted,true);
assert.deepEqual(calls[1],{path:'/api/datasets/301/3dgs-recapture',method:'POST',body:{...request,quality:'balanced'}});
const before=calls.length;
for(const id of [0,-1,NaN,1.5,Number.MAX_SAFE_INTEGER+1])await assert.rejects(api.getPlatformRecaptureSource(session,id));
for(const change of [{source_dataset_id:301},{source_dataset_id:0},{source_job_id:'../x'},
  {model_condition:'unknown'},{camera_relation:'unknown'}])await assert.rejects(api.startPlatformRecapture(session,301,{...request,...change}));
assert.equal(calls.length,before,'Invalid inputs must not reach platform');
unavailable=true;
await assert.rejects(api.getPlatformRecaptureSource(session,300),e=>e.status===404);
assert(!calls.some(c=>c.path.includes('/v1/3dgs')||c.path.endsWith('/upload-complete')),
  'No direct A100 or ordinary first-scan fallback');
console.log('Formal platform recapture helpers: PASS (mock platform, no GPU/upload).');
