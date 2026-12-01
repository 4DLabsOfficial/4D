// Exercise actual TypeScript bridges with synthetic camera results, no platform writes.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { stripTypeScriptTypes } from 'node:module';

let result;
const calls = [];
globalThis.__cameraBridge = {
  startCapture: async options => { calls.push(options); return result; },
};
const shim = `export const Capacitor={getPlatform:()=>"android",isPluginAvailable:()=>true,
  convertFileSrc:url=>"test-native:"+url};export const registerPlugin=()=>globalThis.__cameraBridge;`;
let cases = 0;
for (const app of ['mobile', 'mobile-local']) {
  const source = stripTypeScriptTypes(await readFile(new URL(`../apps/${app}/src/guidedCapture.ts`, import.meta.url), 'utf8'), { mode: 'strip' })
    .replace('"@capacitor/core"', JSON.stringify('data:text/javascript;base64,' + Buffer.from(shim).toString('base64')));
  const api = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
  for (const videoSource of ['camera2', 'camerax']) {
    for (const gallerySaved of [true, false]) {
      result = { cancelled: false, path: '/private/cache/guided-captures/original.mp4',
        filename: 'original.mp4', size: 12_345_678, durationMs: 9_875,
        videoSource, gallerySaved, guidanceEngine: videoSource === 'camera2' ? 'arcore_room_guide' : undefined };
      const outcome = await api.startGuidedCapture();
      assert.equal(outcome.status, 'captured');
      assert.equal(outcome.video.path, result.path);
      assert.equal(outcome.video.size, result.size);
      assert.equal(outcome.video.durationMs, result.durationMs);
      assert.equal(outcome.video.videoSource, videoSource);
      assert.equal(outcome.video.gallerySaved, gallerySaved);
      assert.equal(outcome.video.guidanceEngine, result.guidanceEngine);
      assert.equal(outcome.video.previewUrl, 'test-native:file://' + result.path);
      cases++;
    }
  }
  result = { cancelled: true };
  assert.equal((await api.startGuidedCapture()).status, 'cancelled'); cases++;
  result = { cancelled: false, path: '/invalid', size: 0 };
  await assert.rejects(api.startGuidedCapture(), /no valid video files returned/i); cases++;
}
assert(calls.every(options => options === undefined), 'Recording must not receive a platform credential');
console.log(JSON.stringify({ result: 'PASS', cases, uploads: 0, real_phone_tested: false }));
