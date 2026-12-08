import UIKit
import ARKit
import SceneKit
import AVFoundation
import Photos

final class GuidedCaptureController: UIViewController, ARSessionDelegate {
    private let mode: CaptureGuidanceMode
    var completed: ((Result<[String: Any], Error>) -> Void)?
    private let cameraView = ARSCNView()
    private let cameraPreview = CameraPreviewView()
    private let hud = CaptureHUDView()
    private let roomHUD = RoomCaptureHUDView()
    private var status: UILabel { mode == .indoorScene ? roomHUD.hint : hud.hint }
    private var recordButton: UIButton { mode == .indoorScene ? roomHUD.recordButton : hud.recordButton }
    private var cancelButton: UIButton { mode == .indoorScene ? roomHUD.cancelButton : hud.cancelButton }
    private var recoveryButton: UIButton { mode == .indoorScene ? roomHUD.recoveryButton : hud.retargetButton }
    private let guidance = CaptureGuidance()
    private let indoorGuidance = IndoorCaptureGuidance()
    private let roomWorkflow: RoomCaptureWorkflow
    private let roomDepthQueue = DispatchQueue(label: "splatcapture.ios.room-depth", qos: .utility)
    private let roomDepthEngine = RoomMetricDepthEngine()
    private var roomPreviewScan: RoomMetricPreviewScan?
    private var roomPreviewBusy = false
    private var lastPreviewOffered = -Double.infinity
    private var roomPreviewFailures = 0
    private var roomPreviewCount = 0
    private var reviewingRoom = false  // Capture queue.
    private var roomReviewOverlay: RoomScanReviewView?  // Main queue.
    private var indoorReferenceID: UUID?
    private let queue = DispatchQueue(label: "splatcapture.ios.capture")
    private var viewport = CGSize(width: 390, height: 844)
    private var captureOrientation = UIInterfaceOrientation.portrait
    private var observedSceneOrientation = UIInterfaceOrientation.unknown
    private var orientationRequestError = 0
    private var videoOrientation = UIInterfaceOrientation.portrait
    private var writer: AVAssetWriter?
    private var input: AVAssetWriterInput?
    private var adaptor: AVAssetWriterInputPixelBufferAdaptor?
    private var output: URL?
    private var timeline = CaptureTimeline()
    private var lastEncoded: Double = 0
    private var lastGuidance: Double = 0
    private var recording = false
    private var finishing = false
    private var ready = false
    private var hintMessage: String?
    private var hintUntil: Double = 0
    private var lastMovementInstruction = ""
    private var movementInstructionUntil: Double = 0
    private var lifecycleObservers = [NSObjectProtocol]()
    private var applicationActive = true
    private var sessionInterrupted = false
    private var backgroundTask: UIBackgroundTaskIdentifier = .invalid
    private var pendingSave: (url: URL, duration: Double, coverage: Int, views: Int)?
    private var pendingResult: Result<[String: Any], Error>?
    #if DEBUG
    private var lastGeometryReport: Double = 0
    private var recordTapCount = 0
    private var startBlockReason = ""
    private let captureInstanceID = UUID().uuidString
    private var captureEvents = [[String: Any]]()
    #endif

    init(mode: CaptureGuidanceMode = .indoorScene, guideMode: String? = nil) {
        self.mode = mode
        let stageBuild = mode == .indoorScene && Bundle.main.bundleIdentifier == VideoFrameArchive.bundleID
        roomWorkflow = RoomCaptureWorkflow(wallGuide: RoomCaptureWorkflow.guideUsesWallSweep(stageBuild: stageBuild, guideMode: guideMode),
                                           introduceSteps: stageBuild)
        super.init(nibName: nil, bundle: nil)
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    private func resetMotionHistory() {
        guidance.resetMotionHistory()
        indoorGuidance.resetMotionHistory()
        if roomWorkflow.started { roomWorkflow.suspendObservation() }
    }

    override var supportedInterfaceOrientations: UIInterfaceOrientationMask { mode == .indoorScene ? .landscape : .portrait }
    override var preferredInterfaceOrientationForPresentation: UIInterfaceOrientation { mode == .indoorScene ? .landscapeRight : .portrait }
    override var prefersStatusBarHidden: Bool { true }

    private func setRecordingHUD(_ recording: Bool, elapsed: Double, paused: Bool = false) {
        if mode == .indoorScene { roomHUD.setRecording(recording, elapsed: elapsed, paused: paused) }
        else { hud.setRecording(recording, elapsed: elapsed, paused: paused) }
    }

    override func viewDidLoad() {
        super.viewDidLoad()
        roomHUD.wallGuide = roomWorkflow.wallGuide
        roomHUD.onStartStep = { [weak self] intro in
            self?.queue.async { [weak self] in self?.roomWorkflow.finishStepIntro(intro) }
        }
        isModalInPresentation = true
        view.backgroundColor = .black
        cameraView.scene = SCNScene()
        let cameraSurface: UIView = mode == .indoorScene ? cameraPreview : cameraView
        cameraSurface.translatesAutoresizingMaskIntoConstraints = false
        let captureHUD: UIView = mode == .indoorScene ? roomHUD : hud
        captureHUD.translatesAutoresizingMaskIntoConstraints = false
        view.addSubview(cameraSurface)
        view.addSubview(captureHUD)
        NSLayoutConstraint.activate([
            cameraSurface.leadingAnchor.constraint(equalTo: view.leadingAnchor), cameraSurface.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            cameraSurface.topAnchor.constraint(equalTo: view.topAnchor), cameraSurface.bottomAnchor.constraint(equalTo: view.bottomAnchor),
            captureHUD.leadingAnchor.constraint(equalTo: view.leadingAnchor), captureHUD.trailingAnchor.constraint(equalTo: view.trailingAnchor),
            captureHUD.topAnchor.constraint(equalTo: view.topAnchor), captureHUD.bottomAnchor.constraint(equalTo: view.bottomAnchor)
        ])
        status.text = "Slow mobile phones to locate."
        // A tap during startup must explain what is missing, not silently do
        // nothing because the last tracking/geometry sample disabled the UI.
        recordButton.isEnabled = mode == .indoorScene
        recordButton.addTarget(self, action: #selector(toggleRecording), for: .touchUpInside)
        cancelButton.addTarget(self, action: #selector(cancelCapture), for: .touchUpInside)
        recoveryButton.addTarget(self, action: #selector(retargetCenter), for: .touchUpInside)
        roomHUD.restartButton.addTarget(self, action: #selector(restartCapture), for: .touchUpInside)
        roomHUD.previousButton.addTarget(self, action: #selector(previousRoomStep), for: .touchUpInside)
        roomHUD.helpButton.addTarget(self, action: #selector(showRoomHelp), for: .touchUpInside)
        lifecycleObservers.append(NotificationCenter.default.addObserver(forName: CaptureSceneEvents.geometryDidChange, object: nil, queue: .main) { [weak self] event in
            guard let self, let scene = event.object as? UIWindowScene, scene === self.view.window?.windowScene else { return }
            self.synchronizeCaptureGeometry()
        })
        if mode == .object { cameraView.addGestureRecognizer(UITapGestureRecognizer(target: self, action: #selector(targetTapped(_:)))) }
        cameraView.session.delegate = self
        cameraView.session.delegateQueue = queue
        cameraView.session.run(configuration())
        UIApplication.shared.isIdleTimerDisabled = true
        lifecycleObservers.append(NotificationCenter.default.addObserver(forName: UIApplication.willResignActiveNotification, object: nil, queue: .main) { [weak self] _ in
            self?.roomHUD.setStepIntro(nil); self?.roomHUD.setInlineDemo(nil)
            self?.queue.async { [weak self] in
                guard let self else { return }
                self.applicationActive = false
                self.timeline.pause(.inactive)
            }
        })
        lifecycleObservers.append(NotificationCenter.default.addObserver(forName: UIApplication.didBecomeActiveNotification, object: nil, queue: .main) { [weak self] _ in
            self?.synchronizeCaptureGeometry()
            self?.queue.async { [weak self] in
                guard let self else { return }
                self.applicationActive = true
                self.flushPendingSave()
                if let result = self.pendingResult { self.pendingResult = nil; self.finish(result) }
            }
        })
        lifecycleObservers.append(NotificationCenter.default.addObserver(forName: UIApplication.didEnterBackgroundNotification, object: nil, queue: .main) { [weak self] _ in
            guard let self else { return }
            self.backgroundTask = UIApplication.shared.beginBackgroundTask(withName: "Save captured video") { [weak self] in self?.endBackgroundTask() }
            self.queue.async {
                // Finalize the original stream while iOS grants background time.
                // Do not discard footage or ask for Photos permission in background.
                if self.writer?.status == .writing {
                    if self.recording { self.finishRecording() }
                    else if !self.finishing { self.endBackgroundTask() }
                } else { self.endBackgroundTask() }
            }
        })
    }

    private func configuration() -> ARWorldTrackingConfiguration {
        let configuration = ARWorldTrackingConfiguration()
        // Apple's native 6-DoF visual-inertial world tracking; no custom SLAM.
        configuration.worldAlignment = .gravity
        configuration.planeDetection = mode == .object ? [.horizontal, .vertical] : []
        if let format = ARWorldTrackingConfiguration.supportedVideoFormats
            .filter({ $0.imageResolution.width >= 1920 && $0.framesPerSecond == 30 })
            .min(by: { $0.imageResolution.width < $1.imageResolution.width }) { configuration.videoFormat = format }
        return configuration
    }

    override func viewDidLayoutSubviews() {
        super.viewDidLayoutSubviews()
        synchronizeCaptureGeometry()
    }

    private func synchronizeCaptureGeometry() {
        let size = view.bounds.size
        guard size.width > 0, size.height > 0 else { return }
        let scene = view.window?.windowScene
        let observed: UIInterfaceOrientation
        if #available(iOS 16.0, *) { observed = scene?.effectiveGeometry.interfaceOrientation ?? .unknown }
        else { observed = scene?.interfaceOrientation ?? .unknown }
        let orientation = CaptureOrientation.previewOrientation(viewport: size, scene: observed,
            preferred: preferredInterfaceOrientationForPresentation)
        // Publish size and orientation together on ARSession's serial queue.
        queue.async {
            self.viewport = size; self.captureOrientation = orientation
            self.observedSceneOrientation = observed
        }
    }

    override func viewWillTransition(to size: CGSize, with coordinator: UIViewControllerTransitionCoordinator) {
        super.viewWillTransition(to: size, with: coordinator)
        coordinator.animate(alongsideTransition: nil) { [weak self] _ in
            self?.synchronizeCaptureGeometry()
        }
    }

    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        synchronizeCaptureGeometry()
        if #available(iOS 16.0, *) {
            setNeedsUpdateOfSupportedInterfaceOrientations()
            if mode == .indoorScene {
                view.window?.windowScene?.requestGeometryUpdate(.iOS(interfaceOrientations: .landscape)) { [weak self] error in
                    guard let self else { return }
                    self.queue.async { self.orientationRequestError = (error as NSError).code }
                }
            }
        }
        DispatchQueue.main.async { [weak self] in self?.synchronizeCaptureGeometry() }
    }

    override func viewDidDisappear(_ animated: Bool) {
        super.viewDidDisappear(animated)
        cameraView.session.pause()
        UIApplication.shared.isIdleTimerDisabled = false
        lifecycleObservers.forEach { NotificationCenter.default.removeObserver($0) }
        lifecycleObservers.removeAll()
        endBackgroundTask()
    }

    @objc private func toggleRecording() {
        synchronizeCaptureGeometry()
        let point = CGPoint(x: cameraView.bounds.midX, y: cameraView.bounds.midY)
        let query = mode == .object ? cameraView.raycastQuery(from: point, allowing: .estimatedPlane, alignment: .any) : nil
        queue.async {
            guard !self.finishing else { return }
            #if DEBUG
            self.recordTapCount += 1
            self.traceCapture("start_button_tap")
            #endif
            if !self.recording {
                let frame = self.cameraView.session.currentFrame
                let normal: Bool
                if let frame, case .normal = frame.camera.trackingState { normal = true } else { normal = false }
                if let issue = CaptureStartIssue.check(hasFrame: frame != nil, viewport: self.viewport,
                    orientation: self.captureOrientation, indoor: self.mode == .indoorScene, trackingNormal: normal) {
                    #if DEBUG
                    self.startBlockReason = issue.rawValue
                    self.traceCapture("start_blocked_\(issue.rawValue)")
                    #endif
                    self.hintMessage = issue.message; self.hintUntil = self.timeline.latestSource + 4
                    DispatchQueue.main.async {
                        if self.mode == .indoorScene { self.roomHUD.setHint(issue.message, warning: true) }
                        else { self.status.text = issue.message; self.status.isHidden = false }
                    }
                    return
                }
                #if DEBUG
                self.startBlockReason = ""
                #endif
                if self.mode == .object {
                    guard self.guidance.targetPosition != nil || self.lockTarget(query: query, screenPoint: point) else { return }
                } else if let frame = self.cameraView.session.currentFrame {
                    self.ensureRoomReference(frame)
                    let projection = frame.camera.projectionMatrix(for: self.captureOrientation, viewportSize: self.viewport, zNear: 0.1, zFar: 100)
                    self.roomWorkflow.begin(camera: frame.camera.transform, horizontalFOV: 2 * atan(1 / projection.columns.0.x))
                }
                self.recording = true
                if self.mode == .indoorScene {
                    self.roomPreviewScan = RoomMetricPreviewScan()
                    self.lastPreviewOffered = -Double.infinity
                    self.roomPreviewFailures = 0
                    self.roomPreviewCount = 0
                }
                self.videoOrientation = self.captureOrientation
                self.lastEncoded = 0
                self.timeline = CaptureTimeline()
                #if DEBUG
                self.traceCapture("recording_started")
                #endif
                let intro = self.roomWorkflow.stepIntro
                DispatchQueue.main.async {
                    self.setRecordingHUD(true, elapsed: 0)
                    self.roomHUD.setStepIntro(intro)
                }
            } else {
                guard self.timeline.lastPresentation != nil else {
                    DispatchQueue.main.async {
                        self.status.text = "Not recorded yet, please wait"
                        self.status.isHidden = false
                    }
                    return
                }
                if self.mode == .indoorScene { self.nextRoomStep() }
                else { self.confirmFinish() }
            }
        }
    }

    @objc private func retargetCenter() {
        if mode == .indoorScene {
            if let camera = cameraView.session.currentFrame?.camera, case .normal = camera.trackingState {
                queue.async {
                    self.hintMessage = self.roomWorkflow.phase.instruction
                    self.hintUntil = self.timeline.latestSource + 4
                }
            } else { recoveryOptions() }
            return
        }
        if let camera = cameraView.session.currentFrame?.camera, case .normal = camera.trackingState {
            chooseTarget(at: CGPoint(x: cameraView.bounds.midX, y: cameraView.bounds.midY))
        } else { recoveryOptions() }
    }

    @objc private func nextRoomStep() {
        queue.async {
            guard self.mode == .indoorScene, self.recording, !self.finishing,
                  !self.timeline.isPaused, self.timeline.lastPresentation != nil, self.roomWorkflow.stepIntro == nil else { return }
            if self.roomWorkflow.advance() {
                let phase = self.roomWorkflow.phase
                let progress = self.roomWorkflow.progress
                let intro = self.roomWorkflow.stepIntro
                self.hintMessage = self.roomWorkflow.wallGuide ? nil : phase.instruction
                self.hintUntil = self.timeline.latestSource + 4
                DispatchQueue.main.async {
                    self.roomHUD.setPhase(phase, animated: true); self.roomHUD.setPassProgress(progress)
                    self.roomHUD.setStepIntro(intro)
                }
            } else { self.confirmFinish() }
        }
    }

    @objc private func previousRoomStep() {
        queue.async {
            guard self.mode == .indoorScene, self.recording, !self.finishing,
                  !self.timeline.isPaused, self.roomWorkflow.previous() else { return }
            let phase = self.roomWorkflow.phase, progress = self.roomWorkflow.progress, intro = self.roomWorkflow.stepIntro
            self.hintMessage = self.roomWorkflow.wallGuide ? nil : phase.instruction; self.hintUntil = self.timeline.latestSource + 4
            DispatchQueue.main.async {
                self.roomHUD.setPhase(phase, animated: true); self.roomHUD.setPassProgress(progress)
                self.roomHUD.setStepIntro(intro)
            }
        }
    }

    @objc private func showRoomHelp() {
        guard mode == .indoorScene, presentedViewController == nil else { return }
        let sheet = UIAlertController(title: "Indoor scan", message: roomWorkflow.wallGuide ? RoomWallGuideCopy.help : RoomCaptureInstructions.helpText, preferredStyle: .alert)
        sheet.addAction(UIAlertAction(title: "Return to Shoot", style: .cancel))
        present(sheet, animated: true)
    }

    @objc private func restartCapture() {
        queue.async {
            guard !self.finishing else { return }
            let elapsed = self.timeline.duration, wasRecording = self.recording
            self.timeline.pause(.confirmation)
            DispatchQueue.main.async {
                guard self.presentedViewController == nil else { return }
                self.setRecordingHUD(wasRecording, elapsed: elapsed, paused: true)
                let sheet = UIAlertController(title: "Reshooting?", message: "Recommences will abandon the current video and re-establish the collect coordinates.", preferredStyle: .alert)
                sheet.addAction(UIAlertAction(title: "Keep shooting.", style: .cancel) { _ in self.queue.async {
                    self.timeline.resume(.confirmation, at: self.timeline.latestSource); self.resetMotionHistory()
                } })
                sheet.addAction(UIAlertAction(title: "Give up and re-shoot.", style: .destructive) { _ in self.queue.async { self.resetCaptureSession() } })
                self.present(sheet, animated: true)
            }
        }
    }

    /// Queue-confined, called only by an explicit user-confirmed reset.
    private func resetCaptureSession() {
        writer?.cancelWriting()
        if let output { try? NativeFiles.manager.removeItem(at: output) }
        writer = nil; input = nil; adaptor = nil; output = nil
        recording = false; ready = false; lastEncoded = 0
        #if DEBUG
        traceCapture("confirmed_restart")
        #endif
        timeline = CaptureTimeline(); guidance.reset(); indoorGuidance.reset()
        roomWorkflow.reset(); roomPreviewScan = nil; roomPreviewCount = 0; indoorReferenceID = nil; sessionInterrupted = false
        DispatchQueue.main.async {
            self.roomHUD.setStepIntro(nil); self.roomHUD.setInlineDemo(nil)
            self.roomHUD.setPhase(.panorama)
            self.roomHUD.preview.update(samples: [], camera: matrix_identity_float4x4)
            self.cameraView.session.run(self.configuration(), options: [.resetTracking, .removeExistingAnchors])
        }
    }

    @objc private func targetTapped(_ recognizer: UITapGestureRecognizer) {
        guard mode == .object else { return }
        chooseTarget(at: recognizer.location(in: cameraView))
    }

    private func chooseTarget(at point: CGPoint) {
        let query = cameraView.raycastQuery(from: point, allowing: .estimatedPlane, alignment: .any)
        queue.async {
            guard self.ready, !self.finishing else { return }
            _ = self.lockTarget(query: query, screenPoint: point)
        }
    }

    // Only use measured plane/feature geometry; never invent a point two metres
    // in front of the camera just to make a decorative target appear locked.
    private func lockTarget(query: ARRaycastQuery?, screenPoint: CGPoint) -> Bool {
        guard let frame = cameraView.session.currentFrame else { return false }
        let camera = SIMD3(frame.camera.transform.columns.3.x, frame.camera.transform.columns.3.y, frame.camera.transform.columns.3.z)
        var position: SIMD3<Float>?
        if let query, let hit = cameraView.session.raycast(query).first {
            let translation = hit.worldTransform.columns.3
            let candidate = SIMD3(translation.x, translation.y, translation.z)
            let distance = simd_distance(candidate, camera)
            if distance >= 0.25, distance <= 15 { position = candidate }
        }
        if let cloud = frame.rawFeaturePoints {
            var best: CGFloat = 60 * 60
            var feature: SIMD3<Float>?
            for point in cloud.points {
                let distance = simd_distance(point, camera)
                guard distance >= 0.25, distance <= 15 else { continue }
                let local = frame.camera.viewMatrix(for: .portrait) * SIMD4(point.x, point.y, point.z, 1)
                guard local.z < 0 else { continue }
                let projected = frame.camera.projectPoint(point, orientation: .portrait, viewportSize: viewport)
                let delta = CGPoint(x: projected.x - screenPoint.x, y: projected.y - screenPoint.y)
                let score = delta.x * delta.x + delta.y * delta.y
                if score < best { best = score; feature = point }
            }
            // An estimated wall/table plane may be behind a foreground object.
            // Prefer a precise nearer feature instead of anchoring through it.
            if let feature, position == nil || (best <= 24 * 24 && simd_distance(feature, camera) < simd_distance(position!, camera) + 0.15) {
                position = feature
            }
        }
        guard let position, position.x.isFinite, position.y.isFinite, position.z.isFinite,
              simd_distance(position, camera) >= 0.25, simd_distance(position, camera) <= 15 else {
            hintMessage = "Aim at the texture surface. Try the mobile phone again."
            hintUntil = frame.timestamp + 3
            return false
        }
        if let existing = guidance.nearbyTarget(position) {
            _ = guidance.selectTarget(id: existing, position: position)
        } else {
            var transform = matrix_identity_float4x4
            transform.columns.3 = SIMD4(position.x, position.y, position.z, 1)
            let anchor = ARAnchor(name: "splatcapture-target", transform: transform)
            guard guidance.selectTarget(id: anchor.identifier, position: position) else {
                hintMessage = "The target number has reached its limit, please finish the current shot."
                hintUntil = frame.timestamp + 3
                return false
            }
            cameraView.session.add(anchor: anchor)
        }
        hintMessage = recording ? "New target is in position, slow motion to re-specify the other direction." : "Keep the target in the picture."
        hintUntil = frame.timestamp + 2
        lastMovementInstruction = ""
        return true
    }

    @objc private func cancelCapture() {
        queue.async {
            guard !self.finishing else { return }
            if self.recording { self.confirmFinish() }
            else { self.discardCapture() }
        }
    }

    private func confirmFinish() {
        if mode == .indoorScene && timeline.lastPresentation != nil {
            openRoomReview()
            return
        }
        timeline.pause(.confirmation)
        let elapsed = timeline.duration
        DispatchQueue.main.async {
            guard self.presentedViewController == nil else { return }
            self.setRecordingHUD(true, elapsed: elapsed, paused: true)
            let sheet = UIAlertController(title: "Stop recording", message: "The video has been paused and selects the next operation.", preferredStyle: .actionSheet)
            sheet.addAction(UIAlertAction(title: "Finish and use video", style: .default) { _ in self.queue.async { self.finishRecording() } })
            sheet.addAction(UIAlertAction(title: "Keep shooting.", style: .cancel) { _ in
                self.queue.async {
                    self.timeline.resume(.confirmation, at: self.timeline.latestSource)
                    self.resetMotionHistory()
                    self.lastMovementInstruction = ""
                }
            })
            sheet.addAction(UIAlertAction(title: "Give up the camera.", style: .destructive) { _ in self.queue.async { self.discardCapture() } })
            sheet.popoverPresentationController?.sourceView = self.recordButton
            sheet.popoverPresentationController?.sourceRect = self.recordButton.bounds
            self.present(sheet, animated: true)
        }
    }

    private func openRoomReview() {
        guard recording, !reviewingRoom, !finishing else { return }
        timeline.pause(.review)
        reviewingRoom = true
        let scan = roomPreviewScan
        let elapsed = timeline.duration
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            guard self.presentedViewController == nil else {
                self.queue.async { self.resumeRoomReview() }
                return
            }
            self.setRecordingHUD(true, elapsed: elapsed, paused: true)
            let overlay = RoomScanReviewView()
            self.roomReviewOverlay = overlay
            overlay.onContinue = { [weak self] in
                self?.queue.async { [weak self] in self?.resumeRoomReview() }
            }
            overlay.onUseVideo = { [weak self] in
                self?.queue.async { [weak self] in
                    guard let self, self.reviewingRoom else { return }
                    self.finishRecording()
                }
            }
            overlay.onDiscard = { [weak self] in
                guard let self, self.presentedViewController == nil else { return }
                let confirmation = UIAlertController(title: "Give up this shot?",
                    message: "Only the unused video has been discarded.", preferredStyle: .alert)
                confirmation.addAction(UIAlertAction(title: "Return Preview", style: .cancel))
                confirmation.addAction(UIAlertAction(title: "Give up the camera.", style: .destructive) { [weak self] _ in
                    self?.queue.async { [weak self] in
                        guard let self, self.reviewingRoom else { return }
                        self.discardCapture()
                    }
                })
                self.present(confirmation, animated: true)
            }
            overlay.translatesAutoresizingMaskIntoConstraints = false
            self.view.addSubview(overlay)
            NSLayoutConstraint.activate([
                overlay.leadingAnchor.constraint(equalTo: self.view.leadingAnchor),
                overlay.trailingAnchor.constraint(equalTo: self.view.trailingAnchor),
                overlay.topAnchor.constraint(equalTo: self.view.topAnchor),
                overlay.bottomAnchor.constraint(equalTo: self.view.bottomAnchor),
            ])
            self.roomDepthQueue.async { [weak self, weak overlay] in
                guard overlay != nil else { return }
                let snapshot = scan?.cloud.review()
                DispatchQueue.main.async { [weak self, weak overlay] in
                    guard let overlay, self?.roomReviewOverlay === overlay else { return }
                    overlay.setData(snapshot)
                }
            }
        }
    }

    private func closeRoomReview() {
        reviewingRoom = false
        DispatchQueue.main.async { [weak self] in
            self?.roomReviewOverlay?.removeFromSuperview()
            self?.roomReviewOverlay = nil
        }
    }

    private func resumeRoomReview() {
        guard reviewingRoom, recording, !finishing else { return }
        timeline.resume(.review, at: timeline.latestSource)
        resetMotionHistory()
        lastMovementInstruction = ""
        closeRoomReview()
    }

    private func discardCapture() {
        if reviewingRoom { closeRoomReview() }
        finishing = true
        recording = false
        writer?.cancelWriting()
        // Called only after the user's explicit discard, never for tracking loss.
        if let output { try? NativeFiles.manager.removeItem(at: output) }
        finish(.success(["cancelled": true]))
    }

    private func recoveryOptions() {
        queue.async {
            guard !self.finishing else { return }
            let hasVideo = self.writer?.status == .writing
            DispatchQueue.main.async {
                guard self.presentedViewController == nil else { return }
                let sheet = UIAlertController(title: "Repositioning space", message: "Go back to where you just shot, and keep the camera on the familiar texture. Repositioning opens up a new system of coordinates.", preferredStyle: .actionSheet)
                sheet.addAction(UIAlertAction(title: "Continue repositioning.", style: .cancel))
                if hasVideo {
                    sheet.addAction(UIAlertAction(title: "Save video taken", style: .default) { _ in self.queue.async { self.finishRecording() } })
                }
                sheet.addAction(UIAlertAction(title: hasVideo ? "Drop current video and reposition it" : "Repositioning", style: hasVideo ? .destructive : .default) { _ in
                    self.queue.async {
                        self.resetCaptureSession()
                    }
                })
                sheet.popoverPresentationController?.sourceView = self.recoveryButton
                sheet.popoverPresentationController?.sourceRect = self.recoveryButton.bounds
                self.present(sheet, animated: true)
            }
        }
    }

    private func finish(_ result: Result<[String: Any], Error>) {
        queue.async {
            guard self.applicationActive else { self.pendingResult = result; return }
            DispatchQueue.main.async {
                let callback = self.completed
                self.completed = nil
                if let presenter = self.presentingViewController { presenter.dismiss(animated: true) { callback?(result) } }
                else { callback?(result) }
            }
        }
    }

    private func interrupt(_ message: String) {
        queue.async {
            guard !self.finishing else { return }
            if self.writer?.status == .writing, self.timeline.lastPresentation != nil {
                self.finishRecording()
                return
            }
            self.finishing = true
            self.recording = false
            self.writer?.cancelWriting()
            // Preserve an existing partial file for recovery if writing failed.
            self.finish(.failure(NativeFailure.invalid(message)))
        }
    }

    func session(_ session: ARSession, didFailWithError error: Error) { interrupt("Camera tracking failed. Please check camera access and reshoot.") }
    func sessionWasInterrupted(_ session: ARSession) {
        guard !finishing else { return }
        sessionInterrupted = true
        ready = false
        timeline.pause(.interruption)
        let isRecording = recording
        let elapsed = timeline.duration
        DispatchQueue.main.async {
            self.status.text = "Shooting is suspended, waiting for camera recovery."
            self.status.isHidden = false
            self.setRecordingHUD(isRecording, elapsed: elapsed, paused: true)
        }
    }

    func sessionShouldAttemptRelocalization(_ session: ARSession) -> Bool { true }

    func sessionInterruptionEnded(_ session: ARSession) {
        guard !finishing else { return }
        sessionInterrupted = false
        resetMotionHistory()
        hintMessage = "Back to where we just shot, slowly moving to reposition."
        hintUntil = timeline.latestSource + 3
        lastMovementInstruction = ""
    }

    func session(_ session: ARSession, didUpdate anchors: [ARAnchor]) {
        for anchor in anchors where anchor.identifier == indoorReferenceID {
            indoorGuidance.setReference(anchor.transform)
            roomWorkflow.setReference(anchor.transform)
        }
        for anchor in anchors where anchor.name == "splatcapture-target" {
            let translation = anchor.transform.columns.3
            let rotation = simd_float3x3(columns: (
                SIMD3(anchor.transform.columns.0.x, anchor.transform.columns.0.y, anchor.transform.columns.0.z),
                SIMD3(anchor.transform.columns.1.x, anchor.transform.columns.1.y, anchor.transform.columns.1.z),
                SIMD3(anchor.transform.columns.2.x, anchor.transform.columns.2.y, anchor.transform.columns.2.z)))
            guidance.updateTarget(id: anchor.identifier, position: SIMD3(translation.x, translation.y, translation.z), orientation: rotation)
        }
    }

    func session(_ session: ARSession, didUpdate frame: ARFrame) {
        guard !finishing else { return }
        if mode == .indoorScene, !reviewingRoom {
            let transform = frame.displayTransform(for: captureOrientation, viewportSize: viewport)
            cameraPreview.display(frame.capturedImage, timestamp: frame.timestamp, transform: transform, viewport: viewport)
            #if DEBUG
            if frame.timestamp - lastGeometryReport > 1 {
                lastGeometryReport = frame.timestamp
                recordGeometry(frame: frame, transform: transform)
            }
            #endif
        }
        timeline.observeSource(frame.timestamp)
        let normal: Bool
        if case .normal = frame.camera.trackingState { normal = true } else { normal = false }
        if mode == .indoorScene, recording, (!normal || timeline.isPaused) { roomWorkflow.suspendObservation() }
        if normal, applicationActive, !sessionInterrupted {
            let wasPaused = timeline.isPaused
            timeline.resume(.inactive, at: frame.timestamp)
            timeline.resume(.interruption, at: frame.timestamp)
            if wasPaused, !timeline.isPaused { resetMotionHistory() }
        }
        if reviewingRoom { return }
        if recording, !timeline.isPaused, frame.timestamp - lastEncoded >= 1.0 / 30 {
            #if DEBUG
            let hadEncodedFrame = timeline.lastPresentation != nil
            #endif
            do { try append(frame) }
            catch { interrupt("Video saved failed. Check cell phone space."); return }
            #if DEBUG
            if !hadEncodedFrame, timeline.lastPresentation != nil { traceCapture("first_video_frame_encoded") }
            #endif
            if mode == .indoorScene, abs(frame.timestamp - lastEncoded) < 0.001 {
                roomWorkflow.observe(camera: frame.camera.transform, timestamp: frame.timestamp,
                    valid: normal, recorded: true)
            }
        }
        guard frame.timestamp - lastGuidance >= 0.25 else { return }
        lastGuidance = frame.timestamp
        if mode == .indoorScene {
            updateIndoorScene(frame, normal: normal)
            return
        }
        let sharp = imageUsable(frame.capturedImage)
        let translation = frame.camera.transform.columns.3
        let position = SIMD3(translation.x, translation.y, translation.z)
        ready = normal
        let target = guidance.targetPosition
        var projected: CGPoint?
        var edge: CGVector?
        var visible = false
        if let target {
            let cameraPoint = frame.camera.viewMatrix(for: .portrait) * SIMD4(target.x, target.y, target.z, 1)
            let point = frame.camera.projectPoint(target, orientation: .portrait, viewportSize: viewport)
            if cameraPoint.z < -0.1, point.x.isFinite, point.y.isFinite {
                projected = point
                visible = CGRect(origin: .zero, size: viewport).insetBy(dx: 16, dy: 16).contains(point)
                if !visible { edge = CGVector(dx: point.x - viewport.width / 2, dy: point.y - viewport.height / 2) }
            } else {
                edge = abs(cameraPoint.x) + abs(cameraPoint.y) > 0.01
                    ? CGVector(dx: CGFloat(cameraPoint.x), dy: CGFloat(-cameraPoint.y)) : CGVector(dx: 1, dy: 0)
            }
        }
        let usable = guidance.observe(position: position, timestamp: frame.timestamp, valid: normal && sharp,
                                      recording: recording && !timeline.isPaused && frame.timestamp - lastEncoded < 0.15, targetVisible: visible)
        let snapshot = guidance.snapshot(cameraPosition: position)
        if snapshot.instruction != lastMovementInstruction {
            lastMovementInstruction = snapshot.instruction
            movementInstructionUntil = max(frame.timestamp + 2.5, hintUntil + 2.5)
        }
        let elapsed = timeline.duration
        let text: String
        if !normal {
            switch frame.camera.trackingState {
            case .limited(.relocalizing): text = "Back to where we just shot, slowly moving to reposition."
            case .limited(.excessiveMotion): text = "Moving too fast. Slow down."
            case .limited(.insufficientFeatures): text = "Aim at textureed areas, slowly moving."
            default: text = "Slow mobile phones to locate."
            }
        }
        else if timeline.isPaused { text = "Shooting has been suspended." }
        else if let message = hintMessage, frame.timestamp < hintUntil { text = message }
        else if target == nil { text = "Point the circle towards the target and click to start filming." }
        else if !visible { text = "Please move the target back to the image, or click on the new target." }
        else if !sharp { text = "I’m not sure if it’s too dark or not enough. Please improve the light." }
        else if !usable { text = "Move more slowly." }
        else if !recording { text = "Keep the target in the picture." }
        else { text = snapshot.importantInstruction || frame.timestamp < movementInstructionUntil ? snapshot.instruction : "" }
        let canRecord = ready || recording
        let isRecording = recording
        let isPaused = timeline.isPaused
        let imageSize = frame.camera.imageResolution
        let label = min(imageSize.width, imageSize.height) >= 2160 ? "4K" : "\(Int(min(imageSize.width, imageSize.height)))p"
        DispatchQueue.main.async {
            self.hud.targetRing.target = projected
            self.hud.targetRing.edgeDirection = edge
            self.hud.targetRing.locked = target != nil && normal
            self.hud.trajectory.snapshot = snapshot
            self.hud.trajectory.accessibilityValue = "Current target shot.\(snapshot.capturedDirections)One direction, all together.\(snapshot.targetCount)targets;not complete entire scenes"
            self.hud.trajectory.accessibilityHint = snapshot.instruction
            self.hud.setRecording(isRecording, elapsed: elapsed, paused: isPaused)
            self.status.text = text
            self.status.isHidden = text.isEmpty
            self.hud.resolution.text = label
            self.recordButton.isEnabled = canRecord
            self.hud.retargetButton.isEnabled = true
        }
    }

    private func ensureRoomReference(_ frame: ARFrame) {
        if indoorReferenceID == nil {
            var transform = matrix_identity_float4x4
            transform.columns.3 = frame.camera.transform.columns.3
            let anchor = ARAnchor(name: "splatcapture-indoor-origin", transform: transform)
            indoorReferenceID = anchor.identifier
            indoorGuidance.setReference(transform)
            roomWorkflow.setReference(transform)
            cameraView.session.add(anchor: anchor)
        }
    }

    private func updateIndoorScene(_ frame: ARFrame, normal: Bool) {
        ready = normal && CaptureOrientation.geometryReady(viewport: viewport, orientation: captureOrientation, indoor: true)
        if normal { ensureRoomReference(frame) }
        let cameraViewMatrix = frame.camera.viewMatrix(for: captureOrientation)
        let area = CGRect(origin: .zero, size: viewport).insetBy(dx: 8, dy: 12)
        var targetPoint: CGPoint?
        let translation = frame.camera.transform.columns.3
        let camera = SIMD3(translation.x, translation.y, translation.z)
        let stepIntro = roomWorkflow.stepIntro
        if normal, stepIntro == nil, roomWorkflow.introduceSteps, let wallTarget = roomWorkflow.wallScreenTarget {
            targetPoint = CGPoint(x: CGFloat(wallTarget.x) * viewport.width, y: CGFloat(wallTarget.y) * viewport.height)
        } else if normal, roomWorkflow.aiming, stepIntro == nil {
            for target in roomWorkflow.targets(camera: frame.camera.transform) {
                let world = camera + target.direction * 2
                let local = cameraViewMatrix * SIMD4(world.x, world.y, world.z, 1)
                let point = frame.camera.projectPoint(world, orientation: captureOrientation, viewportSize: viewport)
                let visible = local.z < -0.1 && point.x.isFinite && point.y.isFinite && area.contains(point)
                if visible { targetPoint = point }
            }
        }
        // Only recorded RGB frames with a valid pose enter the offline preview.
        let recordedFrame = recording && !timeline.isPaused && abs(frame.timestamp - lastEncoded) < 0.001
        if normal, recordedFrame { offerRoomPreview(frame) }
        let message: String
        if !normal {
            switch frame.camera.trackingState {
            case .limited(.relocalizing): message = "Back to where we just shot, slowly moving to reposition."
            case .limited(.excessiveMotion): message = "Moving too fast. Slow down."
            case .limited(.insufficientFeatures): message = "Positioning is unstable. Please move slowly to textureed areas."
            case .limited(.initializing): message = "Spatial positioning is in progress. Please move your cell phone slowly."
            default: message = "Space position is not available. Please wait."
            }
        } else if timeline.isPaused { message = "Shooting has been suspended." }
        else if let hintMessage, frame.timestamp < hintUntil { message = hintMessage }
        else if !CaptureOrientation.geometryReady(viewport: viewport, orientation: captureOrientation, indoor: true) { message = "Please use your cell phone to shoot." }
        else if !recording { message = RoomCaptureInstructions.preparation }
        else { message = roomWorkflow.instruction }
        let isRecording = recording, isPaused = timeline.isPaused, elapsed = timeline.duration
        let size = frame.camera.imageResolution
        let label = min(size.width, size.height) >= 2160 ? "4K" : "\(Int(min(size.width, size.height)))p"
        let touching = frame.timestamp - roomWorkflow.activeTouch < 0.23
        let wallGuide = roomWorkflow.wallGuide, arrow = roomWorkflow.arrow, styled = roomWorkflow.styledReticle
        let staged = roomWorkflow.introduceSteps, showIntro = applicationActive && isRecording && !isPaused
        let aiming = roomWorkflow.aiming && isRecording && !isPaused && stepIntro == nil
        let positioning = wallGuide && roomWorkflow.phase == .middle && roomWorkflow.wallSweep.step == .position
        let shifting = wallGuide && roomWorkflow.phase == .middle && roomWorkflow.wallSweep.step == .shift
        let passProgress = roomWorkflow.progress
        let warning = !normal || isPaused || (recording && passProgress.cue != .ready && passProgress.cue != .loop && passProgress.cue != .panoramaDone)
        let inlineCue: RoomMotionCue?
        if !staged || !showIntro || warning || stepIntro != nil { inlineCue = nil }
        else if passProgress.phase == .panorama { inlineCue = .pan }
        else if positioning { inlineCue = .backToWall }
        else if shifting { inlineCue = roomWorkflow.wallSweep.sweeps % 3 == 0 ? .nextWall : .sideStep }
        else if wallGuide { inlineCue = passProgress.phase == .detail ? .detail : .tilt }
        else { inlineCue = nil }
        DispatchQueue.main.async {
            self.roomHUD.setStepIntro(stepIntro, show: showIntro)
            self.roomHUD.updateAim(target: targetPoint, trackingNormal: normal, touching: touching,
                aiming: staged || wallGuide ? aiming : nil, arrow: arrow, positioning: positioning, shifting: shifting,
                styledReticle: styled, wallStage: wallGuide && passProgress.phase == .middle)
            self.roomHUD.setPassProgress(passProgress)
            self.setRecordingHUD(isRecording, elapsed: elapsed, paused: isPaused)
            self.roomHUD.setHint(message, warning: warning)
            self.roomHUD.setInlineDemo(inlineCue)
            self.roomHUD.resolution.text = label
            self.recordButton.isEnabled = !isPaused && stepIntro == nil && !self.finishing
            self.recoveryButton.isEnabled = true
            self.recoveryButton.isHidden = normal
            self.roomHUD.restartButton.isEnabled = !self.finishing
            self.roomHUD.previousButton.isEnabled = isRecording && !isPaused && !self.finishing
        }
    }

    private func offerRoomPreview(_ frame: ARFrame) {
        guard let scan = roomPreviewScan, !roomPreviewBusy, roomPreviewFailures < 2,
              frame.timestamp - lastPreviewOffered >= 0.8 else { return }
        lastPreviewOffered = frame.timestamp
        guard let input = RoomMetricFrame.copy(frame) else {
            DispatchQueue.main.async { [weak self] in self?.roomHUD.preview.showStatus("Waiting for camera footage") }
            return
        }
        roomPreviewBusy = true
        DispatchQueue.main.async { [weak self] in self?.roomHUD.preview.showStatus("AI Generating preview") }
        roomDepthQueue.async { [weak self] in
            guard let self else { return }
            // Capture only an owned downsampled image, never an ARFrame or
            // AVAssetWriter buffer. Ignore stale work after stopping/restarting.
            do {
                let depth = try self.roomDepthEngine.predict(input)
                let accepted = scan.geometry.samples(input, depth: depth)
                if accepted.count >= 32 {
                    scan.cloud.observe(accepted, camera: input.camera, valid: true, recorded: true, time: input.timestamp)
                }
                let previewSamples = accepted.count >= 32 ? scan.cloud.samples : []
                let preview = previewSamples.isEmpty ? nil : RoomReviewPointData(count: previewSamples.count) { previewSamples[$0] }
                let previewCamera = scan.cloud.camera
                let step = max(1, accepted.count / 600)
                let detailPoints = stride(from: 0, to: accepted.count, by: step).prefix(600).map { accepted[$0].position }
                self.queue.async {
                    self.roomPreviewBusy = false
                    guard self.roomPreviewScan === scan, self.recording, !self.finishing, !self.timeline.isPaused else { return }
                    self.roomPreviewFailures = 0
                    guard let preview else { return }
                    if self.roomPreviewCount == 0 { NSLog("SplatCapture AI preview: first cloud points=%ld", preview.count) }
                    self.roomPreviewCount = preview.count
                    _ = self.indoorGuidance.observe(points: detailPoints, camera: input.camera, timestamp: input.timestamp,
                        valid: true, recording: true)
                    DispatchQueue.main.async { self.roomHUD.preview.update(data: preview, camera: previewCamera) }
                }
            } catch {
                NSLog("SplatCapture AI preview: %@", String(describing: type(of: error)))
                self.queue.async {
                    self.roomPreviewBusy = false
                    guard self.roomPreviewScan === scan, self.recording, !self.finishing else { return }
                    self.roomPreviewFailures += 1
                    DispatchQueue.main.async { self.roomHUD.preview.showStatus("AI Preview not available") }
                }
            }
        }
    }

    private func imageUsable(_ buffer: CVPixelBuffer) -> Bool {
        CVPixelBufferLockBaseAddress(buffer, .readOnly)
        defer { CVPixelBufferUnlockBaseAddress(buffer, .readOnly) }
        guard let address = CVPixelBufferGetBaseAddressOfPlane(buffer, 0) else { return false }
        let bytes = address.assumingMemoryBound(to: UInt8.self)
        let width = CVPixelBufferGetWidthOfPlane(buffer, 0)
        let height = CVPixelBufferGetHeightOfPlane(buffer, 0)
        let rowBytes = CVPixelBufferGetBytesPerRowOfPlane(buffer, 0)
        var brightness = 0.0
        var gradient = 0.0
        var count = 0.0
        for y in stride(from: 1, to: height - 1, by: max(1, height / 60)) {
            for x in stride(from: 1, to: width - 1, by: max(1, width / 80)) {
                let value = Double(bytes[y * rowBytes + x])
                brightness += value
                gradient += abs(value - Double(bytes[y * rowBytes + x - 1])) + abs(value - Double(bytes[(y - 1) * rowBytes + x]))
                count += 1
            }
        }
        return count > 0 && brightness / count > 25 && brightness / count < 235 && gradient / count > 2
    }

    #if DEBUG
    /// State only, bounded to 32 events; no camera images, poses or credentials.
    private func traceCapture(_ event: String) {
        captureEvents.append(["event": event, "at": Date().timeIntervalSince1970,
            "instance": captureInstanceID, "mode": mode == .indoorScene ? "indoor" : "object",
            "recording": recording, "paused": timeline.isPaused, "finishing": finishing,
            "orientation": captureOrientation.rawValue, "tapCount": recordTapCount,
            "encoded": timeline.lastPresentation != nil, "duration": timeline.duration])
        if captureEvents.count > 32 { captureEvents.removeFirst(captureEvents.count - 32) }
        if let cache = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first,
           let data = try? JSONSerialization.data(withJSONObject: captureEvents, options: [.sortedKeys]) {
            try? data.write(to: cache.appendingPathComponent("ios-capture-events.json"), options: .atomic)
        }
    }

    /// Geometry/counts only, no images, poses, account data or tokens. Allows
    /// real-device diagnosis without a UI Automation/password bypass.
    private func recordGeometry(frame: ARFrame, transform: CGAffineTransform) {
        let geometry: [String: Any] = [
            "orientation": captureOrientation.rawValue, "viewportWidth": viewport.width, "viewportHeight": viewport.height,
            "sceneOrientation": observedSceneOrientation.rawValue, "orientationRequestError": orientationRequestError,
            "readyToRecord": ready, "startTapCount": recordTapCount, "startBlockReason": startBlockReason,
            "recordedDuration": timeline.duration, "hasEncodedFrame": timeline.lastPresentation != nil,
            "trackingNormal": { if case .normal = frame.camera.trackingState { return true }; return false }(),
            "reportedAt": Date().timeIntervalSince1970,
            "trackingEngine": "Apple ARKit ARWorldTrackingConfiguration (native visual-inertial odometry)",
            "captureInstance": captureInstanceID, "mode": mode == .indoorScene ? "indoor" : "object",
            "build": Bundle.main.object(forInfoDictionaryKey: "CFBundleVersion") as? String ?? "unknown",
            "imageWidth": CVPixelBufferGetWidth(frame.capturedImage), "imageHeight": CVPixelBufferGetHeight(frame.capturedImage),
            "displayTransform": [transform.a, transform.b, transform.c, transform.d, transform.tx, transform.ty],
            "phase": roomWorkflow.phase.rawValue, "recording": recording,
            "panoramaDirections": roomWorkflow.capturedDirections.count, "livePreviewSamples": roomPreviewCount,
            "preview": "original_buffer_explicit_display_transform"
        ]
        if let cache = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first,
           let data = try? JSONSerialization.data(withJSONObject: geometry, options: [.sortedKeys]) {
            try? data.write(to: cache.appendingPathComponent("ios-capture-geometry.json"), options: .atomic)
        }
    }
    #endif

    private func append(_ frame: ARFrame) throws {
        guard let presentation = timeline.presentation(for: frame.timestamp) else { return }
        if writer == nil {
            let url = try NativeFiles.newCapture(extension: "mp4")
            output = url
            let width = CVPixelBufferGetWidth(frame.capturedImage)
            let height = CVPixelBufferGetHeight(frame.capturedImage)
            let writer = try AVAssetWriter(outputURL: url, fileType: .mp4)
            let input = AVAssetWriterInput(mediaType: .video, outputSettings: [
                AVVideoCodecKey: AVVideoCodecType.h264, AVVideoWidthKey: width, AVVideoHeightKey: height,
                AVVideoCompressionPropertiesKey: [AVVideoAverageBitRateKey: 16_000_000, AVVideoExpectedSourceFrameRateKey: 30]
            ])
            input.expectsMediaDataInRealTime = true
            input.transform = CaptureOrientation.videoTransform(videoOrientation, width: width, height: height)
            guard writer.canAdd(input) else { throw NativeFailure.invalid("Camera video format not supported") }
            writer.add(input)
            let adaptor = AVAssetWriterInputPixelBufferAdaptor(assetWriterInput: input, sourcePixelBufferAttributes: nil)
            guard writer.startWriting() else { throw NativeFailure.invalid("Could not create video file") }
            writer.startSession(atSourceTime: CMTime(seconds: presentation, preferredTimescale: 600))
            self.writer = writer
            self.input = input
            self.adaptor = adaptor
        }
        guard writer?.status == .writing else { throw NativeFailure.invalid("Video writing aborted") }
        if input?.isReadyForMoreMediaData == true {
            guard adaptor?.append(frame.capturedImage, withPresentationTime: CMTime(seconds: presentation, preferredTimescale: 600)) == true else {
                throw NativeFailure.invalid("Writing to video frame failed")
            }
            lastEncoded = frame.timestamp
            timeline.encoded(sourceTime: frame.timestamp, presentation: presentation)
        }
    }

    private func finishRecording() {
        guard !finishing else { return }
        guard let writer = writer, let output = output, writer.status == .writing else {
            interrupt("No valid video recorded yet"); return
        }
        if reviewingRoom { closeRoomReview() }
        finishing = true
        recording = false
        input?.markAsFinished()
        let duration = timeline.duration
        let coverage = mode == .object ? guidance.coverage : 0
        let views = mode == .object ? guidance.effectiveViews : indoorGuidance.effectiveViews
        DispatchQueue.main.async {
            self.recordButton.isEnabled = false
            self.recoveryButton.isEnabled = false
            self.roomHUD.nextButton.isEnabled = false
            self.status.text = "Saving video to system album"
            self.status.isHidden = false
        }
        writer.finishWriting {
            guard writer.status == .completed else {
                self.endBackgroundTask()
                self.finish(.failure(NativeFailure.invalid("Failed to save video, local files were not proactively deleted"))); return
            }
            self.queue.async {
                self.pendingSave = (output, duration, coverage, views)
                self.endBackgroundTask()
                self.flushPendingSave()
            }
        }
    }

    private func endBackgroundTask() {
        DispatchQueue.main.async {
            guard self.backgroundTask != .invalid else { return }
            UIApplication.shared.endBackgroundTask(self.backgroundTask)
            self.backgroundTask = .invalid
        }
    }

    private func flushPendingSave() {
        guard applicationActive, let capture = pendingSave else { return }
        pendingSave = nil
        DispatchQueue.main.async {
            PHPhotoLibrary.requestAuthorization(for: .addOnly) { authorization in
                guard authorization == .authorized || authorization == .limited else {
                    self.returnCapture(capture.url, duration: capture.duration, coverage: capture.coverage, views: capture.views, albumError: true)
                    return
                }
                PHPhotoLibrary.shared().performChanges({ PHAssetChangeRequest.creationRequestForAssetFromVideo(atFileURL: capture.url) }) { success, _ in
                    self.returnCapture(capture.url, duration: capture.duration, coverage: capture.coverage, views: capture.views, albumError: !success)
                }
            }
        }
    }

    private func returnCapture(_ output: URL, duration: Double, coverage: Int, views: Int, albumError: Bool) {
        do {
            var result = try NativeFiles.result(output, type: "video/mp4", duration: duration, coverage: coverage, views: views)
            result["guidanceEngine"] = "arkit_native"
            result["guidanceMode"] = mode == .indoorScene ? "indoor_scene" : "object"
            result["videoSource"] = "arkit_camera"
            result["gallerySaved"] = !albumError
            // The capture screen already explains gallerySaved=false. Deliver
            // through the foreground-aware path, rather than presenting an
            // alert if Photos completes after the application became inactive.
            finish(.success(result))
        } catch { finish(.failure(error)) }
    }
}
