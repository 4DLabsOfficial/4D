import assert from 'node:assert/strict';
import {loadCloudApi} from './cloud_api_loader.mjs';
const api=await loadCloudApi();
const session={platformBaseUrl:'https://platform.example.invalid/api',token:'MOCK_USER_TOKEN',
  username:'mock',customerId:9,platformApiMode:'platform'};
const original={id:300,task_id:165,customer_id:9,source_type:'three_dgs',source_format:'video_mp4',name:'original',recapture_root_dataset_id:null};
const newest={...original,id:302,name:'latest',recapture_root_dataset_id:300};
let taskCalls=0, mode='success';
const calls=[];
globalThis.fetch=async(input,init={})=>{
  const url=new URL(String(input));const path=url.pathname;
  assert.equal(url.origin,'https://platform.example.invalid');
  calls.push({path,method:init.method??'GET'});
  const reply=(data,status=200)=>new Response(JSON.stringify({data}),{status,headers:{'Content-Type':'application/json'}});
  if(path==='/api/projects')return reply({list:[{id:18,name:'SplatCapture 3DGS',customer_id:9}]});
  if(path==='/api/datasets')return reply({list:[original]}); // children intentionally hidden
  if(path==='/api/tasks/165'){
    taskCalls++;
    if(mode==='unauthorized')return reply({},401);
    return reply({id:165,project_id:mode==='wrong-project'?99:18,customer_id:9,datasets:[original,
      {...newest,id:301,created_at:'2026-11-04T00:00:00Z'},
      {...newest,created_at:'2026-11-05T00:00:00Z'},
      {...newest,id:999,customer_id:88,created_at:'2027-01-01T00:00:00Z'}]});
  }
  if(path==='/api/datasets/302')return mode==='deleted'?reply({},404):reply(mode==='wrong-root'?{...newest,recapture_root_dataset_id:999}:newest);
  if(path==='/api/files'){
    const dataset=Number(url.searchParams.get('dataset_id'));
    return reply({list:[{id:dataset*10,dataset_id:dataset,file_name:'source.mp4',relative_path:'source.mp4',file_size:100,is_uploaded:true}]});
  }
  if(path==='/api/processing-jobs'){
    const dataset=Number(url.searchParams.get('dataset_id'));
    return reply({list:[{id:dataset+1000,dataset_id:dataset,job_type:'3dgs_reconstruction',status:'success',params:{quality:'balanced',contract_job_id:'job-'+dataset}}]});
  }
  if(path.endsWith('/3dgs-progress')){
    const dataset=Number(path.split('/')[3]);
    return reply({job_id:'job-'+dataset,external_job_id:'internal-'+dataset,dataset_id:dataset,status:'completed',stage:'completed',progress:100,
      stage_progress:null,gpu_index:null,quality:'balanced',processing_seconds:10,timing:null,error_code:null,error_message:null});
  }
  throw Error('Unexpected '+path);
};
let records=await api.listDatasets(session,165);
assert.equal(taskCalls,1);
assert.equal(records.length,1);
assert.equal(records[0].dataset_id,300);
assert.equal(records[0].latest_recapture.dataset_id,302);
assert.equal(records[0].latest_recapture.recapture_root_dataset_id,300);
assert.equal(records[0].latest_recapture.processing_status,'success');
assert(!calls.some(c=>c.path.includes('/301')||c.path.includes('/999')),'Never fetch old/other-tenant child');
for(mode of ['deleted','wrong-root','wrong-project']){
  records=await api.listDatasets(session,165);
  assert.equal(records[0].dataset_id,300);
  assert.equal(records[0].latest_recapture,undefined);
  assert.equal(records[0].recapture_lookup_error,true);
}
mode='unauthorized';
await assert.rejects(api.listDatasets(session,165),e=>e.status===401);
assert(calls.every(c=>c.method==='GET'));
console.log('Recapture history: hidden latest child, project/tenant/root checks, concurrent deletion, original usable, 401: PASS');
