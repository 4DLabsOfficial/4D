import Foundation

enum NativeUploader {
    static func hasHeaderLineBreak(_ value: String) -> Bool {
        value.unicodeScalars.contains { $0.value == 10 || $0.value == 13 }
    }

    static func request(_ url: URL, method: String, token: String? = nil, json: [String: Any]? = nil) throws -> URLRequest {
        var request = URLRequest(url: url)
        request.httpMethod = method
        if let token = token {
            guard !token.isEmpty, !hasHeaderLineBreak(token) else {
                throw NativeFailure.invalid("Login information is invalid, please re-entry")
            }
            request.setValue("Bearer \(token)", forHTTPHeaderField: "Authorization")
        }
        if let json = json {
            request.setValue("application/json", forHTTPHeaderField: "Content-Type")
            request.httpBody = try JSONSerialization.data(withJSONObject: json)
        }
        return request
    }

    static func tusRequest(_ url: URL, method: String, token: String) throws -> URLRequest {
        var value = try request(url, method: method, token: token)
        value.setValue("1.0.0", forHTTPHeaderField: "Tus-Resumable")
        return value
    }

    static func offset(_ response: NativeResponse, length: Int64) throws -> Int64 {
        try response.accept([200, 204])
        guard let header = response.response.value(forHTTPHeaderField: "Upload-Offset"),
              let offset = Int64(header), offset >= 0, offset <= length else {
            throw NativeFailure.invalid("Service returns invalid extension position")
        }
        return offset
    }

    static func canRetry(_ error: Error) -> Bool {
        guard let failure = error as? NativeFailure else { return true }
        switch failure {
        case .http(let status): return status == 408 || status == 409 || status == 429 || status >= 500
        case .cancelled, .invalid: return false
        case .transport: return true
        }
    }

    static func retry<T>(_ control: TaskControl, operation: () throws -> T) throws -> T {
        for attempt in 0..<6 {
            do { try control.check(); return try operation() }
            catch {
                if attempt == 5 || !canRetry(error) { throw error }
                try control.retryWait(attempt)
            }
        }
        throw NativeFailure.transport
    }

    static func read(_ handle: FileHandle, offset: Int64, count: Int) throws -> Data {
        try handle.seek(toOffset: UInt64(offset))
        let data = try handle.read(upToCount: count) ?? Data()
        guard data.count == count else { throw NativeFailure.invalid("Video file reading incomplete") }
        return data
    }

    static func tus(file: URL, endpoint: URL, token: String, uploadId: String, filename: String, contentType: String,
                    control: TaskControl, progress: @escaping (Int64, Int64) -> Void) throws -> Int64 {
        guard NativeFiles.validKey(uploadId), endpoint.query == nil else {
            throw NativeFailure.invalid("Invalid upload credentials.")
        }
        let endpoint = try NativeFiles.httpURL(endpoint.absoluteString.hasSuffix("/") ? endpoint.absoluteString : endpoint.absoluteString + "/")
        var target = endpoint.appendingPathComponent(uploadId)
        let length = try NativeFiles.size(file)
        guard length > 0 else { throw NativeFailure.invalid("Video files are empty") }
        let head = try retry(control) {
            let response = try NativeNetwork.request(tusRequest(target, method: "HEAD", token: token), control: control)
            try response.accept([200, 204, 404, 410])
            return response
        }
        var sent: Int64
        if [404, 410].contains(head.response.statusCode) {
            var create = try tusRequest(endpoint, method: "POST", token: token)
            create.httpBody = Data()
            create.setValue(String(length), forHTTPHeaderField: "Upload-Length")
            let metadata = [("uploadId", uploadId), ("filename", filename), ("filetype", contentType)]
                .map { "\($0.0) \(Data($0.1.utf8).base64EncodedString())" }.joined(separator: ",")
            create.setValue(metadata, forHTTPHeaderField: "Upload-Metadata")
            let response = try NativeNetwork.request(create, control: control)
            try response.accept([201])
            guard let location = response.response.value(forHTTPHeaderField: "Location"),
                  let resolved = URL(string: location, relativeTo: endpoint)?.absoluteURL,
                  NativeFiles.sameOrigin(endpoint, resolved) else {
                throw NativeFailure.invalid("The relay service returned to an unsafe address.")
            }
            target = resolved
            sent = try offset(NativeNetwork.request(tusRequest(target, method: "HEAD", token: token), control: control), length: length)
        } else { sent = try offset(head, length: length) }
        progress(sent, length)
        let handle = try FileHandle(forReadingFrom: file)
        defer { try? handle.close() }
        while sent < length {
            let start = sent
            sent = try retry(control) {
                let confirmed = try offset(NativeNetwork.request(tusRequest(target, method: "HEAD", token: token), control: control), length: length)
                guard confirmed >= start else { throw NativeFailure.invalid("Service lost already uploaded data, please re-upload") }
                if confirmed > start { return confirmed }
                // Match the local Android uploader's 4 MiB TUS chunks. The A100
                // ingress has already been exercised with this chunk size.
                let count = Int(min(4 * 1024 * 1024, length - confirmed))
                let chunk = try read(handle, offset: confirmed, count: count)
                var patch = try tusRequest(target, method: "PATCH", token: token)
                patch.setValue("application/offset+octet-stream", forHTTPHeaderField: "Content-Type")
                patch.setValue(String(confirmed), forHTTPHeaderField: "Upload-Offset")
                let response = try NativeNetwork.request(patch, upload: chunk, control: control) { bytes, _ in
                    progress(min(length, confirmed + bytes), length)
                }
                try response.accept([204])
                let next = try offset(response, length: length)
                guard next == confirmed + Int64(count) else { throw NativeFailure.invalid("Upload fraction confirmed incorrect length") }
                return next
            }
            progress(sent, length)
        }
        return length
    }

    static func multipart(file: URL, platform: URL, token: String, fileId: Int, uploadId: String, partSize: Int,
                          control: TaskControl, progress: @escaping (Int64, Int64) -> Void) throws -> Int64 {
        guard fileId > 0, !uploadId.isEmpty, partSize > 0, partSize <= 64 * 1024 * 1024,
              platform.query == nil else { throw NativeFailure.invalid("Invalid cloud upload parameter") }
        let length = try NativeFiles.size(file)
        guard length > 0 else { throw NativeFailure.invalid("Video files are empty") }
        var prefix = platform
        if platform.lastPathComponent != "api" { prefix.appendPathComponent("api") }
        var components = URLComponents(url: prefix.appendingPathComponent("files/\(fileId)/upload-status"), resolvingAgainstBaseURL: false)!
        components.queryItems = [URLQueryItem(name: "upload_id", value: uploadId)]
        let status = try retry(control) {
            let response = try NativeNetwork.request(request(components.url!, method: "GET", token: token), control: control)
            try response.accept([200])
            return try response.json()
        }
        let totalParts = Int((length + Int64(partSize) - 1) / Int64(partSize))
        var completed = [Int: String]()
        for part in status["completed_parts"] as? [[String: Any]] ?? [] {
            if let number = part["PartNumber"] as? Int, number >= 1, number <= totalParts,
               let etag = part["ETag"] as? String, !etag.isEmpty { completed[number] = etag }
        }
        let handle = try FileHandle(forReadingFrom: file)
        defer { try? handle.close() }
        var sent: Int64 = 0
        for number in 1...totalParts {
            try control.check()
            let start = Int64(number - 1) * Int64(partSize)
            let count = Int(min(Int64(partSize), length - start))
            if completed[number] == nil {
                let chunk = try read(handle, offset: start, count: count)
                let confirmedBeforePart = sent
                completed[number] = try retry(control) {
                    let signing = try request(prefix.appendingPathComponent("files/multipart-part-url"), method: "POST", token: token,
                                              json: ["file_id": fileId, "upload_id": uploadId, "part_number": number])
                    let signed = try NativeNetwork.request(signing, control: control)
                    try signed.accept([200, 201])
                    let data = try signed.json()
                    guard let address = data["upload_url"] as? String else { throw NativeFailure.invalid("Platform did not return the fraction upload address") }
                    var put = try request(NativeFiles.httpURL(address), method: "PUT")
                    for (key, value) in data["headers"] as? [String: String] ?? [:] {
                        guard !hasHeaderLineBreak(key), !hasHeaderLineBreak(value) else {
                            throw NativeFailure.invalid("Invalid upload request header returned from platform")
                        }
                        put.setValue(value, forHTTPHeaderField: key)
                    }
                    let response = try NativeNetwork.request(put, upload: chunk, control: control) { bytes, _ in
                        progress(min(length, confirmedBeforePart + bytes), length)
                    }
                    if [401, 403].contains(response.response.statusCode) { throw NativeFailure.transport }
                    try response.accept([200, 201, 204])
                    guard let etag = response.response.value(forHTTPHeaderField: "ETag"), !etag.isEmpty else {
                        throw NativeFailure.invalid("Cloud Storage Unreturned Specimen ETag")
                    }
                    return etag
                }
            }
            sent += Int64(count)
            progress(sent, length)
        }
        let parts: [[String: Any]] = (1...totalParts).map { ["PartNumber": $0, "ETag": completed[$0]!] }
        try retry(control) {
            let complete = try request(prefix.appendingPathComponent("files/multipart-complete"), method: "POST", token: token,
                                       json: ["file_id": fileId, "upload_id": uploadId, "parts": parts])
            let response = try NativeNetwork.request(complete, control: control)
            try response.accept([200, 201, 204])
        }
        return length
    }
}
