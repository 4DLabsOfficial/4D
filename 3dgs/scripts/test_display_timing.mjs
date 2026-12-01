// Pure client tests; never upload/dispatch, no network required.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {stripTypeScriptTypes} from 'node:module';
const text = await readFile(new URL('../apps/mobile/src/platformCompat.ts',import.meta.url),'utf8');
const compat = await import('data:text/javascript;base64,'+Buffer.from(stripTypeScriptTypes(text,{mode:'strip'})).toString('base64'));
const body={created_at:'2026-01-01T00:00:00Z',updated_at:'2026-12-01T00:00:00Z'};
const complete={status:'completed',created_at:'2026-11-14T00:00:00Z',finished_at:'2026-11-15T00:00:00Z'};
assert.deepEqual(compat.datasetDisplayTime(body,complete),{display_at:complete.finished_at,display_time_kind:'completed'});
assert.deepEqual(compat.datasetDisplayTime(body,{...complete,status:'running'}),{display_at:complete.created_at,display_time_kind:'processing'});
assert.equal(compat.datasetDisplayTime(body).display_at,body.created_at);
assert.equal(compat.datasetDisplayTime({...body,created_at:'bad'}).display_at,null);
const timing=compat.processingTiming({timing:{processing_seconds:60,waiting_seconds:30,stages:[
 {stage:'training',label:'3DGSTraining',processing_seconds:60},
 {stage:'bad',label:'bad',processing_seconds:-1},
]}});
assert.equal(timing.stages.length,1);
assert.equal(timing.waiting_seconds,30);
assert.equal(timing.stages[0].processing_seconds,timing.processing_seconds);
assert.equal(compat.processingTiming({duration_sec:500}),null);
const measured={schema_version:2,basis:'stage_interval_union',processing_seconds:70,waiting_seconds:30,total_seconds:100};
assert.equal(compat.datasetTiming({processing_seconds:100,timing:{processing_seconds:100}},{timing:measured},'completed').processing_seconds,70);
assert.equal(compat.datasetTiming({processing_seconds:100,timing:{schema_version:2,basis:'unavailable',processing_seconds:null}},{timing:measured},'completed').processing_seconds,null);
assert.equal(compat.datasetTiming({processing_seconds:100},{timing:{...measured,schema_version:undefined}},'completed').legacy_unverified,true);
assert.equal(compat.processingTiming({processing_seconds:100,timing:measured}).processing_seconds,70);
assert.equal(compat.datasetTiming(null,{},'completed'),null);
assert.equal(compat.datasetTiming(null,{duration_sec:500},'completed'),null);
assert.equal(compat.datasetTiming(null,{timing:{basis:'made-up',processing_seconds:'Infinity'}},'completed'),null);
assert.deepEqual(compat.datasetTiming(null,{processing_seconds:500},'completed'),{processing_seconds:null,legacy_unverified:true});
assert.deepEqual(compat.datasetTiming(null,{processing_seconds:0},'completed'),{processing_seconds:null,legacy_unverified:true});
assert.equal(compat.datasetTiming(null,{timing:{...measured,processing_seconds:0}},'completed').processing_seconds,0);
const phase = {stage:'main_mapping_ba',label:'Main Map Building  and BA'};
const active = compat.processingTiming({timing:{...measured,current_phase:phase,stages:[{...phase,processing_seconds:70}]}});
assert.deepEqual(active.current_phase, {stage:active.stages[0].stage,label:active.stages[0].label});
for (const bad of [true, "malformed", ["training"], {stage:"<script>",label:"untrusted"}]) {
  assert.equal(compat.processingTiming({timing:{...measured,current_phase:bad}}).current_phase, undefined);
}
const ui = await readFile(new URL('../apps/mobile/src/components/JobProgress.tsx',import.meta.url),'utf8');
const rule = stripTypeScriptTypes(ui.slice(ui.indexOf('export const STAGE_LABELS'),ui.indexOf('export function measuredProgress')));
const {stageLabel} = await import('data:text/javascript;base64,'+Buffer.from(rule).toString('base64'));
assert.equal(stageLabel("processing","colmap",active.current_phase.label),active.stages[0].label);
assert.equal(stageLabel("processing","training"),"3DGSTraining");
assert.equal(stageLabel("processing","colmap","Estimating camera tracks"),"Camera Rebuild (includes features, matching andBA)");
assert.equal(stageLabel("processing","training","Traceback: /data/private"),"3DGSTraining");
assert.equal(stageLabel("pending","queued",phase.label),"Wait. GPU");
assert.equal(stageLabel("awaiting_upload","queued"),"Waiting for upload");
assert.equal(stageLabel("success","training",phase.label),"Reconstruction completed");
console.log(JSON.stringify({result:'PASS',cases:30,network_requests:0}));
