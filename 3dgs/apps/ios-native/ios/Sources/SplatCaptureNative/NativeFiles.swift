import Foundation
import AVFoundation

enum NativeFailure: LocalizedError {
    case invalid(String)
    case http(Int)
    case cancelled
    case transport

    var errorDescription: String? {
        switch self {
        case .invalid(let message): return message
        case .http(let status): return "Service request failed (%1)HTTP \(status))"
        case .cancelled: return "Operation suspended or cancelled"
        case .transport: return "Network connection is down. Check the network and try again."
        }
    }
}

enum NativeFiles {
    static let manager = FileManager.default

    static func root(_ name: String) throws -> URL {
        let base = try manager.url(for: .applicationSupportDirectory, in: .userDomainMask, appropriateFor: nil, create: true)
        var directory = base.appendingPathComponent("SplatCapture", isDirectory: true).appendingPathComponent(name, isDirectory: true)
        try manager.createDirectory(at: directory, withIntermediateDirectories: true)
        var values = URLResourceValues()
        values.isExcludedFromBackup = true
        try directory.setResourceValues(values)
        return directory
    }

    static func newCapture(extension suffix: String) throws -> URL {
        try root("captures").appendingPathComponent(UUID().uuidString.lowercased()).appendingPathExtension(suffix)
    }

    static func capture(_ path: String) throws -> URL {
        let directory = try root("captures").resolvingSymlinksInPath()
        let url = URL(fileURLWithPath: path).resolvingSymlinksInPath().standardizedFileURL
        guard url.deletingLastPathComponent() == directory,
              try url.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile == true else {
            throw NativeFailure.invalid("Not a valid file saved by application")
        }
        return url
    }

    static func size(_ url: URL) throws -> Int64 {
        let attributes = try manager.attributesOfItem(atPath: url.path)
        return (attributes[.size] as? NSNumber)?.int64Value ?? 0
    }

    static func result(_ url: URL, type: String, duration: Double = 0, coverage: Int = 0, views: Int = 0) throws -> [String: Any] {
        let bytes = try size(url)
        guard bytes > 0 else { throw NativeFailure.invalid("File is empty") }
        let modified = try manager.attributesOfItem(atPath: url.path)[.modificationDate] as? Date ?? Date()
        return ["cancelled": false, "path": url.path, "filename": url.lastPathComponent,
                "size": bytes, "contentType": type, "lastModified": modified.timeIntervalSince1970 * 1000,
                "durationMs": duration * 1000, "coverage": coverage, "effectiveViews": views]
    }

    static func httpURL(_ string: String) throws -> URL {
        guard let url = URL(string: string), let scheme = url.scheme?.lowercased(),
              ["https", "http"].contains(scheme), let host = url.host, !host.isEmpty,
              url.user == nil, url.password == nil, url.fragment == nil else {
            throw NativeFailure.invalid("Invalid file or service address")
        }
        return url
    }

    static func sameOrigin(_ first: URL, _ second: URL) -> Bool {
        func port(_ url: URL) -> Int { url.port ?? (url.scheme?.lowercased() == "https" ? 443 : 80) }
        return first.scheme?.lowercased() == second.scheme?.lowercased()
            && first.host?.lowercased() == second.host?.lowercased() && port(first) == port(second)
    }

    static func validKey(_ key: String) -> Bool {
        key.range(of: "^[a-zA-Z0-9-]{1,128}$", options: .regularExpression) != nil
    }

    static func mp4(_ source: URL, completion: @escaping (Result<URL, Error>) -> Void) {
        do {
            let destination = try newCapture(extension: "mp4")
            guard let exporter = AVAssetExportSession(asset: AVURLAsset(url: source), presetName: AVAssetExportPresetPassthrough),
                  exporter.supportedFileTypes.contains(.mp4) else {
                throw NativeFailure.invalid("This video cannot be converted to MP4, select the video taken by the camera")
            }
            exporter.outputURL = destination
            exporter.outputFileType = .mp4
            exporter.shouldOptimizeForNetworkUse = true
            exporter.exportAsynchronously {
                if exporter.status == .completed { completion(.success(destination)) }
                else {
                    try? manager.removeItem(at: destination)
                    completion(.failure(NativeFailure.invalid("Video import failed. Make sure the original video is downloaded to the cell phone")))
                }
            }
        } catch { completion(.failure(error)) }
    }
}

final class TaskControl {
    private let lock = NSLock()
    private var stopped = false
    private var active: URLSessionTask?

    var cancelled: Bool { lock.lock(); defer { lock.unlock() }; return stopped }

    func check() throws {
        if cancelled { throw NativeFailure.cancelled }
    }

    func install(_ task: URLSessionTask) {
        lock.lock()
        active = task
        let shouldCancel = stopped
        lock.unlock()
        if shouldCancel { task.cancel() }
    }

    func cancel() {
        lock.lock()
        stopped = true
        let task = active
        lock.unlock()
        task?.cancel()
    }

    func retryWait(_ attempt: Int) throws {
        let end = Date().addingTimeInterval(min(30, pow(2, Double(attempt))))
        while Date() < end {
            try check()
            Thread.sleep(forTimeInterval: 0.1)
        }
        try check()
    }
}
