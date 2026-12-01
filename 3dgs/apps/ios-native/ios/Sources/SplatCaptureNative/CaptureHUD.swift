import UIKit

final class TargetRingView: UIView {
    var target: CGPoint? { didSet { setNeedsDisplay() } }
    var edgeDirection: CGVector? { didSet { setNeedsDisplay() } }
    var locked = false { didSet { setNeedsDisplay() } }

    override func draw(_ rect: CGRect) {
        guard let context = UIGraphicsGetCurrentContext() else { return }
        context.setStrokeColor(UIColor.white.withAlphaComponent(locked ? 1 : 0.65).cgColor)
        context.setLineWidth(3)
        context.setShadow(offset: .zero, blur: 4, color: UIColor.black.withAlphaComponent(0.4).cgColor)
        if let direction = edgeDirection {
            let length = max(1, hypot(direction.dx, direction.dy))
            let x = direction.dx / length
            let y = direction.dy / length
            let radius = min((bounds.width / 2 - 30) / max(abs(x), 0.01), (bounds.height / 2 - 150) / max(abs(y), 0.01))
            context.translateBy(x: bounds.midX + x * radius, y: bounds.midY + y * radius)
            context.rotate(by: atan2(y, x))
            context.move(to: CGPoint(x: -7, y: -9))
            context.addLine(to: CGPoint(x: 3, y: 0))
            context.addLine(to: CGPoint(x: -7, y: 9))
            context.setLineCap(.round)
            context.setLineJoin(.round)
            context.strokePath()
            return
        }
        let center = target ?? CGPoint(x: bounds.midX, y: bounds.midY)
        if !locked { context.setLineDash(phase: 0, lengths: [3, 4]) }
        context.strokeEllipse(in: CGRect(x: center.x - 11, y: center.y - 11, width: 22, height: 22))
    }
}

final class TrajectoryBallView: UIView {
    var snapshot: TrajectorySnapshot? { didSet { setNeedsDisplay() } }

    override func draw(_ rect: CGRect) {
        guard let context = UIGraphicsGetCurrentContext(), let snapshot else { return }
        let radius = min(bounds.width, bounds.height) * 0.41
        let center = CGPoint(x: bounds.midX, y: bounds.midY)
        let sphere = CGRect(x: center.x - radius, y: center.y - radius, width: 2 * radius, height: 2 * radius)
        context.setFillColor(UIColor.white.withAlphaComponent(0.07).cgColor)
        context.fillEllipse(in: sphere)
        context.setStrokeColor(UIColor.white.withAlphaComponent(0.15).cgColor)
        context.setLineWidth(0.7)
        context.strokeEllipse(in: sphere)
        if let current = snapshot.dots.first(where: { $0.current && $0.depth >= 0 }),
           let next = snapshot.dots.first(where: { $0.suggested && $0.depth >= 0 }) {
            let start = CGPoint(x: center.x + CGFloat(current.x) * radius, y: center.y - CGFloat(current.y) * radius)
            let end = CGPoint(x: center.x + CGFloat(next.x) * radius, y: center.y - CGFloat(next.y) * radius)
            context.setStrokeColor(UIColor.white.withAlphaComponent(0.65).cgColor)
            context.setLineWidth(1)
            context.setLineDash(phase: 0, lengths: [2, 2])
            context.move(to: start); context.addLine(to: end); context.strokePath()
            context.setLineDash(phase: 0, lengths: [])
            let angle = atan2(end.y - start.y, end.x - start.x)
            context.move(to: CGPoint(x: end.x - cos(angle - .pi / 5) * 4, y: end.y - sin(angle - .pi / 5) * 4))
            context.addLine(to: end)
            context.addLine(to: CGPoint(x: end.x - cos(angle + .pi / 5) * 4, y: end.y - sin(angle + .pi / 5) * 4))
            context.strokePath()
        }
        for dot in snapshot.dots.sorted(by: { $0.depth < $1.depth }) {
            let point = CGPoint(x: center.x + CGFloat(dot.x) * radius, y: center.y - CGFloat(dot.y) * radius)
            let front = dot.depth >= 0
            let opacity: CGFloat = dot.captured ? (front ? 0.95 : 0.28) : (front ? 0.22 : 0.07)
            let size: CGFloat = dot.captured ? 3.2 : 2.6
            context.setFillColor(UIColor.white.withAlphaComponent(opacity).cgColor)
            context.fillEllipse(in: CGRect(x: point.x - size / 2, y: point.y - size / 2, width: size, height: size))
            if front, dot.current || dot.suggested {
                context.setStrokeColor(UIColor.white.withAlphaComponent(dot.current ? 1 : 0.6).cgColor)
                context.setLineWidth(dot.current ? 1.5 : 1)
                if dot.suggested { context.setLineDash(phase: 0, lengths: [1.5, 2]) }
                context.strokeEllipse(in: CGRect(x: point.x - 4, y: point.y - 4, width: 8, height: 8))
                context.setLineDash(phase: 0, lengths: [])
            }
        }
    }
}

/// Controls are separate from the encoded camera stream. Coverage is kept in
/// the small trajectory panel instead of drawing dots over the whole preview.
final class CaptureHUDView: UIView {
    let targetRing = TargetRingView()
    let trajectory = TrajectoryBallView()
    let indoorOverlay = IndoorCoverageOverlay()
    let indoorMap = IndoorMapView()
    let indoorSummary = UILabel()
    let recordButton = UIButton(type: .custom)
    let cancelButton = UIButton(type: .system)
    let retargetButton = UIButton(type: .system)
    let resolution = UILabel()
    let timer = UILabel()
    let hint = UILabel()
    let ballPanel = UIVisualEffectView(effect: UIBlurEffect(style: .systemUltraThinMaterialDark))
    private var showingRecording = false
    private static let recordColor = UIColor(red: 1, green: 0.29, blue: 0.38, alpha: 1)

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear
        isOpaque = false
        targetRing.backgroundColor = .clear
        targetRing.isOpaque = false
        targetRing.isUserInteractionEnabled = false
        targetRing.translatesAutoresizingMaskIntoConstraints = false
        addSubview(targetRing)
        indoorOverlay.backgroundColor = .clear
        indoorOverlay.isOpaque = false
        indoorOverlay.isUserInteractionEnabled = false
        indoorOverlay.translatesAutoresizingMaskIntoConstraints = false
        indoorOverlay.isHidden = true
        addSubview(indoorOverlay)
        NSLayoutConstraint.activate([
            targetRing.leadingAnchor.constraint(equalTo: leadingAnchor), targetRing.trailingAnchor.constraint(equalTo: trailingAnchor),
            targetRing.topAnchor.constraint(equalTo: topAnchor), targetRing.bottomAnchor.constraint(equalTo: bottomAnchor),
            indoorOverlay.leadingAnchor.constraint(equalTo: leadingAnchor), indoorOverlay.trailingAnchor.constraint(equalTo: trailingAnchor),
            indoorOverlay.topAnchor.constraint(equalTo: topAnchor), indoorOverlay.bottomAnchor.constraint(equalTo: bottomAnchor)
        ])
        ballPanel.layer.cornerRadius = 24
        ballPanel.clipsToBounds = true
        ballPanel.layer.borderColor = UIColor.white.withAlphaComponent(0.13).cgColor
        ballPanel.layer.borderWidth = 0.7
        ballPanel.isUserInteractionEnabled = false
        trajectory.backgroundColor = .clear
        trajectory.isOpaque = false
        trajectory.translatesAutoresizingMaskIntoConstraints = false
        ballPanel.contentView.addSubview(trajectory)
        indoorMap.backgroundColor = .clear
        indoorMap.isOpaque = false
        indoorMap.isHidden = true
        indoorMap.translatesAutoresizingMaskIntoConstraints = false
        ballPanel.contentView.addSubview(indoorMap)
        NSLayoutConstraint.activate([
            trajectory.leadingAnchor.constraint(equalTo: ballPanel.contentView.leadingAnchor, constant: 7),
            trajectory.trailingAnchor.constraint(equalTo: ballPanel.contentView.trailingAnchor, constant: -7),
            trajectory.topAnchor.constraint(equalTo: ballPanel.contentView.topAnchor, constant: 7),
            trajectory.bottomAnchor.constraint(equalTo: ballPanel.contentView.bottomAnchor, constant: -7),
            indoorMap.leadingAnchor.constraint(equalTo: trajectory.leadingAnchor), indoorMap.trailingAnchor.constraint(equalTo: trajectory.trailingAnchor),
            indoorMap.topAnchor.constraint(equalTo: trajectory.topAnchor), indoorMap.bottomAnchor.constraint(equalTo: trajectory.bottomAnchor)
        ])
        cancelButton.setImage(UIImage(systemName: "chevron.left", withConfiguration: UIImage.SymbolConfiguration(pointSize: 18, weight: .semibold)), for: .normal)
        cancelButton.accessibilityLabel = "Back"
        retargetButton.setImage(UIImage(systemName: "scope", withConfiguration: UIImage.SymbolConfiguration(pointSize: 22, weight: .regular)), for: .normal)
        retargetButton.accessibilityLabel = "Repositioning target."
        for button in [cancelButton, retargetButton] {
            button.tintColor = .white
            button.backgroundColor = UIColor.white.withAlphaComponent(0.13)
            button.layer.cornerRadius = 22
        }
        recordButton.tintColor = Self.recordColor
        recordButton.layer.cornerRadius = 32
        recordButton.layer.borderWidth = 2
        recordButton.layer.borderColor = UIColor.white.cgColor
        recordButton.clipsToBounds = true
        recordButton.accessibilityIdentifier = "capture-record"
        updateRecordAppearance(false)
        resolution.text = "1080p"
        resolution.font = .monospacedSystemFont(ofSize: 12, weight: .medium)
        resolution.textAlignment = .center
        resolution.textColor = .white
        resolution.backgroundColor = UIColor.black.withAlphaComponent(0.22)
        resolution.layer.cornerRadius = 12
        resolution.clipsToBounds = true
        timer.font = .monospacedDigitSystemFont(ofSize: 15, weight: .medium)
        timer.textColor = .white
        timer.textAlignment = .center
        timer.isHidden = true
        hint.font = .systemFont(ofSize: 14, weight: .semibold)
        hint.textColor = .white
        hint.textAlignment = .center
        hint.numberOfLines = 2
        hint.layer.shadowColor = UIColor.black.cgColor
        hint.layer.shadowOpacity = 0.7
        hint.layer.shadowRadius = 3
        hint.layer.shadowOffset = .zero
        for control in [ballPanel, cancelButton, retargetButton, recordButton, resolution, timer, hint] {
            control.translatesAutoresizingMaskIntoConstraints = false
            addSubview(control)
        }
        NSLayoutConstraint.activate([
            cancelButton.topAnchor.constraint(equalTo: safeAreaLayoutGuide.topAnchor, constant: 12),
            cancelButton.leadingAnchor.constraint(equalTo: safeAreaLayoutGuide.leadingAnchor, constant: 18),
            cancelButton.widthAnchor.constraint(equalToConstant: 44), cancelButton.heightAnchor.constraint(equalToConstant: 44),
            resolution.centerYAnchor.constraint(equalTo: cancelButton.centerYAnchor),
            resolution.trailingAnchor.constraint(equalTo: safeAreaLayoutGuide.trailingAnchor, constant: -18),
            resolution.widthAnchor.constraint(equalToConstant: 64), resolution.heightAnchor.constraint(equalToConstant: 26),
            timer.centerXAnchor.constraint(equalTo: centerXAnchor), timer.centerYAnchor.constraint(equalTo: cancelButton.centerYAnchor),
            timer.widthAnchor.constraint(equalToConstant: 130),
            ballPanel.widthAnchor.constraint(equalToConstant: 128), ballPanel.heightAnchor.constraint(equalToConstant: 128),
            ballPanel.centerXAnchor.constraint(equalTo: centerXAnchor),
            ballPanel.bottomAnchor.constraint(equalTo: safeAreaLayoutGuide.bottomAnchor, constant: -20),
            recordButton.leadingAnchor.constraint(equalTo: ballPanel.trailingAnchor, constant: 12),
            recordButton.bottomAnchor.constraint(equalTo: ballPanel.bottomAnchor, constant: -4),
            recordButton.widthAnchor.constraint(equalToConstant: 64), recordButton.heightAnchor.constraint(equalToConstant: 64),
            retargetButton.leadingAnchor.constraint(equalTo: safeAreaLayoutGuide.leadingAnchor, constant: 18),
            retargetButton.centerYAnchor.constraint(equalTo: recordButton.centerYAnchor),
            retargetButton.widthAnchor.constraint(equalToConstant: 44), retargetButton.heightAnchor.constraint(equalToConstant: 44),
            hint.leadingAnchor.constraint(equalTo: safeAreaLayoutGuide.leadingAnchor, constant: 24),
            hint.trailingAnchor.constraint(equalTo: safeAreaLayoutGuide.trailingAnchor, constant: -24),
            hint.bottomAnchor.constraint(equalTo: ballPanel.topAnchor, constant: -18)
        ])
        accessibilityIdentifier = "arkit-trajectory-guidance"
        trajectory.isAccessibilityElement = true
        trajectory.accessibilityLabel = "Target shot orientation overlay"
        indoorSummary.font = .systemFont(ofSize: 11, weight: .medium)
        indoorSummary.textColor = .white
        indoorSummary.textAlignment = .center
        indoorSummary.isHidden = true
        indoorSummary.translatesAutoresizingMaskIntoConstraints = false
        addSubview(indoorSummary)
        NSLayoutConstraint.activate([
            indoorSummary.centerXAnchor.constraint(equalTo: ballPanel.centerXAnchor),
            indoorSummary.bottomAnchor.constraint(equalTo: ballPanel.topAnchor, constant: -5)
        ])
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        let hit = super.hitTest(point, with: event)
        return hit === self ? nil : hit
    }

    func configureIndoorScene() {
        targetRing.isHidden = true
        trajectory.isHidden = true
        indoorOverlay.isHidden = false
        indoorMap.isHidden = false
        indoorMap.isAccessibilityElement = true
        indoorMap.accessibilityLabel = "Indoor measured areas and capture tracks, not complete household pattern"
        indoorSummary.isHidden = false
        retargetButton.setImage(UIImage(systemName: "arrow.triangle.turn.up.right.diamond", withConfiguration: UIImage.SymbolConfiguration(pointSize: 22)), for: .normal)
        retargetButton.accessibilityLabel = "Indoor retweeting and repositioning"
        accessibilityIdentifier = "arkit-indoor-guidance"
    }

    func setRecording(_ recording: Bool, elapsed: Double, paused: Bool = false) {
        if recording != showingRecording { updateRecordAppearance(recording); showingRecording = recording }
        timer.isHidden = !recording
        let duration = Int(max(0, elapsed))
        let time = String(format: "%02d:%02d:%02d", duration / 3600, duration / 60 % 60, duration % 60)
        let text = NSMutableAttributedString(string: paused ? "Ⅱ  " : "●  ", attributes: [.foregroundColor: paused ? UIColor.white : Self.recordColor.withAlphaComponent(Int(elapsed * 2) % 2 == 0 ? 1 : 0.2)])
        text.append(NSAttributedString(string: time, attributes: [.foregroundColor: UIColor.white]))
        timer.attributedText = text
    }

    private func updateRecordAppearance(_ recording: Bool) {
        recordButton.backgroundColor = recording ? .white : Self.recordColor
        recordButton.setImage(recording ? UIImage(systemName: "stop.fill", withConfiguration: UIImage.SymbolConfiguration(pointSize: 27, weight: .regular)) : nil, for: .normal)
        recordButton.accessibilityLabel = recording ? "Stop recording" : "Start recording"
    }
}
