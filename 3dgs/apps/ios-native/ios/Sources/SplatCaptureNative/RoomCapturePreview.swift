import UIKit
import SceneKit
import simd

struct RoomPreviewSample {
    let position: SIMD3<Float>
    let color: SIMD4<Float>
}

/// Weighted voxel integration of model-predicted points. Older rooms survive
/// memory pressure by coarsening the voxel grid instead of truncating it.
final class RoomCapturePreviewModel {
    private struct Cell {
        var position: SIMD3<Float>
        var color: SIMD4<Float>
        var weight: Float
        var camera: UInt16
        var covered: Bool
    }
    private var cells = [Cell]()
    private var keys = [UInt64]()
    private var buckets = [UInt32](repeating: 0, count: 16_384)
    private var cameras = [SIMD3<Float>]()
    private var trail = [(SIMD3<Float>, Double)]()
    private var reference = matrix_identity_float4x4
    private var size: Float = 0.018
    private(set) var camera = matrix_identity_float4x4
    static let capacity = 100_000
    static let reviewCapacity = 1_000_000
    private let maxCells: Int

    init(maxCells: Int = 1_250_000) {
        precondition((8...1_250_000).contains(maxCells))
        self.maxCells = maxCells
    }

    var samples: [RoomPreviewSample] { samples(maximum: Self.capacity) }

    func samples(maximum: Int) -> [RoomPreviewSample] {
        let count = min(cells.count, maximum)
        return (0..<count).map {
            let c = cells[$0 * cells.count / count]
            return RoomPreviewSample(position: c.position, color: c.color)
        }
    }

    func review() -> RoomReviewPointData? {
        guard !cells.isEmpty else { return nil }
        let count = min(cells.count, Self.reviewCapacity)
        var path = [SIMD3<Float>]()
        if trail.count > 1 {
            for i in 1..<trail.count {
                let (a, t0) = trail[i - 1], (b, t1) = trail[i]
                if t1 - t0 <= 3, simd_distance(a, b) <= 2 { path.append(a); path.append(b) }
            }
        }
        return RoomReviewPointData(count: count, route: path, supported: { self.cells[$0 * self.cells.count / count].covered }) {
            let c = cells[$0 * cells.count / count]
            return RoomPreviewSample(position: c.position, color: c.color)
        }
    }

    func setReference(_ transform: simd_float4x4) {
        guard (0..<4).allSatisfy({ c in (0..<4).allSatisfy { transform[c][$0].isFinite } }), abs(transform.determinant) > 0.001 else { return }
        reference = transform
    }
    func reset() {
        cells.removeAll(); keys.removeAll(); cameras.removeAll(); trail.removeAll()
        buckets = [UInt32](repeating: 0, count: 16_384)
        size = 0.018; reference = matrix_identity_float4x4; camera = matrix_identity_float4x4
    }

    private func key(_ position: SIMD3<Float>) -> UInt64 {
        let p = position / size
        func bin(_ value: Float) -> UInt64 { UInt64(bitPattern: Int64(value.rounded())) & 0x1f_ffff }
        return bin(p.x) << 42 | bin(p.y) << 21 | bin(p.z)
    }

    private func bucket(_ key: UInt64) -> Int {
        var hash = (key ^ (key >> 33)) &* 0xff51afd7ed558ccd
        hash = (hash ^ (hash >> 33)) &* 0xc4ceb9fe1a85ec53
        let mask = buckets.count - 1
        var b = Int((hash ^ (hash >> 33)) & UInt64(mask))
        while buckets[b] != 0 && keys[Int(buckets[b]) - 1] != key { b = (b + 1) & mask }
        return b
    }

    private func merge(_ index: Int, _ incoming: Cell) {
        let old = cells[index]
        let amount = incoming.weight / (old.weight + incoming.weight)
        cells[index] = Cell(position: old.position + (incoming.position - old.position) * amount,
            color: old.color + (incoming.color - old.color) * amount,
            weight: min(64, old.weight + incoming.weight),
            camera: old.camera == 0 ? incoming.camera : old.camera,
            covered: old.covered || incoming.covered)
    }

    private func coarsen() {
        size *= 1.25
        buckets.withUnsafeMutableBufferPointer { $0.baseAddress?.update(repeating: 0, count: $0.count) }
        var write = 0
        for read in cells.indices {
            let cell = cells[read]
            let k = key(cell.position), b = bucket(k)
            if buckets[b] != 0 { merge(Int(buckets[b]) - 1, cell) }
            else {
                cells[write] = cell; keys[write] = k
                buckets[b] = UInt32(write + 1)
                write += 1
            }
        }
        cells.removeLast(cells.count - write)
        keys.removeLast(keys.count - write)
    }

    private func add(_ sample: RoomPreviewSample, cameraId: UInt16, position: SIMD3<Float>) {
        let original = Cell(position: sample.position, color: sample.color, weight: 0.42,
                            camera: cameraId, covered: false)
        let k = key(sample.position)
        var b = bucket(k)
        if buckets[b] != 0 {
            let index = Int(buckets[b]) - 1
            let first = cells[index].camera
            merge(index, original)
            guard !cells[index].covered, first != 0, first != cameraId else { return }
            let other = cameras[Int(first) - 1]
            let a = other - cells[index].position, v = position - cells[index].position
            let length = simd_length(a) * simd_length(v)
            if simd_distance(other, position) >= 0.12, length > 0, simd_dot(a, v) / length < 0.985 {
                cells[index].covered = true
            }
            return
        }
        if (cells.count + 1) * 10 > buckets.count * 7 {
            buckets = [UInt32](repeating: 0, count: buckets.count * 2)
            for i in keys.indices {
                let b = bucket(keys[i])
                buckets[b] = UInt32(i + 1)
            }
            b = bucket(k)
        }
        if cells.count == cells.capacity {
            cells.reserveCapacity(min(maxCells + 1, max(8192, cells.count * 2)))
            keys.reserveCapacity(cells.capacity)
        }
        cells.append(original); keys.append(k)
        buckets[b] = UInt32(cells.count)
        while cells.count > maxCells { coarsen() }
    }
    func observe(_ samples: [RoomPreviewSample], camera: simd_float4x4, valid: Bool, recorded: Bool, time: Double? = nil) {
        guard valid, recorded, abs(camera.determinant) > 0.001,
              (0..<4).allSatisfy({ c in (0..<4).allSatisfy { camera[c][$0].isFinite } }) else { return }
        let inverse = reference.inverse
        self.camera = inverse * camera
        let position = SIMD3(self.camera.columns.3.x, self.camera.columns.3.y, self.camera.columns.3.z)
        var cameraId: UInt16 = 0
        if cameras.count < 4096 { cameras.append(position); cameraId = UInt16(cameras.count) }
        if let time, time.isFinite, trail.count < 2048 {
            if let (last, timestamp) = trail.last {
                if simd_distance(last, position) >= 0.15 || time - timestamp > 3 { trail.append((position, time)) }
            } else { trail.append((position, time)) }
        }
        for sample in samples {
            guard sample.position.x.isFinite, sample.position.y.isFinite, sample.position.z.isFinite,
                  sample.color.x.isFinite, sample.color.y.isFinite, sample.color.z.isFinite else { continue }
            let p = inverse * SIMD4(sample.position.x, sample.position.y, sample.position.z, 1)
            let local = SIMD3(p.x, p.y, p.z)
            guard max(abs(local.x), abs(local.y), abs(local.z)) <= 100,
                  (0.3..<20).contains(simd_distance(local, position)) else { continue }
            add(RoomPreviewSample(position: local, color: sample.color), cameraId: cameraId, position: position)
        }
    }
}

enum RoomPreviewSampler {
    static func color(y: UInt8, cb: UInt8, cr: UInt8, limited: Bool) -> SIMD4<Float> {
        let yy = (Float(y) - (limited ? 16 : 0)) / (limited ? 219 : 255)
        let u = (Float(cb) - 128) / (limited ? 224 : 255), v = (Float(cr) - 128) / (limited ? 224 : 255)
        return SIMD4(min(1, max(0, yy + 1.402 * v)), min(1, max(0, yy - 0.344136 * u - 0.714136 * v)), min(1, max(0, yy + 1.772 * u)), 1)
    }
}

final class RoomCapturePreviewView: UIView {
    private let sceneView = SCNView()
    private let cloud = SCNNode()
    private let miniCamera = SCNNode()
    private let hint = UILabel()

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .black; isUserInteractionEnabled = false
        isAccessibilityElement = true
        accessibilityLabel = "Local AI Space preview; undisclosed areas can be completed"
        let scene = SCNScene(); scene.background.contents = UIColor.black
        sceneView.scene = scene; sceneView.backgroundColor = .black
        sceneView.isUserInteractionEnabled = false; sceneView.isPlaying = false
        sceneView.preferredFramesPerSecond = 15
        miniCamera.camera = SCNCamera(); miniCamera.camera?.zNear = 0.01; miniCamera.camera?.zFar = 200
        miniCamera.camera?.fieldOfView = 55
        scene.rootNode.addChildNode(cloud); scene.rootNode.addChildNode(miniCamera)
        sceneView.pointOfView = miniCamera
        sceneView.translatesAutoresizingMaskIntoConstraints = false; addSubview(sceneView)
        NSLayoutConstraint.activate([sceneView.leadingAnchor.constraint(equalTo: leadingAnchor), sceneView.trailingAnchor.constraint(equalTo: trailingAnchor),
            sceneView.topAnchor.constraint(equalTo: topAnchor), sceneView.bottomAnchor.constraint(equalTo: bottomAnchor)])
        hint.textAlignment = .center; hint.font = .systemFont(ofSize: 10); hint.textColor = .white.withAlphaComponent(0.75)
        hint.numberOfLines = 2; hint.translatesAutoresizingMaskIntoConstraints = false
        addSubview(hint)
        NSLayoutConstraint.activate([hint.centerXAnchor.constraint(equalTo: centerXAnchor), hint.centerYAnchor.constraint(equalTo: centerYAnchor),
            hint.widthAnchor.constraint(lessThanOrEqualTo: widthAnchor, multiplier: 0.92)])
        showStatus("To generate preview")
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    func showStatus(_ message: String) {
        guard cloud.geometry == nil else { return }
        hint.text = message
        hint.isHidden = false
        accessibilityValue = message
    }

    func update(samples: [RoomPreviewSample], camera: simd_float4x4) {
        update(data: samples.isEmpty ? nil : RoomReviewPointData(count: samples.count) { samples[$0] }, camera: camera)
    }

    func update(data: RoomReviewPointData?, camera: simd_float4x4) {
        guard let data else { cloud.geometry = nil; showStatus("To generate preview"); return }
        hint.isHidden = true
        accessibilityValue = "Generated \(data.count) A preview point"
        cloud.geometry = data.geometry(coverageMode: false)
        let center = data.center, radius = data.radius
        let forward = SIMD3(camera.columns.2.x, camera.columns.2.y, camera.columns.2.z)
        miniCamera.simdPosition = center + simd_normalize(forward) * radius * 2.5 + SIMD3(0, radius * 0.25, 0)
        miniCamera.look(at: SCNVector3(center.x, center.y, center.z))
        sceneView.setNeedsDisplay()
    }
}
