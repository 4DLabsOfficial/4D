import ARKit
import CoreML
import Foundation
import simd

/// Only small, owned RGB samples leave the capture queue. ARFrame and camera
/// buffers stay with ARKit/AVAssetWriter, and no platform depth is requested.
struct RoomMetricFrame {
    static let modelWidth = 336
    static let modelHeight = 252
    let width: Int
    let height: Int
    let rgb: [SIMD4<Float>]
    let intrinsics: SIMD4<Float> // fx, fy, cx, cy in sampled RGB coordinates
    let camera: simd_float4x4
    let timestamp: Double

    static func copy(_ frame: ARFrame) -> RoomMetricFrame? {
        let buffer = frame.capturedImage
        let format = CVPixelBufferGetPixelFormatType(buffer)
        guard format == kCVPixelFormatType_420YpCbCr8BiPlanarFullRange ||
              format == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange,
              CVPixelBufferGetPlaneCount(buffer) == 2,
              CVPixelBufferLockBaseAddress(buffer, .readOnly) == kCVReturnSuccess else { return nil }
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let luma = CVPixelBufferGetBaseAddressOfPlane(buffer, 0)?.assumingMemoryBound(to: UInt8.self),
              let chroma = CVPixelBufferGetBaseAddressOfPlane(buffer, 1)?.assumingMemoryBound(to: UInt8.self) else { return nil }
        let originalWidth = CVPixelBufferGetWidthOfPlane(buffer, 0), originalHeight = CVPixelBufferGetHeightOfPlane(buffer, 0)
        guard originalWidth > 0, originalHeight > 0 else { return nil }
        let nativeSize = frame.camera.imageResolution
        guard nativeSize.width > 0, nativeSize.height > 0,
              abs(Double(originalWidth) / Double(originalHeight) / (nativeSize.width / nativeSize.height) - 1) < 0.015 else { return nil }
        let scale = Double(modelWidth) / Double(max(originalWidth, originalHeight))
        let w = max(16, Int((Double(originalWidth) * scale).rounded()))
        let h = max(16, Int((Double(originalHeight) * scale).rounded()))
        let ys = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0), cs = CVPixelBufferGetBytesPerRowOfPlane(buffer, 1)
        let limited = format == kCVPixelFormatType_420YpCbCr8BiPlanarVideoRange
        var rgb = [SIMD4<Float>]()
        rgb.reserveCapacity(w * h)
        for y in 0..<h {
            let sy = min(originalHeight - 1, Int((Double(y) + 0.5) * Double(originalHeight) / Double(h)))
            for x in 0..<w {
                let sx = min(originalWidth - 1, Int((Double(x) + 0.5) * Double(originalWidth) / Double(w)))
                let uv = (sy / 2) * cs + (sx / 2) * 2
                rgb.append(RoomPreviewSampler.color(y: luma[sy * ys + sx], cb: chroma[uv], cr: chroma[uv + 1], limited: limited))
            }
        }
        let k = frame.camera.intrinsics
        let sx = Float(w) / Float(nativeSize.width), sy = Float(h) / Float(nativeSize.height)
        let intrinsics = SIMD4(k.columns.0.x * sx, k.columns.1.y * sy,
            (k.columns.2.x + 0.5) * sx - 0.5, (k.columns.2.y + 0.5) * sy - 0.5)
        guard intrinsics.x.isFinite, intrinsics.y.isFinite, intrinsics.x > 0, intrinsics.y > 0 else { return nil }
        return RoomMetricFrame(width: w, height: h, rgb: rgb, intrinsics: intrinsics,
            camera: frame.camera.transform, timestamp: frame.timestamp)
    }
}

struct RoomMetricRaster {
    let width: Int, height: Int
    var scale: Float { min(Float(RoomMetricFrame.modelWidth) / Float(width), Float(RoomMetricFrame.modelHeight) / Float(height)) }
    var xPad: Float { (Float(RoomMetricFrame.modelWidth) - Float(width) * scale) / 2 }
    var yPad: Float { (Float(RoomMetricFrame.modelHeight) - Float(height) * scale) / 2 }

    func normalizedRGB(_ rgb: [SIMD4<Float>], into values: UnsafeMutablePointer<Float>) {
        let w = RoomMetricFrame.modelWidth, h = RoomMetricFrame.modelHeight
        let plane = w * h
        let mean = SIMD4<Float>(0.485, 0.456, 0.406, 0)
        let std = SIMD4<Float>(0.229, 0.224, 0.225, 1)
        let ratio = scale, left = xPad, top = yPad
        for y in 0..<h {
            let sy = max(0, min(Float(height - 1), (Float(y) + 0.5 - top) / ratio - 0.5))
            let iy = Int(sy), y2 = min(iy + 1, height - 1), fy = sy - Float(iy)
            for x in 0..<w {
                let sx = max(0, min(Float(width - 1), (Float(x) + 0.5 - left) / ratio - 0.5))
                let ix = Int(sx), x2 = min(ix + 1, width - 1), fx = sx - Float(ix)
                let a = rgb[iy * width + ix] * (1 - fx) + rgb[iy * width + x2] * fx
                let b = rgb[y2 * width + ix] * (1 - fx) + rgb[y2 * width + x2] * fx
                let normalized = (a * (1 - fy) + b * fy - mean) / std
                let i = y * w + x
                values[i] = normalized.x
                values[plane + i] = normalized.y
                values[2 * plane + i] = normalized.z
            }
        }
    }
}

/// Lives on one utility queue. Failures never change AVAssetWriter or tracking.
final class RoomMetricDepthEngine {
    enum Failure: Error { case assetMissing, invalidDepthOutput }
    private var model: MLModel?

    func predict(_ frame: RoomMetricFrame) throws -> [Float] {
        let model = try load()
        let w = RoomMetricFrame.modelWidth, h = RoomMetricFrame.modelHeight
        let input = try MLMultiArray(shape: [1, 3, NSNumber(value: h), NSNumber(value: w)], dataType: .float32)
        RoomMetricRaster(width: frame.width, height: frame.height)
            .normalizedRGB(frame.rgb, into: input.dataPointer.assumingMemoryBound(to: Float.self))
        let provider = try MLDictionaryFeatureProvider(dictionary: ["rgb": MLFeatureValue(multiArray: input)])
        let output = try model.prediction(from: provider)
        guard let depth = output.featureValue(for: "depth_metres")?.multiArrayValue,
              depth.shape.map(\.intValue) == [1, h, w], depth.dataType == .float32 else { throw Failure.invalidDepthOutput }
        let values = depth.dataPointer.assumingMemoryBound(to: Float.self)
        let row = depth.strides[1].intValue, pixel = depth.strides[2].intValue
        return (0..<(w * h)).map { values[($0 / w) * row + ($0 % w) * pixel] }
    }

    private func load() throws -> MLModel {
        if let model { return model }
        guard let url = Bundle.module.url(forResource: "RoomDepth", withExtension: "mlmodelc", subdirectory: "RoomDepth") else {
            throw Failure.assetMissing
        }
        let configuration = MLModelConfiguration()
        configuration.computeUnits = .all
        let loaded = try MLModel(contentsOf: url, configuration: configuration)
        model = loaded
        return loaded
    }
}

/// V6-style depth consistency and projection. ARKit supplies pose and intrinsics,
/// not foreground structure, sparse features, or per-pixel depth.
final class RoomMetricGeometry {
    private struct Map {
        let frame: RoomMetricFrame
        let depth: [Float]
        let scale: Float
        let raster: RoomMetricRaster
        let worldToCamera: simd_float4x4

        func value(_ x: Float, _ y: Float) -> Float? {
            guard x.isFinite, y.isFinite, x >= 0, y >= 0, x <= Float(frame.width - 1), y <= Float(frame.height - 1) else { return nil }
            let w = RoomMetricFrame.modelWidth, h = RoomMetricFrame.modelHeight
            let sx = min(Float(w - 1), max(0, (x + 0.5) * raster.scale + raster.xPad - 0.5))
            let sy = min(Float(h - 1), max(0, (y + 0.5) * raster.scale + raster.yPad - 0.5))
            let ix = Int(sx), iy = Int(sy), x2 = min(ix + 1, w - 1), y2 = min(iy + 1, h - 1)
            let fx = sx - Float(ix), fy = sy - Float(iy)
            let a = depth[iy * w + ix] * (1 - fx) + depth[iy * w + x2] * fx
            let b = depth[y2 * w + ix] * (1 - fx) + depth[y2 * w + x2] * fx
            let d = a * (1 - fy) + b * fy
            return d.isFinite && (0.20...20).contains(d) ? d : nil
        }

        func smooth(_ x: Float, _ y: Float, _ d: Float, spacing: Float) -> Bool {
            let limit = max(0.16, d * 0.17)
            for (dx, dy) in [(spacing, 0 as Float), (-spacing, 0), (0, spacing), (0, -spacing)] {
                guard let value = value(x + dx, y + dy), abs(value - d) <= limit else { return false }
            }
            return true
        }

        func world(_ x: Float, _ y: Float, _ z: Float) -> SIMD4<Float> {
            let k = frame.intrinsics
            return frame.camera * SIMD4((x - k.z) * z / k.x, (k.w - y) * z / k.y, -z, 1)
        }

        func project(_ world: SIMD4<Float>) -> (Float, Float, Float)? {
            let p = worldToCamera * world
            let d = -p.z
            guard d > 0.25 else { return nil }
            let k = frame.intrinsics
            return (k.z + k.x * p.x / d, k.w - k.y * p.y / d, d)
        }
    }

    private var history = [Map]()
    private let denseSampling: Bool
    private var samplingPhase = 0

    init(denseSampling: Bool = false) { self.denseSampling = denseSampling }
    private func xyz(_ v: SIMD4<Float>) -> SIMD3<Float> { SIMD3(v.x, v.y, v.z) }
    private func angle(_ a: Map, _ b: Map) -> Float { simd_dot(xyz(a.frame.camera.columns.2), xyz(b.frame.camera.columns.2)) }
    private func baseline(_ a: Map, _ b: Map) -> Float { simd_distance(xyz(a.frame.camera.columns.3), xyz(b.frame.camera.columns.3)) }
    private func median(_ numbers: [Float]) -> Float {
        let sorted = numbers.sorted()
        return (sorted[sorted.count / 2] + sorted[(sorted.count - 1) / 2]) * 0.5
    }

    private func alignedScale(_ map: Map, from reference: Map) -> Float {
        guard angle(map, reference) >= 0.93, baseline(map, reference) <= 0.35 else { return 1 }
        let w = reference.frame.width, h = reference.frame.height
        let step = max(3, max(w, h) / 20)
        var tiles = Array(repeating: [Float](), count: 12)
        for y in stride(from: step, to: h - step, by: step) {
            for x in stride(from: step, to: w - step, by: step) {
                let x = Float(x), y = Float(y)
                guard let old = reference.value(x, y), reference.smooth(x, y, old, spacing: 2),
                      let (px, py, z) = map.project(reference.world(x, y, old * reference.scale)),
                      (0.35...12).contains(z), let predicted = map.value(px, py),
                      map.smooth(px, py, predicted, spacing: 2) else { continue }
                let column = min(3, Int(px * 4 / Float(map.frame.width)))
                let row = min(2, Int(py * 3 / Float(map.frame.height)))
                tiles[row * 4 + column].append(z / predicted)
            }
        }
        let all = tiles.flatMap { $0 }
        let voters = tiles.filter { $0.count >= 3 }.map(median)
        guard voters.count >= 5, all.count >= 30 else { return 1 }
        let scale = median(voters)
        guard (0.80...1.25).contains(scale),
              voters.filter({ abs($0 / scale - 1) <= 0.10 }).count * 4 >= voters.count * 3,
              all.filter({ abs($0 / scale - 1) <= 0.14 }).count * 4 >= all.count * 3 else { return 1 }
        return scale
    }

    func samples(_ frame: RoomMetricFrame, depth: [Float]) -> [RoomPreviewSample] {
        guard depth.count == RoomMetricFrame.modelWidth * RoomMetricFrame.modelHeight, frame.width >= 16, frame.height >= 16,
              frame.rgb.count == frame.width * frame.height, abs(frame.camera.determinant) > 0.001 else { return [] }
        history.removeAll { frame.timestamp - $0.frame.timestamp > 5.5 }
        let raster = RoomMetricRaster(width: frame.width, height: frame.height)
        let raw = Map(frame: frame, depth: depth, scale: 1, raster: raster, worldToCamera: frame.camera.inverse)
        let reference = history.reversed().filter { frame.timestamp > $0.frame.timestamp && angle(raw, $0) > 0.70 && baseline(raw, $0) < 0.8 }
            .max { angle(raw, $0) - 0.15 * baseline(raw, $0) < angle(raw, $1) - 0.15 * baseline(raw, $1) }
        let scale = reference.map { alignedScale(raw, from: $0) } ?? 1
        let step = max(2, max(frame.width, frame.height) / 168)
        let checkerboard = denseSampling && step == 2
        let phase = samplingPhase
        if checkerboard { samplingPhase = 1 - phase }
        var matched = 0, conflicts = 0, novel = 0
        var samples = [RoomPreviewSample]()
        samples.reserveCapacity(frame.width * frame.height / (step * (checkerboard ? 1 : step)))
        for y in stride(from: step, to: frame.height - step, by: checkerboard ? 1 : step) {
            let start = step + (checkerboard ? (y + phase) & 1 : 0)
            for x in stride(from: start, to: frame.width - step, by: step) {
                let px = Float(x), py = Float(y)
                guard let d = raw.value(px, py), (0.35...12).contains(d * scale),
                      raw.smooth(px, py, d, spacing: Float(step)) else { continue }
                let point = raw.world(px, py, d * scale)
                if let ref = reference, let (ax, ay, az) = ref.project(point),
                   ax >= 3, ay >= 3, ax < Float(ref.frame.width - 3), ay < Float(ref.frame.height - 3),
                   let previous = ref.value(ax, ay), ref.smooth(ax, ay, previous, spacing: 2) {
                    if abs(previous * ref.scale - az) > max(0.20, az * 0.14) { conflicts += 1; continue }
                    matched += 1
                } else { novel += 1 }
                samples.append(RoomPreviewSample(position: xyz(point), color: frame.rgb[y * frame.width + x]))
            }
        }
        if conflicts >= 32, conflicts > matched {
            return novel * 3 < matched + conflicts + novel ? [] : samples
        }
        if samples.count >= 32 {
            history.append(Map(frame: frame, depth: depth, scale: scale, raster: raster, worldToCamera: raw.worldToCamera))
            if history.count > 3 { history.removeFirst() }
        }
        return samples
    }
}

/// Mutable objects stay in the same preview queue. Identity is used to reject
/// results from a discarded or completed recording.
final class RoomMetricPreviewScan {
    let geometry = RoomMetricGeometry(denseSampling: true)
    let cloud = RoomCapturePreviewModel()
}
