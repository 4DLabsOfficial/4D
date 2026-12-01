import UIKit
import AVFoundation
import CoreMedia

/// Display the original AR camera buffer using the same explicit ARFrame
/// display transform as the projected guidance. This avoids relying on a
/// SceneKit view inferring portrait while the capture controller is landscape.
/// The preview does not encode, scale, crop or rotate the recorded pixel buffer.
final class CameraPreviewView: UIView {
    private let displayLayer = AVSampleBufferDisplayLayer()
    private let pendingLock = NSLock()
    private struct PendingFrame {
        let buffer: CVPixelBuffer
        let timestamp: Double
        let transform: CGAffineTransform
        let viewport: CGSize
    }
    private var pending: PendingFrame?
    private var scheduled = false
    private var format: CMVideoFormatDescription?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .black
        clipsToBounds = true
        displayLayer.videoGravity = .resize
        displayLayer.anchorPoint = .zero
        layer.addSublayer(displayLayer)
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    /// Coalesce rather than queue camera frames if the main thread is busy.
    /// Retain only the buffer, never ARFrame (which would stall ARKit's pool).
    func display(_ buffer: CVPixelBuffer, timestamp: Double,
                 transform: CGAffineTransform, viewport: CGSize) {
        guard timestamp.isFinite, viewport.width > 0, viewport.height > 0 else { return }
        pendingLock.lock()
        pending = PendingFrame(buffer: buffer, timestamp: timestamp, transform: transform, viewport: viewport)
        let shouldSchedule = !scheduled
        scheduled = true
        pendingLock.unlock()
        if shouldSchedule { DispatchQueue.main.async { [weak self] in self?.presentLatest() } }
    }

    private func presentLatest() {
        pendingLock.lock()
        let frame = pending; pending = nil; scheduled = false
        pendingLock.unlock()
        guard let frame else { return }
        if format == nil || !CMVideoFormatDescriptionMatchesImageBuffer(format!, imageBuffer: frame.buffer) {
            guard CMVideoFormatDescriptionCreateForImageBuffer(allocator: kCFAllocatorDefault,
                imageBuffer: frame.buffer, formatDescriptionOut: &format) == noErr else { return }
        }
        guard let format else { return }
        var timing = CMSampleTimingInfo(duration: .invalid,
            presentationTimeStamp: CMTime(seconds: frame.timestamp, preferredTimescale: 60_000), decodeTimeStamp: .invalid)
        var sample: CMSampleBuffer?
        guard CMSampleBufferCreateReadyWithImageBuffer(allocator: kCFAllocatorDefault, imageBuffer: frame.buffer,
            formatDescription: format, sampleTiming: &timing, sampleBufferOut: &sample) == noErr,
              let sample else { return }
        if let attachments = CMSampleBufferGetSampleAttachmentsArray(sample, createIfNecessary: true),
           CFArrayGetCount(attachments) > 0 {
            let dictionary = unsafeBitCast(CFArrayGetValueAtIndex(attachments, 0), to: CFMutableDictionary.self)
            CFDictionarySetValue(dictionary, Unmanaged.passUnretained(kCMSampleAttachmentKey_DisplayImmediately).toOpaque(),
                                 Unmanaged.passUnretained(kCFBooleanTrue).toOpaque())
        }
        let image = CGSize(width: CVPixelBufferGetWidth(frame.buffer), height: CVPixelBufferGetHeight(frame.buffer))
        CATransaction.begin(); CATransaction.setDisableActions(true)
        displayLayer.bounds = CGRect(origin: .zero, size: image)
        displayLayer.position = .zero
        displayLayer.setAffineTransform(Self.layerTransform(image: image, viewport: frame.viewport, normalized: frame.transform))
        CATransaction.commit()
        if displayLayer.status == .failed { displayLayer.flush() }
        if displayLayer.isReadyForMoreMediaData { displayLayer.enqueue(sample) }
    }

    /// ARFrame's transform maps normalized top-left image coordinates to
    /// normalized top-left viewport coordinates. CALayer uses the same origin.
    static func layerTransform(image: CGSize, viewport: CGSize, normalized: CGAffineTransform) -> CGAffineTransform {
        CGAffineTransform(scaleX: 1 / image.width, y: 1 / image.height)
            .concatenating(normalized)
            .concatenating(CGAffineTransform(scaleX: viewport.width, y: viewport.height))
    }
}
