import Foundation

/// Ordered vertical targets at one station, then real lateral movement.
final class RoomWallSweep {
    enum Step { case position, lookUp, lookLevel, lookDown, shift }
    enum Arrow { case left, right, up, down }
    struct Aim {
        let yaw: Double, pitch: Double
        var direction: SIMD3<Float> { SIMD3(Float(-sin(yaw)*cos(pitch)), Float(sin(pitch)), Float(-cos(yaw)*cos(pitch))) }
        func screenTarget(yaw: Double, pitch: Double) -> SIMD2<Double> {
            let horizontal = RoomWallSweep.wrap(yaw - self.yaw)
            let vertical = self.pitch - pitch
            return SIMD2(0.5 + 0.38 * tanh(horizontal / (.pi / 4)), 0.5 - 0.34 * tanh(vertical / (.pi / 4)))
        }
        func arrow(yaw: Double, pitch: Double) -> Arrow? {
            let dx = RoomWallSweep.wrap(yaw - self.yaw), dy = self.pitch - pitch
            guard max(abs(dx), abs(dy)) >= 0.055 else { return nil }
            if abs(dx) >= abs(dy) { return dx > 0 ? .right : .left }
            return dy > 0 ? .up : .down
        }
    }
    private struct Pose {
        let position: SIMD3<Double>, yaw: Double, pitch: Double, time: Double
        func planar(_ other: Pose) -> Double { hypot(position.x-other.position.x, position.z-other.position.z) }
    }
    private var previous: Pose?, shiftOrigin: Pose?, stationYaw: Double?
    private var downward = true, ready = false
    private(set) var step = Step.position
    private(set) var sweeps = 0
    private(set) var lastTouch = -Double.infinity
    private(set) var movingTooFast = false
    var aim: Aim? {
        guard let yaw = stationYaw else { return nil }
        switch step {
        case .lookUp: return Aim(yaw: yaw, pitch: .pi / 4)
        case .lookLevel: return Aim(yaw: yaw, pitch: 0)
        case .lookDown: return Aim(yaw: yaw, pitch: -.pi / 4)
        default: return nil
        }
    }
    func reset() {
        previous = nil; shiftOrigin = nil; stationYaw = nil; ready = false; downward = true
        step = .position; sweeps = 0; lastTouch = -.infinity; movingTooFast = false
    }
    func confirmPosition() { ready = true }
    func suspendTracking() { previous = nil; shiftOrigin = nil; movingTooFast = false }
    func observe(yaw: Double, pitch: Double, time: Double, position: SIMD3<Double>) {
        guard ready, yaw.isFinite, pitch.isFinite, time.isFinite,
            position.x.isFinite, position.y.isFinite, position.z.isFinite else { return }
        let next = Pose(position: position, yaw: yaw, pitch: pitch, time: time)
        if let previous, time <= previous.time { return }
        let last = previous
        previous = next; movingTooFast = false
        if let last {
            let dt = time - last.time
            if dt > 1.5 || hypot(next.planar(last), position.y-last.position.y) > max(0.8, dt * 2.0) {
                shiftOrigin = nil; return
            }
            movingTooFast = abs(Self.wrap(yaw - last.yaw)) / dt > 1.4 ||
                abs(pitch - last.pitch) / dt > 1.4 || next.planar(last) / dt > 1.6
            if movingTooFast { return }
        }
        if step == .position { stationYaw = yaw; step = .lookUp }
        if step == .shift {
            let origin = shiftOrigin ?? next
            shiftOrigin = origin
            let side = (position.x-origin.position.x)*cos(origin.yaw) - (position.z-origin.position.z)*sin(origin.yaw)
            let corner = abs(Self.wrap(yaw - origin.yaw)) >= .pi / 3 && next.planar(origin) >= 0.42
            if abs(side) >= 0.55 || corner {
                stationYaw = yaw; shiftOrigin = nil; downward.toggle(); step = downward ? .lookUp : .lookDown
            }
            return
        }
        guard let target = aim else { return }
        let agreement = sin(pitch)*sin(target.pitch) + cos(pitch)*cos(target.pitch)*cos(yaw-target.yaw)
        guard agreement >= cos(.pi / 24) else { return }
        lastTouch = time
        switch step {
        case .lookUp: step = downward ? .lookLevel : .shift
        case .lookLevel: step = downward ? .lookDown : .lookUp
        case .lookDown: step = downward ? .shift : .lookLevel
        default: return
        }
        if step == .shift {
            sweeps += 1
            shiftOrigin = Pose(position: position, yaw: target.yaw, pitch: pitch, time: time)
        }
    }
    private static func wrap(_ angle: Double) -> Double { atan2(sin(angle), cos(angle)) }
}
