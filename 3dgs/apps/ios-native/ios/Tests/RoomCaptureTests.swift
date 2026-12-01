import XCTest
import UIKit
import simd
@testable import SplatCaptureNative

@MainActor
final class RoomCaptureTests: XCTestCase {
    func testInstructionsMatchRevisedIndoorGuideAtAllEntryPoints() {
        XCTAssertEqual(RoomCaptureInstructions.hints.count, 5)
        XCTAssertEqual(RoomCaptureInstructions.details.count, 5)
        for phase in RoomCapturePhase.allCases {
            XCTAssertEqual(phase.instruction, RoomCaptureInstructions.hints[phase.rawValue])
            XCTAssertTrue(RoomCaptureInstructions.helpText.contains(RoomCaptureInstructions.details[phase.rawValue]))
        }
        XCTAssertTrue(RoomCapturePhase.high.instruction.contains("down about 45"))
        XCTAssertTrue(RoomCapturePhase.middle.instruction.contains("chest height"))
        XCTAssertTrue(RoomCapturePhase.low.instruction.contains("knee height"))
        XCTAssertTrue(RoomCapturePhase.low.instruction.contains("up about 45"))
        XCTAssertTrue(RoomCaptureInstructions.helpText.contains("does not replace translated views"))
        XCTAssertTrue(RoomCaptureInstructions.helpText.contains("doorway"))
        XCTAssertTrue(RoomCaptureInstructions.helpText.contains("do not prove complete surface coverage"))
    }
    private func camera(yaw: Float, position: SIMD3<Float> = .zero) -> simd_float4x4 {
        var transform = simd_float4x4(simd_quatf(angle: yaw, axis: SIMD3(0, 1, 0)))
        transform.columns.3 = SIMD4(position.x, position.y, position.z, 1)
        return transform
    }
    func testOrderedPanoramaRotationRecordsWithoutWalkingOrAutoAdvancing() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        let total = workflow.targetCount
        for index in 1...total {
            let angle = -Float(index) * workflow.angularStep
            workflow.observe(camera: camera(yaw: angle), timestamp: Double(index), valid: true, recorded: true)
        }
        XCTAssertEqual(workflow.capturedDirections.count, total)
        XCTAssertTrue(workflow.panoramaComplete)
        XCTAssertTrue(workflow.targets(camera: camera(yaw: 0)).isEmpty)
        XCTAssertEqual(workflow.phase, .panorama, "No forced step change")
        XCTAssertFalse(workflow.progress.returnedToStart, "Aiming directions are not a physical walking loop")
        XCTAssertEqual(workflow.instruction, "The sweep is complete. Keep your chest on the table and go to the middle.")
        XCTAssertTrue(workflow.advance()); XCTAssertEqual(workflow.phase, .middle)
        workflow.observe(camera: camera(yaw: 0), timestamp: Double(total + 1), valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .ready)
        XCTAssertEqual(workflow.progress.directions, 1, "No height or pitch change after panorama")
    }
    func testOnlyOneTargetAndNoTargetSwitchBeforeItIsHit() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        XCTAssertEqual(workflow.targets(camera: camera(yaw: 0)).count, 1)
        let first = workflow.targets(camera: camera(yaw: 0))[0]
        workflow.observe(camera: camera(yaw: 0), timestamp: 1, valid: true, recorded: true)
        XCTAssertEqual(workflow.capturedDirections.count, 0)
        workflow.observe(camera: camera(yaw: 2 * workflow.angularStep), timestamp: 1.5, valid: true, recorded: true)
        XCTAssertEqual(workflow.targets(camera: camera(yaw: 0))[0].direction, first.direction)
        workflow.observe(camera: camera(yaw: -workflow.angularStep, position: SIMD3(0.2, 0, 0)), timestamp: 2, valid: true, recorded: true)
        let second = workflow.targets(camera: camera(yaw: -workflow.angularStep))
        XCTAssertEqual(second.count, 1); XCTAssertEqual(second[0].index, 1)
        XCTAssertNotEqual(second[0].direction, first.direction)
        XCTAssertEqual(workflow.lastTouch, 2)
    }
    func testPreviewPausedUnencodedInvalidAndDuplicateFramesDoNotTouch() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        let first = camera(yaw: -workflow.angularStep)
        workflow.observe(camera: first, timestamp: 1, valid: true, recorded: false)
        workflow.observe(camera: first, timestamp: 2, valid: false, recorded: true)
        XCTAssertTrue(workflow.capturedDirections.isEmpty)
        workflow.observe(camera: first, timestamp: 3, valid: true, recorded: true)
        workflow.observe(camera: camera(yaw: -2 * workflow.angularStep), timestamp: 3, valid: true, recorded: true)
        workflow.observe(camera: camera(yaw: -2 * workflow.angularStep), timestamp: .nan, valid: true, recorded: true)
        XCTAssertEqual(workflow.capturedDirections.count, 1)
    }
    func testInPlaceAimingCanHitButTranslationAloneCannotFillDirections() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        for index in 1...8 {
            workflow.observe(camera: camera(yaw: -Float(index) * workflow.angularStep), timestamp: Double(index), valid: true, recorded: true)
        }
        XCTAssertEqual(workflow.capturedDirections.count, 8)
        XCTAssertEqual(workflow.progress.cue, .ready)
        workflow.reset(); workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        for index in 1...8 {
            workflow.observe(camera: camera(yaw: 0, position: SIMD3(Float(index) * 0.2, 0, 0)), timestamp: Double(index), valid: true, recorded: true)
        }
        XCTAssertEqual(workflow.capturedDirections.count, 0)
    }
    func testDirectionRecordCountIsConsistentAcrossBothNativePlatforms() {
        let wide = RoomCaptureWorkflow(), narrow = RoomCaptureWorkflow()
        wide.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        narrow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 3)
        XCTAssertEqual(wide.targetCount, 32); XCTAssertEqual(narrow.targetCount, 55)
        XCTAssertGreaterThan(narrow.targetCount, wide.targetCount)
        wide.advance(); narrow.advance()
        XCTAssertEqual(wide.progress.sectors.count, 24); XCTAssertEqual(narrow.progress.sectors.count, 24)
    }
    func testHorizontalAlignmentAloneDoesNotTouchWhenTilted() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        let tilted = camera(yaw: -workflow.angularStep) * simd_float4x4(simd_quatf(angle: 0.7, axis: SIMD3(1, 0, 0)))
        workflow.observe(camera: tilted, timestamp: 1, valid: true, recorded: true)
        XCTAssertTrue(workflow.capturedDirections.isEmpty)
        workflow.observe(camera: camera(yaw: -workflow.angularStep), timestamp: 2, valid: true, recorded: true)
        XCTAssertEqual(workflow.capturedDirections.count, 1)
    }
    func testFiveStepsPreserveIndependentRecordsAndHideAimAfterPanorama() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        workflow.observe(camera: camera(yaw: -workflow.angularStep), timestamp: 1, valid: true, recorded: true)
        for phase in [RoomCapturePhase.middle, .high, .low, .detail] {
            XCTAssertTrue(workflow.advance()); XCTAssertEqual(workflow.phase, phase)
            XCTAssertTrue(workflow.targets(camera: camera(yaw: 0)).isEmpty)
            XCTAssertEqual(workflow.progress.directions, 0)
        }
        XCTAssertFalse(workflow.advance()); XCTAssertEqual(workflow.capturedDirections.count, 1)
        for phase in [RoomCapturePhase.low, .high, .middle, .panorama] {
            XCTAssertTrue(workflow.previous()); XCTAssertEqual(workflow.phase, phase)
        }
        XCTAssertEqual(workflow.phase, .panorama); XCTAssertEqual(workflow.progress.directions, 1)
        XCTAssertFalse(workflow.previous())
    }
    func testIncompletePanoramaDoesNotGateNextStep() {
        let workflow = RoomCaptureWorkflow()
        XCTAssertFalse(workflow.advance())
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        XCTAssertTrue(workflow.advance()); XCTAssertEqual(workflow.phase, .middle)
        XCTAssertTrue(workflow.capturedDirections.isEmpty)
    }
    func testRelocalizedReferenceKeepsNextTargetAttachedAndResetClears() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        let relocated = camera(yaw: .pi / 2, position: SIMD3(5, 0, 3))
        workflow.setReference(relocated)
        workflow.observe(camera: relocated * camera(yaw: -workflow.angularStep), timestamp: 1, valid: true, recorded: true)
        XCTAssertEqual(workflow.capturedDirections.count, 1)
        let expected = relocated * SIMD4<Float>(sin(2 * workflow.angularStep), 0, -cos(2 * workflow.angularStep), 0)
        let target = workflow.targets(camera: relocated)[0].direction
        XCTAssertEqual(target.x, expected.x, accuracy: 0.001); XCTAssertEqual(target.z, expected.z, accuracy: 0.001)
        workflow.reset(); XCTAssertEqual(workflow.phase, .panorama); XCTAssertTrue(workflow.capturedDirections.isEmpty)
    }
    func testInvalidTransformsAndExtremePitchAreNotTouches() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        var bad = matrix_identity_float4x4; bad.columns.3.x = .nan
        workflow.observe(camera: bad, timestamp: 1, valid: true, recorded: true)
        let vertical = simd_float4x4(simd_quatf(angle: .pi / 2, axis: SIMD3(1, 0, 0)))
        workflow.observe(camera: vertical, timestamp: 2, valid: true, recorded: true)
        XCTAssertTrue(workflow.capturedDirections.isEmpty)
    }
    func testHeightsTiltAndIndependentLayersUseStartCalibration() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        workflow.advance()
        func pose(_ height: Float, _ pitch: Float = 0) -> simd_float4x4 {
            camera(yaw: 0, position: SIMD3(0, height, 0)) * simd_float4x4(simd_quatf(angle: pitch, axis: SIMD3(1, 0, 0)))
        }
        workflow.observe(camera: pose(0.3), timestamp: 1, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .chest)
        workflow.observe(camera: pose(0), timestamp: 2, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.directions, 1)
        workflow.advance(); XCTAssertEqual(workflow.progress.directions, 0)
        workflow.observe(camera: pose(0), timestamp: 3, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .raise)
        workflow.observe(camera: pose(0.3, 0.2), timestamp: 4, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .down)
        workflow.observe(camera: pose(0.3, -0.25), timestamp: 5, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.directions, 1)
        workflow.advance(); workflow.observe(camera: pose(0), timestamp: 6, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .lower)
        workflow.observe(camera: pose(-0.3, -0.2), timestamp: 7, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .up)
        workflow.observe(camera: pose(-0.3, 0.25), timestamp: 8, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.directions, 1)
        for phase in [RoomCapturePhase.high, .middle, .low] { XCTAssertEqual(workflow.progressFor(phase).directions, 1) }
        XCTAssertEqual(workflow.progressFor(.panorama).directions, 0)
        workflow.reset()
        XCTAssertTrue(RoomCapturePhase.allCases.allSatisfy { workflow.progressFor($0).directions == 0 })
    }
    func testFastOrLostPosesDoNotInventDirectionsOrLoopClosure() {
        let workflow = RoomCaptureWorkflow()
        workflow.begin(camera: camera(yaw: 0), horizontalFOV: .pi / 2)
        workflow.advance(); workflow.advance()
        func pose(_ yaw: Float, _ x: Float = 0) -> simd_float4x4 {
            camera(yaw: yaw, position: SIMD3(x, 0.3, 0)) * simd_float4x4(simd_quatf(angle: -0.25, axis: SIMD3(1, 0, 0)))
        }
        workflow.observe(camera: pose(0), timestamp: 1, valid: true, recorded: true)
        workflow.observe(camera: pose(workflow.angularStep, 0.9), timestamp: 1.01, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .slow); XCTAssertEqual(workflow.progress.directions, 1)
        workflow.observe(camera: pose(workflow.angularStep, 5), timestamp: 5, valid: true, recorded: true)
        XCTAssertEqual(workflow.progress.cue, .tracking); XCTAssertEqual(workflow.progress.directions, 1)
        workflow.suspendObservation(); XCTAssertEqual(workflow.progress.distance, 0)
        XCTAssertFalse(workflow.progress.returnedToStart)
    }
    func testLandscapeVideoMetadataPreservesCameraDimensions() {
        let raw = CGRect(x: 0, y: 0, width: 1920, height: 1080)
        for orientation in [UIInterfaceOrientation.landscapeRight, .landscapeLeft] {
            XCTAssertEqual(raw.applying(CaptureOrientation.videoTransform(orientation, width: 1920, height: 1080)), raw)
        }
        XCTAssertEqual(CaptureOrientation.videoTransform(.landscapeRight, width: 1920, height: 1080), .identity)
        let portrait = raw.applying(CaptureOrientation.videoTransform(.portrait, width: 1920, height: 1080))
        XCTAssertEqual(portrait.width, 1080); XCTAssertEqual(portrait.height, 1920)
    }
    func testRoomControllerRetainsValidatedCameraOrientationAndObjectMode() {
        XCTAssertEqual(GuidedCaptureController(mode: .indoorScene).supportedInterfaceOrientations, .landscape)
        XCTAssertEqual(GuidedCaptureController(mode: .object).supportedInterfaceOrientations, .portrait)
    }
    func testHUDLayoutsFollowPhaseAndDoNotCoverCameraWithOldMenu() {
        for size in [CGSize(width: 568, height: 320), CGSize(width: 667, height: 375), CGSize(width: 844, height: 390)] {
            let hud = RoomCaptureHUDView(frame: CGRect(origin: .zero, size: size))
            hud.layoutIfNeeded()
            for phase in RoomCapturePhase.allCases {
                hud.setPhase(phase); hud.layoutIfNeeded()
                for control in [hud.recordButton, hud.cancelButton, hud.restartButton, hud.rail, hud.preview, hud.timer, hud.resolution, hud.hint] {
                    XCTAssertTrue(hud.bounds.contains(control.frame), "\(size) \(phase): \(control.frame)")
                }
                XCTAssertLessThanOrEqual(hud.rail.frame.width, 110)
                XCTAssertFalse(hud.restartButton.frame.intersects(hud.recordButton.frame))
                XCTAssertFalse(hud.preview.frame.intersects(hud.recordButton.frame))
                XCTAssertFalse(hud.hint.frame.intersects(hud.recordButton.frame))
                XCTAssertEqual(hud.overlay.active, phase == .panorama)
                XCTAssertGreaterThan(hud.preview.frame.midX, size.width * 0.7)
                XCTAssertEqual(hud.previousButton.isHidden, phase == .panorama || hud.timer.isHidden)
            }
            hud.setPhase(.panorama); hud.setRecording(true, elapsed: 12)
            XCTAssertEqual(hud.recordButton.accessibilityLabel, "Eye-level pass"); XCTAssertEqual(hud.timer.text, "00:12")
            hud.setRecording(true, elapsed: 12, paused: true); XCTAssertFalse(hud.recordButton.isEnabled)
            hud.setPhase(.low); XCTAssertEqual(hud.recordButton.accessibilityLabel, "Detail pass")
            hud.setPhase(.detail); XCTAssertEqual(hud.recordButton.accessibilityLabel, "Stop recording")
            XCTAssertEqual(RoomCapturePhase.detail.title, "Detail pass")
            XCTAssertTrue(hud.rail.accessibilityValue?.hasSuffix("Detail pass") ?? false)
            XCTAssertFalse(hud.overlay.isOpaque)
            XCTAssertTrue(hud.restartButton.clipsToBounds)
        }
    }
    func testRoomPhaseUIAttachmentsAreSyntheticNotCamera() {
        for phase in RoomCapturePhase.allCases {
            let canvas = UIView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
            canvas.backgroundColor = UIColor(red: 0.18, green: 0.21, blue: 0.25, alpha: 1)
            let hud = RoomCaptureHUDView(frame: canvas.bounds); canvas.addSubview(hud)
            hud.setPhase(phase); hud.setRecording(true, elapsed: 32)
            hud.overlay.target = CGPoint(x: 510, y: 195)
            canvas.layoutIfNeeded(); hud.layoutIfNeeded()
            let image = UIGraphicsImageRenderer(size: canvas.bounds.size).image { canvas.layer.render(in: $0.cgContext) }
            let attachment = XCTAttachment(image: image)
            attachment.name = "Room alignment \(phase.title) - synthetic, not phone footage"; attachment.lifetime = .keepAlways; add(attachment)
        }
    }

    func testReferenceProportionsRespectNotchAndKeepFortyFourPointHitTargets() {
        let safe = UIEdgeInsets(top: 0, left: 47, bottom: 21, right: 47)
        for size in [CGSize(width: 568, height: 320), CGSize(width: 844, height: 390), CGSize(width: 896, height: 414)] {
            let bounds = CGRect(origin: .zero, size: size), area = CGRect(origin: .zero, size: size).inset(by: safe)
            for phase in RoomCapturePhase.allCases {
                let layout = RoomHUDLayout(bounds: bounds, safeArea: safe, phase: phase)
                for rect in [layout.preview, layout.rail, layout.close, layout.restart, layout.action, layout.timer, layout.resolution, layout.hint, layout.recovery, layout.help, layout.previous, layout.progress] {
                    XCTAssertTrue(area.contains(rect), "\(size) \(phase): \(rect)")
                }
                for rect in [layout.close, layout.restart, layout.action, layout.recovery, layout.help, layout.previous] {
                    XCTAssertGreaterThanOrEqual(rect.height, 44); XCTAssertGreaterThanOrEqual(rect.width, 44)
                }
                XCTAssertEqual(layout.preview.width / size.height, 0.29, accuracy: 0.001)
                XCTAssertLessThanOrEqual(layout.rail.height, 160)
                XCTAssertFalse(layout.previous.intersects(layout.action))
                XCTAssertFalse(layout.preview.intersects(layout.action))
                XCTAssertFalse(layout.hint.intersects(layout.action))
                XCTAssertFalse(layout.rail.intersects(layout.restart))
                XCTAssertLessThan(layout.timer.minX - layout.timerDot.maxX, 8)
            }
        }
    }

    func testResolutionStaysBesideTimerAndOutsidePrivacyIndicatorCorner() {
        for size in [CGSize(width: 568, height: 320), CGSize(width: 844, height: 390), CGSize(width: 896, height: 414)] {
            for safe in [UIEdgeInsets.zero, UIEdgeInsets(top: 0, left: 47, bottom: 21, right: 0),
                         UIEdgeInsets(top: 0, left: 0, bottom: 21, right: 47)] {
                let bounds = CGRect(origin: .zero, size: size), area = bounds.inset(by: safe)
                let privacyCorner = CGRect(x: bounds.maxX - 92, y: bounds.minY, width: 92, height: 44)
                for phase in RoomCapturePhase.allCases {
                    let layout = RoomHUDLayout(bounds: bounds, safeArea: safe, phase: phase)
                    XCTAssertTrue(area.contains(layout.resolution))
                    XCTAssertFalse(layout.resolution.intersects(privacyCorner))
                    XCTAssertFalse(layout.timer.intersects(layout.resolution))
                    XCTAssertFalse(layout.preview.intersects(layout.resolution))
                    XCTAssertFalse(layout.help.intersects(layout.timer))
                    XCTAssertEqual(layout.resolution.minX - layout.timer.maxX, 12 * layout.scale, accuracy: 0.001)
                    XCTAssertEqual(layout.resolution.midY, layout.timer.midY, accuracy: 0.001)
                }
            }
        }
    }

    func testOrdinaryPanoramaHintHasNoPanelAndWarningsDoNotGetClipped() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        hud.setHint("Turn slowly and point towards the circle."); hud.layoutIfNeeded()
        XCTAssertEqual(hud.hint.backgroundColor?.cgColor.alpha ?? 0, 0.25, accuracy: 0.001)
        let ordinaryHeight = hud.hint.frame.height
        hud.setHint("Back to where we just shot, slowly moving to reposition.", warning: true); hud.layoutIfNeeded()
        XCTAssertGreaterThan(hud.hint.backgroundColor?.cgColor.alpha ?? 0, 0.3)
        XCTAssertGreaterThan(hud.hint.frame.height, ordinaryHeight)
        XCTAssertTrue(hud.hint.clipsToBounds, "The translucent instruction panel must retain its rounded corners")
        XCTAssertTrue(hud.bounds.contains(hud.hint.frame))
        hud.setHint("", warning: false); XCTAssertTrue(hud.hint.isHidden)
        hud.setPhase(.high); hud.layoutIfNeeded()
        XCTAssertGreaterThan(hud.hint.backgroundColor?.cgColor.alpha ?? 0, 0)
        XCTAssertFalse(hud.hint.frame.intersects(hud.preview.frame))
    }

    func testRecordingRailReportsRealPauseNotFakeCoverageOrStageBars() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        hud.setRecording(false, elapsed: 0)
        XCTAssertTrue(hud.timer.isHidden); XCTAssertTrue(hud.rail.accessibilityValue?.contains("To be filmed") ?? false)
        hud.setRecording(true, elapsed: 65)
        XCTAssertEqual(hud.timer.text, "01:05"); XCTAssertTrue(hud.rail.accessibilityValue?.contains("Recording") ?? false)
        hud.setRecording(true, elapsed: 65, paused: true)
        XCTAssertTrue(hud.rail.accessibilityValue?.contains("Paused") ?? false)
        XCTAssertFalse(hud.recordButton.isEnabled)
        hud.setRecording(true, elapsed: .nan); XCTAssertEqual(hud.timer.text, "00:00")
        XCTAssertFalse(hud.rail.accessibilityValue?.contains("%") ?? true)
    }

    func testPhaseRearrangementHasSameFinalLayoutWhenAnimationIsDisabled() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        hud.layoutIfNeeded()
        UIView.performWithoutAnimation { hud.setPhase(.high, animated: true) }
        XCTAssertGreaterThan(hud.preview.frame.midX, hud.bounds.midX)
        XCTAssertFalse(hud.overlay.active)
        hud.setPhase(.panorama)
        XCTAssertGreaterThan(hud.preview.frame.minX, hud.bounds.midX)
        XCTAssertTrue(hud.overlay.active)
        XCTAssertTrue(hud.recordButton === hud.nextButton, "Only one action/handler for advancing")
    }

    func testStartCapsuleRemainsTappableAndCameraOverlayDoesNotSwallowIt() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        hud.setRecording(false, elapsed: 0); hud.layoutIfNeeded()
        XCTAssertTrue(hud.recordButton.isEnabled)
        let hit = hud.hitTest(CGPoint(x: hud.recordButton.frame.midX, y: hud.recordButton.frame.midY), with: nil)
        XCTAssertTrue(hit === hud.recordButton || hit?.isDescendant(of: hud.recordButton) == true)
        var taps = 0
        hud.recordButton.addAction(UIAction { _ in taps += 1 }, for: .touchUpInside)
        hud.recordButton.sendActions(for: .touchUpInside)
        XCTAssertEqual(taps, 1)
        XCTAssertEqual(hud.recordButton.accessibilityLabel, "Start recording")
    }

    func testLimitedTrackingDimsAndFreezesAimInsteadOfMakingItDisappear() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        let measured = CGPoint(x: 510, y: 195)
        hud.updateAim(target: measured, trackingNormal: true)
        hud.updateAim(target: CGPoint(x: 100, y: 90), trackingNormal: false, touching: true)
        XCTAssertTrue(hud.overlay.active)
        XCTAssertEqual(hud.overlay.target, measured, "Unreliable poses must not move the last measured marker")
        XCTAssertFalse(hud.overlay.trackingReliable)
        XCTAssertFalse(hud.overlay.touching, "A dimmed/frozen marker never means a captured direction")
        let recovered = CGPoint(x: 490, y: 195)
        hud.updateAim(target: recovered, trackingNormal: true)
        XCTAssertEqual(hud.overlay.target, recovered); XCTAssertTrue(hud.overlay.trackingReliable)
    }

    func testInitializingCameraKeepsCursorButCannotInventWorldTarget() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        hud.updateAim(target: nil, trackingNormal: false)
        XCTAssertTrue(hud.overlay.active); XCTAssertNil(hud.overlay.target)
        XCTAssertFalse(hud.overlay.trackingReliable)
        hud.updateAim(target: CGPoint(x: 500, y: 195), trackingNormal: true)
        XCTAssertNotNil(hud.overlay.target)
        hud.updateAim(target: nil, trackingNormal: true)
        XCTAssertNil(hud.overlay.target, "A target outside the actual FOV is not fabricated at the edge")
        XCTAssertTrue(hud.overlay.active)
    }

    func testWallAndDetailPhasesStillHidePanoramaAim() {
        let hud = RoomCaptureHUDView(frame: CGRect(x: 0, y: 0, width: 844, height: 390))
        for phase in [RoomCapturePhase.high, .middle, .low, .detail] {
            hud.setPhase(phase)
            hud.updateAim(target: CGPoint(x: 500, y: 195), trackingNormal: false)
            XCTAssertFalse(hud.overlay.active); XCTAssertNil(hud.overlay.target)
        }
    }
}
