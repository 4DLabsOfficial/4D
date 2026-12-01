// Exercise the real installed Capacitor 8 bridge's body conversion in isolation.
// FileReader is emulated; this is not a physical-phone integration test.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import vm from "node:vm";
const source = await readFile(new URL("../apps/mobile/node_modules/@capacitor/android/capacitor/src/main/assets/native-bridge.js", import.meta.url), "utf8");
const start = source.indexOf("const readFileAsBase64 =");
const end = source.indexOf("const CAPACITOR_HTTP_INTERCEPTOR =");
assert(start > 0 && end > start);
class Reader {
  async readAsBinaryString(file) {
    try { this.result = Buffer.from(await file.arrayBuffer()).toString("binary"); this.onloadend(); }
    catch (error) { this.onerror(error); }
  }
}
const sandbox = { File, Blob, FormData, URLSearchParams, ReadableStream, Uint8Array, TextDecoder, FileReader: Reader, btoa: value => Buffer.from(value, "binary").toString("base64") };
vm.runInNewContext(source.slice(start, end) + ";globalThis.convertBody=convertBody;", sandbox);
const raw = new Uint8Array([0, 1, 255, 128, 200, 13, 10, 254]);
const chunk = new File([raw], "chunk.bin", { type: "application/octet-stream" });
const result = await sandbox.convertBody(chunk, "application/octet-stream");
assert.equal(result.type, "file");
assert.deepEqual(Buffer.from(result.data, "base64"), Buffer.from(raw));
const unsupported = await sandbox.convertBody(new Blob([raw]), "application/octet-stream");
assert.equal(unsupported.type, "json", "Track why plain Blob is forbidden for this bridge");
console.log(JSON.stringify({ passed: true, actual_installed_capacitor_body_converter: true, all_binary_bytes_preserved: true, physical_phone_verified: false }));
