import UIKit

struct IndoorScreenPatch {
    let point: CGPoint
    let state: IndoorPatchState
    let suggested: Bool
}

/// Sparse, measured-region badges. No fake full-wall paint or whole-room score.
final class IndoorCoverageOverlay: UIView {
    var patches = [IndoorScreenPatch]() { didSet { setNeedsDisplay() } }
    override func draw(_ rect: CGRect) {
        guard let context = UIGraphicsGetCurrentContext() else { return }
        for patch in patches {
            let color = IndoorMapView.color(patch.state)
            let size: CGFloat = patch.suggested ? 28 : 18
            let box = CGRect(x: patch.point.x - size / 2, y: patch.point.y - size / 2, width: size, height: size)
            let path = UIBezierPath(roundedRect: box, cornerRadius: 5).cgPath
            context.setFillColor(color.withAlphaComponent(0.14).cgColor)
            context.addPath(path); context.fillPath()
            context.setStrokeColor(color.withAlphaComponent(0.9).cgColor)
            context.setLineWidth(patch.suggested ? 2 : 1)
            context.addPath(path); context.strokePath()
            if patch.state == .captured {
                context.move(to: CGPoint(x: box.minX + 4, y: box.midY))
                context.addLine(to: CGPoint(x: box.midX - 1, y: box.maxY - 5))
                context.addLine(to: CGPoint(x: box.maxX - 4, y: box.minY + 5))
                context.strokePath()
            }
        }
    }
}

final class IndoorMapView: UIView {
    var snapshot: IndoorSnapshot? { didSet { setNeedsDisplay() } }
    static func color(_ state: IndoorPatchState) -> UIColor {
        switch state {
        case .observed: return UIColor.white.withAlphaComponent(0.65)
        case .needsView: return .systemOrange
        case .captured: return .systemMint
        }
    }
    override func draw(_ rect: CGRect) {
        guard let snapshot, let context = UIGraphicsGetCurrentContext() else { return }
        let positions = snapshot.patches.map(\.position) + snapshot.path + [snapshot.camera]
        let minX = positions.map(\.x).min() ?? 0, maxX = positions.map(\.x).max() ?? 0
        let minZ = positions.map(\.z).min() ?? 0, maxZ = positions.map(\.z).max() ?? 0
        let scale = min(bounds.width - 22, bounds.height - 38) / CGFloat(max(3, max(maxX - minX, maxZ - minZ)))
        let midX = (minX + maxX) / 2, midZ = (minZ + maxZ) / 2
        func screen(_ x: Float, _ z: Float) -> CGPoint {
            CGPoint(x: bounds.midX + CGFloat(x - midX) * scale, y: bounds.midY + 6 + CGFloat(z - midZ) * scale)
        }
        ("Collect trajectory" as NSString).draw(at: CGPoint(x: 5, y: 0), withAttributes: [.font: UIFont.systemFont(ofSize: 10), .foregroundColor: UIColor.white.withAlphaComponent(0.8)])
        for patch in snapshot.patches {
            let point = screen(patch.position.x, patch.position.z)
            context.setFillColor(Self.color(patch.state).withAlphaComponent(0.65).cgColor)
            context.fillEllipse(in: CGRect(x: point.x - 1.5, y: point.y - 1.5, width: 3, height: 3))
        }
        context.setStrokeColor(UIColor.white.withAlphaComponent(0.7).cgColor)
        context.setLineWidth(1)
        for (index, position) in snapshot.path.enumerated() {
            let point = screen(position.x, position.z)
            if index == 0 { context.move(to: point) } else { context.addLine(to: point) }
        }
        context.strokePath()
        let camera = screen(snapshot.camera.x, snapshot.camera.z)
        context.setFillColor(UIColor.white.cgColor)
        context.fillEllipse(in: CGRect(x: camera.x - 3, y: camera.y - 3, width: 6, height: 6))
        let direction = CGVector(dx: CGFloat(snapshot.forward.x), dy: CGFloat(snapshot.forward.z))
        let length = hypot(direction.dx, direction.dy)
        if length > 0.01 {
            context.move(to: camera)
            context.addLine(to: CGPoint(x: camera.x + direction.dx / length * 12, y: camera.y + direction.dy / length * 12))
            context.strokePath()
        }
    }
}
