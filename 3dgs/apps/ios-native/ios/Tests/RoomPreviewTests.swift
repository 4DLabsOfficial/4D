import XCTest
import simd
@testable import SplatCaptureNative

final class RoomPreviewTests: XCTestCase {
    private func frame(_ timestamp: Double) -> RoomMetricFrame {
        let w = 336, h = 252
        let rgb = (0..<(w * h)).map { i -> SIMD4<Float> in
            let gray = Float(55 + (i / w + (i % w) / 3) % 160) / 255
            return SIMD4(gray, gray, gray, 1)
        }
        return RoomMetricFrame(width: w, height: h, rgb: rgb, intrinsics: SIMD4(250, 250, 167.5, 125.5),
            camera: matrix_identity_float4x4, timestamp: timestamp)
    }

    func testDensePredictionAndConflictingWall() {
        let geometry = RoomMetricGeometry()
        let initial = geometry.samples(frame(1), depth: Array(repeating: 2, count: 336 * 252))
        let dense = RoomMetricGeometry(denseSampling: true).samples(frame(1), depth: Array(repeating: 2, count: 336 * 252))
        XCTAssertGreaterThan(initial.count, 20_000)
        XCTAssertEqual(dense.count, 2 * initial.count)
        XCTAssertTrue(initial.allSatisfy { $0.position.z == -2 })
        XCTAssertTrue(geometry.samples(frame(2.2), depth: Array(repeating: 3.8, count: 336 * 252)).isEmpty)
        let breathing = geometry.samples(frame(3.4), depth: Array(repeating: 2.4, count: 336 * 252))
        XCTAssertGreaterThan(breathing.count, 20_000)
        XCTAssertTrue(breathing.allSatisfy { abs($0.position.z + 2) < 0.001 })
    }

    func testBundledCoreMLPredictionFeedsVoxelPreview() throws {
        let engine = RoomMetricDepthEngine()
        let first = frame(1)
        let prediction: [Float]
        do { prediction = try engine.predict(first) }
        catch RoomMetricDepthEngine.Failure.assetMissing {
            throw XCTSkip("Stage the release model to verify the real Core ML runtime")
        }
        XCTAssertTrue(prediction.allSatisfy { $0.isFinite })
        let scan = RoomMetricPreviewScan()
        for input in [first, frame(2.2)] {
            let samples = scan.geometry.samples(input, depth: try engine.predict(input))
            XCTAssertGreaterThan(samples.count, 10_000)
            scan.cloud.observe(samples, camera: input.camera, valid: true, recorded: true)
        }
        XCTAssertGreaterThan(scan.cloud.samples.count, 1000)
        XCTAssertLessThanOrEqual(scan.cloud.samples.count, 100_000)
    }

    func testOnlyValidRecordedSamplesEnterPreview() {
        let model = RoomCapturePreviewModel()
        let sample = RoomPreviewSample(position: SIMD3(0, 0, -2), color: SIMD4(1, 0, 0, 1))
        model.observe([sample], camera: matrix_identity_float4x4, valid: true, recorded: false)
        model.observe([sample], camera: matrix_identity_float4x4, valid: false, recorded: true)
        XCTAssertTrue(model.samples.isEmpty)
        model.observe([sample], camera: matrix_identity_float4x4, valid: true, recorded: true)
        XCTAssertEqual(model.samples.count, 1); XCTAssertEqual(model.samples[0].color, sample.color)
    }
    func testReferenceCorrectionKeepsLocalCapturePointsAndResetClears() {
        let model = RoomCapturePreviewModel()
        let local = SIMD3<Float>(0, 0, -2), color = SIMD4<Float>(0, 1, 0, 1)
        model.observe([RoomPreviewSample(position: local, color: color)], camera: matrix_identity_float4x4, valid: true, recorded: true)
        var relocated = simd_float4x4(simd_quatf(angle: .pi / 2, axis: SIMD3(0, 1, 0)))
        relocated.columns.3 = SIMD4(5, 0, 3, 1); model.setReference(relocated)
        let world = relocated * SIMD4(local.x, local.y, local.z, 1)
        model.observe([RoomPreviewSample(position: SIMD3(world.x, world.y, world.z), color: color)], camera: relocated, valid: true, recorded: true)
        XCTAssertEqual(model.samples.count, 1)
        XCTAssertEqual(model.samples[0].position.z, -2, accuracy: 0.001)
        model.reset(); XCTAssertTrue(model.samples.isEmpty)
    }
    func testUnknownInvalidAndFarSpaceNeverFabricatesPreview() {
        let model = RoomCapturePreviewModel()
        let bad = [RoomPreviewSample(position: SIMD3(.nan, 0, -2), color: SIMD4(1, 1, 1, 1)),
                   RoomPreviewSample(position: SIMD3(0, 0, -30), color: SIMD4(1, 1, 1, 1))]
        model.observe(bad, camera: matrix_identity_float4x4, valid: true, recorded: true)
        XCTAssertTrue(model.samples.isEmpty)
    }
    func testFullAndVideoRangeNeutralColorAreCorrect() {
        let white = RoomPreviewSampler.color(y: 255, cb: 128, cr: 128, limited: false)
        let black = RoomPreviewSampler.color(y: 0, cb: 128, cr: 128, limited: false)
        XCTAssertEqual(white, SIMD4(1, 1, 1, 1)); XCTAssertEqual(black, SIMD4(0, 0, 0, 1))
        XCTAssertEqual(RoomPreviewSampler.color(y: 16, cb: 128, cr: 128, limited: true), black)
        XCTAssertEqual(RoomPreviewSampler.color(y: 235, cb: 128, cr: 128, limited: true), white)
    }

    func testLiveAndReviewUseIndependentPointBudgetsAndKeepVideoPath() throws {
        let cloud = RoomCapturePreviewModel()
        let rgb = SIMD4<Float>(1, 0, 0, 1)
        var camera = matrix_identity_float4x4
        camera.columns.3 = SIMD4(0, 3, 0, 1)
        for start in stride(from: 0, to: 1_000_000, by: 10_000) {
            let points = (start..<(start + 10_000)).map { i in
                RoomPreviewSample(position: SIMD3((Float(i % 1000) - 500) * 0.02,
                    0, (Float(i / 1000) - 500) * 0.02), color: rgb)
            }
            cloud.observe(points, camera: camera, valid: true, recorded: true, time: 1)
        }
        var second = camera; second.columns.3.x = 0.5
        cloud.observe([RoomPreviewSample(position: SIMD3(0, 0, -1), color: rgb)],
                      camera: second, valid: true, recorded: true, time: 2)
        let live = cloud.samples
        XCTAssertEqual(live.count, 100_000)
        let review = try XCTUnwrap(cloud.review())
        XCTAssertEqual(review.count, 1_000_000)
        XCTAssertEqual(review.route.count, 2)
        XCTAssertEqual(review.geometry(coverageMode: false).elements.first?.primitiveCount, 1_000_000)
        XCTAssertEqual(review.geometry(coverageMode: true).elements.first?.primitiveCount, 1_000_000)
    }
}
