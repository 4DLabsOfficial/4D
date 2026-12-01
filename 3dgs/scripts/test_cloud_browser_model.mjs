#!/usr/bin/env node
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";
const data = source => "data:text/javascript;base64," + Buffer.from(source).toString("base64");
const mock = data("export const Capacitor={isNativePlatform:()=>false}; export const registerPlugin=()=>({});");
const api = data("export const getFileDownload=()=>{throw new Error('Browser must not fetch a direct OBS ticket')}; export const platformUrl=(base,path)=>base+path;");
const source = stripTypeScriptTypes(await readFile(new URL("../apps/mobile/src/cloudMedia.ts", import.meta.url), "utf8"), {mode:"strip"})
  .replaceAll('"@capacitor/core"', JSON.stringify(mock)).replaceAll('"./api"', JSON.stringify(api));
const { requestCloudModel } = await import(data(source));
const originalFetch = globalThis.fetch;
const originalWindow = globalThis.window;
globalThis.window = {location:{href:"http://127.0.0.1:4175/app/", origin:"http://127.0.0.1:4175"}};
const session = {platformBaseUrl:"./platform-api", token:"USER_MOCK_ONLY"};
const file = {file_id:45, size_bytes:8};
const options = () => ({signal:new AbortController().signal, refresh:false, onProgress:()=>{}});
try {
  const calls = [], progress = [];
  globalThis.fetch = async (url, init) => {
    calls.push({url:String(url), init});
    return new Response(new ReadableStream({start(controller){controller.enqueue(new Uint8Array([1,2,3,4])); controller.enqueue(new Uint8Array([5,6,7,8])); controller.close();}}), {headers:{"Content-Length":"8"}});
  };
  const url = await requestCloudModel(session,file,{...options(),onProgress:event=>progress.push(event)});
  assert(url.startsWith("blob:"));
  assert.equal(calls[0].url,"http://127.0.0.1:4175/app/platform-api/api/files/45/content");
  assert.equal(calls[0].init.headers.Authorization,"Bearer USER_MOCK_ONLY");
  assert.equal(calls[0].init.cache,"no-store");
  assert.deepEqual(progress.map(row=>row.percent),[50,100,100]);
  assert.deepEqual([...new Uint8Array(await (await originalFetch(url)).arrayBuffer())],[1,2,3,4,5,6,7,8]);
  URL.revokeObjectURL(url);
  await assert.rejects(requestCloudModel({...session,platformBaseUrl:"https://untrusted.invalid"},file,options()),/cloud web portal/);
  await assert.rejects(requestCloudModel(session,{...file,file_id:0},options()),/Model file number invalid/);
  for (const [status, message] of [[401,/Login expired/],[403,/does not have access/],[404,/does not exist/],[502,/not available for the time being/]]) {
    globalThis.fetch = async()=>new Response("",{status});
    await assert.rejects(requestCloudModel(session,file,options()),message);
  }
  globalThis.fetch=async()=>new Response(new Uint8Array([1,2,3]));
  await assert.rejects(requestCloudModel(session,file,options()),/download is incomplete/);
  globalThis.fetch=async()=>new Response(new Uint8Array(9));
  await assert.rejects(requestCloudModel(session,file,options()),/does not match size/);
  const controller=new AbortController(); let cancelled=false;
  globalThis.fetch=async()=>new Response(new ReadableStream({start(reader){reader.enqueue(new Uint8Array([1]));},cancel(){cancelled=true;}}));
  await assert.rejects(requestCloudModel(session,file,{signal:controller.signal,refresh:false,onProgress:()=>controller.abort()}),/abort/i);
  assert(cancelled);
  console.log("Browser model: same-origin auth, real byte progress, Blob contents, permissions, size validation and cancellation PASS");
} finally { globalThis.fetch=originalFetch; globalThis.window=originalWindow; }
