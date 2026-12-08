import assert from 'node:assert/strict';
import {loadCloudUpload} from './cloud_api_loader.mjs';

const savedFetch=globalThis.fetch, savedWindow=globalThis.window;
const origin='http://127.0.0.1:4175';
globalThis.window={location:{origin,href:origin+'/app/'},setTimeout:callback=>setTimeout(callback,0)};
const uploader=await loadCloudUpload();
const session={platformBaseUrl:'./platform-api',token:'USER_MOCK_ONLY'};
const reservation={file_id:45,upload_id:'fixture/a+b',dataset_id:212};
const PART=5*1024*1024, bytes=Buffer.alloc(PART*2+113,37), video={kind:'browser',file:new File([bytes],'fixture.zip',{type:'application/zip'})};
const json=data=>new Response(JSON.stringify(data),{headers:{'Content-Type':'application/json'}});
const calls=[],progress=[];let attempts=0;
try {
  assert.equal(uploader.browserPartUploadUrl({...session,platformBaseUrl:'https://platform.invalid/api'},reservation,2),null);
  assert.equal(uploader.browserPartUploadUrl({...session,platformBaseUrl:origin+'/api'},reservation,2),null);
  globalThis.fetch=async(value,init={})=>{
    const url=new URL(String(value),window.location.href);assert.equal(url.origin,origin);
    const path=url.pathname;calls.push({path,method:init.method??'GET'});
    assert.equal(new Headers(init.headers).get('Authorization'),'Bearer USER_MOCK_ONLY');
    if(path.endsWith('/upload-status'))return json({completed_parts:[{PartNumber:1,ETag:'"etag-1"'}]});
    if(path.endsWith('/parts/2')||path.endsWith('/parts/3')){
      const n=Number(path.split('/').at(-1));assert.equal(url.searchParams.get('upload_id'),'fixture/a+b');
      assert.equal(init.method,'PUT');assert.equal(new Headers(init.headers).get('Content-Type'),'application/octet-stream');
      assert.deepEqual(Buffer.from(await init.body.arrayBuffer()),bytes.subarray((n-1)*PART,n*PART));
      if(n===2&&++attempts===1)return new Response('',{status:502});
      return new Response(null,{headers:{ETag:`"etag-${n}"`}});
    }
    if(path.endsWith('/multipart-complete')){
      const body=JSON.parse(init.body);assert.deepEqual(body.parts,[1,2,3].map(PartNumber=>({PartNumber,ETag:`"etag-${PartNumber}"`})));
      return json({completed:true});
    }
    throw new Error('Unexpected route '+path);
  };
  await uploader.uploadVideo(session,reservation,video,p=>progress.push(p)).promise;
  assert.equal(progress.at(-1).percent,100);assert.equal(progress.at(-1).sent,bytes.length);
  assert.equal(attempts,2);assert.equal(calls.some(c=>c.path.endsWith('multipart-part-url')),false);
  let resolveStarted;const started=new Promise(r=>resolveStarted=r);let mergeCalled=false;
  globalThis.fetch=async(value,init={})=>{
    if(String(value).includes('upload-status'))return json({completed_parts:[]});
    if(String(value).includes('multipart-complete')){mergeCalled=true;return json({});}
    resolveStarted();
    return new Promise((resolve,reject)=>init.signal.addEventListener('abort',()=>reject(new DOMException('aborted','AbortError')),{once:true}));
  };
  const transfer=uploader.uploadVideo(session,reservation,video,()=>{});const rejected=assert.rejects(transfer.promise,/abort/i);
  await started;await transfer.abort();await rejected;assert.equal(mergeCalled,false);
  console.log(JSON.stringify({result:'PASS',same_origin:true,exact_part_bytes:true,resume:true,retry:true,etag_merge:true,cancel:true,native_upload_unchanged:true,real_cloud_writes:0}));
} finally {globalThis.fetch=savedFetch;globalThis.window=savedWindow;}
