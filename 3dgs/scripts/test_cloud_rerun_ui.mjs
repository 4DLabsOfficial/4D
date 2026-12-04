import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { createServer } from "node:http";
import { readFile, mkdtemp, mkdir, writeFile } from "node:fs/promises";
import { dirname, resolve, join, sep } from "node:path";
import { fileURLToPath } from "node:url";
import { tmpdir } from "node:os";

// Actual compiled UI, entirely mocked platform. Never log in, upload, rerun,
// delete or dispatch user data. Screenshots contain only marked demo records.
const root = resolve(dirname(fileURLToPath(import.meta.url)), "../apps/mobile/dist");
const report = resolve(process.env.SPLAT_RERUN_TEST_REPORT || "/home/developer/3dgs/3dgs_api_tests/20261014_cloud_rerun");
await mkdir(report, { recursive: true });
const server = createServer(async (request, response) => {
  const pathname = new URL(request.url, "http://localhost").pathname;
  if (pathname === "/cover.svg") {
    response.writeHead(200, { "Content-Type": "image/svg+xml" });
    response.end('<svg xmlns="http://www.w3.org/2000/svg" width="256" height="144"><rect width="256" height="144" fill="#234940"/><text x="128" y="78" text-anchor="middle" fill="#c8e8da" font-size="28">Example material</text></svg>'); return;
  }
  try {
    const path = resolve(root, "." + (pathname === "/" ? "/index.html" : pathname));
    assert(path.startsWith(root + sep));
    const bytes = await readFile(path);
    response.writeHead(200, { "Content-Type": path.endsWith(".js") ? "text/javascript" : path.endsWith(".css") ? "text/css" : "text/html" }); response.end(bytes);
  } catch { response.writeHead(404); response.end(); }
});
await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
const origin = `http://127.0.0.1:${server.address().port}`;
const profile = await mkdtemp(join(tmpdir(), "splat-rerun-ui-"));
const chrome = spawn("/usr/bin/google-chrome", ["--headless=new", "--no-proxy-server", "--no-first-run", "--disable-background-networking", "--disable-component-update", "--no-default-browser-check", "--remote-debugging-port=0", `--user-data-dir=${profile}`, "about:blank"], { stdio: "ignore" });
let socket;
let sequence = 0;
const pending = new Map();
const command = (method, params = {}) => new Promise((resolve, reject) => {
  const id = ++sequence; pending.set(id, { resolve, reject }); socket.send(JSON.stringify({ id, method, params }));
});
const evaluate = async expression => {
  const result = await command("Runtime.evaluate", { expression, returnByValue: true, awaitPromise: true, userGesture: true });
  assert(!result.exceptionDetails, result.exceptionDetails?.exception?.description ?? result.exceptionDetails?.text);
  return result.result.value;
};
const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));
async function waitFor(expression, seconds = 8) {
  const deadline = Date.now() + seconds * 1000;
  while (Date.now() < deadline) { if (await evaluate(`Boolean(${expression})`)) return; await sleep(80); }
  throw new Error("Timed out: " + expression + "\n" + await evaluate("document.body.innerText"));
}
const fixture = `
  localStorage.setItem('splat-capture-platform-session-v2', JSON.stringify({platformBaseUrl:'https://platform.example.invalid/api',
    token:'MOCK_ONLY',username:'Examples of operations',platformApiMode:'platform',customerId:9}));
  window.rerunCalls=[]; window.progressCalls=[]; window.fixtureMode='success'; window.fixtureDelay=0;
  window.rows=[
    {id:110,name:'Example Room.mp4',format:'video_mp4',status:'success',old:300},
    {id:111,name:'Example Photo Collection.zip',format:'image_zip',status:'success',old:301},
    {id:112,name:'Processing.mp4',format:'video_mp4',status:'running',old:302},
    {id:113,name:'Example of failure.mp4',format:'video_mp4',status:'failed',old:303},
    {id:114,name:'Cancel Example.mp4',format:'video_mp4',status:'cancelled',old:304},
    {id:115,name:'No raw material.mp4',format:'video_mp4',status:'success',old:305,missing:true}];
  window.nextJob=400; window.fixtureJobs=new Map();
  window.recaptureCalls=[];window.recaptureMode='success';window.reserveCount=0;
  window.progressRoutesToRecapture=false;window.cloneCalls=[];window.deleteVersionCalls=[];window.cloneReceipts=new Map();window.loseCloneReply=false;
  const originalFetch=window.fetch.bind(window);
  window.fetch=async(value,init={})=>{
    const url=new URL(String(value),location.href);
    if(url.origin===${JSON.stringify(origin)})return originalFetch(value,init);
    if(url.origin==='https://storage.fixture.invalid')return new Response('',{status:200,headers:{ETag:'mock-etag'}});
    if(url.origin!=='https://platform.example.invalid')throw new Error('Unexpected remote request');
    const reply=(data,status=200)=>new Response(JSON.stringify({code:0,data}),{status,headers:{'Content-Type':'application/json'}});
    const path=url.pathname;
    if(path.endsWith('/recapture-source'))return recaptureMode===404?reply({message:'not implemented'},404):reply({available:true,dataset_id:110,source_job_id:'retained-110'});
    if(path==='/api/datasets'&&init.method==='POST'){
      const body=JSON.parse(init.body);reserveCount++;return reply({...body,id:301,customer_id:9});
    }
    if(path==='/api/files/multipart-init')return reply({file_id:9001,upload_id:'recapture-upload'});
    if(path==='/api/files/9001/upload-status')return reply({completed_parts:[]});
    if(path==='/api/files/multipart-part-url')return reply({part_number:1,upload_url:'https://storage.fixture.invalid/part',headers:{}});
    if(path==='/api/files/multipart-complete')return reply({uploaded:true});
    if(path==='/api/datasets/301/3dgs-recapture'){
      recaptureCalls.push({path,body:JSON.parse(init.body)});
      if(recaptureMode===502){recaptureMode='success';return reply({message:'Simulation of the submission of a backup camera'},502);}
      return reply({accepted:true,external_job_id:'mock-rec-new'});
    }
    if(path==='/api/projects')return reply({list:[{id:77,name:'SplatCapture 3DGS',customer_id:9}]});
    const versions=/^\\/api\\/datasets\\/(\\d+)\\/summary$/.exec(path);
    if(versions){const id=Number(versions[1]);const source=rows.find(row=>row.id===id&&!row.deleted);const children=rows.filter(row=>row.root===id&&!row.deleted);
      return source?reply({id,source_type:'three_dgs',recapture_root_dataset_id:null,
        three_dgs_effective_dataset_id:children.at(-1)?.id??id,
        three_dgs_recapture_records:[source,...children].map(row=>({dataset_id:row.id,name:row.name,is_original:row.id===id,
          recapture_root_dataset_id:row.root??null,latest_job:{id:row.old,status:row.status,lifecycle_status:row.status==='running'?'running':row.status,progress:row.status==='success'?100:0,stage:row.status==='success'?'completed':'queued'}}))}):reply({},404);}
    const clone=/^\\/api\\/datasets\\/(\\d+)\\/clone-as-new-3dgs$/.exec(path);
    if(clone){const id=Number(clone[1]),body=JSON.parse(init.body);cloneCalls.push({id,body});
      if(!cloneReceipts.has(body.request_id)){
        rows.push({id:1000,name:body.name,format:'video_mp4',status:'running',old:2100});
        cloneReceipts.set(body.request_id,{accepted:true,source_dataset_id:id,new_dataset_id:1000,processing_job_id:2100});}
      if(loseCloneReply){loseCloneReply=false;throw new TypeError('Simulate created successfully but responded aborted');}
      return reply(cloneReceipts.get(body.request_id),201);}
    const removeVersion=/^\\/api\\/datasets\\/(\\d+)\\/3dgs-recaptures\\/(\\d+)$/.exec(path);
    if(removeVersion){const root=Number(removeVersion[1]),id=Number(removeVersion[2]);deleteVersionCalls.push({root,id,method:init.method});
      const child=rows.find(row=>row.id===id&&row.root===root);if(!child)return reply({},404);child.deleted=true;
      return new Response(JSON.stringify({code:0,message:'success'}),{status:200});}
    if(path==='/api/datasets')return reply({list:rows.filter(row=>!row.deleted&&!row.root).map(row=>({id:row.id,task_id:90,name:row.name,
      ...(window.showRecaptureRelation?{recapture_root_dataset_id:null}:{}),
      source_type:'three_dgs',source_format:row.format,customer_id:9,created_at:'2026-10-14T00:00:00Z',cover_url:${JSON.stringify(origin + "/cover.svg")}}))});
    if(path==='/api/tasks/90')return reply({id:90,project_id:77,customer_id:9,datasets:rows.map(row=>({id:row.id,task_id:90,customer_id:9,recapture_root_dataset_id:row.root??null}))});
    const dataset=/^\\/api\\/datasets\\/(\\d+)$/.exec(path);
    if(dataset){const row=rows.find(row=>row.id===Number(dataset[1]));return row&&!row.deleted?reply({id:row.id,task_id:90,name:row.name,recapture_root_dataset_id:row.root??null,source_type:'three_dgs',source_format:row.format,customer_id:9}):reply({},404);}
    if(path==='/api/files'){
      const row=rows.find(row=>row.id===Number(url.searchParams.get('dataset_id')));
      return reply({list:row.missing?[]:[{id:row.id*10,dataset_id:row.id,file_name:row.name,relative_path:row.name,file_size:10,is_uploaded:true}]});
    }
    if(path==='/api/processing-jobs'){
      const row=rows.find(row=>row.id===Number(url.searchParams.get('dataset_id')));
      const next=fixtureJobs.get(row.id);
      return reply({list:next&&!row.staleJobs?[next]:[{id:row.old,dataset_id:row.id,job_type:'3dgs_reconstruction',status:row.status,
        created_at:'2026-11-15T08:00:00Z',finished_at:'2026-11-15T08:30:00Z',
        params:{contract_job_id:'old-'+row.id,quality:'balanced'},error_message:row.status==='failed'?'Example Failed':null}]});
    }
    const progress=/^\\/api\\/datasets\\/(\\d+)\\/3dgs-progress$/.exec(path);
    if(progress){
      const requested=rows.find(row=>row.id===Number(progress[1]));
      const row=window.progressRoutesToRecapture?(rows.find(row=>row.root===requested.id&&!row.deleted)||requested):requested;
      const next=fixtureJobs.get(row.id);
      progressCalls.push({id:row.id,time:Date.now()});
      if(row.progressFailure)return new Response(JSON.stringify({message:'temporarily unavailable'}),{status:502});
      const old=row.staleProgress||!next;
      const status=old?(row.status==='success'?'completed':row.status==='running'?'running':row.status):next.status==='success'?'completed':next.status==='failed'?'failed':'queued';
      return reply({job_id:old?'old-'+row.id:next.params.contract_job_id,external_job_id:'internal-'+row.id,dataset_id:row.id,
        status,stage:status==='completed'?'completed':status==='failed'?'failed':status==='running'?'training':'queued',
        progress:status==='completed'?100:status==='running'?42.5:0,
        stage_progress:null,gpu_index:null,quality:'balanced',processing_seconds:status==='completed'?99:0,
        timing:status==='completed'?{schema_version:2,processing_seconds:99,waiting_seconds:30,basis:'stage_interval_union',stages:[
          {stage:'source_download',label:'Raw material download',processing_seconds:5},
          {stage:'feature_matching',label:'Image Retrieving Matches',processing_seconds:20},
          {stage:'mapping_ba',label:'Camera-building maps, triangulation andBA',processing_seconds:40},
          {stage:'training',label:'3DGSTraining',processing_seconds:24},
          {stage:'preview_export',label:'Model export and preview rendering',processing_seconds:10}]}:null,
        error_code:null,error_message:status==='failed'?'Pyramid failed.':null});
    }
    const rerun=/^\\/api\\/datasets\\/(\\d+)\\/3dgs\\/rerun$/.exec(path);
    if(rerun){
      const row=rows.find(row=>row.id===Number(rerun[1]));const body=JSON.parse(init.body);
      rerunCalls.push({id:row.id,body,time:Date.now(),method:init.method});
      await new Promise(resolve=>setTimeout(resolve,fixtureDelay));
      if(fixtureMode!=='success'){
        if(fixtureMode===409){fixtureJobs.set(row.id,{id:nextJob++,dataset_id:row.id,job_type:'3dgs_reconstruction',status:'pending',params:{contract_job_id:'new-'+row.id,quality:'balanced',training_steps:15000}});}
        if(fixtureMode===404)row.deleted=true;
        return new Response(JSON.stringify({code:fixtureMode,message:'fixture-error-'+fixtureMode}),{status:fixtureMode});
      }
      const created={id:nextJob++,dataset_id:row.id,job_type:'3dgs_reconstruction',status:'running',params:{contract_job_id:'new-'+row.id,quality:body.quality,training_steps:15000}};
      fixtureJobs.set(row.id,created);return reply(created,201);
    }
    throw new Error('Unexpected request '+path);
  };
`;
try {
  let port;
  for (let n = 0; n < 100; n++) { try { port = (await readFile(join(profile, "DevToolsActivePort"), "utf8")).split("\n")[0]; break; } catch { await sleep(50); } }
  assert(port);
  const pages = await (await fetch(`http://127.0.0.1:${port}/json/list`)).json();
  socket = new WebSocket(pages.find(page => page.type === "page").webSocketDebuggerUrl);
  await new Promise(resolve => { socket.onopen = resolve; });
  socket.onmessage = event => { const result = JSON.parse(event.data); const item = pending.get(result.id); if (!item) return;
    pending.delete(result.id); result.error ? item.reject(new Error(result.error.message)) : item.resolve(result.result); };
  await command("Page.enable"); await command("Runtime.enable");
  await command("Page.addScriptToEvaluateOnNewDocument", { source: fixture });
  async function reset() {
    await command("Page.navigate", { url: origin + "/" });
    await waitFor("document.querySelector('.bottom-nav')");
    await evaluate("document.querySelectorAll('.bottom-nav button')[1].click()");
    await waitFor("document.querySelectorAll('.job-card').length===6");
  }
  const selector = id => `[data-dataset-id="${id}"] .job-rerun`;
  await command("Emulation.setDeviceMetricsOverride", { width: 390, height: 844, deviceScaleFactor: 1, mobile: true });
  await reset();
  assert(await evaluate("document.querySelector('[data-dataset-id=\"110\"] time').title==='Completion of current round'"));
  assert(await evaluate("document.querySelector('[data-dataset-id=\"112\"] time').title==='Present round of submissions'"));
  await evaluate("document.querySelector('[data-dataset-id=\"110\"] .job-card-open').click()");
  await waitFor("document.querySelector('.processing-times-toggle')");
  assert.equal(await evaluate("document.querySelector('.processing-times-toggle').getAttribute('aria-expanded')"), "false");
  assert(!await evaluate("!!document.querySelector('.processing-stage-times')"), "Timing details must be collapsed on first open");
  assert(await evaluate("document.querySelector('.detail-sheet').innerText.includes('Processing time')"));
  await command("Page.captureScreenshot",{format:"png"}).then(r=>writeFile(join(report,"processing-times-collapsed.png"),Buffer.from(r.data,"base64")));
  await evaluate("document.querySelector('.processing-times-toggle').click()");
  await waitFor("document.querySelector('.processing-stage-times')?.innerText.includes('3DGSTraining')");
  assert.equal(await evaluate("document.querySelector('.processing-times-toggle').getAttribute('aria-expanded')"), "true");
  assert(await evaluate("document.querySelector('.detail-sheet').innerText.includes('Queue and resources to wait: 30sec (not included)')"));
  await command("Page.captureScreenshot",{format:"png"}).then(r=>writeFile(join(report,"processing-phases.png"),Buffer.from(r.data,"base64")));
  assert(await evaluate("document.querySelector('.processing-times-toggle').tagName==='BUTTON' && document.querySelector('.processing-times-toggle').type==='button'"));
  await evaluate("document.querySelector('.processing-times-toggle').click()");
  await waitFor("document.querySelector('.processing-times-toggle').getAttribute('aria-expanded')==='false'");
  assert(!await evaluate("!!document.querySelector('.processing-stage-times')"));
  await evaluate("document.querySelector('.detail-sheet header button').click(); document.querySelector('[data-dataset-id=\"111\"] .job-card-open').click()");
  await waitFor("document.querySelector('.processing-times-toggle')?.getAttribute('aria-expanded')==='false'");
  await evaluate("document.querySelector('.detail-sheet header button').click()");
  assert(await evaluate("document.querySelector('[data-dataset-id=\"112\"]').innerText.includes('43%')"),
    "Distinct contract/native IDs must display the actual progress percentage");
  assert.equal(await evaluate("document.querySelectorAll('.job-rerun').length"), 2);
  for (const id of [112, 113, 114, 115]) assert(!await evaluate(`!!document.querySelector('${selector(id)}')`));
  for (const width of [320, 390, 680]) {
    await command("Emulation.setDeviceMetricsOverride", { width, height: 844, deviceScaleFactor: 1, mobile: true });
    await evaluate("document.querySelector('[data-dataset-id=\"110\"] .job-card-open').click()");
    await waitFor("document.querySelector('.processing-times-toggle')?.getAttribute('aria-expanded')==='false'");
    await evaluate("document.querySelector('.processing-times-toggle').click()");
    await waitFor("document.querySelector('.processing-stage-times')");
    assert(await evaluate(`(()=>{const e=document.querySelector('.processing-times-details');return e.scrollWidth<=e.clientWidth+1&&e.getBoundingClientRect().right<=${width}})()`));
    await command("Page.captureScreenshot",{format:"png"}).then(r=>writeFile(join(report,`processing-expanded-${width}.png`),Buffer.from(r.data,"base64")));
    await evaluate("document.querySelector('.detail-sheet header button').click()");
    await evaluate(`document.querySelector('${selector(110)}').click()`);
    await waitFor("document.querySelector('#cloud-rerun-dialog').open");
    assert(await evaluate("document.querySelector('#cloud-rerun-warning').innerText.includes('Overwrite')"));
    assert(await evaluate(`(()=>{const r=document.querySelector('#cloud-rerun-dialog').getBoundingClientRect();return r.left>=0&&r.right<=${width}&&r.bottom<=844})()`));
    assert.equal(await evaluate("document.activeElement.className"), "cloud-rerun-cancel");
    const screenshot = await command("Page.captureScreenshot", { format: "png" });
    await writeFile(join(report, `confirm-${width}.png`), Buffer.from(screenshot.data, "base64"));
    await evaluate("document.querySelector('.cloud-rerun-cancel').click()");
    await waitFor("!document.querySelector('#cloud-rerun-dialog').open");
  }
  assert.equal(await evaluate("rerunCalls.length"), 0, "Cancelling never mutates platform data");
  // Formal App recapture: platform query, new OBS dataset, bounded upload,
  // dedicated dispatch, interrupted response retry reuses reservation.
  await evaluate("recaptureMode=404;document.querySelector('[data-dataset-id=\"110\"] .job-recapture').click()");
  await waitFor("document.querySelector('#recapture-dialog .inline-error')?.innerText.includes('It’s not open yet.')");
  assert(!await evaluate("!!document.querySelector('#recapture-dialog .capture-panel')"));
  await evaluate("document.querySelector('[aria-label=\"Close the catch.\"]').click();recaptureMode=502;document.querySelector('[data-dataset-id=\"110\"] .job-recapture').click()");
  await waitFor("document.querySelector('#recapture-dialog .capture-panel')");
  assert.equal(await evaluate("document.querySelector('#recapture-dialog .capture-guide > strong').innerText"), "A catch-up note.");
  assert(await evaluate("document.querySelector('#recapture-dialog .capture-guide > p').innerText.includes('Keep old and new images overlapping')"));
  await evaluate("document.querySelector('#recapture-dialog .capture-guide summary').click()");
  const revisedHelp = await evaluate("document.querySelector('#recapture-dialog .capture-guide').innerText");
  for (const text of ["On the chest.", "About to Down45°", "Near the knee.", "About to the top.45°", "Multi-room connection."])
    assert(revisedHelp.includes(text), "Recapture must show revised indoor instructions: " + text);
  assert(!revisedHelp.includes("The waist.") && !revisedHelp.includes("Three phases"));
  await evaluate("document.querySelector('#recapture-dialog .capture-guide summary').click()");
  const recVideo=join(report,'recapture-fixture.mp4');await writeFile(recVideo,Buffer.alloc(256*1024,42));
  const doc=await command('DOM.getDocument');
  const input=await command('DOM.querySelector',{nodeId:doc.root.nodeId,selector:'#recapture-dialog input[type=file][capture=environment]'});
  await command('DOM.setFileInputFiles',{nodeId:input.nodeId,files:[recVideo]});
  await waitFor("document.querySelector('#recapture-dialog .file-row')");
  await evaluate("document.querySelector('#recapture-dialog .action-button').click()");
  await waitFor("document.querySelector('#recapture-dialog .inline-error')?.innerText.includes('502')");
  await evaluate("document.querySelector('#recapture-dialog .action-button').click()");
  await waitFor("!document.querySelector('#recapture-dialog')");
  assert.equal(await evaluate('reserveCount'),1,'Interrupted dispatch must reuse child dataset and upload');
  const recPosts=await evaluate('recaptureCalls');assert.equal(recPosts.length,2);
  assert.deepEqual(recPosts[0],recPosts[1]);
  assert.equal(recPosts[0].body.source_dataset_id,110);assert.equal(recPosts[0].body.source_job_id,'retained-110');
  assert.equal(recPosts[0].body.quality,'balanced');
  const recScreenshot=await command('Page.captureScreenshot',{format:'png'});
  await writeFile(join(report,'formal-recapture-submitted.png'),Buffer.from(recScreenshot.data,'base64'));
  // Success + double click + stale job list and progress relay.
  await evaluate("rows[0].staleJobs=true; rows[0].staleProgress=true; fixtureDelay=300");
  await evaluate(`document.querySelector('${selector(110)}').click()`);
  await waitFor("document.querySelector('#cloud-rerun-dialog').open");
  await evaluate("document.querySelector('.cloud-rerun-confirm').click();document.querySelector('.cloud-rerun-confirm').click()");
  await waitFor("!document.querySelector('#cloud-rerun-dialog').open");
  assert.equal(await evaluate("rerunCalls.length"), 1);
  assert.deepEqual(await evaluate("rerunCalls[0].body"), { quality: "balanced" });
  assert(!await evaluate(`!!document.querySelector('${selector(110)}')`));
  await sleep(2200);
  assert.equal(await evaluate("document.querySelector('[data-dataset-id=\"110\"]').dataset.status"), "pending");
  assert(!await evaluate("document.querySelector('[data-dataset-id=\"110\"]').innerText.includes('99')"));
  const initial = await evaluate("progressCalls.filter(call=>call.id===110&&call.time>=rerunCalls[0].time)");
  assert.equal(initial.length, 1); assert(initial[0].time - await evaluate("rerunCalls[0].time") >= 1900);
  await evaluate("rows[0].staleJobs=false;rows[0].staleProgress=false;rows[0].progressFailure=true;document.querySelector('.jobs-heading button').click()");
  await waitFor("!document.querySelector('.jobs-heading svg').classList.contains('spin')");
  assert.equal(await evaluate("document.querySelector('[data-dataset-id=\"110\"]').dataset.status"), "processing");
  await evaluate("rows[0].progressFailure=false;fixtureJobs.get(110).status='failed';fixtureJobs.get(110).error_message='Pyramid failed.';document.querySelector('.jobs-heading button').click()");
  await waitFor("document.querySelector('[data-dataset-id=\"110\"]').dataset.status==='failed'");
  assert(!await evaluate(`!!document.querySelector('${selector(110)}')`));
  await evaluate("document.querySelector('[data-dataset-id=\"110\"] .job-card-open').click()");
  await waitFor("document.querySelector('.detail-sheet')?.innerText.includes('Pyramid failed.')");
  await evaluate("document.querySelector('.detail-sheet header button').click()");
  // Existing image ZIP uses the same endpoint without upload or reservation.
  await evaluate(`fixtureDelay=0;document.querySelector('${selector(111)}').click()`);
  await waitFor("document.querySelector('#cloud-rerun-dialog').open");
  await evaluate("document.querySelector('.cloud-rerun-confirm').click()");
  await waitFor("rerunCalls.length===2 && !document.querySelector('#cloud-rerun-dialog').open");
  assert.deepEqual(await evaluate("rerunCalls[1].body"), { quality: "balanced" });
  // Terminal HTTP failures are not silently downgraded or replayed.
  for (const code of [400, 403, 404, 409, 502, 401]) {
    await reset(); await evaluate(`fixtureMode=${code};document.querySelector('${selector(110)}').click()`);
    await waitFor("document.querySelector('#cloud-rerun-dialog').open");
    await evaluate("document.querySelector('.cloud-rerun-confirm').click()");
    if (code === 401) await waitFor("document.querySelector('.login-form')");
    else if (code === 404) await waitFor("!document.querySelector('[data-dataset-id=\"110\"]')");
    else if (code === 409) {
      await waitFor("!document.querySelector('#cloud-rerun-dialog').open");
      assert.equal(await evaluate("document.querySelector('[data-dataset-id=\"110\"]').dataset.status"), "pending");
    } else {
      await waitFor(`document.querySelector('#cloud-rerun-dialog .inline-error')?.innerText.includes('fixture-error-${code}')`);
      if (code === 403) assert(await evaluate("document.querySelector('.cloud-rerun-confirm').disabled"));
      assert.equal(await evaluate("document.querySelector('[data-dataset-id=\"110\"]').dataset.status"), "success");
    }
    assert.equal(await evaluate("rerunCalls.length"), 1);
  }
  await reset();
  await evaluate("showRecaptureRelation=true;progressRoutesToRecapture=true;rows.push({id:998,root:110,name:'Recent complementary examples.mp4',format:'video_mp4',status:'success',old:1998},{id:999,root:110,name:'Recent complementary examples.mp4',format:'video_mp4',status:'success',old:1999});document.querySelector('.jobs-heading button').click()");
  await waitFor("document.querySelector('[data-dataset-id=\"110\"]').innerText.includes('Original Results')");
  await evaluate("document.querySelector('[data-dataset-id=\"110\"] .recapture-versions-toggle').click()");
  await waitFor("document.querySelector('[data-version-id=\"999\"]')");
  assert.equal(await evaluate("document.querySelector('[data-dataset-id=\"110\"] .recapture-version-list [data-version-id=\"110\"]') === null"), true, "Original is never duplicated inside the recapture list");
  assert.equal(await evaluate("document.querySelector('[data-dataset-id=\"110\"] .recapture-versions-toggle span').innerText"), "Recapture version");
  assert.equal(await evaluate("document.querySelector('[data-version-id=\"999\"] .recapture-version-open b').innerText"), "Recent complementary examples.mp4");
  assert.equal(await evaluate("document.querySelector('[data-version-id=\"999\"] .recapture-version-open small').innerText"), "Recapture #999");
  assert.equal(await evaluate("document.querySelector('[data-version-id=\"998\"] .recapture-version-open small').innerText"), "Recapture #998");
  assert.equal(await evaluate("new Set([...document.querySelectorAll('[data-dataset-id=\"110\"] .recapture-version-open')].map(button=>button.innerText)).size"),2,"Versions remain distinguishable even with identical dataset names");
  assert.equal(await evaluate("document.querySelectorAll('.job-card').length"),6);
  assert(await evaluate("document.querySelector('[data-dataset-id=\"110\"]').innerText.includes('Original Results')"));
  for (const width of [320,390,680]) {
    await command("Emulation.setDeviceMetricsOverride",{width,height:844,deviceScaleFactor:1,mobile:true});
    const appearance=await evaluate(`(()=>{const e=document.querySelector('[data-version-id="999"]'),r=e.getBoundingClientRect(),p=e.closest('.job-card').getBoundingClientRect();return {background:getComputedStyle(e).backgroundColor,inset:r.left-p.left,height:r.height,overflow:document.documentElement.scrollWidth>innerWidth}})()`);
    assert(appearance.inset>=12&&appearance.height>=44&&!appearance.overflow,JSON.stringify(appearance));
    await evaluate("document.querySelector('[data-dataset-id=\"110\"]').scrollIntoView({block:'start'})");
    const capture=await command("Page.captureScreenshot",{format:'png'});
    await writeFile(join(report,`latest-recapture-card-${width}.png`),Buffer.from(capture.data,'base64'));
  }
  await evaluate("document.querySelector('[data-version-id=\"999\"] .recapture-version-open').click()");
  await waitFor("document.body.innerText.includes('Cloud-based data sets 999 · Task number internal-999')");
  await evaluate("document.querySelector('.jobs-heading button').click()");
  await waitFor("!document.querySelector('.jobs-heading button .spin')");
  assert(await evaluate("document.body.innerText.includes('Cloud-based data sets 999 · Task number internal-999')"),"Refreshing must preserve the selected child detail");
  await command("Page.captureScreenshot",{format:"png"}).then(result=>writeFile(join(report,'latest-recapture-detail.png'),Buffer.from(result.data,'base64')));
  await evaluate("document.querySelector('[aria-label=\"Close Details\"]').click();loseCloneReply=true;document.querySelector('[data-version-id=\"999\"] .recapture-version-actions button').click()");
  await waitFor("document.querySelector('.recapture-manage-dialog[open]')");
  assert(await evaluate("document.querySelector('.recapture-manage-dialog').innerText.includes('Do not contain raw job material')"));
  await evaluate("document.querySelector('.recapture-manage-dialog .cloud-rerun-confirm').click()");
  await waitFor("document.querySelector('.recapture-manage-dialog').innerText.includes('Simulate created successfully but responded aborted')");
  await evaluate("document.querySelector('.recapture-manage-dialog .cloud-rerun-confirm').click()");
  await waitFor("document.querySelector('.detail-backdrop')?.innerText.includes('Cloud-based data sets 1000')");
  assert.equal(await evaluate("cloneCalls.length"),2);
  assert.equal(await evaluate("new Set(cloneCalls.map(call=>call.body.request_id)).size"),1);
  assert(await evaluate("cloneCalls.every(call=>call.body.quality==='balanced')"));
  await evaluate("document.querySelector('[aria-label=\"Close Details\"]').click();document.querySelector('[data-version-id=\"999\"] .recapture-version-open').click()");
  await waitFor("document.querySelector('.detail-backdrop')?.innerText.includes('Cloud-based data sets 999')");
  await evaluate("document.querySelector('[data-version-id=\"999\"] .danger').click()");
  await waitFor("document.querySelector('.recapture-manage-dialog[open] .cloud-delete-confirm')");
  assert.equal(await evaluate("deleteVersionCalls.length"),0);
  await command("Page.captureScreenshot",{format:"png"}).then(result=>writeFile(join(report,'delete-version-confirm.png'),Buffer.from(result.data,'base64')));
  await evaluate("document.querySelector('.recapture-manage-dialog .cloud-delete-confirm').click()");
  await waitFor("!document.querySelector('[data-version-id=\"999\"]')");
  await waitFor("document.querySelector('.detail-backdrop')?.innerText.includes('Cloud-based data sets 110')");
  assert.deepEqual(await evaluate("deleteVersionCalls"),[{root:110,id:999,method:'DELETE'}]);
  assert(await evaluate("!!document.querySelector('[data-version-id=\"998\"]')"),"Deleting one recapture preserves the other version");
  assert(await evaluate("!rows.find(row=>row.id===110).deleted&&rows.some(row=>row.id===1000&&!row.deleted)"));
  await evaluate("document.querySelector('[aria-label=\"Close Details\"]').click();rows.find(row=>row.id===998).name='gallery_'.repeat(35)+'raw.mp4';document.querySelector('[data-dataset-id=\"110\"] .recapture-versions-toggle').click()");
  await waitFor("document.querySelector('[data-dataset-id=\"110\"] .recapture-versions-toggle').getAttribute('aria-expanded')==='false'");
  await evaluate("document.querySelector('[data-dataset-id=\"110\"] .recapture-versions-toggle').click()");
  await waitFor("document.querySelector('[data-version-id=\"998\"] b')?.innerText.length>280");
  assert(await evaluate("(()=>{const b=document.querySelector('[data-version-id=\"998\"] b');return b.scrollWidth<=b.clientWidth+1&&document.documentElement.scrollWidth<=innerWidth})()"),"Long source names must wrap rather than overflow or truncate the distinguishing label");
  const result = { result: "PASS", compiled_ui: true, completed_only: true, video_and_image_zip: true,
    timing_details_default_collapsed:true,timing_details_toggle_round_trip:true,
    timing_total_remains_visible:true,timing_details_isolated_between_tasks:true,
    original_plus_hidden_latest_recapture:true,
    dark_full_width_recapture_entry:true,version_summary_loaded:true,recapture_list_hides_original:true,recapture_group_label_only:true,recapture_version_names_distinct:true,clone_retry_same_uuid:true,delete_version_confirmation:true,delete_current_preview_returns_original:true,
    confirmation_and_cancel: true, double_click_one_post: true, stale_jobs_and_snapshots_ignored: true,
    first_poll_delayed_2s: true, temporary_progress_502_preserves_running: true, dispatch_failure_visible: true,
    production_shaped_distinct_ids_display_percentage: true,
    original_progress_resolving_to_verified_recapture_keeps_history_usable:true,
    formal_recapture_platform_dispatch:true,recapture_404_no_fallback:true,recapture_retry_reuses_child:true,
    errors: [400, 401, 403, 404, 409, 502], responsive_widths: [320, 390, 680], real_cloud_mutations: 0 };
  await writeFile(join(report, "ui-verified.json"), JSON.stringify(result, null, 2) + "\n");
  console.log(JSON.stringify(result));
} finally {
  socket?.close(); chrome.kill(); await new Promise(resolve => server.close(resolve));
}
