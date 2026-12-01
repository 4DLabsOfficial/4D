import XCTest
import UIKit
import simd
@testable import SplatCaptureNative

@MainActor
final class IndoorCaptureTests: XCTestCase {
    private func camera(_ x: Float = 0, _ z: Float = 0) -> simd_float4x4 {
        var result = matrix_identity_float4x4
        result.columns.3 = SIMD4(x, 0, z, 1)
        return result
    }

    func testPreviewAndPureRotationCannotMarkRegionCaptured() {
        let guide = IndoorCaptureGuidance()
        guide.setReference(matrix_identity_float4x4)
        let point = SIMD3<Float>(0, 0, -2)
        guide.observe(points: [point], camera: camera(), timestamp: 1, valid: true, recording: false)
        XCTAssertEqual(guide.snapshot(camera: camera()).patches.first?.state, .observed)
        for index in 2...15 {
            var rotated = simd_float4x4(simd_quatf(angle: Float(index) * 0.05, axis: SIMD3(0, 1, 0)))
            rotated.columns.3 = SIMD4(0, 0, 0, 1)
            guide.observe(points: [point, point], camera: rotated, timestamp: Double(index), valid: true, recording: true)
        }
        XCTAssertEqual(guide.snapshot(camera: camera()).captured, 0)
        XCTAssertEqual(guide.snapshot(camera: camera()).patches.first?.state, .needsView)
        XCTAssertEqual(guide.effectiveViews, 1)
    }

    func testSidewaysRecordedBaselineAddsMultiViewNotRadialMotion() {
        let guide = IndoorCaptureGuidance()
        guide.setReference(matrix_identity_float4x4)
        let point = SIMD3<Float>(0, 0, -2)
        guide.observe(points: [point], camera: camera(), timestamp: 1, valid: true, recording: true)
        guide.observe(points: [point], camera: camera(0, 0.4), timestamp: 2, valid: true, recording: true)
        XCTAssertEqual(guide.snapshot(camera: camera()).captured, 0)
        guide.observe(points: [point], camera: camera(0.6, 0.4), timestamp: 3, valid: true, recording: true)
        XCTAssertEqual(guide.snapshot(camera: camera()).captured, 1)
    }

    func testChangingRegionsAndReturningPreservesRoomMap() {
        let guide = IndoorCaptureGuidance()
        guide.setReference(matrix_identity_float4x4)
        let first = SIMD3<Float>(0, 0, -2), second = SIMD3<Float>(3, 0, -2)
        guide.observe(points: [first], camera: camera(), timestamp: 1, valid: true, recording: true)
        guide.observe(points: [first], camera: camera(0.5), timestamp: 2, valid: true, recording: true)
        guide.resetMotionHistory()
        guide.observe(points: [second], camera: camera(3), timestamp: 10, valid: true, recording: true)
        let snapshot = guide.snapshot(camera: camera(3))
        XCTAssertEqual(snapshot.patches.count, 2)
        XCTAssertEqual(snapshot.captured, 1)
        guide.resetMotionHistory()
        guide.observe(points: [first], camera: camera(), timestamp: 20, valid: true, recording: false)
        XCTAssertEqual(guide.snapshot(camera: camera()).captured, 1)
        XCTAssertEqual(guide.snapshot(camera: camera()).patches.count, 2)
    }

    func testBadTrackingFastMovementAndPausedFramesDoNotPaintCoverage() {
        let guide = IndoorCaptureGuidance()
        guide.setReference(matrix_identity_float4x4)
        let point = SIMD3<Float>(0, 0, -2)
        guide.observe(points: [point], camera: camera(), timestamp: 1, valid: true, recording: true)
        XCTAssertFalse(guide.observe(points: [point], camera: camera(0.5), timestamp: 1.1, valid: true, recording: true))
        guide.observe(points: [point], camera: camera(0.5), timestamp: 2, valid: false, recording: true)
        guide.observe(points: [point], camera: camera(0.5), timestamp: 3, valid: true, recording: false)
        XCTAssertEqual(guide.snapshot(camera: camera()).captured, 0)
    }

    func testMapFollowsRelocalizedReferenceWithoutLosingRegions() {
        let guide = IndoorCaptureGuidance()
        guide.setReference(matrix_identity_float4x4)
        let point = SIMD3<Float>(0, 0, -2)
        guide.observe(points: [point], camera: camera(), timestamp: 1, valid: true, recording: true)
        var relocated = simd_float4x4(simd_quatf(angle: .pi / 2, axis: SIMD3(0, 1, 0)))
        relocated.columns.3 = SIMD4(5, 0, 3, 1)
        guide.setReference(relocated)
        let world = guide.worldPosition(point)
        guide.observe(points: [world], camera: relocated * camera(0.5), timestamp: 2, valid: true, recording: true)
        let snapshot = guide.snapshot(camera: relocated * camera(0.5))
        XCTAssertEqual(snapshot.patches.count, 1)
        XCTAssertEqual(snapshot.captured, 1)
        XCTAssertEqual(snapshot.camera.x, 0.5, accuracy: 0.001)
    }

    func testNoImaginaryRegionsAndResetStartsSeparateMap() {
        let guide = IndoorCaptureGuidance()
        guide.setReference(simd_float4x4(columns: (.zero, .zero, .zero, .zero)))
        guide.observe(points: [SIMD3(0, 0, -2)], camera: camera(), timestamp: 1, valid: true, recording: true)
        XCTAssertTrue(guide.snapshot(camera: camera()).patches.isEmpty)
        guide.setReference(matrix_identity_float4x4)
        guide.observe(points: [SIMD3(.nan, 0, -2), SIMD3(0, 0, -20)], camera: camera(), timestamp: 2, valid: true, recording: true)
        XCTAssertTrue(guide.snapshot(camera: camera()).patches.isEmpty)
        guide.observe(points: [SIMD3(0, 0, -2)], camera: camera(), timestamp: 3, valid: true, recording: true)
        guide.reset()
        XCTAssertTrue(guide.snapshot(camera: camera()).patches.isEmpty)
        XCTAssertEqual(guide.effectiveViews, 0)
    }

    func testIndoorHUDReplacesObjectControlsAndKeepsCameraTapsTransparent() {
        for size in [CGSize(width: 320, height: 568), CGSize(width: 390, height: 844)] {
            let hud = CaptureHUDView(frame: CGRect(origin: .zero, size: size))
            hud.configureIndoorScene()
            hud.layoutIfNeeded()
            XCTAssertTrue(hud.targetRing.isHidden)
            XCTAssertTrue(hud.trajectory.isHidden)
            XCTAssertFalse(hud.indoorMap.isHidden)
            XCTAssertFalse(hud.indoorOverlay.isHidden)
            XCTAssertFalse(hud.indoorOverlay.isOpaque)
            XCTAssertNil(hud.hitTest(CGPoint(x: size.width / 2, y: size.height / 2), with: nil))
            XCTAssertTrue(hud.bounds.contains(hud.recordButton.frame))
            XCTAssertFalse(hud.recordButton.frame.intersects(hud.ballPanel.frame))
        }
    }

    func testIndoorMapPreviewAttachment() {
        let canvas = UIView(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        canvas.backgroundColor = UIColor(red: 0.15, green: 0.19, blue: 0.22, alpha: 1)
        let hud = CaptureHUDView(frame: canvas.bounds)
        hud.configureIndoorScene()
        canvas.addSubview(hud)
        let guide = IndoorCaptureGuidance()
        guide.setReference(matrix_identity_float4x4)
        let points: [SIMD3<Float>] = [SIMD3(-1, 0, -2), SIMD3(0, 0, -2), SIMD3(1, 0, -2)]
        guide.observe(points: points, camera: camera(), timestamp: 1, valid: true, recording: true)
        guide.observe(points: [points[0], points[1]], camera: camera(0.7), timestamp: 2, valid: true, recording: true)
        hud.indoorMap.snapshot = guide.snapshot(camera: camera(0.7))
        hud.indoorOverlay.patches = [IndoorScreenPatch(point: CGPoint(x: 80, y: 300), state: .captured, suggested: false),
                                    IndoorScreenPatch(point: CGPoint(x: 200, y: 350), state: .needsView, suggested: true)]
        hud.indoorSummary.text = "Cyan is in. · Orange complementary."
        hud.hint.text = ""
        hud.setRecording(true, elapsed: 20)
        canvas.layoutIfNeeded(); hud.layoutIfNeeded()
        let image = UIGraphicsImageRenderer(size: canvas.bounds.size).image { canvas.layer.render(in: $0.cgContext) }
        let attachment = XCTAttachment(image: image)
        attachment.name = "Indoor UI mock background - not phone footage"
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
