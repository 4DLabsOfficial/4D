// Actual TS bridge wrapper with a mocked native call; not a physical-device test.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { stripTypeScriptTypes } from 'node:module';
let source=stripTypeScriptTypes(await readFile(new URL('../apps/mobile/src/guidedCapture.ts',import.meta.url),'utf8'),{mode:'strip'});
source=source.replace(/import\s*\{\s*Capacitor,\s*registerPlugin\s*\}\s*from\s*["']@capacitor\/core["'];?/,`const Capacitor={getPlatform:()=>"android",isPluginAvailable:()=>true};const registerPlugin=()=>globalThis.__nativeFixture;`);
const bytes=Buffer.from([0,255,128,42,1]);let calls=0;
globalThis.__nativeFixture={async readCaptureChunk(options){calls++;assert.equal(options.path,'/private/capture.mp4');return {base64:bytes.subarray(options.offset,options.offset+options.length).toString('base64'),bytes:options.length};}};
const bridge=await import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
const chunk=await bridge.readNativeCaptureChunk('/private/capture.mp4',1,3);
assert.deepEqual(Buffer.from(await chunk.arrayBuffer()),bytes.subarray(1,4));
for(const [offset,length]of [[-1,1],[0,0],[0,5*1024*1024+1],[.5,1],[0,NaN]])await assert.rejects(()=>bridge.readNativeCaptureChunk('/private/capture.mp4',offset,length));
assert.equal(calls,1,'reject unbounded reads before invoking native');
globalThis.__nativeFixture.readCaptureChunk=async()=>({base64:'AA==',bytes:3});
await assert.rejects(()=>bridge.readNativeCaptureChunk('/private/capture.mp4',0,3),/Fragment decode verification failed/);
console.log(JSON.stringify({passed:true,bounded_native_segment_reads:true,bytes_preserved:true,physical_phone_verified:false}));
