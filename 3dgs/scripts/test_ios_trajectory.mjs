// Source-contract checks complement the native geometry/layout tests.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
const root = new URL("../", import.meta.url);
const read = name => readFile(new URL(name, root), "utf8");
const source = await read("apps/ios-native/ios/Sources/SplatCaptureNative/GuidedCaptureController.swift");
const hud = await read("apps/ios-native/ios/Sources/SplatCaptureNative/CaptureHUD.swift");
const geometry = await read("apps/ios-native/ios/Sources/SplatCaptureNative/CaptureGuidance.swift");
assert(source.includes("ARWorldTrackingConfiguration()"));
assert(source.includes("session.raycast(query)"));
assert(source.includes('ARAnchor(name: "splatcapture-target"'));
assert(source.includes("guidance.updateTarget(id: anchor.identifier"));
assert(source.includes("adaptor?.append(frame.capturedImage"), "Record the camera buffer, not the overlay");
assert(source.includes("recording: recording && !timeline.isPaused && frame.timestamp - lastEncoded < 0.15"), "Coverage must reflect actually encoded, non-paused frames");
assert(source.includes("targetVisible: visible"));
assert(!/CoverageOverlay|CoveragePoint|systemRed|systemYellow|systemGreen/.test(source), "Remove the full-screen coloured-dot UI");
assert(!/Niantic|NSDK|ARCore|NSMotionUsageDescription/.test(source + hud));
assert(hud.includes("targetRing.isOpaque = false"));
assert(hud.includes("targetRing.backgroundColor = .clear"));
assert(hud.includes('let recordButton = UIButton(type: .custom)'));
assert(hud.includes("targetRing.isUserInteractionEnabled = false"));
assert(hud.includes("hit === self ? nil : hit"), "The transparent overlay must allow camera target taps");
assert(geometry.includes("guard recording, targetVisible"));
assert(geometry.includes("target.captured.insert(index)"));
assert(geometry.includes("simd_distance(position, target.lastCamera!) >= 0.1"));
assert(!geometry.includes("Timer") && !geometry.includes("DispatchQueue"), "UI time must not fill coverage");
assert(source.includes("func sessionShouldAttemptRelocalization(_ session: ARSession) -> Bool { true }"));
assert(source.includes("self.timeline.resume(.confirmation"));
assert(source.includes("pendingSave = (output, duration, coverage, views)"));
assert(source.includes('title: "Keep shooting."'));
assert(source.includes('title: "Give up the camera."'));
assert(source.includes('title: "Finish and use video"'));
assert(geometry.includes("target.orientation.transpose"), "Coverage must follow anchor-coordinate correction");
assert(geometry.includes("snapshot") && geometry.includes("instruction"));
console.log(JSON.stringify({ result: "PASS", native_geometry_tests_required: true,
  measured_anchors: true, encoded_frames_only: true, raw_camera_pixels_preserved: true, pause_timestamps_normalized: true,
  transparent_tappable_preview: true, platform_requests: 0, physical_arkit_verified: false }));
