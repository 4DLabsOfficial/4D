import { readFile } from "node:fs/promises";
import { stripTypeScriptTypes } from "node:module";

// Compile the production client in memory; never store login credentials or
// generated tokens in a fixture, build artifact, or temporary source file.
async function cloudApiUrl() {
  const compile = (source) => stripTypeScriptTypes(source, { mode: "strip" });
  const dataUrl = (source) => "data:text/javascript;base64," + Buffer.from(source).toString("base64");
  const compat = compile(await readFile(new URL("../apps/mobile/src/platformCompat.ts", import.meta.url), "utf8"));
  const api = compile(await readFile(new URL("../apps/mobile/src/api.ts", import.meta.url), "utf8"))
    .replace(/(["'])\.\/platformCompat\1/g, JSON.stringify(dataUrl(compat)));
  return dataUrl(api);
}

export async function loadCloudApi() {
  return import(await cloudApiUrl());
}

// Browser upload implementation in Node, with an explicitly unsupported native
// bridge. Exercises the actual upload code without a phone or cloud writes.
export async function loadCloudUpload() {
  const bridge = "data:text/javascript," + encodeURIComponent(
    "export function hashNativeCapture(){throw new Error('Native bridge not mocked')};" +
    "export function pauseNativeUpload(){throw new Error('Native bridge not mocked')};" +
    "export function uploadNativeCaptureMultipart(){throw new Error('Native bridge not mocked')};",
  );
  const source = stripTypeScriptTypes(await readFile(new URL("../apps/mobile/src/upload.ts", import.meta.url), "utf8"), {mode: "strip"})
    .replace(/(["'])\.\/api\1/g, JSON.stringify(await cloudApiUrl()))
    .replace(/(["'])\.\/guidedCapture\1/g, JSON.stringify(bridge))
    .replace(/(["'])spark-md5\1/g, JSON.stringify(new URL("../apps/mobile/node_modules/spark-md5/spark-md5.js", import.meta.url).href))
    .replace("import.meta.env.VITE_MULTIPART_PART_SIZE_BYTES", "undefined");
  return import("data:text/javascript;base64," + Buffer.from(source).toString("base64"));
}
