import XCTest

/// Explicitly run on an attached, unlocked iPhone with the cloud app logged in.
/// Does not log in, reset storage, submit a reconstruction or touch other apps.
/// It records a short camera clip and leaves it selected for the user to inspect.
@MainActor
final class CaptureDeviceUITests: XCTestCase {
    func testCameraStopContinueAndSaveWithoutUploading() throws {
        #if targetEnvironment(simulator)
        throw XCTSkip("A real ARKit camera and an iPhone are required")
        #else
        continueAfterFailure = false
        let app = XCUIApplication(bundleIdentifier: "com.guanzhen.splatcapture.cloud")
        app.activate()
        guard !app.buttons["capture-record"].exists else {
            throw XCTSkip("Do not take over an existing capture")
        }
        let camera = app.buttons["Guided capture"]
        guard camera.waitForExistence(timeout: 15) else {
            throw XCTSkip("User must log in and leave the capture home screen open")
        }
        camera.tap()
        let record = app.buttons["capture-record"]
        guard record.waitForExistence(timeout: 20) else {
            throw XCTSkip("Camera permission or physical phone interaction is required")
        }
        attach(app, "Physical iPhone ARKit preview - not simulated")
        XCTAssertTrue(app.otherElements["capture-live-preview"].exists, "The App must open indoor guidance with its live preview")
        let ready = XCTNSPredicateExpectation(predicate: NSPredicate(format: "enabled == true"), object: record)
        guard XCTWaiter.wait(for: [ready], timeout: 25) == .completed else {
            attach(app, "ARKit requires physical movement or a textured target")
            throw XCTSkip("Move the real phone to establish tracking; do not fake camera poses")
        }
        record.tap()
        XCTAssertTrue(app.buttons["capture-record"].waitForExistence(timeout: 3))
        guard app.buttons["capture-record"].label == "Eye-level pass" else {
            attach(app, "No measured target - recording did not begin")
            throw XCTSkip("Point at a measurable textured surface and move the phone")
        }
        let recorded = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            app.staticTexts.matching(NSPredicate(format: "label CONTAINS '00:03'")).count > 0
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [recorded], timeout: 10), .completed)
        let preview = app.otherElements["capture-live-preview"]
        let aiDepthReady = XCTNSPredicateExpectation(predicate: NSPredicate { object, _ in
            ((object as? XCUIElement)?.value as? String)?.contains("A preview point") == true
        }, object: preview)
        XCTAssertEqual(XCTWaiter.wait(for: [aiDepthReady], timeout: 20), .completed,
            "The signed iPhone build must generate visible points using its bundled depth model")
        app.buttons["capture-close"].tap()
        XCTAssertTrue(app.buttons["Finish and use video"].waitForExistence(timeout: 5))
        XCTAssertTrue(app.buttons["Keep shooting."].exists)
        XCTAssertTrue(app.buttons["Give up the camera."].exists)
        attach(app, "Physical iPhone stop confirmation")
        app.buttons["Keep shooting."].tap()
        XCTAssertTrue(record.waitForExistence(timeout: 5))
        XCTAssertEqual(record.label, "Eye-level pass")
        let resumed = XCTNSPredicateExpectation(predicate: NSPredicate { _, _ in
            app.staticTexts.matching(NSPredicate(format: "label CONTAINS '00:06'")).count > 0
        }, object: nil)
        XCTAssertEqual(XCTWaiter.wait(for: [resumed], timeout: 10), .completed)
        app.buttons["capture-close"].tap()
        XCTAssertTrue(app.buttons["Finish and use video"].waitForExistence(timeout: 5))
        app.buttons["Finish and use video"].tap()
        let saved = app.staticTexts.matching(NSPredicate(format: "label CONTAINS 'Original video saved to album' OR label CONTAINS 'Original video can be uploaded'")).firstMatch
        XCTAssertTrue(saved.waitForExistence(timeout: 20), "No upload is performed; check Photos permission on the phone if prompted")
        attach(app, "Physical iPhone captured clip selected - not uploaded")
        #endif
    }

    private func attach(_ app: XCUIApplication, _ name: String) {
        let attachment = XCTAttachment(screenshot: app.screenshot())
        attachment.name = name
        attachment.lifetime = .keepAlways
        add(attachment)
    }
}
