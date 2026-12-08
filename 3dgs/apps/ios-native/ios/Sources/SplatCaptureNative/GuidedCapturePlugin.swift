import Capacitor
import UIKit
import ARKit
import AVFoundation
import PhotosUI
import UniformTypeIdentifiers
import CryptoKit
import ImageIO
import ZIPFoundation

@objc(GuidedCapturePlugin)
public class GuidedCapturePlugin: CAPPlugin, CAPBridgedPlugin, PHPickerViewControllerDelegate, UIDocumentPickerDelegate, UIAdaptivePresentationControllerDelegate {
    public let identifier = "GuidedCapturePlugin"
    public let jsName = "GuidedCapture"
    public let pluginMethods: [CAPPluginMethod] = [
        CAPPluginMethod(name: "startCapture", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "selectVideo", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "selectImages", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "selectImageArchive", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "prepareVideoFrames", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "cancelVideoFrames", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "hashCapture", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "readCaptureChunk", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "uploadCapture", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "uploadCaptureMultipart", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "pauseUpload", returnType: CAPPluginReturnPromise),
        CAPPluginMethod(name: "deleteCapture", returnType: CAPPluginReturnPromise)
    ]
    private var mediaCall: CAPPluginCall?
    private var pickingImages = false
    private let fileQueue = DispatchQueue(label: "splatcapture.ios.files")
    private let frameQueue = DispatchQueue(label: "splatcapture.ios.frame-stage", qos: .userInitiated)
    // Main queue only; TaskControl protects its cancellation state across queues.
    private var frameControl: TaskControl?
    private let uploadQueue = DispatchQueue(label: "splatcapture.ios.upload")
    private let uploadLock = NSLock()
    private var uploadControl: TaskControl?
    private var uploadPath: String?
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid

    private func onMain(_ action: @escaping () -> Void) { DispatchQueue.main.async(execute: action) }

    private func beginMedia(_ call: CAPPluginCall) -> Bool {
        guard mediaCall == nil, bridge?.viewController != nil else {
            call.reject("Photographed or selected operation already in place, please finish the current operation"); return false
        }
        mediaCall = call
        return true
    }

    private func finishMedia(_ result: Result<[String: Any], Error>) {
        onMain {
            let call = self.mediaCall
            self.mediaCall = nil
            switch result {
            case .success(let value): call?.resolve(value)
            case .failure(let error): call?.reject(error.localizedDescription)
            }
        }
    }

    @objc func startCapture(_ call: CAPPluginCall) {
        onMain {
            guard self.beginMedia(call) else { return }
            guard ARWorldTrackingConfiguration.isSupported else {
                self.finishMedia(.success(["cancelled": true, "unsupported": true, "reason": "The current device does not support space tracking. Use a system camera to film and select video"])); return
            }
            AVCaptureDevice.requestAccess(for: .video) { allowed in
                self.onMain {
                    guard allowed else {
                        self.finishMedia(.failure(NativeFailure.invalid("Please allow in the system settings SplatCapture Use camera"))); return
                    }
                    // Preserve the object mode in native code, but the App's
                    // capture entry is exclusively indoor scene scanning.
                    let controller = GuidedCaptureController(mode: .indoorScene, guideMode: call.getString("guideMode"))
                    controller.completed = { [weak self] result in self?.finishMedia(result) }
                    controller.modalPresentationStyle = .fullScreen
                    self.bridge?.viewController?.present(controller, animated: true)
                }
            }
        }
    }

    @objc func selectVideo(_ call: CAPPluginCall) { presentPicker(call, images: false) }
    @objc func selectImages(_ call: CAPPluginCall) { presentPicker(call, images: true) }

    private func presentPicker(_ call: CAPPluginCall, images: Bool) {
        onMain {
            guard self.beginMedia(call) else { return }
            self.pickingImages = images
            var configuration = PHPickerConfiguration()
            configuration.filter = images ? .images : .videos
            configuration.selectionLimit = images ? call.getInt("maxImages").map { min(10000, max(2, $0)) } ?? 0 : 1
            configuration.selection = .ordered
            configuration.preferredAssetRepresentationMode = .current
            let picker = PHPickerViewController(configuration: configuration)
            picker.delegate = self
            self.bridge?.viewController?.present(picker, animated: true) { picker.presentationController?.delegate = self }
        }
    }

    public func picker(_ picker: PHPickerViewController, didFinishPicking results: [PHPickerResult]) {
        let images = pickingImages
        picker.dismiss(animated: true)
        guard !results.isEmpty else { finishMedia(.success(["cancelled": true])); return }
        let minimum = min(10000, max(2, mediaCall?.getInt("minImages") ?? 2))
        if images && results.count < minimum {
            finishMedia(.failure(NativeFailure.invalid("At least. \(minimum) A picture of the same scene. \(results.count) Chang. Please by-election before uploading.")))
            return
        }
        fileQueue.async {
            if images { self.packImages(results) }
            else {
                do {
                    let imported = try self.importFile(results[0].itemProvider, type: UTType.movie.identifier)
                    let suggested = results[0].itemProvider.suggestedName ?? "video"
                    let filename = URL(fileURLWithPath: suggested).deletingPathExtension().lastPathComponent + ".mp4"
                    if imported.pathExtension.lowercased() == "mp4" {
                        var result = try NativeFiles.result(imported, type: "video/mp4")
                        result["filename"] = filename
                        self.finishMedia(.success(result))
                    } else {
                        NativeFiles.mp4(imported) { converted in
                            defer { try? NativeFiles.manager.removeItem(at: imported) }
                            do {
                                var result = try NativeFiles.result(converted.get(), type: "video/mp4")
                                result["filename"] = filename
                                self.finishMedia(.success(result))
                            } catch { self.finishMedia(.failure(error)) }
                        }
                    }
                } catch { self.finishMedia(.failure(error)) }
            }
        }
    }

    private func importFile(_ provider: NSItemProvider, type: String) throws -> URL {
        let finished = DispatchSemaphore(value: 0)
        var outcome: Result<URL, Error> = .failure(NativeFailure.invalid("Could not read album file"))
        provider.loadFileRepresentation(forTypeIdentifier: type) { source, _ in
            do {
                guard let source = source else { throw NativeFailure.invalid("Could not close temporary folder: %s iCloud File Downloaded") }
                let suffix = source.pathExtension.isEmpty ? "media" : source.pathExtension
                let destination = try NativeFiles.newCapture(extension: suffix)
                try NativeFiles.manager.copyItem(at: source, to: destination)
                outcome = .success(destination)
            } catch { outcome = .failure(error) }
            finished.signal()
        }
        finished.wait()
        return try outcome.get()
    }

    private func packImages(_ results: [PHPickerResult]) {
        var archiveURL: URL?
        var work: URL?
        do {
            guard results.count >= 2 else { throw NativeFailure.invalid("Please select at least two photographs of the same scene.") }
            let directory = try NativeFiles.root("imports").appendingPathComponent(UUID().uuidString, isDirectory: true)
            work = directory
            try NativeFiles.manager.createDirectory(at: directory, withIntermediateDirectories: false)
            let destination = try NativeFiles.newCapture(extension: "zip")
            archiveURL = destination
            let archive = try Archive(url: destination, accessMode: .create)
            for (index, result) in results.enumerated() {
                try autoreleasepool {
                    let imported = try importFile(result.itemProvider, type: UTType.image.identifier)
                    defer { try? NativeFiles.manager.removeItem(at: imported) }
                    guard let source = CGImageSourceCreateWithURL(imported as CFURL, nil),
                          let properties = CGImageSourceCopyPropertiesAtIndex(source, 0, nil) as? [String: Any] else {
                        throw NativeFailure.invalid("Photo decode failed")
                    }
                    let maxDimension = max(properties[kCGImagePropertyPixelWidth as String] as? Int ?? 0,
                                           properties[kCGImagePropertyPixelHeight as String] as? Int ?? 0)
                    guard maxDimension > 0,
                          let image = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                            kCGImageSourceCreateThumbnailFromImageAlways: true,
                            kCGImageSourceCreateThumbnailWithTransform: true,
                            kCGImageSourceThumbnailMaxPixelSize: maxDimension
                          ] as CFDictionary), let jpeg = UIImage(cgImage: image).jpegData(compressionQuality: 0.95) else {
                        throw NativeFailure.invalid("Photo conversion failed")
                    }
                    let name = String(format: "frame_%06d.jpg", index + 1)
                    let imageFile = directory.appendingPathComponent(name)
                    try jpeg.write(to: imageFile, options: .atomic)
                    try archive.addEntry(with: name, relativeTo: directory, compressionMethod: .none)
                    try NativeFiles.manager.removeItem(at: imageFile)
                }
                notifyListeners("imagePackProgress", data: ["percent": (index + 1) * 100 / results.count])
            }
            finishMedia(.success(try NativeFiles.result(destination, type: "application/zip")))
            archiveURL = nil
        } catch { finishMedia(.failure(error)) }
        if let archiveURL = archiveURL { try? NativeFiles.manager.removeItem(at: archiveURL) }
        if let work = work { try? NativeFiles.manager.removeItem(at: work) }
    }

    @objc func selectImageArchive(_ call: CAPPluginCall) {
        onMain {
            guard self.beginMedia(call) else { return }
            let picker = UIDocumentPickerViewController(forOpeningContentTypes: [.zip], asCopy: true)
            picker.delegate = self
            self.bridge?.viewController?.present(picker, animated: true) { picker.presentationController?.delegate = self }
        }
    }

    public func documentPicker(_ controller: UIDocumentPickerViewController, didPickDocumentsAt urls: [URL]) {
        guard let source = urls.first else { finishMedia(.success(["cancelled": true])); return }
        fileQueue.async {
            let scoped = source.startAccessingSecurityScopedResource()
            defer { if scoped { source.stopAccessingSecurityScopedResource() } }
            do {
                let destination = try NativeFiles.newCapture(extension: "zip")
                try NativeFiles.manager.copyItem(at: source, to: destination)
                var result = try NativeFiles.result(destination, type: "application/zip")
                result["filename"] = source.lastPathComponent
                self.finishMedia(.success(result))
            } catch { self.finishMedia(.failure(error)) }
        }
    }

    public func documentPickerWasCancelled(_ controller: UIDocumentPickerViewController) { finishMedia(.success(["cancelled": true])) }
    public func presentationControllerDidDismiss(_ presentationController: UIPresentationController) { finishMedia(.success(["cancelled": true])) }

    @objc func prepareVideoFrames(_ call: CAPPluginCall) {
        onMain {
            guard Bundle.main.bundleIdentifier == VideoFrameArchive.bundleID else {
                call.reject("Only iOS Frame Test Edition supports this function"); return
            }
            guard self.frameControl == nil else { call.reject("_Other Organiser"); return }
            let file: URL
            do {
                file = try NativeFiles.capture(call.getString("path") ?? "")
                guard ["mp4", "mov", "m4v"].contains(file.pathExtension.lowercased()) else {
                    throw NativeFailure.invalid("Please select the video from your cell phone.")
                }
            } catch { call.reject(error.localizedDescription); return }
            let control = TaskControl()
            let minimum = max(20, min(VideoFrameBestN.maximum, call.getInt("minImages") ?? 20))
            self.frameControl = control
            let finish: (Result<[String: Any], Error>) -> Void = { result in
                self.onMain {
                    self.frameControl = nil
                    switch result {
                    case .success(let value):
                        if control.cancelled, let path = value["path"] as? String, let zip = try? NativeFiles.capture(path) {
                            try? NativeFiles.manager.removeItem(at: zip)
                            call.resolve(["cancelled": true])
                        } else { call.resolve(value) }
                    case .failure(let error):
                        if control.cancelled { call.resolve(["cancelled": true]) }
                        else { call.reject(error.localizedDescription) }
                    }
                }
            }
            Task {
                do {
                    let source = try await VideoFrameArchive.Source.load(file)
                    self.frameQueue.async {
                        finish(Result {
                            try VideoFrameArchive.build(source, minimum: minimum, control: control) { phase, percent in
                                self.onMain { self.notifyListeners("videoFrameProgress", data: ["phase": phase, "percent": percent]) }
                            }
                        })
                    }
                } catch { finish(.failure(error)) }
            }
        }
    }

    @objc func cancelVideoFrames(_ call: CAPPluginCall) {
        onMain {
            self.frameControl?.cancel()
            call.resolve()
        }
    }

    @objc func readCaptureChunk(_ call: CAPPluginCall) {
        fileQueue.async {
            do {
                let file = try NativeFiles.capture(call.getString("path") ?? "")
                let offset = call.getDouble("offset") ?? -1
                let length = call.getInt("length") ?? 0
                let size = try NativeFiles.size(file)
                guard offset.isFinite, offset >= 0, offset.rounded(.down) == offset,
                      offset <= 9_007_199_254_740_991, length > 0, length <= 5 * 1024 * 1024,
                      offset <= Double(size) - Double(length) else {
                    throw NativeFailure.invalid("Ineffectual replicas")
                }
                let handle = try FileHandle(forReadingFrom: file)
                defer { try? handle.close() }
                try handle.seek(toOffset: UInt64(offset))
                var data = Data()
                while data.count < length {
                    guard let part = try handle.read(upToCount: length - data.count), !part.isEmpty else {
                        throw NativeFailure.invalid("Complementary material reading incomplete.")
                    }
                    data.append(part)
                }
                call.resolve(["base64": data.base64EncodedString(), "bytes": data.count])
            } catch { call.reject("Could not read supplement material fraction") }
        }
    }

    @objc func hashCapture(_ call: CAPPluginCall) {
        fileQueue.async {
            do {
                let file = try NativeFiles.capture(call.getString("path") ?? "")
                let handle = try FileHandle(forReadingFrom: file)
                defer { try? handle.close() }
                var hash = Insecure.MD5()
                while let chunk = try handle.read(upToCount: 1024 * 1024), !chunk.isEmpty { hash.update(data: chunk) }
                let md5 = hash.finalize().map { String(format: "%02x", $0) }.joined()
                call.resolve(["md5": md5, "size": try NativeFiles.size(file)])
            } catch { call.reject(error.localizedDescription) }
        }
    }

    @objc func uploadCapture(_ call: CAPPluginCall) {
        upload(call) { file, control, progress in
            try NativeUploader.tus(file: file, endpoint: NativeFiles.httpURL(call.getString("endpoint") ?? ""),
                                   token: call.getString("token") ?? "", uploadId: call.getString("uploadId") ?? "",
                                   filename: call.getString("filename") ?? file.lastPathComponent,
                                   contentType: call.getString("contentType") ?? "video/mp4", control: control, progress: progress)
        }
    }

    @objc func uploadCaptureMultipart(_ call: CAPPluginCall) {
        upload(call) { file, control, progress in
            try NativeUploader.multipart(file: file, platform: NativeFiles.httpURL(call.getString("platformBaseUrl") ?? ""),
                                         token: call.getString("token") ?? "", fileId: call.getInt("fileId") ?? 0,
                                         uploadId: call.getString("uploadId") ?? "", partSize: call.getInt("partSize") ?? 5 * 1024 * 1024,
                                         control: control, progress: progress)
        }
    }

    private func upload(_ call: CAPPluginCall, operation: @escaping (URL, TaskControl, @escaping (Int64, Int64) -> Void) throws -> Int64) {
        let control = TaskControl()
        uploadLock.lock()
        if uploadControl != nil { uploadLock.unlock(); call.reject("Video already being uploaded"); return }
        uploadControl = control
        uploadPath = call.getString("path")
        uploadLock.unlock()
        onMain {
            self.backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "SplatCaptureUpload") {
                control.cancel()
                if self.backgroundTask != .invalid {
                    UIApplication.shared.endBackgroundTask(self.backgroundTask)
                    self.backgroundTask = .invalid
                }
            }
            self.uploadQueue.async {
                let outcome: Result<Int64, Error>
                do {
                    let file = try NativeFiles.capture(call.getString("path") ?? "")
                    var lastProgress: TimeInterval = 0
                    let bytes = try operation(file, control) { sent, total in
                        let now = Date().timeIntervalSinceReferenceDate
                        guard now - lastProgress >= 0.15 || sent == total else { return }
                        lastProgress = now
                        self.notifyListeners("uploadProgress", data: ["sent": sent, "total": total, "percent": Double(sent) * 100 / Double(max(1, total))])
                    }
                    outcome = .success(bytes)
                } catch { outcome = .failure(error) }
                self.onMain {
                    if self.backgroundTask != .invalid {
                        UIApplication.shared.endBackgroundTask(self.backgroundTask)
                        self.backgroundTask = .invalid
                    }
                    self.uploadLock.lock()
                    self.uploadControl = nil
                    self.uploadPath = nil
                    self.uploadLock.unlock()
                    switch outcome {
                    case .success(let bytes): call.resolve(["sent": bytes, "total": bytes])
                    case .failure(let error): call.reject(error.localizedDescription)
                    }
                }
            }
        }
    }

    @objc func pauseUpload(_ call: CAPPluginCall) {
        uploadLock.lock()
        let control = uploadControl
        uploadLock.unlock()
        control?.cancel()
        call.resolve()
    }

    @objc func deleteCapture(_ call: CAPPluginCall) {
        let path = call.getString("path") ?? ""
        uploadLock.lock()
        let active = uploadPath == path
        uploadLock.unlock()
        guard !active else { call.reject("Uploading video cannot be deleted"); return }
        fileQueue.async {
            do {
                let file = try NativeFiles.capture(path)
                try NativeFiles.manager.removeItem(at: file)
                call.resolve(["deleted": true])
            } catch { call.reject(error.localizedDescription) }
        }
    }
}
