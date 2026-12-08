// Synthetic credentials only. Legacy platform responses must not feed the offline guide.
import assert from 'node:assert/strict';
import {readFile} from 'node:fs/promises';
import {stripTypeScriptTypes} from 'node:module';
import {loadCloudApi} from './cloud_api_loader.mjs';
const api = await loadCloudApi();
let fields = {niantic: {accessToken: 'sdk-synthetic-only', expiresAt: '2027-01-09T00:00:00Z'}};
let envelope = false;
let headers = [];
globalThis.fetch = async (url, init={}) => {
  const path = new URL(url).pathname;
  if (path === '/api/auth/login') {
    const data = {accessToken: 'platform-synthetic-only', user: {}, ...fields};
    return new Response(JSON.stringify(envelope ? {data} : data));
  }
  assert.equal(path, '/api/auth/profile');
  headers.push(new Headers(init.headers).get('Authorization'));
  return new Response(JSON.stringify({customer_id: 9}));
};
const calls = [];
const bridge = { startCapture: async (...args) => { calls.push(args); return {cancelled:true}; } };
globalThis.__guidanceFixture = { bridge, platform: 'android' };
const capacitor = 'export const Capacitor={getPlatform:()=>globalThis.__guidanceFixture.platform,' +
  'isNativePlatform:()=>true,isPluginAvailable:()=>true};export const registerPlugin=()=>globalThis.__guidanceFixture.bridge;';
const source = stripTypeScriptTypes(await readFile(new URL('../apps/mobile/src/guidedCapture.ts', import.meta.url), 'utf8'), {mode:'strip'})
  .replace('"@capacitor/core"', JSON.stringify('data:text/javascript;base64,' + Buffer.from(capacitor).toString('base64')));
const capture = await import('data:text/javascript;base64,' + Buffer.from(source).toString('base64'));
const sessionSource = stripTypeScriptTypes(await readFile(new URL('../apps/mobile/src/platformSession.ts', import.meta.url), 'utf8'), {mode:'strip'});
const {platformSessionForStorage} = await import('data:text/javascript;base64,' + Buffer.from(sessionSource).toString('base64'));
for (const wrapped of [false, true]) {
  envelope = wrapped;
  const session = await api.login('https://platform.example.invalid/api', 'user', 'TEST_ONLY');
  assert.equal(session.token, 'platform-synthetic-only');
  assert(!('niantic' in session));
  const saved = platformSessionForStorage({...session, ...fields, extraCredential: 'extra-synthetic-only',
    refreshToken: 'refresh-synthetic-only', canUpdateFiles: true, canDeleteFiles: false});
  assert(!('niantic' in saved));
  assert(!JSON.stringify(saved).includes('sdk-synthetic-only'));
  assert(!('extraCredential' in saved));
  assert.equal(saved.refreshToken, 'refresh-synthetic-only');
  assert.equal(saved.customerId, 9);
  assert.equal(saved.platformApiMode, 'platform');
  assert.equal(saved.canUpdateFiles, true);
  assert.equal(saved.canDeleteFiles, false);
  await capture.startGuidedCapture();
}
assert.deepEqual(calls, [[], []]);
assert(headers.every(value => value === 'Bearer platform-synthetic-only'));
assert(!capture.configurePlatformGuidance && !capture.clearPlatformGuidance);
console.log('PASS: both login envelopes ignore legacy SDK tokens; native capture receives no credentials');
