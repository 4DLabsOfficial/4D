// Real compiled UI/Chrome; all network and GPU actions are mocked, never user data.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdtemp, readFile, writeFile, mkdir } from "node:fs/promises";
import { resolve } from "node:path";
const output=resolve(process.argv[2]||"artifacts/recapture-task-ui");
await mkdir(output,{recursive:true});
const profile=await mkdtemp(output+"/chrome-");
const video=output+"/fixture.mp4";
await writeFile(video,Buffer.alloc(7*1024*1024,42));
const photos=[output+"/photo-001.png",output+"/photo-002.png"];
for(const photo of photos)await writeFile(photo,Buffer.from("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=","base64"));
const chrome=spawn("google-chrome",["--headless=new","--no-sandbox","--no-proxy-server","--disable-dev-shm-usage","--remote-debugging-port=0","--user-data-dir="+profile,"about:blank"],{stdio:"ignore"});
let socket;
try{
  let port;
  for(let n=0;n<100;n++){try{port=(await readFile(profile+"/DevToolsActivePort","utf8")).split("\n")[0];break;}catch{await new Promise(r=>setTimeout(r,100));}}
  assert(port);
  const page=await(await fetch(`http://127.0.0.1:${port}/json/new?about:blank`,{method:"PUT"})).json();
  socket=new WebSocket(page.webSocketDebuggerUrl);await new Promise(r=>socket.addEventListener("open",r,{once:true}));
  let seq=0;const pending=new Map();
  socket.addEventListener("message",event=>{const m=JSON.parse(event.data);if(m.id&&pending.has(m.id)){const p=pending.get(m.id);pending.delete(m.id);if(m.error)p.reject(Error(JSON.stringify(m.error)));else p.resolve(m.result);}});
  const call=(method,params={})=>new Promise((resolve,reject)=>{const id=++seq;pending.set(id,{resolve,reject});socket.send(JSON.stringify({id,method,params}));});
  const evaluate=async expression=>{const r=await call("Runtime.evaluate",{expression,awaitPromise:true,returnByValue:true,userGesture:true});if(r.exceptionDetails)throw Error(JSON.stringify(r.exceptionDetails));return r.result.value;};
  const wait=async expression=>{for(let n=0;n<150;n++){if(await evaluate(`Boolean(${expression})`))return;await new Promise(r=>setTimeout(r,80));}throw Error("Timed out: "+expression+"\n"+await evaluate("document.body.innerText"));};
  const click=selector=>evaluate(`document.querySelector(${JSON.stringify(selector)}).click()`);
  const screenshot=async name=>{const r=await call("Page.captureScreenshot",{format:"png",captureBeyondViewport:false});await writeFile(output+"/"+name+".png",Buffer.from(r.data,"base64"));};
  const choose=async(selector,files)=>{const doc=await call("DOM.getDocument");const node=await call("DOM.querySelector",{nodeId:doc.root.nodeId,selector});assert(node.nodeId);await call("DOM.setFileInputFiles",{nodeId:node.nodeId,files});};
  await call("Page.enable");await call("Runtime.enable");
  await call("Emulation.setDeviceMetricsOverride",{width:390,height:844,deviceScaleFactor:1,mobile:true});
  await call("Page.addScriptToEvaluateOnNewDocument",{source:`
    localStorage.setItem('splat-capture-recapture-session-v1',JSON.stringify({platformBaseUrl:'https://neux-omnidata.neuvision.cn/api',token:'MOCK_ONLY',username:'fixture',customerId:9,platformApiMode:'platform'}));
    window.__calls=[];window.__jobs=[];window.__uploads=new Map();window.__number=0;window.__failJobOnce=false;
    const rows=[{id:110,name:'Room A.mp4',status:'success'},{id:111,name:'Room B.zip',status:'success',format:'image_zip'},{id:112,name:'Running.mp4',status:'running'},{id:113,name:'Legacy.mp4',status:'success'}];
    const real=window.fetch.bind(window);
    window.fetch=async(input,init={})=>{
      const url=new URL(String(input),location.href),p=url.pathname;
      if(!p.includes('/api/'))return real(input,init);
      const body=typeof init.body==='string'?JSON.parse(init.body):null;
      window.__calls.push({p,method:init.method||'GET',body,bytes:init.body?.size??0});
      const ok=(value,status=200)=>Promise.resolve(new Response(JSON.stringify(value),{status,headers:{'Content-Type':'application/json'}}));
      const reply=value=>ok({code:0,data:value});
      if(p.includes('/api/v1/recapture')){
        if(p.endsWith('/sources'))return ok({sources:[{source_id:'room-a',name:'Room A',dataset_id:110,external_job_id:'old-110'},{source_id:'room-b',name:'Room B',dataset_id:111,external_job_id:'old-111'},...__jobs.map(j=>({source_id:j.derived_source_id,name:'Derived'}))]});
        if(p.endsWith('/jobs')&&init.method==='POST'){
          if(__failJobOnce){__failJobOnce=false;return ok({detail:'Simulate the submission of an aborted response, please try again'},502);}
          const j={...body,filename:__uploads.get(body.upload_id).filename,status:'completed',stage:'completed',progress:100,processing_seconds:2400,queue_wait_seconds:120,created_at:Date.now()/1000,registered_new_images:480,registered_total_images:1680,gaussians:1000000,derived_source_id:'derived-'+body.job_id};
          if(!__jobs.some(x=>x.job_id===body.job_id))__jobs.unshift(j);return ok(j);
        }
        if(p.endsWith('/jobs'))return ok({jobs:__jobs});
        if(p.endsWith('/uploads')&&init.method==='POST'){const id=String(++__number).padStart(32,'0');const receipt={...body,upload_id:id,received:0,complete:false};__uploads.set(id,receipt);return ok(receipt);}
        const match=p.match(new RegExp('/uploads/([0-9a-f]{32})'));if(match){const receipt=__uploads.get(match[1]);if(p.includes('/chunks/')){receipt.received+=init.body.size;return ok({received:receipt.received});}if(p.endsWith('/complete'))receipt.complete=true;return ok(receipt);}
        return ok({});
      }
      if(p==='/api/projects')return reply({list:[{id:77,name:'SplatCapture 3DGS',customer_id:9}]});
      if(p==='/api/datasets')return reply({list:rows.map(row=>({id:row.id,task_id:90,name:row.name,source_type:'three_dgs',source_format:row.format||'video_mp4',customer_id:9,created_at:'2026-11-04T00:00:00Z'}))});
      if(p==='/api/tasks/90')return reply({id:90,project_id:77,customer_id:9});
      if(p==='/api/files'){const row=rows.find(r=>r.id===Number(url.searchParams.get('dataset_id')));return reply({list:[{id:row.id*10,dataset_id:row.id,file_name:row.name,relative_path:row.name,file_size:10,is_uploaded:true}]});}
      if(p==='/api/processing-jobs'){const row=rows.find(r=>r.id===Number(url.searchParams.get('dataset_id')));return reply({list:[{id:row.id+1000,dataset_id:row.id,job_type:'3dgs_reconstruction',status:row.status,params:{contract_job_id:'old-'+row.id}}]});}
      if(p.endsWith('/3dgs-progress')){const id=Number(p.split('/')[3]);const row=rows.find(r=>r.id===id);return reply({job_id:'native-'+id,dataset_id:id,external_job_id:'old-'+id,status:row.status==='running'?'running':'completed',stage:row.status==='running'?'training':'completed',progress:row.status==='running'?70:100,stage_progress:null,gpu_index:null,quality:'balanced',processing_seconds:null,timing:null,error_code:null,error_message:null});}
      return reply({});
    };
  `});
  await call("Page.navigate",{url:"http://127.0.0.1:4176/"});
  await wait("document.querySelector('[data-dataset-id=\"110\"] .job-recapture')&&document.querySelector('[data-source-id=\"room-a\"]')");
  assert.deepEqual(await evaluate("[...document.querySelector('[data-dataset-id=\"110\"] .job-card-actions').children].map(b=>b.textContent)"),["Reprocess","Recapture","Delete"]);
  assert(await evaluate("document.querySelector('[data-dataset-id=\"112\"] .job-recapture').disabled"));
  await screenshot("task-cards");
  await click('[data-dataset-id="113"] .job-recapture');
  await wait("document.querySelector('#recapture-dialog[open]')");
  assert(await evaluate("document.querySelector('#recapture-dialog').innerText.includes('No full reconstruction work associated with available')"));
  assert(!await evaluate("!!document.querySelector('#recapture-dialog .capture-panel')"));
  await click('[aria-label="Close the catch."]');
  await click('[data-dataset-id="110"] .job-recapture');
  await wait("document.querySelector('#recapture-dialog .capture-ring')");
  assert(await evaluate("document.querySelector('#recapture-dialog').innerText.includes('Upload recapture and start reconstruction')"));
  assert(await evaluate("document.querySelector('#recapture-dialog .action-button').disabled"));
  await screenshot("capture-dialog-empty");
  await choose('#recapture-dialog input[type="file"][capture="environment"]',[video]);
  await wait("document.querySelector('#recapture-dialog .file-row')");
  await screenshot("capture-dialog-video");
  await click('#recapture-dialog .action-button');
  await wait("!document.querySelector('#recapture-dialog')&&document.body.innerText.includes('New Registration 480')");
  let posts=await evaluate("__calls.filter(x=>x.p.endsWith('/jobs')&&x.method==='POST')");
  assert.equal(posts.length,1);assert.equal(posts[0].body.source_id,'room-a');assert.equal(posts[0].body.camera_relation,'unsure');
  assert.equal((await evaluate("__calls.filter(x=>x.p.includes('/chunks/'))")).length,2);
  await click('[data-dataset-id="111"] .job-recapture');
  await click('#recapture-dialog .capture-action:last-child');
  await wait("document.querySelector('#image-source-picker[open]')");
  await screenshot("image-source-picker");
  await click('.image-source-cancel');
  await choose('#recapture-dialog input[type="file"][multiple]',photos);
  await wait("document.querySelector('#recapture-dialog .file-row')?.innerText.includes('photos.zip')");
  await screenshot("capture-dialog-photos");
  await evaluate("__failJobOnce=true");
  await click('#recapture-dialog .action-button');
  await wait("document.querySelector('#recapture-dialog .inline-error')");
  await click('#recapture-dialog .action-button');
  await wait("!document.querySelector('#recapture-dialog')&&__jobs.length===2");
  posts=await evaluate("__calls.filter(x=>x.p.endsWith('/jobs')&&x.method==='POST')");
  assert.equal(posts.length,3);assert.equal(posts[1].body.source_id,'room-b');assert.equal(posts[1].body.job_id,posts[2].body.job_id);
  assert.equal((await evaluate("__calls.filter(x=>x.p.endsWith('/uploads')&&x.method==='POST')")).length,2,'retry must reuse completed upload');
  await click('.recapture-job-card .job-recapture');
  await wait("document.querySelector('#recapture-dialog .capture-panel')");
  assert(await evaluate("document.querySelector('.recapture-dialog-heading p').textContent.includes('photos.zip')"));
  for(const [width,height]of [[320,568],[844,390],[390,844]]){
    await call("Emulation.setDeviceMetricsOverride",{width,height,deviceScaleFactor:1,mobile:true});
    const bounds=await evaluate("(()=>{const d=document.querySelector('#recapture-dialog');return {left:d.getBoundingClientRect().left,right:d.getBoundingClientRect().right,inner:d.clientWidth,scroll:d.scrollWidth,height:d.getBoundingClientRect().height}})()");
    assert(bounds.left>=0&&bounds.right<=width+1&&bounds.scroll<=bounds.inner+1&&bounds.height<=height,JSON.stringify(bounds));
  }
  await click('[aria-label="Close the catch."]');
  assert(!await evaluate("__calls.some(x=>x.method==='POST'&&!x.p.includes('/api/v1/recapture/'))"),'no normal upload/rerun/dispatch mutation allowed');
  await writeFile(output+"/verification.json",JSON.stringify({passed:true,real_browser:true,mocked_api:true,physical_phone_verified:false,checks:["card action order","busy task disabled","no source guess for old PLY-only task","same capture UI reused","capture video and multi-photo ZIP","600 max and bounded chunk unit tests separate","retry retains job ID/upload","derived model entry","320/390px and landscape no overflow","no formal upload or rerun mutations"]},null,2));
  console.log("Recapture task-card/dialog UI PASS (mock API; no real reconstruction)");
}finally{socket?.close();chrome.kill('SIGTERM');}
