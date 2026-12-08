import Foundation
import simd

struct TrajectoryDot {
    let x: Float
    let y: Float
    let depth: Float
    let captured: Bool
    let current: Bool
    let suggested: Bool
}

struct TrajectorySnapshot {
    let dots: [TrajectoryDot]
    let capturedDirections: Int
    let targetCount: Int
    let instruction: String
    let importantInstruction: Bool
}

/// Direction coverage around a real ARKit target, not scene completeness.
/// These geometric rules are ours, not Remy's unpublished coverage algorithm.
final class CaptureGuidance {
    private struct Target {
        var position: SIMD3<Float>
        var orientation = matrix_identity_float3x3
        var captured = Set<Int>()
        var lastCamera: SIMD3<Float>?
        var referenceDistance: Float?
        var lastDirection: SIMD3<Float>?
        var turnSign: Float = 1
    }

    static let directions: [SIMD3<Float>] = (-4...4).flatMap { row in
        (0..<24).map { column in
            let elevation = Float(row) * Float.pi / 9
            let azimuth = Float(column) * Float.pi / 12
            return SIMD3(cos(elevation) * sin(azimuth), sin(elevation), cos(elevation) * cos(azimuth))
        }
    }
    private var targets = [UUID: Target]()
    private(set) var targetID: UUID?
    private var previousPosition: SIMD3<Float>?
    private var previousTime: Double?
    private(set) var effectiveViews = 0
    var targetPosition: SIMD3<Float>? { targetID.flatMap { targets[$0]?.position } }

    func resetMotionHistory() {
        previousPosition = nil
        previousTime = nil
    }

    func reset() {
        targets.removeAll()
        targetID = nil
        previousPosition = nil
        previousTime = nil
        effectiveViews = 0
    }

    func nearbyTarget(_ position: SIMD3<Float>) -> UUID? {
        targets.filter { simd_distance($0.value.position, position) <= 0.3 }
            .min { simd_distance($0.value.position, position) < simd_distance($1.value.position, position) }?.key
    }

    @discardableResult
    func selectTarget(id: UUID, position: SIMD3<Float>) -> Bool {
        guard Self.finite(position), targets[id] != nil || targets.count < 64 else { return false }
        if targets[id] == nil { targets[id] = Target(position: position) }
        targetID = id
        return true
    }

    func updateTarget(id: UUID, position: SIMD3<Float>, orientation: simd_float3x3? = nil) {
        guard Self.finite(position), var target = targets[id] else { return }
        let updatedOrientation = orientation ?? target.orientation
        guard Self.finite(updatedOrientation.columns.0), Self.finite(updatedOrientation.columns.1), Self.finite(updatedOrientation.columns.2) else { return }
        if let camera = target.lastCamera {
            target.lastCamera = position + updatedOrientation * target.orientation.transpose * (camera - target.position)
        }
        target.position = position
        target.orientation = updatedOrientation
        targets[id] = target
    }

    @discardableResult
    func observe(position: SIMD3<Float>, timestamp: Double, valid: Bool, recording: Bool, targetVisible: Bool) -> Bool {
        guard Self.finite(position), timestamp.isFinite else { return false }
        defer { previousPosition = position; previousTime = timestamp }
        let elapsed = previousTime.map { timestamp - $0 }
        let speed = previousPosition.map { simd_distance(position, $0) / Float(max(0.01, elapsed ?? 0.01)) } ?? 0
        guard valid, elapsed == nil || elapsed! > 0, speed <= 0.65 else { return false }
        guard recording, targetVisible, let id = targetID, var target = targets[id] else { return true }
        let ray = position - target.position
        let distance = simd_length(ray)
        guard distance >= 0.25, distance <= 15 else { return true }
        guard target.lastCamera == nil || simd_distance(position, target.lastCamera!) >= 0.1 else { return true }
        // Repeated frames and pure rotation do not reveal a new viewpoint.
        let direction = target.orientation.transpose * (ray / distance)
        if let index = Self.nearestDirection(direction) {
            if let previous = target.lastDirection {
                let turn = simd_cross(previous, direction).y
                if abs(turn) > 0.01 { target.turnSign = turn > 0 ? 1 : -1 }
            }
            if target.referenceDistance == nil { target.referenceDistance = distance }
            target.captured.insert(index)
            target.lastCamera = position
            target.lastDirection = direction
            targets[id] = target
            effectiveViews += 1
        }
        return true
    }

    func snapshot(cameraPosition: SIMD3<Float>) -> TrajectorySnapshot {
        let target = targetID.flatMap { targets[$0] }
        let relative = (target?.orientation.transpose ?? matrix_identity_float3x3) * (cameraPosition - (target?.position ?? .zero))
        let towardCamera = Self.finite(relative) && simd_length(relative) >= 0.01 ? simd_normalize(relative) : SIMD3<Float>(0, 0, 1)
        let cross = simd_cross(SIMD3<Float>(0, 1, 0), towardCamera)
        let right = simd_length(cross) > 0.01 ? simd_normalize(cross) : SIMD3<Float>(1, 0, 0)
        let up = simd_normalize(simd_cross(towardCamera, right))
        let current = target == nil ? nil : Self.nearestDirection(towardCamera)
        let captured = target?.captured ?? []
        // Continue the user's orbit instead of switching left/right at ties.
        let candidates = Self.directions.indices.filter {
            !captured.contains($0) && abs(Self.directions[$0].y - towardCamera.y) < 0.35
                && simd_cross(towardCamera, Self.directions[$0]).y * (target?.turnSign ?? 1) >= -0.01
        }
        let next = target == nil || captured.isEmpty ? nil : candidates.max {
            simd_dot(Self.directions[$0], towardCamera) < simd_dot(Self.directions[$1], towardCamera)
        }
        let instruction: String
        var important = false
        let distance = simd_length(relative)
        if let reference = target?.referenceDistance, distance < max(0.25, reference * 0.6) {
            instruction = "Keep your eyes on the target and step back a bit."
            important = true
        } else if let reference = target?.referenceDistance, distance > reference * 1.7 {
            instruction = "Stay away from the target. Please come closer."
            important = true
        } else if let next {
            let delta = Self.directions[next] - towardCamera
            let horizontal = simd_dot(delta, right)
            if abs(delta.y) > abs(horizontal) * 1.2 {
                instruction = delta.y > 0 ? "Keep your eyes on the target and lift up to catch up." : "Stay on target and lower position."
            } else {
                instruction = horizontal >= 0 ? "Stay on target. Move to the right." : "Stay on target. Move to the left."
            }
        } else {
            instruction = captured.isEmpty ? "Keep the target in the picture." : "This floor has been shot. We can change altitude or choose a new target."
        }
        let dots = Self.directions.enumerated().map { index, direction in
            TrajectoryDot(x: simd_dot(direction, right), y: simd_dot(direction, up), depth: simd_dot(direction, towardCamera),
                          captured: captured.contains(index), current: index == current, suggested: index == next)
        }
        return TrajectorySnapshot(dots: dots, capturedDirections: captured.count, targetCount: targets.count, instruction: instruction, importantInstruction: important)
    }

    var coverage: Int {
        guard !targets.isEmpty else { return 0 }
        return Int(100 * Double(targets.values.reduce(0) { $0 + $1.captured.count }) / Double(targets.count * Self.directions.count))
    }

    private static func nearestDirection(_ ray: SIMD3<Float>) -> Int? {
        guard finite(ray), simd_length(ray) > 0 else { return nil }
        return directions.indices.max { simd_dot(directions[$0], ray) < simd_dot(directions[$1], ray) }
    }

    private static func finite(_ value: SIMD3<Float>) -> Bool { value.x.isFinite && value.y.isFinite && value.z.isFinite }
}
