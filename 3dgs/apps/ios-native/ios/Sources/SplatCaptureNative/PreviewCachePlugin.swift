import Capacitor
import Foundation

@objc(PreviewCachePlugin)
public class PreviewCachePlugin: CAPPlugin, CAPBridgedPlugin {
    public let identifier = "PreviewCachePlugin"
    public let jsName = "PreviewCache"
    public let pluginMethods: [CAPPluginMethod] = [CAPPluginMethod(name: "prepare", returnType: CAPPluginReturnPromise)]
    private let queue = DispatchQueue(label: "splatcapture.ios.previews")

    @objc func prepare(_ call: CAPPluginCall) {
        queue.async {
            var partial: URL?
            defer { if let partial = partial { try? NativeFiles.manager.removeItem(at: partial) } }
            do {
                let url = try NativeFiles.httpURL(call.getString("url") ?? "")
                let key = call.getString("cacheKey") ?? ""
                guard NativeFiles.validKey(key) else { throw NativeFailure.invalid("Invalid Preview Parameter") }
                let directory = try NativeFiles.root("preview-videos")
                let destination = directory.appendingPathComponent(key).appendingPathExtension("mp4")
                try NativeCache.prune(directory, budget: 1024 * 1024 * 1024, age: 7 * 86400, protecting: [destination.lastPathComponent])
                if let size = try? NativeFiles.size(destination), size > 0 {
                    NativeCache.touch(destination)
                    call.resolve(["path": destination.absoluteString]); return
                }
                let temporary = directory.appendingPathComponent(UUID().uuidString).appendingPathExtension("part")
                partial = temporary
                try NativeNetwork.download(url, to: temporary, limit: 1024 * 1024 * 1024, control: TaskControl())
                try NativeCache.publish(temporary, to: destination)
                partial = nil
                try NativeCache.prune(directory, budget: 1024 * 1024 * 1024, age: 7 * 86400, protecting: [destination.lastPathComponent])
                call.resolve(["path": destination.absoluteString])
            } catch { call.reject(error.localizedDescription) }
        }
    }
}
