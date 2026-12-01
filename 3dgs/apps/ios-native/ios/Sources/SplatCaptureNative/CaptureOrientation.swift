import UIKit

public enum CaptureSceneEvents {
    public static let geometryDidChange = Notification.Name("SplatCaptureSceneGeometryDidChange")
}

/// Metadata only: never rotate/resample the camera's pixel buffers.
enum CaptureOrientation {
    /// During full-screen presentation UIKit can report the old scene
    /// orientation after the view has already adopted its landscape size.
    /// Never combine a portrait transform with a landscape viewport (or vice
    /// versa). Preserve the actual left/right direction when it is consistent.
    static func previewOrientation(viewport: CGSize, scene: UIInterfaceOrientation,
                                   preferred: UIInterfaceOrientation) -> UIInterfaceOrientation {
        if viewport.width > viewport.height {
            return scene.isLandscape ? scene : preferred.isLandscape ? preferred : .landscapeRight
        }
        return scene.isPortrait ? scene : preferred.isPortrait ? preferred : .portrait
    }

    static func geometryReady(viewport: CGSize, orientation: UIInterfaceOrientation, indoor: Bool) -> Bool {
        guard viewport.width.isFinite, viewport.height.isFinite,
              viewport.width > 0, viewport.height > 0, viewport.width != viewport.height else { return false }
        if indoor { return viewport.width > viewport.height && orientation.isLandscape }
        return viewport.height > viewport.width && orientation.isPortrait
    }

    static func videoTransform(_ orientation: UIInterfaceOrientation, width: Int, height: Int) -> CGAffineTransform {
        switch orientation {
        case .landscapeRight: return .identity
        case .landscapeLeft: return CGAffineTransform(a: -1, b: 0, c: 0, d: -1, tx: CGFloat(width), ty: CGFloat(height))
        case .portraitUpsideDown: return CGAffineTransform(a: 0, b: -1, c: 1, d: 0, tx: 0, ty: CGFloat(width))
        default: return CGAffineTransform(a: 0, b: 1, c: -1, d: 0, tx: CGFloat(height), ty: 0)
        }
    }
}

enum CaptureStartIssue: String {
    case cameraNotReady, changingOrientation, trackingNotReady

    var message: String {
        switch self {
        case .cameraNotReady: return "The camera is on. Please start filming later."
        case .changingOrientation: return "Switching screen, please start filming later."
        case .trackingNotReady: return "Spatial positioning is being established. Please target texture areas to move slowly."
        }
    }

    static func check(hasFrame: Bool, viewport: CGSize, orientation: UIInterfaceOrientation,
                      indoor: Bool, trackingNormal: Bool) -> CaptureStartIssue? {
        guard hasFrame else { return .cameraNotReady }
        guard CaptureOrientation.geometryReady(viewport: viewport, orientation: orientation, indoor: indoor) else { return .changingOrientation }
        return trackingNormal ? nil : .trackingNotReady
    }
}
