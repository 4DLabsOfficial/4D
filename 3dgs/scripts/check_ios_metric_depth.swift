import CoreML
import Foundation

// Run on the Mac with the compiled model and fixtures from export_ios_metric_depth.py.
guard CommandLine.arguments.count == 3 else { fatalError("usage: swift check_ios_metric_depth.swift MODEL.mlmodelc FIXTURE_DIR") }
let compiled = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
let fixture = URL(fileURLWithPath: CommandLine.arguments[2], isDirectory: true)
let rgb = try Data(contentsOf: fixture.appendingPathComponent("rgb.bin"))
let expectedData = try Data(contentsOf: fixture.appendingPathComponent("depth.bin"))
let w = 336, h = 252
precondition(rgb.count == 3 * w * h * MemoryLayout<Float>.size && expectedData.count == w * h * MemoryLayout<Float>.size)
let tensor = try MLMultiArray(shape: [1, 3, 252, 336], dataType: .float32)
rgb.copyBytes(to: UnsafeMutableRawBufferPointer(start: tensor.dataPointer, count: rgb.count))
let features = try MLDictionaryFeatureProvider(dictionary: ["rgb": MLFeatureValue(multiArray: tensor)])
let configuration = MLModelConfiguration()
configuration.computeUnits = .all
let started = ProcessInfo.processInfo.systemUptime
let model = try MLModel(contentsOf: compiled, configuration: configuration)
for pass in 0..<2 {
    let measured = ProcessInfo.processInfo.systemUptime
    let result = try model.prediction(from: features)
    let depth = result.featureValue(for: "depth_metres")!.multiArrayValue!
    precondition(depth.shape.map(\.intValue) == [1, h, w] && depth.dataType == .float32)
    let values = depth.dataPointer.assumingMemoryBound(to: Float.self)
    let errors: [Float] = expectedData.withUnsafeBytes { raw in
        let expected = raw.bindMemory(to: Float.self)
        return (0..<(w * h)).map { i in
            let value = values[(i / w) * depth.strides[1].intValue + (i % w) * depth.strides[2].intValue]
            precondition(value.isFinite && value >= 0 && value <= 20)
            return abs(value - expected[i]) / max(expected[i], 0.1)
        }.sorted()
    }
    let p95 = errors[Int(Double(errors.count - 1) * 0.95)]
    print("pass=\(pass + 1) p50=\(errors[errors.count / 2]) p95=\(p95) seconds=\(ProcessInfo.processInfo.systemUptime - measured)")
    precondition(p95 < 0.08, "Core ML export deviates from original checkpoint")
}
print("Core ML parity PASS; total seconds=\(ProcessInfo.processInfo.systemUptime - started)")
