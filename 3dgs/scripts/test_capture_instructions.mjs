// Offline copy/wiring regression. Does not record, log in or submit jobs.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
const read = path => readFile(new URL("../" + path, import.meta.url), "utf8");
const cloud = await read("apps/mobile/src/components/CaptureInstructions.tsx");
const local = await read("apps/mobile-local/src/components/CaptureInstructions.tsx");
assert.equal(cloud.split("export const CAPTURE_GUIDE_LABELS")[0].trim(),
  local.split("const WALL_GUIDE_STEPS")[0].trim(),
  "Cloud and Local must share the standard capture copy");
const wallSteps = source => source.match(/const WALL_GUIDE_STEPS = \[([\s\S]*?)\n\];/)?.[1];
assert(wallSteps(cloud));
assert.equal(wallSteps(cloud), wallSteps(local), "Both clients must share the wall-sweep copy");
assert(cloud.includes("Sweep Up and Down") && cloud.includes("Scan Along the Walls"));
assert(!local.includes("CAPTURE_GUIDE_LABELS"), "The experimental picker must remain Cloud-only");
assert.equal(await read("apps/mobile/src/components/CaptureInstructions.css"), await read("apps/mobile-local/src/components/CaptureInstructions.css"));
const kotlinBase = "apps/android-guidance/src/main/java/com/guanzhen/splatcapture/guidance/";
const swiftBase = "apps/ios-native/ios/Sources/SplatCaptureNative/";
const kotlin = await read(kotlinBase + "RoomGuideInstructions.kt");
const swift = await read(swiftBase + "RoomCaptureInstructions.swift");
const arrayValues = (source, name) => {
  const block = source.match(new RegExp(`\\b${name}\\s*=\\s*(?:listOf\\(|\\[)([\\s\\S]*?)^\\s*[)\\]]`, "m"));
  assert(block, `Missing native ${name} array`);
  return [...block[1].matchAll(/"(?:\\.|[^"\\])*"/g)].map(m => JSON.parse(m[0]));
};
const standard = cloud.match(/export const CAPTURE_STEPS = \[([\s\S]*?)\n\];/)?.[1];
assert(standard);
assert.deepEqual([...standard.matchAll(/title:\s*"([^"]+)"/g)].map(m => m[1]),
  ["Pan in place", "Eye-level pass", "High pass", "Low pass", "Detail pass"]);
for (const [field, pattern] of [["instruction", /instruction:\s*("(?:\\.|[^"\\])*")/g], ["detail", /detail:\s*("(?:\\.|[^"\\])*")/g]]) {
  const values = [...standard.matchAll(pattern)].map(m => JSON.parse(m[1]));
  assert.equal(values.length, 5, field);
  const array = field === "instruction" ? "hints" : "details";
  assert.deepEqual(arrayValues(kotlin, array), values, "Android " + field);
  assert.deepEqual(arrayValues(swift, array), values, "iOS " + field);
}
for (const text of [cloud, kotlin, swift]) {
  for (const required of ["chest height", "down about 45", "knee height", "up about 45", "doorway", "do not prove complete surface coverage"])
    assert(text.includes(required), required);
  assert(!text.includes("The waist.") && !text.includes("Three phases"));
}
const androidHUD = await read(kotlinBase + "RoomGuideHud.kt");
assert(androidHUD.includes("else RoomGuideInstructions.helpText"));
assert(androidHUD.includes("RoomGuideInstructions.preparation"));
const controller = await read(swiftBase + "GuidedCaptureController.swift");
assert(controller.includes("roomWorkflow.wallGuide ? RoomWallGuideCopy.help : RoomCaptureInstructions.helpText"));
assert((await read(swiftBase + "RoomCaptureWorkflow.swift")).includes("RoomCaptureInstructions.hints[rawValue]"));
assert((await read(swiftBase + "RoomCaptureWorkflow.swift")).includes('case .detail: return "Detail pass"'));
assert((await read(kotlinBase + "RoomGuideWorkflow.kt")).includes("LOW(\"Low pass\", RoomGuideInstructions.hints[3])"));
assert((await read(kotlinBase + "RoomGuideWorkflow.kt")).includes('DETAIL("Detail pass", RoomGuideInstructions.hints[4])'));
for (const app of ["mobile", "mobile-local"]) {
  const entry = await read(`apps/${app}/src/App.tsx`);
  assert(entry.includes("<CaptureInstructions"));
  assert(!entry.includes("Three phases") && !entry.includes("Effective coverage of areas"));
}
assert((await read("apps/mobile/src/App.tsx")).includes("wallGuide={nativeFrameStageAvailable()}"));
assert(cloud.includes("recapture ? RECAPTURE_INSTRUCTIONS") && cloud.includes("View the five capture steps"));
assert(cloud.includes("Keep old and new views overlapping") && cloud.includes("Wide-area coverage"));
const androidWallCopy = await read("apps/android-guidance/src/main/res/values/room_wall_guide.xml");
const iosWallCopy = await read(swiftBase + "RoomWallGuideCopy.swift");
for (const text of ["Pan in place", "Wide-area coverage", "Detail pass", "In position", "Move sideways a short distance."]) {
  assert(androidWallCopy.includes(text) && iosWallCopy.includes(text), text);
}
console.log(JSON.stringify({result:"PASS", native_platforms:2, clients:2, stage_pairs:5, recapture_help:true,
  recording_started:false, platform_requests:0, tracking_thresholds_changed:false}));
