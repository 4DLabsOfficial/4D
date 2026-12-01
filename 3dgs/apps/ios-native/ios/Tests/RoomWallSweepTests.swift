import XCTest
import simd
@testable import SplatCaptureNative

final class RoomWallSweepTests: XCTestCase {
    func testWallTargetMovesOnScreenWhenTiltedEvenBeforeItIsInTheFrustum() {
        let aim = RoomWallSweep.Aim(yaw: 0, pitch: .pi / 4)
        let level = aim.screenTarget(yaw: 0, pitch: 0)
        let tilted = aim.screenTarget(yaw: 0, pitch: .pi / 18)
        XCTAssertEqual(level.x, 0.5)
        XCTAssertGreaterThan(tilted.y, level.y)
        XCTAssertLessThan(tilted.y, 0.5)
        XCTAssertEqual(aim.screenTarget(yaw: 0, pitch: .pi / 4).y, 0.5)
    }

    func testDualGuideSelectionKeepsProductionAndBothStageRoutesSeparate() {
        XCTAssertFalse(RoomCaptureWorkflow.guideUsesWallSweep(stageBuild: false, guideMode: "wall_sweep"))
        XCTAssertTrue(RoomCaptureWorkflow.guideUsesWallSweep(stageBuild: true, guideMode: nil))
        XCTAssertTrue(RoomCaptureWorkflow.guideUsesWallSweep(stageBuild: true, guideMode: "wall_sweep"))
        XCTAssertFalse(RoomCaptureWorkflow.guideUsesWallSweep(stageBuild: true, guideMode: "multi_height"))
        let legacy = RoomCaptureWorkflow()
        legacy.begin(camera: matrix_identity_float4x4, horizontalFOV: .pi / 2)
        XCTAssertNil(legacy.stepIntro)
        for isWall in [true, false] {
            let guide = RoomCaptureWorkflow(wallGuide: isWall, introduceSteps: true)
            guide.begin(camera: matrix_identity_float4x4, horizontalFOV: .pi / 2)
            var previous: RoomCaptureWorkflow.StepIntro?
            for phase in guide.phases {
                guard let intro = guide.stepIntro else { return XCTFail("Missing step illustration") }
                XCTAssertEqual(intro.phase, phase)
                XCTAssertFalse(guide.advance())
                if let previous { guide.finishStepIntro(previous) }
                XCTAssertEqual(guide.stepIntro, intro)
                guide.observe(camera: matrix_identity_float4x4, timestamp: 1, valid: true, recorded: true)
                XCTAssertEqual(guide.progress.views, 0)
                guide.finishStepIntro(intro)
                XCTAssertNil(guide.stepIntro)
                if isWall && phase == .middle {
                    XCTAssertTrue(guide.advance()) // Position confirmation does not open a second intro.
                    XCTAssertNil(guide.stepIntro)
                    guide.observe(camera: matrix_identity_float4x4, timestamp: 2, valid: true, recorded: true)
                    XCTAssertEqual(guide.wallSweep.step, .lookUp)
                }
                XCTAssertEqual(guide.advance(), phase != .detail)
                previous = intro
            }
        }
    }

    func testWallStationMovesFromUpToLevelToDownThenSideways() {
        let w = RoomWallSweep()
        w.observe(yaw: 0, pitch: 0, time: 0, position: .zero)
        XCTAssertNil(w.aim)
        w.confirmPosition()
        w.observe(yaw: 0, pitch: 0, time: 1, position: .zero)
        XCTAssertEqual(w.aim?.arrow(yaw: 0, pitch: 0), .up)
        w.observe(yaw: 0, pitch: .pi / 4, time: 2, position: .zero)
        XCTAssertEqual(w.aim?.arrow(yaw: 0, pitch: .pi / 4), .down)
        w.observe(yaw: 0, pitch: 0, time: 3, position: .zero)
        XCTAssertEqual(w.step, .lookDown)
        w.observe(yaw: 0, pitch: -.pi / 4, time: 4, position: .zero)
        XCTAssertNil(w.aim)
        XCTAssertEqual(w.sweeps, 1)
        w.observe(yaw: 0, pitch: -.pi / 4, time: 5, position: SIMD3(0.1, 0, 0.6))
        XCTAssertNil(w.aim)
        w.observe(yaw: 0, pitch: -.pi / 4, time: 6, position: SIMD3(0.56, 0, 0.6))
        XCTAssertEqual(w.step, .lookDown)
    }

    func testFastMotionDoesNotHitATarget() {
        let w = RoomWallSweep()
        w.confirmPosition()
        w.observe(yaw: 0, pitch: 0, time: 1, position: .zero)
        w.observe(yaw: 0, pitch: .pi / 4, time: 1.01, position: .zero)
        XCTAssertTrue(w.movingTooFast)
        XCTAssertEqual(w.step, .lookUp)
        w.suspendTracking()
        XCTAssertNotNil(w.aim)
    }
}
