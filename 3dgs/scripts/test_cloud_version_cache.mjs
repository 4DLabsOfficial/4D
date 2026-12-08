import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {stripTypeScriptTypes} from 'node:module';
const data=source=>'data:text/javascript;base64,'+Buffer.from(source).toString('base64');
const source=stripTypeScriptTypes(await readFile(new URL('../apps/mobile/src/cloudMedia.ts',import.meta.url),'utf8'),{mode:'strip'});
const state={native:false,calls:[],resolve:null};globalThis.__versionCacheFixture=state;
const bridge=data(`const s=globalThis.__versionCacheFixture;
 export const Capacitor={isNativePlatform:()=>s.native,isPluginAvailable:()=>true,convertFileSrc:p=>p};
 export const registerPlugin=()=>({clearFiles:async input=>{s.calls.push(input)},addListener:async()=>({remove:async()=>{}}),
 cancelModel:async()=>{},prepareModel:async()=>new Promise(resolve=>{s.resolve=resolve})});`);
const api=data('export const getFileDownload=async()=>({url:"https://storage.invalid/model.sog"});export const platformUrl=(base,path)=>base+path;');
const module=await import(data(source.replaceAll('"@capacitor/core"',JSON.stringify(bridge)).replaceAll('"./api"',JSON.stringify(api))));
const originalFetch=globalThis.fetch;const originalWindow=globalThis.window;
globalThis.window={location:{href:'https://platform.invalid/app/',origin:'https://platform.invalid'}};
const session={platformBaseUrl:'https://platform.invalid',token:'FIXTURE_ONLY'};
const file=id=>({file_id:id,size_bytes:4,kind:'mobile_sog'});
const options=()=>({signal:new AbortController().signal,refresh:false,onProgress:()=>{}});
try{
  globalThis.fetch=async()=>new Response(new Uint8Array([1,2,3,4]));
  const first=await module.requestCloudModel(session,file(12),options());
  const other=await module.requestCloudModel(session,file(123),options());
  await module.clearCloudDatasetCache([file(12)]);
  await assert.rejects(originalFetch(first));
  assert.equal((await (await originalFetch(other)).arrayBuffer()).byteLength,4);
  await assert.rejects(module.requestCloudModel(session,file(12),options()),/Deleted/);
  state.native=true;
  const pending=module.requestCloudModel(session,file(22),options());
  while(!state.resolve)await new Promise(resolve=>setTimeout(resolve,1));
  await module.clearCloudDatasetCache([file(22),file(22)]);
  state.resolve({path:'/native/cache/old.sog'});
  await assert.rejects(pending,/Deleted/);
  assert.deepEqual(state.calls,[{fileIds:[22]}]);
  await assert.rejects(module.clearCloudDatasetCache([file(-1)]),/Numbering/);
  console.log(JSON.stringify({result:'PASS',browser_blob_revoked:true,other_version_preserved:true,late_native_response_rejected:true,scoped_native_clear:true}));
}finally{globalThis.fetch=originalFetch;globalThis.window=originalWindow;}
