import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { stripTypeScriptTypes } from 'node:module';

const url = source => 'data:text/javascript;base64,' + Buffer.from(source).toString('base64');
const source = stripTypeScriptTypes(await readFile(new URL('../apps/mobile/src/guidedCapture.ts', import.meta.url), 'utf8'), {mode: 'strip'});
const stub = url('export const Capacitor={getPlatform:()=>globalThis.fixture.platform,isPluginAvailable:()=>true};export const registerPlugin=()=>globalThis.fixture.bridge;');
const clip = {kind: 'native', path: '/captures/source.mp4', name: 'room.mp4', type: 'video/mp4', size: 50000};
const files = [], progress = [];
let removed = 0, requested = 0, cancelled = 0, observer;
let result = {path: '/captures/derived.zip', size: 10000, frameCount: 22, candidateCount: 88, scoringSeconds: 2.1, exportSeconds: 3.2};
globalThis.fixture = {platform: 'ios', bridge: {
  addListener: async (name, cb) => {
    assert.equal(name, 'videoFrameProgress'); observer = cb;
    return {remove: async () => { removed++; }};
  },
  prepareVideoFrames: async input => {
    requested++;
    assert.deepEqual(input, {path: clip.path, minImages: 20});
    observer({phase: 'scoring', percent: 90});
    return result;
  },
  cancelVideoFrames: async () => { cancelled++; },
  deleteCapture: async ({path}) => { files.push(path); return {deleted: true}; },
}};
const load = (ios, android = 'false') => import(url(source.replace('"@capacitor/core"', JSON.stringify(stub))
  .replace('import.meta.env.VITE_IOS_LOCAL_FRAME_STAGE', JSON.stringify(ios))
  .replace('import.meta.env.VITE_ANDROID_LOCAL_FRAME_STAGE', JSON.stringify(android))));
const formal = await load('false');
assert.equal(formal.nativeFrameStageAvailable(), false);
await assert.rejects(formal.prepareNativeVideoFrames(clip, 20, () => {}), /not enabled/);
const stage = await load('true');
globalThis.fixture.platform = 'android';
assert.equal(stage.nativeFrameStageAvailable(), false);
assert.equal(formal.nativeFrameStageAvailable(), false);
await assert.rejects(stage.prepareNativeVideoFrames(clip, 20, () => {}), /not enabled/);
assert.equal(requested, 0);
globalThis.fixture.platform = 'ios';
const pass = await stage.prepareNativeVideoFrames(clip, 20, event => progress.push(event));
assert.equal(pass.input.name, 'room-frames.zip');
assert.equal(pass.input.path, result.path);
assert.equal(pass.input.type, 'application/zip');
assert.equal(pass.input.size, 10000);
assert.equal(pass.selected, 22);
assert.equal(clip.path, '/captures/source.mp4');
assert.deepEqual(progress, [{phase: 'scoring', percent: 90}]);
assert.equal(removed, 1);
result = {cancelled: true};
await stage.cancelNativeVideoFrames();
assert.equal(await stage.prepareNativeVideoFrames(clip, 20, () => {}), null);
assert.equal(cancelled, 1);
result = {path: clip.path, size: 2000, frameCount: 20};
await assert.rejects(stage.prepareNativeVideoFrames(clip, 20, () => {}), /frame archive/);
assert.deepEqual(files, []);
result = {path: '/captures/invalid.zip', size: 2000, frameCount: 19};
await assert.rejects(stage.prepareNativeVideoFrames(clip, 20, () => {}), /frame archive/);
assert.deepEqual(files, ['/captures/invalid.zip']);
assert.equal(removed, 4);
const android = await load('false', 'true');
assert.equal(android.nativeFrameStageAvailable(), false);
globalThis.fixture.platform = 'web';
assert.equal(android.nativeFrameStageAvailable(), false);
globalThis.fixture.platform = 'android';
assert.equal(android.nativeFrameStageAvailable(), true);
result = {path: '/captures/android.zip', size: 12345, frameCount: 30, candidateCount: 120, scoringSeconds: 4, exportSeconds: 2};
assert.equal((await android.prepareNativeVideoFrames(clip, 20, () => {})).input.path, result.path);
assert.equal(removed, 5);
console.log('PASS: isolated iOS/Android feature gates, progress, cancellation, ZIP identity, invalid output cleanup and source protection');
