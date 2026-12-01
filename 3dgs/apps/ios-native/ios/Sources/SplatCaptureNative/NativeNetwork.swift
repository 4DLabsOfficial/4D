import Foundation

struct NativeResponse {
    let body: Data
    let response: HTTPURLResponse

    func accept(_ statuses: [Int]) throws {
        guard statuses.contains(response.statusCode) else { throw NativeFailure.http(response.statusCode) }
    }

    func json() throws -> [String: Any] {
        guard let root = try JSONSerialization.jsonObject(with: body) as? [String: Any] else {
            throw NativeFailure.invalid("Invalid data format for service return")
        }
        return root["data"] as? [String: Any] ?? root
    }
}

final class NativeNetwork: NSObject, URLSessionDataDelegate, URLSessionDownloadDelegate {
    static var configurationFactory: () -> URLSessionConfiguration = { .ephemeral }
    private let done = DispatchSemaphore(value: 0)
    private var body = Data()
    private var response: HTTPURLResponse?
    private var failure: Error?
    private var downloaded: URL?
    private var destination: URL?
    private var expected: Int64 = 0
    private var limit: Int64 = 1024 * 1024
    private var progress: ((Int64, Int64) -> Void)?

    private func session() -> URLSession {
        let configuration = Self.configurationFactory()
        configuration.timeoutIntervalForRequest = 90
        configuration.timeoutIntervalForResource = 3600
        configuration.httpCookieStorage = nil
        configuration.urlCache = nil
        let queue = OperationQueue()
        queue.maxConcurrentOperationCount = 1
        return URLSession(configuration: configuration, delegate: self, delegateQueue: queue)
    }

    static func request(_ request: URLRequest, upload: Data? = nil, control: TaskControl,
                        progress: ((Int64, Int64) -> Void)? = nil) throws -> NativeResponse {
        try control.check()
        let client = NativeNetwork()
        client.progress = progress
        let session = client.session()
        defer { session.finishTasksAndInvalidate() }
        let task: URLSessionTask
        if let upload = upload { task = session.uploadTask(with: request, from: upload) }
        else { task = session.dataTask(with: request) }
        control.install(task)
        task.resume()
        client.done.wait()
        try control.check()
        if let failure = client.failure { throw failure }
        guard let response = client.response else { throw NativeFailure.transport }
        return NativeResponse(body: client.body, response: response)
    }

    static func download(_ url: URL, to destination: URL, expected: Int64 = 0, limit: Int64,
                         control: TaskControl, progress: ((Int64, Int64) -> Void)? = nil) throws {
        try control.check()
        let client = NativeNetwork()
        client.destination = destination
        client.expected = expected
        client.limit = limit
        client.progress = progress
        let session = client.session()
        defer { session.finishTasksAndInvalidate() }
        let task = session.downloadTask(with: url)
        control.install(task)
        task.resume()
        client.done.wait()
        do {
            try control.check()
            if let failure = client.failure { throw failure }
            guard client.downloaded != nil else { throw NativeFailure.transport }
        } catch {
            if client.downloaded != nil { try? NativeFiles.manager.removeItem(at: destination) }
            throw error
        }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask,
                    willPerformHTTPRedirection response: HTTPURLResponse,
                    newRequest request: URLRequest, completionHandler: @escaping (URLRequest?) -> Void) {
        completionHandler(nil)
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask,
                    didReceive response: URLResponse, completionHandler: @escaping (URLSession.ResponseDisposition) -> Void) {
        self.response = response as? HTTPURLResponse
        if response.expectedContentLength > limit {
            failure = NativeFailure.invalid("Service response exceeding permissible size")
            completionHandler(.cancel)
        } else { completionHandler(.allow) }
    }

    func urlSession(_ session: URLSession, dataTask: URLSessionDataTask, didReceive data: Data) {
        if Int64(body.count + data.count) > limit {
            failure = NativeFailure.invalid("Service response exceeding permissible size")
            dataTask.cancel()
        } else { body.append(data) }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didSendBodyData bytesSent: Int64,
                    totalBytesSent: Int64, totalBytesExpectedToSend: Int64) {
        progress?(totalBytesSent, totalBytesExpectedToSend)
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask,
                    didWriteData bytesWritten: Int64, totalBytesWritten: Int64, totalBytesExpectedToWrite: Int64) {
        if totalBytesWritten > limit || totalBytesExpectedToWrite > limit {
            failure = NativeFailure.invalid("File exceeding cell cache limit")
            downloadTask.cancel()
        } else { progress?(totalBytesWritten, expected > 0 ? expected : max(0, totalBytesExpectedToWrite)) }
    }

    func urlSession(_ session: URLSession, downloadTask: URLSessionDownloadTask, didFinishDownloadingTo location: URL) {
        do {
            guard let response = downloadTask.response as? HTTPURLResponse else { throw NativeFailure.transport }
            guard response.statusCode == 200 else { throw NativeFailure.http(response.statusCode) }
            let size = try NativeFiles.size(location)
            let declared = response.expectedContentLength
            guard size > 0, size <= limit, (expected <= 0 || size == expected),
                  (declared <= 0 || size == declared), let destination = destination else {
                throw NativeFailure.invalid("The file download is incomplete, please redownload")
            }
            try NativeFiles.manager.moveItem(at: location, to: destination)
            downloaded = destination
        } catch { failure = error }
    }

    func urlSession(_ session: URLSession, task: URLSessionTask, didCompleteWithError error: Error?) {
        if failure == nil, error != nil { failure = NativeFailure.transport }
        done.signal()
    }
}
