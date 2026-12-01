import assert from "node:assert/strict";
import { readFile, readdir } from "node:fs/promises";
import { resolve, dirname, sep } from "node:path";
import { fileURLToPath } from "node:url";

const root = fileURLToPath(new URL("../", import.meta.url));
const sourceRoot = resolve(root, "apps/mobile/src");
let checked = 0;
for (const relative of await readdir(sourceRoot, { recursive: true })) {
  if (!/\.(?:ts|tsx)$/.test(relative)) continue;
  const path = resolve(sourceRoot, relative);
  const source = await readFile(path, "utf8");
  for (const match of source.matchAll(/(?:from\s*|import\s*\()(["'])(\.[^"']+)\1/g)) {
    const imported = resolve(dirname(path), match[2]);
    assert(imported.startsWith(sourceRoot + sep), `Cloud source depends on another app: ${relative} -> ${match[2]}`);
    checked++;
  }
}
// Existing local metrics remain unchanged. Cloud has its own versioned timing
// details; compare the shared result presentation, not its Cloud-only controls.
// Cloud-only source bundles on the Mac must still be supported.
let parity = 0;
for (const relative of ["imageArchive.ts", "components/JobProgress.tsx", "components/ReconstructionSummary.tsx"]) {
  let local;
  try { local = await readFile(resolve(root, "apps/mobile-local/src", relative), "utf8"); }
  catch (error) { if (error.code !== "ENOENT") throw error; continue; }
  const cloud = await readFile(resolve(sourceRoot, relative), "utf8");
  if (relative === "components/ReconstructionSummary.tsx") {
    const metrics = source => source.slice(source.indexOf("export function ReconstructionSummary("));
    const duration = source => source.match(/export function formatDuration[\s\S]*?\n}/)?.[0];
    assert(metrics(cloud).startsWith("export function ReconstructionSummary("));
    assert.equal(metrics(cloud), metrics(local), "Shared reconstruction metrics changed");
    assert(duration(cloud));
    assert.equal(duration(cloud), duration(local), "Shared duration formatting changed");
  } else assert.equal(cloud, local, `Presentation changed: ${relative}`);
  parity++;
}
const script = await readFile(resolve(root, "scripts/verify_ios_cloud_macos.sh"), "utf8");
assert(!script.includes("apps/mobile-local"));
assert(script.includes("CODE_SIGNING_ALLOWED=NO"));
assert(script.includes("--cloud-only"));
const config = JSON.parse(await readFile(resolve(root, "apps/mobile/ios/App/App/capacitor.config.json"), "utf8"));
assert.equal(config.appId, "com.guanzhen.splatcapture.cloud");
assert.equal(config.server?.url, undefined);
console.log(JSON.stringify({ result: "PASS", cloud_only: true, relative_imports: checked, identical_presentations: parity,
  local_app_builds: 0, platform_writes: 0, device_signing_verified: false }));
