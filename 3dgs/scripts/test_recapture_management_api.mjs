import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {stripTypeScriptTypes} from 'node:module';
import {loadCloudApi} from './cloud_api_loader.mjs';
const api=await loadCloudApi();
const compile=source=>'data:text/javascript;base64,'+Buffer.from(stripTypeScriptTypes(source,{mode:'strip'})).toString('base64');
const management=await import(compile(await readFile(new URL('../apps/mobile/src/recaptureManagement.ts',import.meta.url),'utf8')));
const storage=new Map();globalThis.localStorage={getItem:key=>storage.get(key)??null,setItem:(key,value)=>storage.set(key,value),removeItem:key=>storage.delete(key)};
const session={platformBaseUrl:'https://platform.invalid/api',token:'FIXTURE_ONLY',username:'fixture',customerId:9,platformApiMode:'platform',canUpdateFiles:true,canDeleteFiles:true};
let summary,calls,error,created;let cases=0;
function reset(){
  summary={id:300,source_type:'three_dgs',recapture_root_dataset_id:null,three_dgs_effective_dataset_id:305,
    three_dgs_recapture_records:[{dataset_id:300,name:'Original',is_original:true,recapture_root_dataset_id:null,latest_job:null},
      {dataset_id:304,name:'Recapture one',is_original:false,recapture_root_dataset_id:300,latest_job:{id:701,status:'success',progress:100,stage:'completed'}},
      {dataset_id:305,name:'Recapture two',is_original:false,recapture_root_dataset_id:300,latest_job:{id:702,status:'pending',lifecycle_status:'retry_wait',progress:0}}]};
  calls=[];error=null;created={accepted:true,source_dataset_id:304,new_dataset_id:900,processing_job_id:703};
}
const reply=(data,status=200)=>Response.json({code:0,data},{status});
const savedFetch=globalThis.fetch;
globalThis.fetch=async(value,init={})=>{
  const url=new URL(String(value));assert.equal(url.origin,'https://platform.invalid');
  assert.equal(new Headers(init.headers).get('Authorization'),'Bearer FIXTURE_ONLY');
  calls.push({path:url.pathname,method:init.method??'GET',body:init.body});
  if(url.pathname==='/api/datasets/300/summary')return reply(summary);
  if(url.pathname==='/api/datasets/304/clone-as-new-3dgs'){
    if(error instanceof Error)throw error;
    if(error)return Response.json({code:error,message:'server-message-'+error},{status:error});
    return reply(created,201);
  }
  if(url.pathname==='/api/datasets/300/3dgs-recaptures/304'){
    if(error)return Response.json({code:error,message:'server-message-'+error},{status:error});
    return Response.json({code:0,message:'success'}); // No data is legal.
  }
  throw Error('Unexpected/unsafe request '+url.pathname);
};
const mutations=()=>calls.filter(row=>row.method!=='GET');
try {
  reset();let value=await api.getRecaptureSummary(session,300);
  assert.equal(value.root_dataset_id,300);assert.equal(value.versions.length,3);assert.equal(value.effective_dataset_id,305);
  assert(management.recaptureRunning(value.versions[2]));assert(!management.recaptureRunning(value.versions[1]));cases++;
  const input={name:'Independent scene',request_id:'b9abf2f7-1c0e-4496-bad1-45486b232455'};
  reset();assert.deepEqual(await api.cloneRecaptureAsNew(session,300,304,input),created);
  assert.deepEqual(mutations().map(row=>JSON.parse(row.body)),[{...input,quality:'balanced'}]);cases++;
  reset();await api.deleteRecaptureVersion(session,300,304);
  assert.deepEqual(mutations(),[{path:'/api/datasets/300/3dgs-recaptures/304',method:'DELETE',body:undefined}]);cases++;
  for(const [key,fn] of [['canUpdateFiles',()=>api.cloneRecaptureAsNew({...session,canUpdateFiles:false},300,304,input)],['canDeleteFiles',()=>api.deleteRecaptureVersion({...session,canDeleteFiles:false},300,304)]]){
    reset();await assert.rejects(fn(),e=>e.status===403);assert.equal(calls.length,0,key);cases++;
  }
  for(const child of [300,999,0,-1,NaN,1.5]){
    reset();await assert.rejects(api.cloneRecaptureAsNew(session,300,child,input));assert.equal(mutations().length,0);
    reset();await assert.rejects(api.deleteRecaptureVersion(session,300,child));assert.equal(mutations().length,0);cases+=2;
  }
  for(const change of [()=>summary.id=301,()=>summary.customer_id=10,()=>summary.source_type='other',()=>summary.recapture_root_dataset_id=299,
    ()=>summary.three_dgs_recapture_records[1].is_original=true,()=>summary.three_dgs_recapture_records[1].recapture_root_dataset_id=299,
    ()=>summary.three_dgs_recapture_records.push(summary.three_dgs_recapture_records[1]),()=>summary.three_dgs_effective_dataset_id=999]){
    reset();change();await assert.rejects(api.deleteRecaptureVersion(session,300,304));assert.equal(mutations().length,0);cases++;
  }
  for(const name of ['', '   ', 'a/b', 'a\\b', 'a'.repeat(301)]){
    reset();await assert.rejects(api.cloneRecaptureAsNew(session,300,304,{...input,name}));assert.equal(mutations().length,0);cases++;
  }
  reset();await assert.rejects(api.cloneRecaptureAsNew(session,300,304,{...input,request_id:'not-a-uuid'}));assert.equal(mutations().length,0);cases++;
  for(const status of [400,401,403,404,409,500]){
    reset();error=status;await assert.rejects(api.cloneRecaptureAsNew(session,300,304,input),e=>e.status===status&&e.message==='server-message-'+status);assert.equal(mutations().length,1);cases++;
    reset();error=status;await assert.rejects(api.deleteRecaptureVersion(session,300,304),e=>e.status===status);assert.equal(mutations().length,1);cases++;
  }
  reset();error=new TypeError('Lost response after acceptance');await assert.rejects(api.cloneRecaptureAsNew(session,300,304,input));assert.equal(mutations().length,1);cases++;
  reset();const draft=management.prepareCloneDraft(session,300,304,'Room');
  assert.match(draft.request_id,/^[0-9a-f-]{36}$/);assert.deepEqual(management.prepareCloneDraft(session,300,304,'Changed after timeout'),draft);
  assert.equal(management.readCloneDraft({...session,username:'other'},300,304),null);
  assert.equal(management.readCloneDraft(session,300,305),null);
  assert(![...storage.values()].some(value=>value.includes('FIXTURE_ONLY')));cases++;
  management.saveCloneResult(session,300,304,draft,created);
  assert.equal(management.readCloneDraft(session,300,304).result.new_dataset_id,900);cases++;
  management.clearCloneDraft(session,300,304);
  assert.notEqual(management.prepareCloneDraft(session,300,304,'Explicit new operation').request_id,draft.request_id);cases++;
  // Even Capacitor fetch ignoring cancellation may never send a late mutation.
  const timeout=globalThis.setTimeout;let release;
  reset();const fetch=globalThis.fetch;
  globalThis.fetch=(url,init)=>String(url).endsWith('/summary')?new Promise(resolve=>{release=resolve;}):fetch(url,init);
  globalThis.setTimeout=(fn,delay,...args)=>timeout(fn,delay===30000?5:delay,...args);
  await assert.rejects(api.cloneRecaptureAsNew(session,300,304,input),e=>e.status===408);
  release(reply(summary));await new Promise(resolve=>timeout(resolve,15));assert.equal(mutations().length,0);cases++;
  globalThis.setTimeout=timeout;
}finally{globalThis.fetch=savedFetch;}
console.log(JSON.stringify({result:'PASS',cases,no_real_writes:true,clone_idempotency_persists:true,original_and_other_versions_protected:true}));
