import UIKit

/// Five-pass camera-first layout; all actions retain >=44pt touch targets.
struct RoomHUDLayout {
    let scale: CGFloat
    let preview: CGRect
    let hint: CGRect
    let rail: CGRect
    let close: CGRect
    let restart: CGRect
    let action: CGRect
    let timer: CGRect
    let timerDot: CGRect
    let resolution: CGRect
    let recovery: CGRect
    let previous: CGRect
    let help: CGRect
    let progress: CGRect

    init(bounds: CGRect, safeArea: UIEdgeInsets, phase: RoomCapturePhase, warning: Bool = false) {
        let area = bounds.inset(by: safeArea)
        scale = max(0.7, min(1.15, bounds.height / 390))
        let s = scale, hit: CGFloat = 44
        let bottom = area.maxY - 14 * s - hit
        close = CGRect(x: area.minX + 10 * s, y: area.minY + 2 * s, width: hit, height: hit)
        recovery = CGRect(x: close.maxX + 12 * s + hit, y: close.minY, width: hit, height: hit)
        restart = CGRect(x: area.minX + 20 * s, y: bottom, width: max(66, 76 * s), height: hit)
        let actionWidth = max(140, 148 * s)
        action = CGRect(x: area.maxX - 20 * s - actionWidth, y: bottom, width: actionWidth, height: hit)
        // Hiding the status bar does not remove the system camera privacy dot.
        // Center the timer + resolution group; never use that top-end corner.
        timer = CGRect(x: area.midX - 52 * s, y: area.minY + 12 * s, width: 40 * s, height: 20 * s)
        timerDot = CGRect(x: timer.minX - 7 * s, y: timer.midY - 1.5 * s, width: 3 * s, height: 3 * s)
        resolution = CGRect(x: timer.maxX + 12 * s, y: timer.minY, width: 52 * s, height: timer.height)
        previous = CGRect(x: restart.maxX + 8 * s, y: bottom, width: 86, height: hit)
        help = CGRect(x: close.maxX + 6 * s, y: close.minY, width: hit, height: hit)
        progress = CGRect(x: bounds.midX - 83, y: area.minY + 43 * s, width: 166, height: 44)
        let railHeight = min(160, area.height - 120)
        rail = CGRect(x: area.minX + 16 * s, y: bounds.midY - railHeight / 2, width: 108, height: railHeight)
        let side = max(72, min(130, bounds.height * 0.29))
        let previewCenter = CGPoint(x: area.maxX - 20 * s - side / 2, y: area.minY + 48 * s + side / 2)
        preview = CGRect(x: previewCenter.x - side / 2, y: previewCenter.y - side / 2, width: side, height: side)
        let hintWidth = max(178, area.width * 0.46), hintHeight: CGFloat = warning ? 54 : 42
        let hintBottom = bottom - 8 * s
        hint = CGRect(x: bounds.midX - hintWidth / 2, y: hintBottom - hintHeight, width: hintWidth, height: hintHeight)
    }
}

/// Small visible chrome and an independent >=44pt touch target. Custom drawing
/// avoids new system button appearances changing the reference's flat capsules.
final class RoomChromeButton: UIButton {
    var chromeHeight: CGFloat = 32 { didSet { setNeedsDisplay() } }
    var chromeFill = UIColor.clear { didSet { setNeedsDisplay() } }
    var chromeStroke = UIColor.clear { didSet { setNeedsDisplay() } }
    var circular = false { didSet { setNeedsDisplay() } }
    override var isHighlighted: Bool { didSet { setNeedsDisplay() } }
    override func draw(_ rect: CGRect) {
        let height = min(bounds.height, chromeHeight)
        let width = circular ? height : bounds.width
        let chrome = CGRect(x: bounds.midX - width / 2, y: bounds.midY - height / 2, width: width, height: height).insetBy(dx: 0.5, dy: 0.5)
        let path = UIBezierPath(roundedRect: chrome, cornerRadius: chrome.height / 2)
        (isHighlighted ? chromeFill.withAlphaComponent(0.72) : chromeFill).setFill(); path.fill()
        chromeStroke.setStroke(); path.lineWidth = 0.8; path.stroke()
        super.draw(rect)
    }
}

/// Fixed solid cursor + one hollow world-direction target. No checkmark trail.
final class RoomDirectionOverlay: UIView {
    var target: CGPoint? { didSet { setNeedsDisplay() } }
    var active = true { didSet { setNeedsDisplay() } }
    var touching = false { didSet { setNeedsDisplay() } }
    var trackingReliable = true { didSet { setNeedsDisplay() } }
    var styledReticle = false { didSet { setNeedsDisplay() } }
    var wallStage = false { didSet { setNeedsDisplay() } }
    var arrow: RoomWallSweep.Arrow? { didSet { setNeedsDisplay() } }
    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear; isOpaque = false; isUserInteractionEnabled = false
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    override func draw(_ rect: CGRect) {
        guard active, let c = UIGraphicsGetCurrentContext() else { return }
        let radius = styledReticle ? min(28, max(12, min(bounds.height, bounds.width) * 0.072)) : bounds.height * 0.06
        let alpha: CGFloat = trackingReliable ? 1 : 0.38
        c.setShadow(offset: .zero, blur: 2, color: UIColor.black.withAlphaComponent(0.14).cgColor)
        var point = target
        if styledReticle && !wallStage && point == nil {
            switch arrow {
            case .left: point = CGPoint(x: bounds.width * 0.10, y: bounds.midY)
            case .right: point = CGPoint(x: bounds.width * 0.90, y: bounds.midY)
            case .up: point = CGPoint(x: bounds.midX, y: bounds.height * 0.20)
            case .down: point = CGPoint(x: bounds.midX, y: bounds.height * 0.75)
            case nil: break
            }
        }
        if var point, point.x.isFinite, point.y.isFinite {
            if styledReticle && !wallStage {
                point.x = max(bounds.width * 0.07, min(bounds.width * 0.93, point.x))
                point.y = max(bounds.height * 0.16, min(bounds.height * 0.82, point.y))
            }
            let r = radius * (styledReticle ? 1.18 : touching ? 1.10 : 1.25)
            c.setStrokeColor(UIColor.white.withAlphaComponent(styledReticle ? alpha * (touching ? 1 : 0.92) : trackingReliable ? 0.87 : 0.35).cgColor)
            c.setLineWidth(styledReticle ? max(1, radius * 0.089) : max(1, bounds.height / 235))
            c.strokeEllipse(in: CGRect(x: point.x - r, y: point.y - r, width: r * 2, height: r * 2))
        }
        c.setFillColor(UIColor(white: styledReticle ? 254.0 / 255.0 : 1, alpha: styledReticle ? alpha : trackingReliable ? 1 : 0.5).cgColor)
        let proximity: CGFloat
        if styledReticle, wallStage, trackingReliable, let target, bounds.width > 0, bounds.height > 0 {
            proximity = max(0, 1 - hypot(target.x / bounds.width - 0.5, target.y / bounds.height - 0.5) / 0.24)
        } else { proximity = 0 }
        let r = radius * (touching ? (wallStage ? 1.12 : 1.06) : 1 + 0.1 * proximity)
        c.fillEllipse(in: CGRect(x: bounds.midX - r, y: bounds.midY - r, width: r * 2, height: r * 2))
        if styledReticle, trackingReliable, !touching, let arrow {
            let unit: CGPoint
            switch arrow {
            case .left: unit = CGPoint(x: -1, y: 0)
            case .right: unit = CGPoint(x: 1, y: 0)
            case .up: unit = CGPoint(x: 0, y: -1)
            case .down: unit = CGPoint(x: 0, y: 1)
            }
            func point(_ forward: CGFloat, _ side: CGFloat = 0) -> CGPoint {
                CGPoint(x: bounds.midX + radius * (unit.x * forward - unit.y * side),
                        y: bounds.midY + radius * (unit.y * forward + unit.x * side))
            }
            c.setShadow(offset: .zero, blur: 0, color: nil)
            c.setLineWidth(radius * 0.087); c.setLineCap(.round); c.setLineJoin(.round)
            c.setStrokeColor(UIColor(white: 22.0 / 255.0, alpha: 1).cgColor)
            c.move(to: point(-0.36)); c.addLine(to: point(0.36))
            c.move(to: point(0.02, 0.29)); c.addLine(to: point(0.36)); c.addLine(to: point(0.02, -0.29)); c.strokePath()
        }
    }
}

/// Explicit steps, not completion checkmarks: a skipped pass is never called complete.
final class RoomStageRailView: UIView {
    var phase = RoomCapturePhase.panorama { didSet { refresh() } }
    var wallGuide = false { didSet { refresh() } }
    var recording = false { didSet { refresh() } }
    var paused = false { didSet { refresh() } }
    private static let red = UIColor(red: 1, green: 0.28, blue: 0.34, alpha: 1)
    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear; isOpaque = false; isUserInteractionEnabled = false
        isAccessibilityElement = true; accessibilityLabel = "Shooting phase and recording status"
        refresh()
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    private func refresh() {
        accessibilityValue = "\(recording ? paused ? "Paused" : "Recording" : "To be filmed"), \(phase.title)"
        setNeedsDisplay()
    }
    override func draw(_ rect: CGRect) {
        let items: [RoomCapturePhase] = wallGuide ? [.panorama, .middle, .detail] : RoomCapturePhase.allCases
        for (index, item) in items.enumerated() {
            let y = CGFloat(index) * 27
            let alpha: CGFloat = phase == item ? 1 : 0.5
            UIColor.white.withAlphaComponent(alpha).setFill()
            UIBezierPath(roundedRect: CGRect(x: 0, y: y, width: 3, height: 20), cornerRadius: 1.5).fill()
            "\(index + 1)  \(wallGuide ? RoomWallGuideCopy.title(item) : item.title)".draw(in: CGRect(x: 10, y: y + 2, width: bounds.width - 10, height: 22),
                withAttributes: [.font: UIFont.systemFont(ofSize: 12), .foregroundColor: UIColor.white.withAlphaComponent(alpha)])
        }
    }
}

/// Current-pass observations, deliberately separate from the cumulative sparse preview.
final class RoomPassProgressView: UIView {
    var sectors = Array(repeating: false, count: 24) { didSet { refresh() } }
    var reliable = false { didSet { setNeedsDisplay() } }
    override init(frame: CGRect) {
        super.init(frame: frame); backgroundColor = .clear; isOpaque = false
        isUserInteractionEnabled = false
        isAccessibilityElement = true; accessibilityLabel = "Level direction log, non-constructive completion"
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    private func refresh() { accessibilityValue = "\(sectors.filter { $0 }.count)/\(sectors.count)"; setNeedsDisplay() }
    override func draw(_ rect: CGRect) {
        UIColor.black.withAlphaComponent(0.36).setFill()
        UIBezierPath(roundedRect: bounds, cornerRadius: 18).fill()
        for index in sectors.indices {
            let angle = CGFloat(index) * 2 * .pi / CGFloat(sectors.count) - .pi / 2
            let color = sectors[index] ? UIColor(red: 0.56, green: 0.89, blue: 0.74, alpha: 1) : UIColor.white.withAlphaComponent(0.28)
            color.withAlphaComponent(color.cgColor.alpha * (reliable ? 1 : 0.38)).setFill()
            UIBezierPath(ovalIn: CGRect(x: 22 + cos(angle) * 13 - 1.5, y: 22 + sin(angle) * 13 - 1.5, width: 3, height: 3)).fill()
        }
        "Directions observed \(sectors.filter { $0 }.count)/\(sectors.count)".draw(in: CGRect(x: 46, y: 15, width: 116, height: 22),
            withAttributes: [.font: UIFont.systemFont(ofSize: 11), .foregroundColor: UIColor.white])
    }
}

/// The camera dominates: explicit five-step rail, manual navigation and a
/// cumulative preview kept clear of the camera's floor/foreground region.
final class RoomCaptureHUDView: UIView {
    let overlay = RoomDirectionOverlay()
    let recordButton = RoomChromeButton(type: .custom)
    var nextButton: UIButton { recordButton }
    let cancelButton = RoomChromeButton(type: .custom)
    let restartButton = RoomChromeButton(type: .custom)
    let recoveryButton = RoomChromeButton(type: .custom)
    let previousButton = RoomChromeButton(type: .custom)
    let helpButton = RoomChromeButton(type: .custom)
    let passProgress = RoomPassProgressView()
    let resolution = UILabel()
    let timer = UILabel()
    let hint = UILabel()
    let rail = RoomStageRailView()
    let preview = RoomCapturePreviewView()
    private let timerDot = UIView()
    private let inlineDemo = RoomMotionView()
    private let stepDemo = RoomStepDemoView()
    private var activeIntro: RoomCaptureWorkflow.StepIntro?
    var onStartStep: ((RoomCaptureWorkflow.StepIntro) -> Void)?
    private var phase = RoomCapturePhase.panorama
    var wallGuide = false { didSet { rail.wallGuide = wallGuide; updateAction() } }
    private var wallPositioning = false
    private var wallShifting = false
    private var recording = false
    private var paused = false
    private var warning = false
    private static let red = UIColor(red: 1, green: 0.28, blue: 0.34, alpha: 1)

    override init(frame: CGRect) {
        super.init(frame: frame)
        backgroundColor = .clear; isOpaque = false; accessibilityIdentifier = "arkit-room-guidance"
        overlay.autoresizingMask = [.flexibleWidth, .flexibleHeight]; addSubview(overlay)
        cancelButton.setImage(UIImage(systemName: "xmark", withConfiguration: UIImage.SymbolConfiguration(pointSize: 10, weight: .regular)), for: .normal)
        cancelButton.accessibilityLabel = "End or Return"; cancelButton.accessibilityIdentifier = "capture-close"; cancelButton.tintColor = .white
        cancelButton.circular = true; cancelButton.chromeFill = UIColor.black.withAlphaComponent(0.16)
        restartButton.setTitle("Reshoot.", for: .normal)
        restartButton.setImage(UIImage(systemName: "arrow.counterclockwise", withConfiguration: UIImage.SymbolConfiguration(pointSize: 9, weight: .medium)), for: .normal)
        restartButton.tintColor = .white; restartButton.setTitleColor(.white, for: .normal)
        restartButton.chromeFill = UIColor.black.withAlphaComponent(0.1)
        restartButton.chromeStroke = UIColor.white.withAlphaComponent(0.65)
        restartButton.clipsToBounds = true; restartButton.accessibilityLabel = "Reshoot."; restartButton.accessibilityIdentifier = "capture-restart"
        recoveryButton.setImage(UIImage(systemName: "location.slash", withConfiguration: UIImage.SymbolConfiguration(pointSize: 13)), for: .normal)
        recoveryButton.tintColor = .white; recoveryButton.circular = true; recoveryButton.chromeFill = UIColor.black.withAlphaComponent(0.3)
        recoveryButton.isHidden = true; recoveryButton.accessibilityLabel = "Repositioning space"
        previousButton.setTitle("← Previous", for: .normal); previousButton.setTitleColor(.white, for: .normal)
        previousButton.accessibilityIdentifier = "capture-previous"; previousButton.accessibilityLabel = "Previous"
        helpButton.setTitle("?", for: .normal); helpButton.setTitleColor(.white, for: .normal)
        helpButton.circular = true; helpButton.chromeFill = UIColor.black.withAlphaComponent(0.16)
        helpButton.accessibilityIdentifier = "capture-help"; helpButton.accessibilityLabel = "Capture guide"
        recordButton.chromeFill = UIColor.white.withAlphaComponent(0.94)
        recordButton.setTitleColor(.black, for: .normal); recordButton.tintColor = .black
        recordButton.semanticContentAttribute = .forceRightToLeft
        recordButton.accessibilityIdentifier = "capture-record"
        timer.textColor = .white; timer.textAlignment = .center
        timerDot.backgroundColor = Self.red
        resolution.textColor = .white; resolution.textAlignment = .right; resolution.text = "1080p"
        hint.numberOfLines = 2; hint.textColor = .white; hint.textAlignment = .center; hint.clipsToBounds = true
        hint.adjustsFontSizeToFitWidth = true; hint.minimumScaleFactor = 0.8
        hint.layer.shadowColor = UIColor.black.cgColor; hint.layer.shadowOffset = CGSize(width: 0, height: 0.5)
        hint.layer.shadowRadius = 1.5; hint.layer.shadowOpacity = 0.4
        preview.clipsToBounds = true; preview.accessibilityIdentifier = "capture-live-preview"
        preview.accessibilityLabel = "Total AI Space preview, not floor cover or eventual reconstruction"
        let previewCaption = UILabel()
        previewCaption.text = "Live depth preview"; previewCaption.textColor = .lightGray
        previewCaption.font = .systemFont(ofSize: 9); previewCaption.textAlignment = .center
        previewCaption.backgroundColor = UIColor.black.withAlphaComponent(0.5)
        previewCaption.translatesAutoresizingMaskIntoConstraints = false; preview.addSubview(previewCaption)
        NSLayoutConstraint.activate([previewCaption.leadingAnchor.constraint(equalTo: preview.leadingAnchor),
            previewCaption.trailingAnchor.constraint(equalTo: preview.trailingAnchor),
            previewCaption.bottomAnchor.constraint(equalTo: preview.bottomAnchor), previewCaption.heightAnchor.constraint(equalToConstant: 18)])
        preview.layer.borderWidth = 0.5; preview.layer.borderColor = UIColor.white.withAlphaComponent(0.2).cgColor
        for control in [rail, preview, cancelButton, restartButton, recoveryButton, previousButton, helpButton, passProgress, recordButton, timer, timerDot, resolution, hint] { addSubview(control) }
        inlineDemo.isHidden = true; addSubview(inlineDemo); addSubview(stepDemo)
        setPhase(.panorama); setRecording(false, elapsed: 0)
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }
    override func hitTest(_ point: CGPoint, with event: UIEvent?) -> UIView? {
        let hit = super.hitTest(point, with: event)
        return hit === self ? nil : hit
    }
    override func layoutSubviews() {
        super.layoutSubviews()
        guard bounds.width > 0, bounds.height > 0 else { return }
        let layout = RoomHUDLayout(bounds: bounds, safeArea: safeAreaInsets, phase: phase, warning: warning), s = layout.scale
        overlay.frame = bounds
        cancelButton.frame = layout.close; restartButton.frame = layout.restart; recordButton.frame = layout.action
        recoveryButton.frame = layout.recovery; timer.frame = layout.timer; timerDot.frame = layout.timerDot
        previousButton.frame = layout.previous; helpButton.frame = layout.help; passProgress.frame = layout.progress
        resolution.frame = layout.resolution; rail.frame = layout.rail; preview.frame = layout.preview; hint.frame = layout.hint
        if wallGuide {
            rail.frame.size.width = 142
            if wallPositioning || wallShifting {
                hint.center = CGPoint(x: bounds.midX, y: bounds.midY)
                if wallPositioning { recordButton.center = CGPoint(x: bounds.midX, y: bounds.midY + 49) }
            }
        }
        if wallPositioning || wallShifting {
            inlineDemo.frame = CGRect(x: bounds.midX - 40 * s, y: hint.frame.minY - 54 * s, width: 80 * s, height: 50 * s)
        } else {
            inlineDemo.frame = CGRect(x: hint.frame.minX - 40 * s, y: hint.frame.midY - 14 * s, width: 36 * s, height: 28 * s)
        }
        let demoWidth = min(320, bounds.width * 0.58), demoHeight = min(204, bounds.height - 20)
        stepDemo.frame = CGRect(x: bounds.midX - demoWidth / 2, y: bounds.midY - demoHeight / 2,
                                width: demoWidth, height: demoHeight)
        cancelButton.chromeHeight = 24 * s; recoveryButton.chromeHeight = 30 * s
        restartButton.chromeHeight = 31 * s; recordButton.chromeHeight = 35 * s
        previousButton.titleLabel?.font = .systemFont(ofSize: 12); helpButton.titleLabel?.font = .systemFont(ofSize: 20)
        recordButton.titleLabel?.adjustsFontSizeToFitWidth = true; recordButton.titleLabel?.minimumScaleFactor = 0.85
        timerDot.layer.cornerRadius = timerDot.bounds.height / 2
        preview.layer.cornerRadius = 19 * s; hint.layer.cornerRadius = 6 * s
        restartButton.titleLabel?.font = .systemFont(ofSize: max(10, 11 * s), weight: .regular)
        recordButton.titleLabel?.font = .systemFont(ofSize: max(11, 12 * s), weight: .medium)
        timer.font = .monospacedDigitSystemFont(ofSize: max(10, 11 * s), weight: .regular)
        resolution.font = .monospacedSystemFont(ofSize: max(9, 10 * s), weight: .regular)
        hint.font = .systemFont(ofSize: 12, weight: .regular)
    }
    func setPhase(_ value: RoomCapturePhase, animated: Bool = false) {
        if animated { layoutIfNeeded() }
        phase = value; rail.phase = value; overlay.active = value == .panorama
        wallPositioning = wallGuide && value == .middle
        hint.text = value.instruction; hint.isHidden = false; updateHintStyle(); updateAction(); setNeedsLayout()
        if animated, !UIAccessibility.isReduceMotionEnabled {
            UIView.animate(withDuration: 0.28, delay: 0, options: [.beginFromCurrentState, .curveEaseInOut]) { self.layoutIfNeeded() }
        } else { layoutIfNeeded() }
    }
    func setHint(_ text: String, warning: Bool = false) {
        hint.text = text; hint.isHidden = text.isEmpty || activeIntro != nil
        if self.warning != warning { setNeedsLayout() }
        self.warning = warning; updateHintStyle()
    }
    func updateAim(target: CGPoint?, trackingNormal: Bool, touching: Bool = false,
                   aiming: Bool? = nil, arrow: RoomWallSweep.Arrow? = nil, positioning: Bool = false, shifting: Bool = false,
                   styledReticle: Bool = false, wallStage: Bool = false) {
        overlay.styledReticle = styledReticle; overlay.wallStage = wallStage
        overlay.active = aiming ?? (phase == .panorama)
        if wallPositioning != positioning || wallShifting != shifting {
            wallPositioning = positioning; wallShifting = shifting
            updateAction(); setNeedsLayout()
        }
        overlay.trackingReliable = trackingNormal
        passProgress.reliable = trackingNormal
        overlay.touching = trackingNormal && touching
        if !overlay.active { overlay.target = nil; overlay.arrow = nil }
        else if trackingNormal { overlay.target = target; overlay.arrow = arrow }
        // Limited tracking: keep the last screen marker dimmed and stationary,
        // never project an unreliable pose or increment coverage from this UI.
    }
    func setInlineDemo(_ cue: RoomMotionCue?) { inlineDemo.display(activeIntro == nil ? cue : nil) }
    func setStepIntro(_ intro: RoomCaptureWorkflow.StepIntro?, show: Bool = true) {
        let wanted = show ? intro : nil
        guard wanted != activeIntro else { return }
        activeIntro = wanted
        stepDemo.clear()
        if let wanted {
            let cue = RoomMotionCue.forStep(wanted.phase, wallGuide: wallGuide)
            let route: [RoomCapturePhase] = wallGuide ? [.panorama, .middle, .detail] : RoomCapturePhase.allCases
            let title = wallGuide ? RoomWallGuideCopy.title(wanted.phase) : wanted.phase.title
            overlay.active = false; setInlineDemo(nil)
            stepDemo.present(cue: cue, title: title, step: (route.firstIndex(of: wanted.phase) ?? 0) + 1, steps: route.count) { [weak self] in
                self?.onStartStep?(wanted)
            }
        }
        hint.isHidden = wanted != nil || (hint.text ?? "").isEmpty
        updateAction(); setNeedsLayout()
    }
    private func updateHintStyle() {
        hint.backgroundColor = UIColor.black.withAlphaComponent(warning ? 0.4 : 0.25)
    }
    func setPassProgress(_ value: RoomCaptureWorkflow.Progress) { passProgress.sectors = value.sectors }
    func setRecording(_ value: Bool, elapsed: Double, paused: Bool = false) {
        recording = value; self.paused = paused; rail.recording = value; rail.paused = paused
        passProgress.isHidden = !value || wallGuide || activeIntro != nil || overlay.styledReticle
        timer.isHidden = !value; timerDot.isHidden = !value
        let safeElapsed = elapsed.isFinite ? max(0, elapsed) : 0
        let seconds = Int(safeElapsed); timer.text = String(format: "%02d:%02d", seconds / 60, seconds % 60)
        timerDot.alpha = paused ? 0.25 : 1
        recordButton.alpha = paused ? 0.5 : 1; updateAction()
    }
    private func updateAction() {
        let next = RoomCapturePhase(rawValue: phase.rawValue + 1)
        let title: String
        if wallGuide && recording {
            if wallPositioning { title = RoomWallGuideCopy.positioned.text }
            else if phase == .detail { title = RoomWallGuideCopy.finish.text }
            else { title = String(format: RoomWallGuideCopy.next.text, phase == .panorama ? 1 : 2) }
        } else { title = !recording ? "Start recording" : (next.map { $0.title } ?? "Stop recording") }
        recordButton.setTitle("  \(title)  ", for: .normal)
        let symbol = !recording ? "record.circle" : phase == .detail ? "stop.fill" : "arrow.right"
        recordButton.setImage(UIImage(systemName: symbol, withConfiguration: UIImage.SymbolConfiguration(pointSize: 10, weight: .medium)), for: .normal)
        recordButton.accessibilityLabel = title; recordButton.isEnabled = !paused
        recordButton.isHidden = activeIntro != nil
        previousButton.isHidden = activeIntro != nil || !recording || phase == .panorama; previousButton.isEnabled = !paused
    }
}
