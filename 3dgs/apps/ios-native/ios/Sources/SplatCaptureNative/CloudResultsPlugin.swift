import Capacitor
import UIKit
import AVFoundation

@objc(CloudResultsPlugin)
public class CloudResultsPlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "CloudResultsPlugin"
    public let jsName = "CloudResults"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "prepareModel", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancelModel", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "openDownload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "thumbnail", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "clearFiles", returnType: CAPPluginReturnPromise)
    ]
    private let queue = DispatchQueue(label: "splatcapture.ios.models")
    private let thumbnails = DispatchQueue(label: "splatcapture.ios.thumbnails")
    private let lock = NSLock()
    private var downloads = [String: TaskControl]()
    private var cancelled = [String: Date]()
    private var downloadKeys = [String: String]()
    private var clearedPrefixes = Set<String>()
    private let maximum: Int64 = 512 * 1024 * 1024

    private func cleared(_ key: String) -> Bool {
        lock.lock(); defer { lock.unlock() }
        return clearedPrefixes.contains { key.hasPrefix($0) }
    }

    @objc func prepareModel(_ call: CAPPluginCall) {
        do {
            let url = try NativeFiles.httpURL(call.getString("url") ?? "")
            let key = call.getString("cacheKey") ?? ""
            let requestId = call.getString("requestId") ?? ""
            let expectedValue = call.getDouble("expectedBytes") ?? 0
            guard NativeFiles.validKey(key), NativeFiles.validKey(requestId), expectedValue.isFinite,
                  expectedValue >= 0, expectedValue <= Double(maximum), expectedValue.rounded(.down) == expectedValue,
                  !cleared(key) else {
                throw NativeFailure.invalid("Cell phone model exceeded 512MB or download parameters are invalid, please download complete PLY View")
            }
            let expected = Int64(expectedValue)
            let control = TaskControl()
            lock.lock()
            cancelled = cancelled.filter { Date().timeIntervalSince($0.value) < 60 }
            if cancelled.removeValue(forKey: requestId) != nil { control.cancel() }
            if downloads[requestId] != nil { lock.unlock(); throw NativeFailure.invalid("Model Download Request Repeated") }
            downloads[requestId] = control
            downloadKeys[requestId] = key
            lock.unlock()
            queue.async {
                var partial: URL?
                defer {
                    if let partial = partial { try? NativeFiles.manager.removeItem(at: partial) }
                    self.lock.lock(); self.downloads.removeValue(forKey: requestId); self.downloadKeys.removeValue(forKey: requestId); self.lock.unlock()
                }
                do {
                    try control.check()
                    if self.cleared(key) { throw NativeFailure.cancelled }
                    let directory = try NativeFiles.root("cloud-models")
                    let destination = directory.appendingPathComponent(key).appendingPathExtension("sog")
                    try NativeCache.prune(directory, budget: 768 * 1024 * 1024 - max(expected, 0), age: 3 * 86400, protecting: [destination.lastPathComponent])
                    if !call.getBool("refresh", false), let size = try? NativeFiles.size(destination), size > 0,
                       (expected == 0 || size == expected) {
                        NativeCache.touch(destination)
                        self.notifyListeners("modelDownloadProgress", data: ["requestId": requestId, "loadedBytes": size, "totalBytes": size, "percent": 100])
                        call.resolve(["path": destination.absoluteString]); return
                    }
                    let temporary = directory.appendingPathComponent(UUID().uuidString).appendingPathExtension("part")
                    partial = temporary
                    var lastProgress: TimeInterval = 0
                    try NativeNetwork.download(url, to: temporary, expected: expected, limit: self.maximum, control: control) { loaded, total in
                        let now = Date().timeIntervalSinceReferenceDate
                        guard now - lastProgress >= 0.15 else { return }
                        lastProgress = now
                        self.notifyListeners("modelDownloadProgress", data: ["requestId": requestId, "loadedBytes": loaded,
                                                                            "totalBytes": total, "percent": total > 0 ? min(99, Double(loaded) * 100 / Double(total)) : 0])
                    }
                    try control.check()
                    if self.cleared(key) { throw NativeFailure.cancelled }
                    try NativeCache.publish(temporary, to: destination)
                    partial = nil
                    try NativeCache.prune(directory, budget: 768 * 1024 * 1024, age: 3 * 86400, protecting: [destination.lastPathComponent])
                    let size = try NativeFiles.size(destination)
                    self.notifyListeners("modelDownloadProgress", data: ["requestId": requestId, "loadedBytes": size, "totalBytes": size, "percent": 100])
                    call.resolve(["path": destination.absoluteString])
                } catch { call.reject(error.localizedDescription) }
            }
        } catch { call.reject(error.localizedDescription) }
    }

    @objc func cancelModel(_ call: CAPPluginCall) {
        let requestId = call.getString("requestId") ?? ""
        guard NativeFiles.validKey(requestId) else { call.reject("Download request invalid"); return }
        lock.lock()
        let control = downloads[requestId]
        if control == nil { cancelled[requestId] = Date() }
        lock.unlock()
        control?.cancel()
        call.resolve()
    }

    @objc func openDownload(_ call: CAPPluginCall) {
        do {
            let url = try NativeFiles.httpURL(call.getString("url") ?? "")
            DispatchQueue.main.async {
                UIApplication.shared.open(url, options: [:]) { success in
                    if success { call.resolve() } else { call.reject("Could not open system browser to download file") }
                }
            }
        } catch { call.reject(error.localizedDescription) }
    }

    @objc func thumbnail(_ call: CAPPluginCall) {
        thumbnails.async {
            do {
                let url = try NativeFiles.httpURL(call.getString("url") ?? "")
                let key = call.getString("cacheKey") ?? ""
                guard NativeFiles.validKey(key), !self.cleared(key) else { throw NativeFailure.invalid("Cover Parameter Invalid") }
                let directory = try NativeFiles.root("cloud-thumbnails")
                let destination = directory.appendingPathComponent(key).appendingPathExtension("jpg")
                try NativeCache.prune(directory, budget: 32 * 1024 * 1024, age: 3 * 86400, protecting: [destination.lastPathComponent])
                let jpeg: Data
                if let size = try? NativeFiles.size(destination), size > 0, size <= 256 * 1024 {
                    jpeg = try Data(contentsOf: destination)
                    NativeCache.touch(destination)
                } else {
                    let generator = AVAssetImageGenerator(asset: AVURLAsset(url: url))
                    generator.appliesPreferredTrackTransform = true
                    generator.maximumSize = CGSize(width: 256, height: 256)
                    let image = try generator.copyCGImage(at: CMTime(seconds: 0.1, preferredTimescale: 600), actualTime: nil)
                    guard let encoded = UIImage(cgImage: image).jpegData(compressionQuality: 0.8), encoded.count <= 256 * 1024 else {
                        throw NativeFailure.invalid("Video cover not available for now")
                    }
                    jpeg = encoded
                    if self.cleared(key) { throw NativeFailure.cancelled }
                    try jpeg.write(to: destination, options: .atomic)
                }
                call.resolve(["dataUrl": "data:image/jpeg;base64," + jpeg.base64EncodedString()])
            } catch { call.reject("Video cover not available for now") }
        }
    }

    @objc func clearFiles(_ call: CAPPluginCall) {
        guard let values = call.getArray("fileIds", NSNumber.self), values.count <= 2000,
              values.allSatisfy({ $0.doubleValue.isFinite && $0.doubleValue > 0 && $0.doubleValue <= 9007199254740991 && $0.doubleValue.rounded(.down) == $0.doubleValue }) else {
            call.reject("Clear file number is invalid"); return
        }
        let prefixes = Set(values.map { "file-\($0.int64Value)-" })
        lock.lock()
        clearedPrefixes.formUnion(prefixes)
        let controls = downloadKeys.compactMap { pair in prefixes.contains(where: { pair.value.hasPrefix($0) }) ? downloads[pair.key] : nil }
        lock.unlock()
        for control in controls { control.cancel() }
        // Serialize after both download and thumbnail writers; late callbacks
        // cannot restore a just-deleted version's on-device files.
        queue.async { self.thumbnails.async {
            do {
                for name in ["cloud-models", "cloud-thumbnails"] {
                    let directory = try NativeFiles.root(name)
                    for file in try NativeFiles.manager.contentsOfDirectory(at: directory, includingPropertiesForKeys: [.isRegularFileKey, .isSymbolicLinkKey]) {
                        let properties = try file.resourceValues(forKeys: [.isRegularFileKey, .isSymbolicLinkKey])
                        if properties.isRegularFile == true, properties.isSymbolicLink != true,
                           prefixes.contains(where: { file.lastPathComponent.hasPrefix($0) }) {
                            try NativeFiles.manager.removeItem(at: file)
                        }
                    }
                }
                call.resolve()
            } catch { call.reject("This version of the machine cache cleanup failed") }
        } }
    }
}
