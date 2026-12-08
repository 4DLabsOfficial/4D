import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";
const data = source => "data:text/javascript;base64," + Buffer.from(source).toString("base64");
globalThis.rerunCacheCalls = [];
const bridge = data(`export const Capacitor={isNativePlatform:()=>true,isPluginAvailable:()=>true,convertFileSrc:path=>path};
  export const registerPlugin=()=>({addListener:async()=>({remove:async()=>{}}),cancelModel:async()=>{},
    prepareModel:async options=>{globalThis.rerunCacheCalls.push(options.cacheKey);return {path:'fixture://'+options.cacheKey}},
    thumbnail:async options=>{globalThis.rerunCacheCalls.push(options.cacheKey);return {dataUrl:'data:image/png;base64,MOCK'}}});`);
const api = data(`export const getFileDownload=async()=>({url:'https://storage.invalid/model.sog'});export const platformUrl=()=>'';`);
const source = stripTypeScriptTypes(await readFile(new URL("../apps/mobile/src/cloudMedia.ts", import.meta.url), "utf8"), { mode: "strip" })
  .replaceAll('"@capacitor/core"', JSON.stringify(bridge)).replaceAll('"./api"', JSON.stringify(api));
const { requestCloudModel, requestCloudThumbnail } = await import(data(source));
const session = { token: "FIXTURE" };
const file = { file_id: 10, size_bytes: 1000, kind: "mobile_sog" };
const options = revision => ({ signal: new AbortController().signal, refresh: false, onProgress: () => {}, revision });
for (const revision of [300, 301]) await requestCloudModel(session, file, options(revision));
assert.notEqual(rerunCacheCalls[0], rerunCacheCalls[1], "Replaced files cannot reuse the old job's model cache");
assert(rerunCacheCalls[1].endsWith("-job-301"));
await requestCloudModel(session, file, options(undefined));
assert.equal(rerunCacheCalls[2], "file-10-1000-no-md5", "Legacy calls retain their cache format");
await requestCloudThumbnail(session, { ...file, kind: "preview_video" }, 300);
await requestCloudThumbnail(session, { ...file, kind: "preview_video" }, 301);
assert.notEqual(rerunCacheCalls[3], rerunCacheCalls[4]);
console.log(JSON.stringify({ result: "PASS", replaced_file_id_and_size_unchanged: true,
  model_and_thumbnail_cache_isolated_by_processing_job: true, actual_native_downloads: 0 }));
