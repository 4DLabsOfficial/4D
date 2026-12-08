import UIKit

enum RoomMotionCue: Equatable {
    case pan, station, middle, high, low, detail, backToWall, tilt, sideStep, nextWall

    static func forStep(_ phase: RoomCapturePhase, wallGuide: Bool) -> RoomMotionCue {
        switch phase {
        case .panorama: return .pan
        case .middle: return wallGuide ? .station : .middle
        case .high: return .high
        case .low: return .low
        case .detail: return .detail
        }
    }

    var instructions: String {
        switch self {
        case .pan: return "Stand in place and turn slowly. Follow each ring with the center ball."
        case .station: return "Back up near a wall. Sweep up and down from one spot, then step sideways and repeat."
        case .middle: return "Walk along the walls with the phone level at chest height, facing into the room."
        case .high: return "Raise the phone near eye height. Walk along the walls with the lens tilted down."
        case .low: return "Hold the phone near knee height. Walk along the walls with the lens tilted up."
        case .detail: return "Walk around objects and corners you missed. Include some of the area you already captured."
        case .backToWall, .tilt, .sideStep, .nextWall: return ""
        }
    }
}

@MainActor private final class RoomMotionTick: NSObject {
    weak var view: RoomMotionView?
    @objc func tick(_ loop: CADisplayLink) { view?.tick(loop) }
}

/// Native vector illustration, not part of the recorder's camera buffer.
final class RoomMotionView: UIView {
    private var cue: RoomMotionCue?
    private var link: CADisplayLink?
    private let receiver = RoomMotionTick()
    private var started: CFTimeInterval = 0
    private var duration: CFTimeInterval = 3
    private var phase: CGFloat = 0
    private var completed: (() -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear; isOpaque = false; isUserInteractionEnabled = false
        receiver.view = self
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    deinit { link?.invalidate() }

    func display(_ next: RoomMotionCue?, completion: (() -> Void)? = nil) {
        if cue == next && (next == nil || link != nil) { return }
        link?.invalidate(); link = nil
        cue = next; completed = completion; phase = 0; started = CACurrentMediaTime()
        duration = completion == nil ? 2.4 : 3
        isHidden = next == nil; setNeedsDisplay()
        guard next != nil else { return }
        let loop = CADisplayLink(target: receiver, selector: #selector(RoomMotionTick.tick(_:)))
        loop.preferredFramesPerSecond = 30
        loop.add(to: .main, forMode: .common)
        link = loop
    }

    fileprivate func tick(_ loop: CADisplayLink) {
        let elapsed = max(0, loop.timestamp - started)
        if let completed, elapsed >= duration {
            display(nil)
            completed()
            return
        }
        phase = UIAccessibility.isReduceMotionEnabled ? 0.40 : CGFloat(elapsed.truncatingRemainder(dividingBy: duration) / duration)
        setNeedsDisplay()
    }

    override func draw(_ rect: CGRect) {
        guard let cue, let c = UIGraphicsGetCurrentContext(), bounds.width > 0, bounds.height > 0 else { return }
        c.saveGState(); defer { c.restoreGState() }
        c.scaleBy(x: bounds.width, y: bounds.height)
        c.setLineCap(.round); c.setLineJoin(.round)
        func p(_ x: CGFloat, _ y: CGFloat) -> CGPoint { CGPoint(x: x, y: y) }
        func lerp(_ a: CGPoint, _ b: CGPoint, _ t: CGFloat) -> CGPoint { p(a.x + (b.x - a.x)*t, a.y + (b.y - a.y)*t) }
        func path(_ points: [CGPoint], alpha: CGFloat = 0.9, width: CGFloat = 0.018, fill: CGFloat? = nil) {
            guard let first = points.first else { return }
            c.beginPath(); c.move(to: first)
            for point in points.dropFirst() { c.addLine(to: point) }
            c.setStrokeColor(UIColor.white.withAlphaComponent(alpha).cgColor); c.setLineWidth(width)
            if let fill { c.closePath(); c.setFillColor(UIColor.white.withAlphaComponent(fill).cgColor); c.drawPath(using: .fillStroke) }
            else { c.strokePath() }
        }
        func arrow(_ a: CGPoint, _ b: CGPoint) {
            let dx = b.x-a.x, dy = b.y-a.y, length = hypot(dx, dy)
            guard length > 0.01 else { return }
            let x = dx/length, y = dy/length
            path([a, b], alpha: 0.48)
            path([p(b.x - x*0.06 - y*0.04, b.y - y*0.06 + x*0.04), b,
                  p(b.x - x*0.06 + y*0.04, b.y - y*0.06 - x*0.04)], alpha: 0.48)
        }
        func room() {
            path([p(0.10,0.64),p(0.50,0.43),p(0.90,0.64),p(0.50,0.90)], alpha: 0.42, width: 0.012, fill: 0.13)
            path([p(0.10,0.64),p(0.10,0.34),p(0.50,0.11),p(0.50,0.43)], alpha: 0.42, width: 0.012, fill: 0.16)
            path([p(0.50,0.43),p(0.50,0.11),p(0.90,0.34),p(0.90,0.64)], alpha: 0.42, width: 0.012, fill: 0.08)
        }
        func person(_ feet: CGPoint, phone: CGPoint, pitch: CGFloat = 0, height h: CGFloat = 0.34) {
            let neck = p(feet.x, feet.y-h*0.73), waist = p(feet.x, feet.y-h*0.42)
            c.setFillColor(UIColor(white: 0.96, alpha: 1).cgColor)
            c.fillEllipse(in: CGRect(x: feet.x-h*0.09, y: feet.y-h*1.04, width: h*0.18, height: h*0.23))
            path([neck, waist], width: 0.026)
            path([p(feet.x-h*0.11,feet.y),waist,p(feet.x+h*0.12,feet.y)], width: 0.023)
            path([p(neck.x-h*0.13,neck.y+h*0.24),neck,phone], width: 0.020)
            c.saveGState(); c.translateBy(x: phone.x, y: phone.y); c.rotate(by: pitch)
            c.setFillColor(UIColor.white.cgColor)
            c.fill(CGRect(x: -h*0.12, y: -h*0.07, width: h*0.24, height: h*0.14)); c.restoreGState()
        }
        let angle = phase * 2 * .pi
        let movement = min(1, max(0, (phase - 0.08) / 0.80))
        switch cue {
        case .pan:
            c.setStrokeColor(UIColor.white.withAlphaComponent(0.38).cgColor); c.setLineWidth(0.018)
            c.strokeEllipse(in: CGRect(x: 0.22, y: 0.66, width: 0.56, height: 0.20))
            arrow(p(0.72,0.70), p(0.67,0.66))
            person(p(0.50,0.76), phone: p(0.50+0.15*cos(angle),0.52+0.035*sin(angle)), pitch: 0.14*cos(angle), height: 0.40)
        case .station, .backToWall, .tilt, .sideStep, .nextWall:
            room()
            let initial = p(0.45,0.77), station = p(0.23,0.66), next = p(0.44,0.54), far = p(0.74,0.62)
            let feet: CGPoint, tilt: CGFloat
            switch cue {
            case .backToWall: arrow(initial, station); feet = lerp(initial, station, movement); tilt = 0
            case .sideStep: arrow(station, next); feet = lerp(station, next, movement); tilt = 0
            case .nextWall: arrow(station, next); arrow(next, far)
                feet = movement < 0.5 ? lerp(station, next, movement*2) : lerp(next, far, movement*2-1); tilt = 0
            case .tilt: feet = station; tilt = sin(angle)
            default:
                arrow(initial, station); arrow(station, next)
                if phase < 0.25 { feet = lerp(initial, station, phase/0.25); tilt = 0 }
                else if phase > 0.76 { feet = lerp(station, next, (phase-0.76)/0.24); tilt = 0 }
                else { feet = station; tilt = sin((phase-0.25)/0.51*2 * .pi) }
            }
            let phone = p(feet.x+0.078, feet.y-0.185-tilt*0.05)
            arrow(p(phone.x+0.04,phone.y), p(phone.x+0.31,phone.y-tilt*0.20))
            person(feet, phone: phone, pitch: -0.69*tilt)
        case .middle, .high, .low:
            room()
            let initial = p(0.18,0.68), end = p(0.45,0.53), feet = lerp(initial, end, movement)
            let height: CGFloat = cue == .high ? 0.86 : cue == .low ? 0.23 : 0.57
            let pitch: CGFloat = cue == .high ? .pi/4 : cue == .low ? -.pi/4 : 0
            let phone = p(feet.x+0.074,feet.y-0.34*height)
            arrow(initial, end); arrow(p(phone.x+0.04,phone.y), p(phone.x+0.28,phone.y + pitch/(.pi/4)*0.17))
            person(feet, phone: phone, pitch: pitch)
        case .detail:
            c.setStrokeColor(UIColor.white.withAlphaComponent(0.38).cgColor); c.setLineWidth(0.018)
            c.strokeEllipse(in: CGRect(x: 0.13, y: 0.34, width: 0.74, height: 0.49))
            path([p(0.38,0.36),p(0.50,0.27),p(0.62,0.36),p(0.50,0.45)], alpha: 0.55, fill: 0.24)
            path([p(0.38,0.36),p(0.50,0.45),p(0.50,0.67),p(0.38,0.57)], alpha: 0.55, fill: 0.16)
            path([p(0.50,0.45),p(0.62,0.36),p(0.62,0.57),p(0.50,0.67)], alpha: 0.55, fill: 0.10)
            let feet = p(0.50+0.37*cos(angle),0.59+0.245*sin(angle))
            person(feet, phone: p(feet.x+(feet.x < 0.50 ? 0.064 : -0.064),feet.y-0.126), height: 0.21)
        }
    }
}

final class RoomStepDemoView: UIView {
    private let art = RoomMotionView()
    private let counter = UILabel(), titleLabel = UILabel(), instructions = UILabel()
    private let button = UIButton(type: .system)
    private var onContinue: (() -> Void)?

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = UIColor(white: 0.08, alpha: 0.94)
        layer.cornerRadius = 18; layer.borderWidth = 0.5; layer.borderColor = UIColor.white.withAlphaComponent(0.2).cgColor
        accessibilityIdentifier = "room-step-demo"
        counter.font = .systemFont(ofSize: 11); counter.textColor = .lightGray
        titleLabel.font = .systemFont(ofSize: 17, weight: .semibold)
        instructions.font = .systemFont(ofSize: 12); instructions.numberOfLines = 3
        for label in [counter, titleLabel, instructions] { label.textAlignment = .center; if label !== counter { label.textColor = .white } }
        button.setTitle("Start step", for: .normal); button.tintColor = UIColor(red: 0.56, green: 0.89, blue: 0.74, alpha: 1)
        button.accessibilityIdentifier = "room-step-demo-start"
        button.addTarget(self, action: #selector(done), for: .touchUpInside)
        let stack = UIStackView(arrangedSubviews: [counter, titleLabel, art, instructions, button])
        stack.axis = .vertical; stack.alignment = .fill; stack.distribution = .fill; stack.spacing = 3
        stack.translatesAutoresizingMaskIntoConstraints = false; addSubview(stack)
        let artHeight = art.heightAnchor.constraint(equalToConstant: 74); artHeight.priority = .defaultHigh
        NSLayoutConstraint.activate([stack.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 14),
            stack.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -14), stack.topAnchor.constraint(equalTo: topAnchor, constant: 8),
            stack.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -4), artHeight, button.heightAnchor.constraint(equalToConstant: 44)])
        isHidden = true
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    func present(cue: RoomMotionCue, title: String, step: Int, steps: Int, onContinue: @escaping () -> Void) {
        self.onContinue = onContinue
        counter.text = "Step \(step) of \(steps)"; titleLabel.text = title; instructions.text = cue.instructions
        isHidden = false; art.display(cue) { [weak self] in self?.done() }
    }
    func clear() { art.display(nil); onContinue = nil; isHidden = true }
    @objc private func done() {
        let action = onContinue
        clear(); action?()
    }
}
