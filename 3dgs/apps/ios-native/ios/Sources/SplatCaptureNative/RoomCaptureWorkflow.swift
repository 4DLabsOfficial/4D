import Foundation
import simd

enum RoomCapturePhase: Int, CaseIterable {
    case panorama, middle, high, low, detail
    var title: String {
        switch self {
        case .panorama: return "Pan in place"
        case .middle: return "Eye-level pass"
        case .high: return "High pass"
        case .low: return "Low pass"
        case .detail: return "Detail pass"
        }
    }
    var instruction: String {
        RoomCaptureInstructions.hints[rawValue]
    }
}

struct RoomDirectionTarget { let index: Int; let direction: SIMD3<Float> }

/// Same five-pass policy as Android: real recorded poses and manual navigation.
/// Direction records are NOT full-room coverage or a reconstruction quality score.
final class RoomCaptureWorkflow {
    enum Cue { case prepare, ready, raise, lower, chest, down, up, context, level, walk, slow, tracking, loop, panoramaDone }
    struct Progress {
        let phase: RoomCapturePhase
        let sectors: [Bool]
        let views: Int
        let distance: Double
        let returnedToStart: Bool
        let cue: Cue
        let heightDelta: Double?
        var directions: Int { sectors.filter { $0 }.count }
    }
    private struct Position {
        let x: Double, y: Double, z: Double
        func planar(_ other: Position) -> Double { hypot(x - other.x, z - other.z) }
        func distance(_ other: Position) -> Double {
            sqrt(pow(x - other.x, 2) + pow(y - other.y, 2) + pow(z - other.z, 2))
        }
    }
    private struct Pass {
        var seen = Array(repeating: false, count: 24)
        var views = 0
        var distance = 0.0
        var start: Position?, last: Position?
        var returned = false
    }
    private struct Motion { let position: Position; let yaw: Double; let timestamp: Double }
    struct StepIntro: Equatable { let phase: RoomCapturePhase; let sequence: UInt64 }
    private(set) var phase = RoomCapturePhase.panorama
    let wallGuide: Bool
    let introduceSteps: Bool
    private(set) var stepIntro: StepIntro?
    private var introSequence: UInt64 = 0
    let wallSweep = RoomWallSweep()
    var phases: [RoomCapturePhase] { wallGuide ? [.panorama, .middle, .detail] : RoomCapturePhase.allCases }
    private var gazeYaw = 0.0, gazePitch = 0.0
    var activeTouch: Double { wallGuide && phase == .middle ? wallSweep.lastTouch : lastTouch }
    var aiming: Bool { phase == .panorama || (wallGuide && phase == .middle && wallSweep.aim != nil) }
    var styledReticle: Bool { wallGuide || (introduceSteps && phase == .panorama) }
    var wallStage: Bool { wallGuide && phase == .middle }
    var arrow: RoomWallSweep.Arrow? { styledReticle ? aim()?.arrow(yaw: gazeYaw, pitch: gazePitch) : nil }
    var wallScreenTarget: SIMD2<Double>? { wallStage ? aim()?.screenTarget(yaw: gazeYaw, pitch: gazePitch) : nil }
    init(wallGuide: Bool = false, introduceSteps: Bool = false) {
        self.wallGuide = wallGuide; self.introduceSteps = introduceSteps
    }
    static func guideUsesWallSweep(stageBuild: Bool, guideMode: String?) -> Bool {
        stageBuild && guideMode != "multi_height"
    }
    func finishStepIntro(_ intro: StepIntro) {
        if stepIntro == intro { stepIntro = nil }
    }
    private func introduceCurrentStep() {
        guard introduceSteps else { return }
        introSequence += 1
        stepIntro = StepIntro(phase: phase, sequence: introSequence)
    }
    private(set) var started = false
    private(set) var targetCount = 24
    private(set) var angularStep = Float.pi / 12
    private(set) var lastTouch = -Double.infinity
    private var reference = matrix_identity_float4x4
    private var passes = RoomCapturePhase.allCases.map { _ in Pass() }
    private var startYaw: Double?, middleHeight: Double?, heightDelta: Double?
    private var lastObservation = -Double.infinity
    private var motion: Motion?
    private var cue = Cue.prepare
    private let step = Double.pi / 12

    var progress: Progress { progressFor(phase) }
    func progressFor(_ pass: RoomCapturePhase) -> Progress {
        let value = passes[pass.rawValue]
        return Progress(phase: pass, sectors: value.seen, views: value.views, distance: value.distance,
            returnedToStart: value.returned, cue: phase == pass ? cue : .ready,
            heightDelta: phase == pass ? heightDelta : nil)
    }
    var capturedDirections: Set<Int> { Set(passes[0].seen.indices.filter { passes[0].seen[$0] }) }
    var panoramaFraction: Float { Float(capturedDirections.count) / Float(targetCount) }
    var panoramaComplete: Bool { capturedDirections.count == targetCount }
    var instruction: String {
        if styledReticle && started && cue != .tracking && cue != .slow {
            switch phase {
            case .panorama: return RoomWallGuideCopy.panHint.text
            case .middle:
                switch wallSweep.step {
                case .position: return RoomWallGuideCopy.position.text
                case .shift: return (wallSweep.sweeps % 3 == 0 ? RoomWallGuideCopy.repeatWalls : .shift).text
                default: return RoomWallGuideCopy.tilt.text
                }
            case .detail: return RoomWallGuideCopy.detailHint.text
            default: break
            }
        }
        switch cue {
        case .prepare: return RoomCaptureInstructions.preparation
        case .raise: return "Put your cell phone in front of your eyes.45°Keep the furniture and the wall corner visible."
        case .lower: return "Cell phone down near the knee.45°Be safe."
        case .chest: return "Back to the beginning of the chest height, look up and walk slowly inside the wall."
        case .down: return "The camera is down.45°Keep the furniture and the corner of the wall, not just the ground."
        case .up: return "Camera Up.45°Keep the furniture and the door frames, not just the ceiling."
        case .context: return "Adjusting angles, with furniture, door frames or wall corners, not just on the ground or ceiling"
        case .level: return "The camera is almost flat, and continues to capture furniture, door frames and wall corners."
        case .walk: return "Walk slowly inside the outer room, from different positions to the same area."
        case .slow: return "Moving or turning too fast. Slow down."
        case .tracking: return "Recovering tracking. Point at an area you have already captured."
        case .loop: return "The floor is back to the starting point, so we can proceed with the omission."
        case .panoramaDone: return "The sweep is complete. Keep your chest on the table and go to the middle."
        case .ready: return phase.instruction
        }
    }
    func setReference(_ transform: simd_float4x4) {
        guard Self.finite(transform), abs(transform.determinant) > 0.001 else { return }
        reference = transform
    }
    func begin(camera: simd_float4x4, horizontalFOV: Float) {
        guard !started, Self.finite(camera), horizontalFOV.isFinite else { return }
        let local = reference.inverse * camera
        guard Self.finite(local) else { return }
        // Restore the validated ARKit overview spacing and ordered single target.
        let spacing = atan(tan(min(2.6, max(0.3, horizontalFOV)) / 2) * 0.20)
        targetCount = max(16, min(72, Int((2 * Float.pi / max(0.08, spacing)).rounded())))
        angularStep = 2 * .pi / Float(targetCount)
        passes[RoomCapturePhase.panorama.rawValue].seen = Array(repeating: false, count: targetCount)
        // Calibrate chest height at Start, not after the phone is raised.
        middleHeight = Double(local.columns.3.y)
        let forward = -SIMD3(local.columns.2.x, local.columns.2.y, local.columns.2.z)
        startYaw = introduceSteps ? nil : atan2(Double(-forward.x), Double(-forward.z))
        started = true; cue = .ready
        introduceCurrentStep()
    }
    func reset() {
        wallSweep.reset(); gazeYaw = 0; gazePitch = 0
        phase = .panorama; started = false; stepIntro = nil; passes = RoomCapturePhase.allCases.map { _ in Pass() }
        reference = matrix_identity_float4x4; startYaw = nil; middleHeight = nil; heightDelta = nil
        lastObservation = -Double.infinity; lastTouch = -Double.infinity; motion = nil
        targetCount = 24; angularStep = .pi / 12; cue = .prepare
    }
    private func clearSpan() {
        motion = nil; passes[phase.rawValue].start = nil; passes[phase.rawValue].last = nil
        passes[phase.rawValue].distance = 0; passes[phase.rawValue].returned = false
    }
    @discardableResult func advance() -> Bool {
        guard started, stepIntro == nil, let index = phases.firstIndex(of: phase), index + 1 < phases.count else { return false }
        if wallGuide && phase == .middle && wallSweep.step == .position { wallSweep.confirmPosition(); return true }
        phase = phases[index + 1]; if wallGuide && phase == .middle { wallSweep.reset() }
        clearSpan(); cue = .ready; introduceCurrentStep(); return true
    }
    @discardableResult func previous() -> Bool {
        guard started, stepIntro == nil, let index = phases.firstIndex(of: phase), index > 0 else { return false }
        phase = phases[index - 1]; if wallGuide && phase == .middle { wallSweep.reset() }
        clearSpan(); cue = .ready; introduceCurrentStep(); return true
    }
    func suspendObservation() { wallSweep.suspendTracking(); clearSpan(); cue = .tracking }

    /// Called only after an encoded camera-frame append. Guide rules never drop video.
    func observe(camera: simd_float4x4, timestamp: Double, valid: Bool, recorded: Bool) {
        guard started, recorded, stepIntro == nil else { return }
        guard valid else { suspendObservation(); return }
        guard timestamp.isFinite, timestamp > lastObservation, Self.finite(camera) else { return }
        let local = reference.inverse * camera
        guard Self.finite(local) else { return }
        let forward = simd_normalize(-SIMD3(local.columns.2.x, local.columns.2.y, local.columns.2.z))
        guard forward.x.isFinite, forward.y.isFinite, forward.z.isFinite else { return }
        let yaw = atan2(Double(-forward.x), Double(-forward.z))
        let pitch = asin(min(1, max(-1, Double(forward.y))))
        gazeYaw = yaw; gazePitch = pitch
        if wallGuide && phase == .middle {
            lastObservation = timestamp
            wallSweep.observe(yaw: yaw, pitch: pitch, time: timestamp,
                position: SIMD3(Double(local.columns.3.x), Double(local.columns.3.y), Double(local.columns.3.z)))
            cue = wallSweep.movingTooFast ? .slow : .ready
            return
        }
        // Aiming a panorama target does not require translation. Only native
        // tracked, actually encoded frames reach this path; no timer credits.
        if phase == .panorama {
            lastObservation = timestamp
            if startYaw == nil { startYaw = yaw }
            if panoramaComplete { cue = .panoramaDone; return }
            if abs(pitch) > .pi / 6 { cue = .level; return }
            guard let startYaw else { return }
            let captured = capturedDirections.count
            let angle = startYaw - Double(captured + 1) * Double(angularStep)
            let target = SIMD3<Float>(Float(-sin(angle)), 0, Float(-cos(angle)))
            if simd_dot(forward, target) >= cos(angularStep * 0.24) {
                passes[0].seen[captured] = true
                passes[0].views += 1
                lastTouch = timestamp
            }
            cue = panoramaComplete ? .panoramaDone : .ready
            return
        }
        let position = Position(x: Double(local.columns.3.x), y: Double(local.columns.3.y), z: Double(local.columns.3.z))
        let previous = motion
        motion = Motion(position: position, yaw: yaw, timestamp: timestamp); lastObservation = timestamp
        if let previous {
            let seconds = timestamp - previous.timestamp
            if seconds > 2 || position.distance(previous.position) > max(1, seconds * 2) {
                passes[phase.rawValue].start = nil; passes[phase.rawValue].last = nil
                passes[phase.rawValue].distance = 0; passes[phase.rawValue].returned = false
                cue = .tracking; return
            }
            if abs(Self.wrap(yaw - previous.yaw)) / seconds > 1.2 || position.planar(previous.position) / seconds > 2 {
                cue = .slow; return
            }
        }
        let height = position.y - (middleHeight ?? position.y)
        heightDelta = height
        switch phase {
        case .high:
            if height < 0.18 { cue = .raise; return }
            if pitch > 0.10 { cue = .down; return }
            if pitch < -.pi / 3 { cue = .context; return }
        case .middle:
            if abs(height) > 0.15 { cue = .chest; return }
            if abs(pitch) > .pi / 4 { cue = .level; return }
        case .low:
            if height > -0.18 { cue = .lower; return }
            if pitch < -0.10 { cue = .up; return }
            if pitch > .pi / 3 { cue = .context; return }
        case .panorama:
            if abs(pitch) > .pi / 6 { cue = .level; return }
        case .detail: break
        }
        let slot = phase.rawValue
        let distance = passes[slot].last.map { $0.planar(position) } ?? 0
        if passes[slot].last != nil, distance < 0.12 { cue = .walk; return }
        passes[slot].distance += distance; passes[slot].last = position
        if passes[slot].start == nil { passes[slot].start = position }
        passes[slot].views += 1
        let origin = startYaw ?? yaw
        let count = passes[slot].seen.count
        let index = (Int((Self.wrap(yaw - origin) / step).rounded()) % count + count) % count
        if abs(Self.wrap(yaw - origin - Double(index) * step)) <= step * 0.40 {
            if !passes[slot].seen[index] { lastTouch = timestamp }
            passes[slot].seen[index] = true
        }
        if phase != .detail, passes[slot].distance >= 4, progress.directions >= 12,
           let start = passes[slot].start, start.planar(position) <= 0.6 { passes[slot].returned = true }
        cue = passes[slot].returned ? .loop : .ready
    }
    private func aim() -> RoomWallSweep.Aim? {
        if wallGuide && phase == .middle { return wallSweep.aim }
        guard phase == .panorama, !panoramaComplete, let startYaw else { return nil }
        return RoomWallSweep.Aim(yaw: startYaw - Double(capturedDirections.count + 1) * Double(angularStep), pitch: 0)
    }
    func targets(camera: simd_float4x4) -> [RoomDirectionTarget] {
        guard Self.finite(camera), let target = aim() else { return [] }
        let world = reference * SIMD4<Float>(target.direction, 0)
        return [RoomDirectionTarget(index: phase == .panorama ? capturedDirections.count : wallSweep.sweeps,
            direction: simd_normalize(SIMD3(world.x, world.y, world.z)))]
    }
    private static func wrap(_ angle: Double) -> Double { atan2(sin(angle), cos(angle)) }
    private static func finite(_ matrix: simd_float4x4) -> Bool {
        (0..<4).allSatisfy { column in (0..<4).allSatisfy { matrix[column][$0].isFinite } }
    }
}
