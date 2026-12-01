import AVFoundation
import Foundation
import ZIPFoundation
#if canImport(CanonicalMediaKit)
import CanonicalMediaKit
#endif

/// Strict experimental profile. Never substitute the older AVFoundation
/// luma selector for a build that doesn't contain the canonical decoder.
enum VideoFrameArchive {
    static let bundleID = "com.guanzhen.splatcapture.cloud.framestage"

    struct Source {
        let file: URL
        let duration: Double

        static func load(_ file: URL) async throws -> Source {
            let asset = AVURLAsset(url: file)
            let duration = try await asset.load(.duration).seconds
            guard duration.isFinite, duration > 0 else { throw NativeFailure.invalid("Could not read video for long") }
            return Source(file: file, duration: duration)
        }
    }

    static func build(_ source: Source, minimum: Int, control: TaskControl,
                      progress: (String, Int) -> Void) throws -> [String: Any] {
        #if canImport(CanonicalMediaKit)
        return try withoutActuallyEscaping(progress) { notify in
            try canonical(source, minimum: minimum, control: control, progress: notify)
        }
        #else
        throw NativeFailure.invalid("This package is not available. A100 Same frame selection component, not replaced by approximation algorithms")
        #endif
    }
}

#if canImport(CanonicalMediaKit)
private extension VideoFrameArchive {
    struct Time: Encodable, Equatable {
        let value: Int64
        let num: Int32
        let den: Int32
        var seconds: Double { Double(value)*Double(num)/Double(den) }
    }
    struct Pick: Encodable {
        let filename: String
        let sourceIndex: Int64
        let ptsValue: Int64
        let ptsTimescale: Int32
        let ptsNumerator: Int32
        let width: Int32
        let height: Int32
    }
    struct Manifest: Encodable {
        let profile: String
        let durationSeconds: Double
        let decodedFrames: Int
        let selected: [Pick]
    }

    final class Scan {
        let source: Source, control: TaskControl, progress: (String, Int) -> Void
        var scores = [Double](), times = [Time](), last = -1, failure: Error?
        init(_ source: Source, _ control: TaskControl, _ progress: @escaping (String, Int) -> Void) {
            self.source = source; self.control = control; self.progress = progress
        }
        func ingest(_ ordinal: Int64, _ time: Time, _ score: Double) throws {
            try control.check()
            guard ordinal == times.count, time.num > 0, time.den > 0, score.isFinite, score >= 0,
                  times.last.map({ $0.seconds <= time.seconds }) ?? true else {
                throw NativeFailure.invalid("Invalid candidate frame or presentation timestamp.")
            }
            times.append(time); scores.append(score)
            let percent = Int(100 * min(1, max(0, (time.seconds-times[0].seconds)/source.duration)))
            if percent != last { last = percent; progress("scoring", percent) }
        }
    }

    final class Export {
        let work: URL, archive: Archive, scan: Scan, selected: [Int64]
        var picks = [Pick](), last = -1, failure: Error?
        init(_ work: URL, _ archive: Archive, _ scan: Scan, _ selected: [Int64]) {
            self.work = work; self.archive = archive; self.scan = scan; self.selected = selected
        }
        func ingest(_ ordinal: Int64, _ time: Time, _ width: Int32, _ height: Int32,
                    _ bytes: UnsafePointer<UInt8>?, _ length: Int) throws {
            try scan.control.check()
            guard picks.count < selected.count, ordinal == selected[picks.count], time == scan.times[Int(ordinal)],
                  let bytes, length > 0, width > 0, height > 0, max(width,height) <= 1920 else {
                throw NativeFailure.invalid("The exported frame does not match the selected source frame.")
            }
            let name = String(format: "frame_%010lld.jpg", ordinal), file = work.appendingPathComponent(name)
            try Data(bytes: bytes, count: length).write(to: file)
            defer { try? NativeFiles.manager.removeItem(at: file) }
            try archive.addEntry(with: name, relativeTo: work, compressionMethod: .none)
            picks.append(Pick(filename: name, sourceIndex: ordinal, ptsValue: time.value, ptsTimescale: time.den,
                              ptsNumerator: time.num, width: width, height: height))
            let percent = 100 * picks.count / selected.count
            if percent != last { last = percent; scan.progress("exporting", percent) }
        }
    }

    static func canonical(_ source: Source, minimum: Int, control: TaskControl,
                          progress: @escaping (String, Int) -> Void) throws -> [String: Any] {
        let started = ProcessInfo.processInfo.systemUptime
        let scan = Scan(source, control, progress)
        var message = [CChar](repeating: 0, count: 160)
        let reader = Unmanaged.passUnretained(scan).toOpaque()
        let scanStatus = source.file.path.withCString { path in
            message.withUnsafeMutableBufferPointer { error in
                sc_score_video(path, { userdata, ordinal, value, num, den, score in
                    let scan = Unmanaged<Scan>.fromOpaque(userdata!).takeUnretainedValue()
                    do { try scan.ingest(ordinal, Time(value: value, num: num, den: den), score); return 0 }
                    catch { scan.failure = error; return 1 }
                }, reader, error.baseAddress, error.count)
            }
        }
        if let failure = scan.failure { throw failure }
        guard scanStatus == 0 else { throw NativeFailure.invalid("A100 This video is not supported by the same decoded version: \(String(cString: message))") }
        let selected = VideoFrameBestN.choose(scan.scores).map(Int64.init)
        let scoringSeconds = ProcessInfo.processInfo.systemUptime - started
        guard selected.count >= minimum else {
            throw NativeFailure.invalid("Cell phone’s been selected. \(selected.count) Chang, upload at least. \(minimum) Chang. The original film can still be uploaded alone.")
        }
        try control.check()
        let output = try NativeFiles.newCapture(extension: "zip")
        let work = try NativeFiles.root("imports").appendingPathComponent(UUID().uuidString, isDirectory: true)
        try NativeFiles.manager.createDirectory(at: work, withIntermediateDirectories: false)
        var keep = false
        defer {
            try? NativeFiles.manager.removeItem(at: work)
            if !keep { try? NativeFiles.manager.removeItem(at: output) }
        }
        let archive = try Archive(url: output, accessMode: .create)
        let export = Export(work, archive, scan, selected)
        let writer = Unmanaged.passUnretained(export).toOpaque()
        progress("exporting", 0)
        let exportStatus = source.file.path.withCString { path in
            selected.withUnsafeBufferPointer { indices in
                message.withUnsafeMutableBufferPointer { error in
                    sc_export_video(path, indices.baseAddress, indices.count, { userdata, ordinal, value, num, den, width, height, bytes, size in
                        let export = Unmanaged<Export>.fromOpaque(userdata!).takeUnretainedValue()
                        do {
                            try autoreleasepool { try export.ingest(ordinal, Time(value: value, num: num, den: den), width, height, bytes, size) }
                            return 0
                        } catch { export.failure = error; return 1 }
                    }, writer, error.baseAddress, error.count)
                }
            }
        }
        if let failure = export.failure { throw failure }
        guard exportStatus == 0, export.picks.count == selected.count else {
            throw NativeFailure.invalid("Could not close temporary folder: %s: \(String(cString: message))")
        }
        try control.check()
        let manifest = "frame-timestamps.json", version = String(cString: sc_media_version())
        let plan = Manifest(profile: version, durationSeconds: source.duration, decodedFrames: scan.times.count, selected: export.picks)
        try JSONEncoder().encode(plan).write(to: work.appendingPathComponent(manifest))
        try archive.addEntry(with: manifest, relativeTo: work, compressionMethod: .none)
        var result = try NativeFiles.result(output, type: "application/zip")
        result["frameCount"] = selected.count; result["candidateCount"] = scan.times.count
        result["scoringSeconds"] = scoringSeconds
        result["exportSeconds"] = ProcessInfo.processInfo.systemUptime - started - scoringSeconds
        keep = true
        return result
    }
}
#endif
