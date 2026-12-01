import XCTest
import Foundation
import simd
@testable import SplatCaptureNative

final class StubProtocol: URLProtocol {
    static var handler: ((URLRequest) throws -> (Int, [String: String], Data))?

    override class func canInit(with request: URLRequest) -> Bool { true }
    override class func canonicalRequest(for request: URLRequest) -> URLRequest { request }

    override func startLoading() {
        do {
            guard let handler = Self.handler else { throw NativeFailure.invalid("Missing test handler") }
            let (status, headers, data) = try handler(request)
            let response = HTTPURLResponse(url: request.url!, statusCode: status, httpVersion: "HTTP/1.1", headerFields: headers)!
            client?.urlProtocol(self, didReceive: response, cacheStoragePolicy: .notAllowed)
            if !data.isEmpty { client?.urlProtocol(self, didLoad: data) }
            client?.urlProtocolDidFinishLoading(self)
        } catch { client?.urlProtocol(self, didFailWithError: error) }
    }

    override func stopLoading() {}

    static func body(_ request: URLRequest) throws -> Data {
        if let data = request.httpBody { return data }
        guard let stream = request.httpBodyStream else { throw NativeFailure.invalid("Missing test request body") }
        stream.open()
        defer { stream.close() }
        var data = Data()
        var buffer = [UInt8](repeating: 0, count: 4096)
        while true {
            let count = stream.read(&buffer, maxLength: buffer.count)
            if count < 0 { throw stream.streamError ?? NativeFailure.transport }
            if count == 0 { return data }
            data.append(contentsOf: buffer.prefix(count))
        }
    }
}

final class NativeTests: XCTestCase {
    override func setUp() {
        NativeNetwork.configurationFactory = {
            let configuration = URLSessionConfiguration.ephemeral
            configuration.protocolClasses = [StubProtocol.self]
            return configuration
        }
    }

    override func tearDown() {
        NativeNetwork.configurationFactory = { .ephemeral }
        StubProtocol.handler = nil
    }

    func testURLValidationAndCredentialScope() throws {
        let origin = try NativeFiles.httpURL("http://192.168.1.2:8765/files/")
        XCTAssertTrue(NativeFiles.sameOrigin(origin, try NativeFiles.httpURL("http://192.168.1.2:8765/files/id")))
        XCTAssertFalse(NativeFiles.sameOrigin(origin, try NativeFiles.httpURL("http://192.168.1.2:7080/files/id")))
        XCTAssertFalse(NativeFiles.sameOrigin(origin, try NativeFiles.httpURL("https://192.168.1.2:8765/files/id")))
        for url in ["file:///etc/passwd", "ftp://host/file", "https://user:pass@example.com/file", "https:///", "/relative"] {
            XCTAssertThrowsError(try NativeFiles.httpURL(url))
        }
        XCTAssertFalse(NativeFiles.validKey("../model"))
        XCTAssertTrue(NativeFiles.validKey("file-1-1024-no-md5"))
        for token in ["a\r\nb", "a\rb", "a\nb"] {
            XCTAssertThrowsError(try NativeUploader.request(origin, method: "GET", token: token))
            XCTAssertTrue(NativeUploader.hasHeaderLineBreak(token))
        }
    }

    func testCancellationBeforeTaskAndRetryPolicy() throws {
        let control = TaskControl()
        control.cancel()
        XCTAssertThrowsError(try control.check())
        XCTAssertThrowsError(try NativeNetwork.request(URLRequest(url: URL(string: "https://example.invalid")!), control: control))
        XCTAssertFalse(NativeUploader.canRetry(NativeFailure.http(401)))
        XCTAssertFalse(NativeUploader.canRetry(NativeFailure.http(403)))
        XCTAssertTrue(NativeUploader.canRetry(NativeFailure.http(503)))
        XCTAssertTrue(NativeUploader.canRetry(NativeFailure.http(409)))
    }

    func testCaptureFileScopeDoesNotDeleteLibraryFiles() throws {
        let file = try NativeFiles.newCapture(extension: "mp4")
        try Data([1, 2, 3]).write(to: file)
        defer { try? NativeFiles.manager.removeItem(at: file) }
        XCTAssertEqual(try NativeFiles.capture(file.path), file.resolvingSymlinksInPath())
        XCTAssertThrowsError(try NativeFiles.capture("/etc/passwd"))
        XCTAssertThrowsError(try NativeFiles.capture(file.deletingLastPathComponent().path))
        XCTAssertEqual(try NativeFiles.size(file), 3)
    }

    func testStationaryCameraDoesNotAccumulateViews() {
        let guidance = CaptureGuidance()
        XCTAssertTrue(guidance.selectTarget(id: UUID(), position: SIMD3(0, 0, -1)))
        for index in 0..<20 {
            XCTAssertTrue(guidance.observe(position: .zero, timestamp: Double(index) * 0.25,
                                           valid: true, recording: true, targetVisible: true))
        }
        XCTAssertEqual(guidance.effectiveViews, 1)
        XCTAssertEqual(guidance.snapshot(cameraPosition: .zero).capturedDirections, 1)
        XCTAssertTrue(guidance.observe(position: SIMD3(0.2, 0, 0), timestamp: 6, valid: true, recording: true, targetVisible: true))
        XCTAssertTrue(guidance.observe(position: SIMD3(0.4, 0, 0), timestamp: 7, valid: true, recording: true, targetVisible: true))
        XCTAssertEqual(guidance.effectiveViews, 3)
        XCTAssertGreaterThan(guidance.snapshot(cameraPosition: .zero).capturedDirections, 1)
        XCTAssertFalse(guidance.observe(position: SIMD3(3, 0, 0), timestamp: 7.25, valid: true, recording: true, targetVisible: true))
        XCTAssertEqual(guidance.effectiveViews, 3)
    }

    func testTrajectoryPersistsAcrossTargetsAndReturn() {
        let guidance = CaptureGuidance()
        let first = UUID()
        let second = UUID()
        let point = SIMD3<Float>(0, 0, -1)
        XCTAssertTrue(guidance.selectTarget(id: first, position: point))
        XCTAssertTrue(guidance.observe(position: .zero, timestamp: 0, valid: true, recording: false, targetVisible: true))
        XCTAssertEqual(guidance.snapshot(cameraPosition: .zero).capturedDirections, 0)
        for index in 0..<3 {
            XCTAssertTrue(guidance.observe(position: SIMD3(Float(index) * 0.2, 0, 0), timestamp: Double(index + 1), valid: true, recording: true, targetVisible: true))
        }
        let captured = guidance.snapshot(cameraPosition: .zero).capturedDirections
        XCTAssertGreaterThan(captured, 1)
        XCTAssertTrue(guidance.selectTarget(id: second, position: SIMD3(2, 0, -1)))
        XCTAssertEqual(guidance.snapshot(cameraPosition: .zero).capturedDirections, 0)
        XCTAssertEqual(guidance.nearbyTarget(point + SIMD3(0.01, 0.01, 0)), first)
        XCTAssertTrue(guidance.selectTarget(id: first, position: point))
        XCTAssertEqual(guidance.snapshot(cameraPosition: .zero).capturedDirections, captured)
        guidance.updateTarget(id: first, position: point + SIMD3(0.1, 0, 0))
        XCTAssertEqual(guidance.snapshot(cameraPosition: .zero).capturedDirections, captured)
        guidance.reset()
        XCTAssertNil(guidance.targetPosition)
        XCTAssertEqual(guidance.effectiveViews, 0)
    }

    func testTrajectoryRejectsInvisibleInvalidAndDuplicateDirections() {
        let guidance = CaptureGuidance()
        XCTAssertTrue(guidance.selectTarget(id: UUID(), position: SIMD3(0, 0, -2)))
        for index in 0..<3 {
            XCTAssertTrue(guidance.observe(position: SIMD3(0, 0, Float(index) * 0.2), timestamp: Double(index), valid: true, recording: true, targetVisible: true))
        }
        XCTAssertEqual(guidance.effectiveViews, 3)
        XCTAssertEqual(guidance.snapshot(cameraPosition: .zero).capturedDirections, 1)
        XCTAssertFalse(guidance.observe(position: SIMD3(0.2, 0, 0), timestamp: 4, valid: false, recording: true, targetVisible: true))
        XCTAssertTrue(guidance.observe(position: SIMD3(0.4, 0, 0), timestamp: 5, valid: true, recording: true, targetVisible: false))
        XCTAssertEqual(guidance.effectiveViews, 3)
        XCTAssertFalse(guidance.observe(position: SIMD3(.nan, 0, 0), timestamp: 6, valid: true, recording: true, targetVisible: true))
        XCTAssertFalse(guidance.selectTarget(id: UUID(), position: SIMD3(.infinity, 0, 0)))
        XCTAssertTrue(guidance.snapshot(cameraPosition: .zero).dots.allSatisfy { $0.x.isFinite && $0.y.isFinite && $0.depth.isFinite })
    }

    func testTUSResumesAfterUncertainSuccessfulPatch() throws {
        let file = try NativeFiles.newCapture(extension: "mp4")
        try Data(repeating: 7, count: 1024).write(to: file)
        defer { try? NativeFiles.manager.removeItem(at: file) }
        var offset: Int64 = 0
        var patches = 0
        StubProtocol.handler = { request in
            XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer unit-token")
            XCTAssertEqual(request.value(forHTTPHeaderField: "Tus-Resumable"), "1.0.0")
            if request.httpMethod == "HEAD" { return (200, ["Upload-Offset": String(offset)], Data()) }
            XCTAssertEqual(request.httpMethod, "PATCH")
            XCTAssertEqual(request.value(forHTTPHeaderField: "Upload-Offset"), "0")
            XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "application/offset+octet-stream")
            patches += 1
            offset = 1024
            return (503, [:], Data())
        }
        let sent = try NativeUploader.tus(file: file, endpoint: URL(string: "http://example.invalid/files/")!, token: "unit-token",
                                          uploadId: "upload-id", filename: "video.mp4", contentType: "video/mp4", control: TaskControl(), progress: {_, _ in})
        XCTAssertEqual(sent, 1024)
        XCTAssertEqual(patches, 1)
    }

    func testTUSRejectsCrossOriginLocation() throws {
        let file = try NativeFiles.newCapture(extension: "mp4")
        try Data([1]).write(to: file)
        defer { try? NativeFiles.manager.removeItem(at: file) }
        StubProtocol.handler = { request in
            if request.httpMethod == "HEAD" { return (404, [:], Data()) }
            return (201, ["Location": "https://unrelated.invalid/files/id"], Data())
        }
        XCTAssertThrowsError(try NativeUploader.tus(file: file, endpoint: URL(string: "http://example.invalid/files/")!, token: "unit-token",
                                                  uploadId: "upload-id", filename: "video.mp4", contentType: "video/mp4", control: TaskControl(), progress: {_, _ in}))
    }

    func testCloudMultipartNeverSendsPlatformTokenToStorage() throws {
        let file = try NativeFiles.newCapture(extension: "mp4")
        try Data(repeating: 8, count: 1024).write(to: file)
        defer { try? NativeFiles.manager.removeItem(at: file) }
        var puts = 0
        var completed = false
        StubProtocol.handler = { request in
            let url = request.url!
            if url.host == "storage.invalid" {
                XCTAssertNil(request.value(forHTTPHeaderField: "Authorization"))
                XCTAssertEqual(request.httpMethod, "PUT")
                XCTAssertEqual(request.value(forHTTPHeaderField: "Content-Type"), "video/mp4")
                puts += 1
                return (200, ["ETag": "\"part-etag\""], Data())
            }
            XCTAssertEqual(request.value(forHTTPHeaderField: "Authorization"), "Bearer unit-token")
            let value: [String: Any]
            if url.path.hasSuffix("upload-status") { value = ["completed_parts": [["PartNumber": 1, "ETag": "\"already-done\""]]] }
            else if url.path.hasSuffix("multipart-part-url") {
                value = ["upload_url": "https://storage.invalid/video?signature=unit", "headers": ["Content-Type": "video/mp4"]]
            } else {
                XCTAssertTrue(url.path.hasSuffix("multipart-complete"))
                let body = try StubProtocol.body(request)
                guard let json = try JSONSerialization.jsonObject(with: body) as? [String: Any],
                      let parts = json["parts"] as? [[String: Any]], parts.count == 2 else {
                    XCTFail("Invalid multipart completion body")
                    throw NativeFailure.invalid("Invalid test completion body")
                }
                XCTAssertEqual(parts.count, 2)
                XCTAssertEqual(parts[0]["PartNumber"] as? Int, 1)
                XCTAssertEqual(parts[1]["PartNumber"] as? Int, 2)
                XCTAssertEqual(parts[1]["ETag"] as? String, "\"part-etag\"")
                completed = true
                value = [:]
            }
            return (200, ["Content-Type": "application/json"], try JSONSerialization.data(withJSONObject: ["data": value]))
        }
        let sent = try NativeUploader.multipart(file: file, platform: URL(string: "https://platform.invalid/api")!, token: "unit-token",
                                                fileId: 1, uploadId: "upload-id", partSize: 512, control: TaskControl(), progress: {_, _ in})
        XCTAssertEqual(sent, 1024)
        XCTAssertEqual(puts, 1)
        XCTAssertTrue(completed)
    }
}
