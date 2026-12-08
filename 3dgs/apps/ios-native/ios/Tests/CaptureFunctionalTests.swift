import XCTest
import UIKit
import AVFoundation
import simd
@testable import SplatCaptureNative

@MainActor
final class CaptureFunctionalTests: XCTestCase {
    func testMovementInstructionFollowsOrbitDirection() {
        let guidance = CaptureGuidance()
        guidance.selectTarget(id: UUID(), position: .zero)
        guidance.observe(position: SIMD3(0, 0, 1), timestamp: 0, valid: true, recording: true, targetVisible: true)
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(0, 0, 1)).instruction.contains("Right"))
        guidance.observe(position: SIMD3(-0.3, 0, 0.95), timestamp: 1, valid: true, recording: true, targetVisible: true)
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(-0.3, 0, 0.95)).instruction.contains("Left"))
    }

    func testDistanceAndHeightInstructionsAreNotFakeCoverage() {
        let guidance = CaptureGuidance()
        guidance.selectTarget(id: UUID(), position: .zero)
        for index in 0..<24 {
            let angle = Float(index) * Float.pi / 12
            guidance.observe(position: SIMD3(sin(angle), 0, cos(angle)), timestamp: Double(index), valid: true, recording: true, targetVisible: true)
        }
        let before = guidance.snapshot(cameraPosition: SIMD3(0, 0, 1)).capturedDirections
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(0, 0, 0.3)).instruction.contains("Back"))
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(0, 0, 0.3)).importantInstruction)
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(0, 0, 2)).instruction.contains("Come closer."))
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(0, 0, 2)).importantInstruction)
        XCTAssertTrue(guidance.snapshot(cameraPosition: SIMD3(0, 0, 1)).instruction.contains("Airlock."))
        XCTAssertFalse(guidance.snapshot(cameraPosition: SIMD3(0, 0, 1)).importantInstruction)
        XCTAssertEqual(guidance.snapshot(cameraPosition: SIMD3(0, 0, 1)).capturedDirections, before)
    }

    func testAnchorRotationCorrectionKeepsCapturedDirectionAttached() {
        let guidance = CaptureGuidance()
        let id = UUID()
        guidance.selectTarget(id: id, position: .zero)
        guidance.observe(position: SIMD3(0, 0, 1), timestamp: 1, valid: true, recording: true, targetVisible: true)
        let rotation = simd_float3x3(simd_quatf(angle: .pi / 2, axis: SIMD3(0, 1, 0)))
        guidance.updateTarget(id: id, position: SIMD3(1, 0, 0), orientation: rotation)
        let snapshot = guidance.snapshot(cameraPosition: SIMD3(2, 0, 0))
        XCTAssertEqual(snapshot.capturedDirections, 1)
        XCTAssertTrue(snapshot.dots.contains { $0.current && $0.captured })
        guidance.resetMotionHistory()
        XCTAssertTrue(guidance.observe(position: SIMD3(2, 0, 0), timestamp: 2, valid: true, recording: true, targetVisible: true))
        XCTAssertEqual(guidance.snapshot(cameraPosition: SIMD3(2, 0, 0)).capturedDirections, 1)
    }

    func testNestedPausesMustAllClearAndDoNotCountTowardDuration() {
        var timeline = CaptureTimeline()
        timeline.encoded(sourceTime: 100, presentation: 100)
        timeline.encoded(sourceTime: 101, presentation: 101)
        timeline.pause(.confirmation)
        timeline.observeSource(110)
        timeline.pause(.interruption)
        timeline.resume(.confirmation, at: 115)
        XCTAssertNil(timeline.presentation(for: 116))
        timeline.resume(.interruption, at: 121)
        XCTAssertNil(timeline.presentation(for: 121), "Do not encode duplicate PTS at the resume boundary")
        let timestamp = timeline.presentation(for: 122)!
        XCTAssertEqual(timestamp, 102, accuracy: 0.0001)
        timeline.encoded(sourceTime: 122, presentation: timestamp)
        XCTAssertEqual(timeline.duration, 2, accuracy: 0.0001)
    }

    func testTimelineRejectsBadOrDuplicateTimestamps() {
        var timeline = CaptureTimeline()
        XCTAssertNil(timeline.presentation(for: .nan))
        timeline.encoded(sourceTime: 5, presentation: 5)
        XCTAssertNil(timeline.presentation(for: 5))
        XCTAssertNil(timeline.presentation(for: 4))
        timeline.pause(.inactive)
        timeline.resume(.inactive, at: .infinity)
        XCTAssertTrue(timeline.isPaused)
        timeline.resume(.inactive, at: 10)
        XCTAssertEqual(timeline.presentation(for: 11), 6)
    }

    func testPausedTimerDoesNotPretendToRecord() {
        let hud = CaptureHUDView(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        hud.setRecording(true, elapsed: 12, paused: true)
        XCTAssertEqual(hud.timer.attributedText?.string, "Ⅱ  00:00:12")
        hud.setRecording(true, elapsed: 12.5)
        XCTAssertEqual(hud.timer.attributedText?.string, "●  00:00:12")
    }

    func testRealMP4PauseResumeHasNoThirtySecondFreeze() async throws {
        // Synthetic pixel buffers verify media timestamps, not AR camera quality.
        let output = try NativeFiles.newCapture(extension: "mp4")
        defer { try? FileManager.default.removeItem(at: output) }
        let writer = try AVAssetWriter(outputURL: output, fileType: .mp4)
        let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
            AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: 64, AVVideoHeightKey: 64
        ])
        writer.add(input)
        let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: nil)
        XCTAssertTrue(writer.startWriting())
        writer.startSession(atSourceTime: CMTime(seconds: 100, preferredTimescale: 600))
        var timeline = CaptureTimeline()
        for index in 0..<60 {
            if index == 30 {
                timeline.pause(.review)
                let pausedAt = timeline.latestSource
                timeline.observeSource(pausedAt + 10)
                XCTAssertNil(timeline.presentation(for: pausedAt + 10))
                timeline.resume(.review, at: pausedAt + 30)
            }
            let source = 100 + Double(index) / 30 + (index >= 30 ? 30 : 0)
            let presentation = try XCTUnwrap(timeline.presentation(for: source))
            let deadline = Date().addingTimeInterval(5)
            while !input.isReadyForMoreMediaData, writer.status == .writing, Date() < deadline {
                try await Task.sleep(nanoseconds: 5_000_000)
            }
            XCTAssertTrue(input.isReadyForMoreMediaData)
            var optional: CVPixelBuffer?
            XCTAssertEqual(CVPixelBufferCreate(kCFAllocatorDefault, 64, 64, kCVPixelFormatType_32BGRA, nil, &optional), kCVReturnSuccess)
            let buffer = try XCTUnwrap(optional)
            CVPixelBufferLockBaseAddress(buffer, [])
            memset(CVPixelBufferGetBaseAddress(buffer), Int32(index * 3), CVPixelBufferGetBytesPerRow(buffer) * 64)
            CVPixelBufferUnlockBaseAddress(buffer, [])
            XCTAssertTrue(adaptor.append(buffer, withPresentationTime: CMTime(seconds: presentation, preferredTimescale: 600)))
            timeline.encoded(sourceTime: source, presentation: presentation)
        }
        input.markAsFinished()
        await writer.finishWriting()
        XCTAssertEqual(writer.status, .completed, writer.error?.localizedDescription ?? "")
        let duration = try await AVURLAsset(url: output).load(.duration)
        XCTAssertEqual(duration.seconds, 2, accuracy: 0.1)
        let attachment = XCTAttachment(data: try Data(contentsOf: output), uniformTypeIdentifier: "public.mpeg-4")
        attachment.name = "Synthetic MP4 pause-resume - not phone footage"
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
