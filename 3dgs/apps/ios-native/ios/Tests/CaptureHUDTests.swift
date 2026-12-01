import XCTest
import UIKit
import simd
@testable import SplatCaptureNative

@MainActor
final class CaptureHUDTests: XCTestCase {
    func testTrajectoryControlsFitSmallAndNotchedPhones() {
        for size in [CGSize(width: 320, height: 568), CGSize(width: 375, height: 667), CGSize(width: 390, height: 844), CGSize(width: 428, height: 926)] {
            let controller = UIViewController()
            controller.view.frame = CGRect(origin: .zero, size: size)
            controller.additionalSafeAreaInsets = UIEdgeInsets(top: 47, left: 0, bottom: 34, right: 0)
            let hud = CaptureHUDView(frame: controller.view.bounds)
            XCTAssertFalse(hud.isOpaque)
            XCTAssertFalse(hud.targetRing.isOpaque, "The AR overlay must not cover camera imagery with black")
            XCTAssertEqual(hud.targetRing.backgroundColor, UIColor.clear)
            hud.autoresizingMask = [.flexibleWidth, .flexibleHeight]
            controller.view.addSubview(hud)
            controller.view.layoutIfNeeded()
            hud.layoutIfNeeded()
            for control in [hud.cancelButton, hud.retargetButton, hud.recordButton, hud.ballPanel, hud.resolution, hud.timer] {
                XCTAssertTrue(hud.bounds.contains(control.frame), "Off-screen control: \(size), \(control.frame)")
            }
            XCTAssertFalse(hud.recordButton.frame.intersects(hud.ballPanel.frame))
            XCTAssertFalse(hud.retargetButton.frame.intersects(hud.ballPanel.frame))
            XCTAssertFalse(hud.timer.frame.intersects(hud.resolution.frame))
            XCTAssertNil(hud.hitTest(CGPoint(x: size.width / 2, y: size.height / 2), with: nil), "Preview taps must pass through for target selection")
            XCTAssertNotNil(hud.hitTest(hud.recordButton.center, with: nil), "Record button must remain interactive")
            hud.setRecording(true, elapsed: 65)
            XCTAssertEqual(hud.recordButton.accessibilityLabel, "Stop recording")
            XCTAssertEqual(hud.timer.attributedText?.string, "●  00:01:05")
        }
    }

    func testTrajectoryPreviewAttachment() {
        let canvas = UIView(frame: CGRect(x: 0, y: 0, width: 390, height: 844))
        canvas.backgroundColor = UIColor(red: 0.13, green: 0.2, blue: 0.22, alpha: 1)
        let hud = CaptureHUDView(frame: canvas.bounds)
        canvas.addSubview(hud)
        let guidance = CaptureGuidance()
        guidance.selectTarget(id: UUID(), position: .zero)
        for index in 0...8 {
            let angle = Float(index) * Float.pi / 12
            guidance.observe(position: SIMD3(sin(angle), 0, cos(angle)), timestamp: Double(index), valid: true, recording: true, targetVisible: true)
        }
        hud.trajectory.snapshot = guidance.snapshot(cameraPosition: SIMD3(sin(Float.pi / 3), 0, cos(Float.pi / 3)))
        hud.targetRing.locked = true
        hud.hint.text = ""
        hud.setRecording(true, elapsed: 12)
        canvas.layoutIfNeeded()
        hud.layoutIfNeeded()
        let image = UIGraphicsImageRenderer(size: canvas.bounds.size).image { context in
            canvas.layer.render(in: context.cgContext)
        }
        XCTAssertNotNil(image.pngData())
        let attachment = XCTAttachment(image: image)
        attachment.name = "Trajectory UI mock background - not camera footage"
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
