import Foundation

enum NativeCache {
    static func prune(_ directory: URL, budget: Int64, age: TimeInterval, protecting: Set<String> = []) throws {
        let keys: Set<URLResourceKey> = [.contentModificationDateKey, .fileSizeKey, .isRegularFileKey]
        let files = try NativeFiles.manager.contentsOfDirectory(at: directory, includingPropertiesForKeys: Array(keys))
            .filter { (try? $0.resourceValues(forKeys: [.isRegularFileKey]).isRegularFile) == true }
            .sorted { ((try? $0.resourceValues(forKeys: keys).contentModificationDate) ?? .distantPast)
                < ((try? $1.resourceValues(forKeys: keys).contentModificationDate) ?? .distantPast) }
        var total = files.reduce(Int64(0)) { $0 + ((try? NativeFiles.size($1)) ?? 0) }
        for file in files where !protecting.contains(file.lastPathComponent) {
            let modified = (try? file.resourceValues(forKeys: keys).contentModificationDate) ?? .distantPast
            if total > budget || Date().timeIntervalSince(modified) > age {
                let size = (try? NativeFiles.size(file)) ?? 0
                try NativeFiles.manager.removeItem(at: file)
                total -= size
            }
        }
    }

    static func touch(_ file: URL) { try? NativeFiles.manager.setAttributes([.modificationDate: Date()], ofItemAtPath: file.path) }

    static func publish(_ partial: URL, to destination: URL) throws {
        if NativeFiles.manager.fileExists(atPath: destination.path) {
            _ = try NativeFiles.manager.replaceItemAt(destination, withItemAt: partial)
        } else { try NativeFiles.manager.moveItem(at: partial, to: destination) }
    }
}
