import UIKit
import SceneKit
import simd

/// Packed immutable vertex buffers. Prepared off the UI queue, reused by
/// SceneKit on camera gestures without cloning the million-point cloud.
struct RoomReviewPointData {
    let count: Int
    let center: SIMD3<Float>
    let radius: Float
    let route: [SIMD3<Float>]
    private let positions: Data
    private let colors: Data
    private let coverage: Data?
    private let indices: Data

    init(count: Int, route: [SIMD3<Float>] = [], supported: ((Int) -> Bool)? = nil,
         sample: (Int) -> RoomPreviewSample) {
        precondition(count > 0)
        self.count = count; self.route = route
        var p = Data(count: count * 12), rgb = Data(count: count * 16)
        var flags = Data(count: supported == nil ? 0 : count * 16)
        var index = Data(count: count * 4)
        var lower = SIMD3<Float>(repeating: .infinity)
        var upper = SIMD3<Float>(repeating: -.infinity)
        p.withUnsafeMutableBytes { (pos: UnsafeMutableRawBufferPointer) in
            rgb.withUnsafeMutableBytes { (colored: UnsafeMutableRawBufferPointer) in
                flags.withUnsafeMutableBytes { (shaded: UnsafeMutableRawBufferPointer) in
                    index.withUnsafeMutableBytes { (ind: UnsafeMutableRawBufferPointer) in
                        let xyz = pos.bindMemory(to: Float.self)
                        let rgba = colored.bindMemory(to: SIMD4<Float>.self)
                        let heat = shaded.bindMemory(to: SIMD4<Float>.self)
                        let draw = ind.bindMemory(to: UInt32.self)
                        for i in 0..<count {
                            let point = sample(i), v = point.position
                            xyz[3 * i] = v.x; xyz[3 * i + 1] = v.y; xyz[3 * i + 2] = v.z
                            rgba[i] = point.color; draw[i] = UInt32(i)
                            if let supported {
                                heat[i] = supported(i) ? SIMD4(0.32, 0.88, 0.65, 1) : SIMD4(1, 0.70, 0.25, 1)
                            }
                            lower = simd_min(lower, v); upper = simd_max(upper, v)
                        }
                    }
                }
            }
        }
        positions = p; colors = rgb; coverage = supported == nil ? nil : flags; indices = index
        center = (lower + upper) / 2
        radius = max(0.8, simd_length(upper - lower) / 2)
    }

    func geometry(coverageMode: Bool) -> SCNGeometry {
        let positionSource = SCNGeometrySource(data: positions, semantic: .vertex, vectorCount: count,
            usesFloatComponents: true, componentsPerVector: 3, bytesPerComponent: 4,
            dataOffset: 0, dataStride: 12)
        let colorSource = SCNGeometrySource(data: coverageMode ? (coverage ?? colors) : colors,
            semantic: .color, vectorCount: count, usesFloatComponents: true, componentsPerVector: 4,
            bytesPerComponent: 4, dataOffset: 0, dataStride: 16)
        let element = SCNGeometryElement(data: indices, primitiveType: .point, primitiveCount: count, bytesPerIndex: 4)
        element.pointSize = 2.5; element.minimumPointScreenSpaceRadius = 1; element.maximumPointScreenSpaceRadius = 3
        let result = SCNGeometry(sources: [positionSource, colorSource], elements: [element])
        let material = SCNMaterial()
        material.lightingModel = .constant; material.diffuse.contents = UIColor.white
        result.materials = [material]
        return result
    }
}

final class RoomScanReviewView: UIView {
    var onContinue: (() -> Void)?
    var onUseVideo: (() -> Void)?
    var onDiscard: (() -> Void)?
    private let view3D = SCNView()
    private let cloud = SCNNode()
    private let route = SCNNode()
    private let camera = SCNNode()
    private let detail = UILabel()
    private let mode = UIButton(type: .system)
    private let path = UIButton(type: .system)
    private let reset = UIButton(type: .system)
    private let hint = UILabel()
    private let progress = UIActivityIndicatorView(style: .medium)
    private var data: RoomReviewPointData?
    private var showCoverage = false

    init() {
        super.init(frame: .zero)
        backgroundColor = UIColor(red: 0.07, green: 0.10, blue: 0.12, alpha: 1)
        let title = UILabel(); title.text = "Film Area Preview"
        title.textColor = .white; title.font = .systemFont(ofSize: 19, weight: .semibold)
        detail.text = "Cleaning up the machine."; detail.textColor = .lightGray; detail.font = .systemFont(ofSize: 12)
        let labels = UIStackView(arrangedSubviews: [title, detail]); labels.axis = .vertical; labels.spacing = 2
        configure(mode, "Coverage", #selector(toggleCoverage))
        configure(path, "Hide Tracks", #selector(togglePath))
        configure(reset, "Reset Perspective", #selector(resetCamera))
        let spacer = UIView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let header = UIStackView(arrangedSubviews: [labels, spacer, mode, path, reset])
        header.alignment = .center; header.spacing = 8
        let scene = SCNScene()
        scene.rootNode.addChildNode(cloud); scene.rootNode.addChildNode(route); scene.rootNode.addChildNode(camera)
        let optics = SCNCamera(); optics.zNear = 0.01; optics.zFar = 700
        optics.usesOrthographicProjection = true; camera.camera = optics
        view3D.scene = scene; view3D.pointOfView = camera
        view3D.backgroundColor = .black; view3D.allowsCameraControl = false
        view3D.isPlaying = false
        hint.text = "Generating preview. Video paused."
        hint.font = .systemFont(ofSize: 12); hint.textColor = .lightGray
        hint.textAlignment = .center; hint.numberOfLines = 2
        let discard = UIButton(type: .system), more = UIButton(type: .system), done = UIButton(type: .system)
        configure(discard, "Give up the camera.", #selector(discardTapped)); discard.tintColor = .systemRed
        configure(more, "Keep cleaning up.", #selector(continueTapped))
        configure(done, "Use video", #selector(useVideoTapped), prominent: true)
        let buttons = UIStackView(arrangedSubviews: [discard, UIView(), more, done])
        buttons.spacing = 8; buttons.alignment = .center
        let stack = UIStackView(arrangedSubviews: [header, view3D, hint, buttons])
        stack.axis = .vertical; stack.spacing = 5
        stack.translatesAutoresizingMaskIntoConstraints = false; addSubview(stack)
        progress.color = .white; progress.translatesAutoresizingMaskIntoConstraints = false
        view3D.addSubview(progress); progress.startAnimating()
        let guide = safeAreaLayoutGuide
        NSLayoutConstraint.activate([
            stack.leadingAnchor.constraint(equalTo: guide.leadingAnchor, constant: 12),
            stack.trailingAnchor.constraint(equalTo: guide.trailingAnchor, constant: -12),
            stack.topAnchor.constraint(equalTo: guide.topAnchor, constant: 4),
            stack.bottomAnchor.constraint(equalTo: guide.bottomAnchor, constant: -5),
            progress.centerYAnchor.constraint(equalTo: view3D.centerYAnchor),
            progress.centerXAnchor.constraint(equalTo: view3D.centerXAnchor),
        ])
        for button in [mode, path, reset] { button.isHidden = true }
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) has not been implemented") }

    private func configure(_ button: UIButton, _ title: String, _ action: Selector, prominent: Bool = false) {
        var c: UIButton.Configuration = prominent ? .filled() : .tinted()
        c.title = title; c.buttonSize = .small; c.cornerStyle = .medium
        button.configuration = c
        button.addTarget(self, action: action, for: .touchUpInside)
        button.accessibilityIdentifier = "room-review-" + String(describing: action)
        button.heightAnchor.constraint(greaterThanOrEqualToConstant: 36).isActive = true
    }

    func setData(_ data: RoomReviewPointData?) {
        progress.stopAnimating(); self.data = data
        guard let data else {
            detail.text = "There’s no cloud to show."
            hint.text = "Still able to refill or use recorded videos"
            return
        }
        detail.text = "Synchronising folder · \(data.count.formatted()) Points · Non-final model"
        cloud.geometry = data.geometry(coverageMode: false)
        mode.isHidden = false; reset.isHidden = false
        if !data.route.isEmpty {
            let vertices = data.route.map { SCNVector3($0.x, $0.y, $0.z) }
            let element = SCNGeometryElement(indices: vertices.indices.map(UInt32.init), primitiveType: .line)
            route.geometry = SCNGeometry(sources: [SCNGeometrySource(vertices: vertices)], elements: [element])
            let material = SCNMaterial(); material.lightingModel = .constant
            material.diffuse.contents = UIColor.cyan; material.readsFromDepthBuffer = false
            route.geometry?.materials = [material]; path.isHidden = false
        }
        view3D.allowsCameraControl = true
        resetCamera()
        hint.text = "Drag rotation · Double-finger scaling · Preview does not represent the final reconstruction range"
    }

    @objc private func toggleCoverage() {
        guard let data else { return }
        showCoverage.toggle()
        cloud.geometry = data.geometry(coverageMode: showCoverage)
        mode.configuration?.title = showCoverage ? "Real Color" : "Coverage"
        hint.text = showCoverage ? "Green: Sweeping from different angles · Yellow: Insufficient observation · Blank: Not confirmed" : "Drag rotation · Double-finger scaling"
        view3D.setNeedsDisplay()
    }
    @objc private func togglePath() {
        route.isHidden.toggle()
        path.configuration?.title = route.isHidden ? "Show tracks" : "Hide Tracks"
        view3D.setNeedsDisplay()
    }
    @objc private func resetCamera() {
        guard let data else { return }
        let r = data.radius
        camera.camera?.orthographicScale = Double(r * 1.25)
        camera.simdPosition = data.center + SIMD3(1.4, 2.1, 2.0) * r
        camera.simdLook(at: data.center)
        view3D.pointOfView = camera
        view3D.defaultCameraController.target = SCNVector3(data.center.x, data.center.y, data.center.z)
        view3D.setNeedsDisplay()
    }
    @objc private func continueTapped() { onContinue?() }
    @objc private func useVideoTapped() { onUseVideo?() }
    @objc private func discardTapped() { onDiscard?() }
}
