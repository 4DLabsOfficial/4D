import Foundation
import simd

enum CaptureGuidanceMode { case object, indoorScene }
enum IndoorPatchState: Equatable { case observed, needsView, captured }

struct IndoorPatch {
    let position: SIMD3<Float>
    let state: IndoorPatchState
    let lastSeen: Double
}

struct IndoorSnapshot {
    let patches: [IndoorPatch]
    let path: [SIMD3<Float>]
    let camera: SIMD3<Float>
    let forward: SIMD3<Float>
    let suggested: SIMD3<Float>?
    let instruction: String
    var captured: Int { patches.filter { $0.state == .captured }.count }
    var pending: Int { patches.filter { $0.state != .captured }.count }
}

/// A bounded map of measured regions, NOT a complete mesh, floor plan or room
/// completion score. Unknown/occluded/untextured surfaces are never invented.
/// Positions and recorded viewpoints live in one ARAnchor's local coordinates.
final class IndoorCaptureGuidance {
    private struct Key: Hashable { let x: Int; let y: Int; let z: Int }
    private struct Cell {
        var position: SIMD3<Float>
        var firstCamera: SIMD3<Float>?
        var captured = false
        var lastSeen: Double
    }
    private var cells = [Key: Cell]()
    private var reference = matrix_identity_float4x4
    private var hasReference = false
    private var previousCamera: SIMD3<Float>?
    private var previousTime: Double?
    private var path = [SIMD3<Float>]()
    private(set) var effectiveViews = 0
    private let cellSize: Float = 0.45
    private let capacity = 6000

    func setReference(_ transform: simd_float4x4) {
        guard (0..<4).allSatisfy({ Self.finite(transform[$0]) }), abs(transform.determinant) > 0.001 else { return }
        reference = transform
        hasReference = true
        resetMotionHistory()
    }

    func resetMotionHistory() { previousCamera = nil; previousTime = nil }
    func reset() {
        cells.removeAll(); path.removeAll(); hasReference = false
        effectiveViews = 0; resetMotionHistory()
    }

    func worldPosition(_ local: SIMD3<Float>) -> SIMD3<Float> {
        let point = reference * SIMD4(local.x, local.y, local.z, 1)
        return SIMD3(point.x, point.y, point.z)
    }

    @discardableResult
    func observe(points: [SIMD3<Float>], camera: simd_float4x4, timestamp: Double,
                 valid: Bool, recording: Bool) -> Bool {
        guard hasReference, timestamp.isFinite, valid,
              (0..<4).allSatisfy({ Self.finite(camera[$0]) }) else { resetMotionHistory(); return false }
        let inverse = reference.inverse
        let localCamera = inverse * camera.columns.3
        let position = SIMD3(localCamera.x, localCamera.y, localCamera.z)
        if let previousCamera, let previousTime {
            let elapsed = timestamp - previousTime
            guard elapsed > 0 else { return false }
            let speed = simd_distance(previousCamera, position) / Float(elapsed)
            if speed > 0.8 {
                self.previousCamera = position; self.previousTime = timestamp
                return false
            }
        }
        previousCamera = position; previousTime = timestamp
        var observed = Set<Key>()
        // Only current, visible measured feature samples are passed in. Aggregate
        // once per cell per frame; feature count is not a proxy for view count.
        for world in points.prefix(800) where Self.finite(world) {
            let local = inverse * SIMD4(world.x, world.y, world.z, 1)
            let point = SIMD3(local.x, local.y, local.z)
            let distance = simd_distance(position, point)
            guard distance >= 0.3, distance <= 8 else { continue }
            let key = Key(x: Int(floor(point.x / cellSize)), y: Int(floor(point.y / cellSize)), z: Int(floor(point.z / cellSize)))
            guard observed.insert(key).inserted else { continue }
            guard cells[key] != nil || cells.count < capacity else { continue }
            var cell = cells[key] ?? Cell(position: point, lastSeen: timestamp)
            cell.lastSeen = timestamp
            if recording {
                if let first = cell.firstCamera {
                    let firstRay = first - cell.position
                    let currentRay = position - cell.position
                    let baseline = max(0.12, min(0.5, distance * 0.08))
                    if simd_length(firstRay) > 0.1, simd_length(currentRay) > 0.1,
                       simd_distance(first, position) >= baseline,
                       simd_dot(simd_normalize(firstRay), simd_normalize(currentRay)) < cos(Float.pi / 22.5) {
                        cell.captured = true
                    }
                } else { cell.firstCamera = position }
            }
            cells[key] = cell
        }
        if recording, !observed.isEmpty, path.last == nil || simd_distance(path.last!, position) >= 0.1 {
            if path.count < 1800 { path.append(position) }
            effectiveViews += 1
        }
        return true
    }

    func snapshot(camera: simd_float4x4) -> IndoorSnapshot {
        let local = reference.inverse * camera
        let position = SIMD3(local.columns.3.x, local.columns.3.y, local.columns.3.z)
        let forward = -SIMD3(local.columns.2.x, local.columns.2.y, local.columns.2.z)
        let patches = cells.values.map { cell in
            IndoorPatch(position: cell.position,
                        state: cell.captured ? .captured : (cell.firstCamera == nil ? .observed : .needsView), lastSeen: cell.lastSeen)
        }
        // Prefer a nearby measured region already recorded from only one angle.
        // Never point through an unknown room or invent a route around obstacles.
        let suggested = patches.filter {
            let ray = $0.position - position
            return $0.state == .needsView && simd_length(ray) > 0.3 && simd_length(ray) < 6
                && simd_dot(simd_normalize(ray), forward) > 0.2
        }.min { simd_distance($0.position, position) < simd_distance($1.position, position) }?.position
        let instruction: String
        if patches.isEmpty { instruction = "Walk slowly, first take a picture of the room." }
        else if suggested != nil { instruction = "Walk a few steps in the side, recapturing the orange area." }
        else { instruction = "Keep moving along the wall, replay the corner and different heights." }
        return IndoorSnapshot(patches: patches, path: path, camera: position, forward: forward, suggested: suggested, instruction: instruction)
    }

    private static func finite(_ value: SIMD3<Float>) -> Bool { value.x.isFinite && value.y.isFinite && value.z.isFinite }
    private static func finite(_ value: SIMD4<Float>) -> Bool { value.x.isFinite && value.y.isFinite && value.z.isFinite && value.w.isFinite }
}
