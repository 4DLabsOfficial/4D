import XCTest
import UIKit
@testable import SplatCaptureNative

final class CameraPreviewTests: XCTestCase {
    func testRealPhoneRegressionLandscapeBoundsWithStalePortraitScene() {
        // Exact geometry read from the affected physical iPhone, not a guessed
        // landscape transform passed straight into the renderer as before.
        let size = CGSize(width: 844, height: 390)
        let orientation = CaptureOrientation.previewOrientation(viewport: size, scene: .portrait, preferred: .landscapeRight)
        XCTAssertEqual(orientation, .landscapeRight)
        XCTAssertTrue(CaptureOrientation.geometryReady(viewport: size, orientation: orientation, indoor: true))
        XCTAssertNil(CaptureStartIssue.check(hasFrame: true, viewport: size, orientation: orientation, indoor: true, trackingNormal: true))
        XCTAssertFalse(CaptureOrientation.geometryReady(viewport: size, orientation: .portrait, indoor: true))
    }

    func testBothRealLandscapeDirectionsAreRetainedForPreviewAndRecording() {
        let size = CGSize(width: 844, height: 390)
        for orientation in [UIInterfaceOrientation.landscapeLeft, .landscapeRight] {
            let resolved = CaptureOrientation.previewOrientation(viewport: size, scene: orientation, preferred: .landscapeRight)
            XCTAssertEqual(resolved, orientation)
            XCTAssertNil(CaptureStartIssue.check(hasFrame: true, viewport: size, orientation: resolved, indoor: true, trackingNormal: true))
            let metadata = CaptureOrientation.videoTransform(resolved, width: 1920, height: 1440)
            XCTAssertEqual(CGRect(x: 0, y: 0, width: 1920, height: 1440).applying(metadata), CGRect(x: 0, y: 0, width: 1920, height: 1440))
        }
    }

    func testTransitionFallbackNeverRotatesLandscapeViewportAsPortrait() {
        for scene in [UIInterfaceOrientation.unknown, .portrait, .portraitUpsideDown] {
            let resolved = CaptureOrientation.previewOrientation(viewport: CGSize(width: 844, height: 390), scene: scene, preferred: .landscapeRight)
            XCTAssertTrue(resolved.isLandscape)
        }
        let portrait = CGSize(width: 390, height: 844)
        let resolved = CaptureOrientation.previewOrientation(viewport: portrait, scene: .landscapeRight, preferred: .landscapeRight)
        XCTAssertEqual(resolved, .portrait)
        XCTAssertEqual(CaptureStartIssue.check(hasFrame: true, viewport: portrait, orientation: resolved, indoor: true, trackingNormal: true), .changingOrientation)
        XCTAssertNil(CaptureStartIssue.check(hasFrame: true, viewport: portrait, orientation: resolved, indoor: false, trackingNormal: true))
    }

    func testStartExplainsInitializationInsteadOfSilentlyBypassingAppleTracking() {
        let size = CGSize(width: 844, height: 390)
        XCTAssertEqual(CaptureStartIssue.check(hasFrame: false, viewport: size, orientation: .landscapeRight, indoor: true, trackingNormal: false), .cameraNotReady)
        XCTAssertEqual(CaptureStartIssue.check(hasFrame: true, viewport: size, orientation: .landscapeRight, indoor: true, trackingNormal: false), .trackingNotReady)
        XCTAssertFalse(CaptureStartIssue.trackingNotReady.message.isEmpty)
        XCTAssertFalse(CaptureOrientation.geometryReady(viewport: .zero, orientation: .landscapeRight, indoor: true))
        XCTAssertFalse(CaptureOrientation.geometryReady(viewport: CGSize(width: CGFloat.nan, height: 390), orientation: .landscapeRight, indoor: true))
    }

    func testLandscapeRawCameraCornersDoNotGetPortraitRotation() {
        let image = CGSize(width: 1920, height: 1080), view = CGSize(width: 844, height: 390)
        let transform = CameraPreviewView.layerTransform(image: image, viewport: view, normalized: .identity)
        XCTAssertEqual(CGPoint.zero.applying(transform), .zero)
        let rightBottom = CGPoint(x: 1920, y: 1080).applying(transform)
        XCTAssertEqual(rightBottom.x, 844, accuracy: 0.001)
        XCTAssertEqual(rightBottom.y, 390, accuracy: 0.001)
        let rightTop = CGPoint(x: 1920, y: 0).applying(transform)
        XCTAssertEqual(rightTop.x, 844, accuracy: 0.001)
        XCTAssertEqual(rightTop.y, 0, accuracy: 0.001)
    }

    func testExplicitPortraitTransformRotatesExactlyOnceNotTwice() {
        let image = CGSize(width: 1920, height: 1080), view = CGSize(width: 390, height: 844)
        let normalized = CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: 1, ty: 0)
        let transform = CameraPreviewView.layerTransform(image: image, viewport: view, normalized: normalized)
        let upperLeft = CGPoint.zero.applying(transform)
        let lowerLeft = CGPoint(x: 0, y: 1080).applying(transform)
        XCTAssertEqual(upperLeft.x, 390, accuracy: 0.001); XCTAssertEqual(upperLeft.y, 0, accuracy: 0.001)
        XCTAssertEqual(lowerLeft.x, 0, accuracy: 0.001); XCTAssertEqual(lowerLeft.y, 0, accuracy: 0.001)
    }

    func testCameraImageAndOverlayUseSameAspectFillCrop() {
        let image = CGSize(width: 1920, height: 1080), view = CGSize(width: 844, height: 390)
        // 16:9 image fills a wider phone screen: crop its top/bottom equally.
        let scale = (844.0 / 390) / (1920.0 / 1080)
        let normalized = CGAffineTransform(a: 1, b: 0, c: 0, d: scale, tx: 0, ty: (1 - scale) / 2)
        let transform = CameraPreviewView.layerTransform(image: image, viewport: view, normalized: normalized)
        for raw in [CGPoint(x: 250, y: 200), CGPoint(x: 960, y: 540), CGPoint(x: 1750, y: 950)] {
            let rendered = raw.applying(transform)
            let projected = CGPoint(x: raw.x / image.width, y: raw.y / image.height).applying(normalized)
            XCTAssertEqual(rendered.x, projected.x * view.width, accuracy: 0.001)
            XCTAssertEqual(rendered.y, projected.y * view.height, accuracy: 0.001)
        }
    }
}
