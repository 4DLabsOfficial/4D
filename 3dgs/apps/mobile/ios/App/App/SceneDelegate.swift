import UIKit
import Capacitor
import SplatCaptureNative

class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?

    func scene(_ scene: UIScene, willConnectTo session: UISceneSession, options connectionOptions: UIScene.ConnectionOptions) {
        guard let windowScene = scene as? UIWindowScene else { return }

        window = UIWindow(windowScene: windowScene)
        window?.rootViewController = CloudBridgeViewController()
        window?.makeKeyAndVisible()

        SceneDelegateProxy.shared.scene(scene, willConnectTo: session, options: connectionOptions)
    }

    func scene(_ scene: UIScene, openURLContexts URLContexts: Set<UIOpenURLContext>) {
        SceneDelegateProxy.shared.scene(scene, openURLContexts: URLContexts)
    }

    func scene(_ scene: UIScene, continue userActivity: NSUserActivity) {
        SceneDelegateProxy.shared.scene(scene, continue: userActivity)
    }

    @available(iOS 26.0, *)
    func windowScene(_ windowScene: UIWindowScene, didUpdateEffectiveGeometry previousEffectiveGeometry: UIWindowScene.Geometry) {
        NotificationCenter.default.post(name: CaptureSceneEvents.geometryDidChange, object: windowScene)
    }

    func windowScene(_ windowScene: UIWindowScene, didUpdate previousCoordinateSpace: UICoordinateSpace,
                     interfaceOrientation previousInterfaceOrientation: UIInterfaceOrientation,
                     traitCollection previousTraitCollection: UITraitCollection) {
        if #available(iOS 26.0, *) { return }
        NotificationCenter.default.post(name: CaptureSceneEvents.geometryDidChange, object: windowScene)
    }
}

private final class CloudBridgeViewController: CAPBridgeViewController {
    // The web UI stays portrait; full-screen room capture requests landscape.
    override var supportedInterfaceOrientations: UIInterfaceOrientationMask { .portrait }
    override var preferredInterfaceOrientationForPresentation: UIInterfaceOrientation { .portrait }

    #if DEBUG
    override func viewDidAppear(_ animated: Bool) {
        super.viewDidAppear(animated)
        // Only geometry is collected: no DOM text, account details, or storage.
        // This lets device validation detect a zoomed/cropped visual viewport.
        DispatchQueue.main.asyncAfter(deadline: .now() + 1) { [weak self] in
            self?.recordViewportGeometry()
        }
    }

    private func recordViewportGeometry() {
        let script = """
        JSON.stringify({width: innerWidth, height: innerHeight,
          clientWidth: document.documentElement.clientWidth,
          scrollWidth: document.documentElement.scrollWidth,
          visualWidth: visualViewport.width, visualHeight: visualViewport.height,
          scale: visualViewport.scale,
          controls: [...document.querySelectorAll('.topbar, .capture-hero, .action-button, .bottom-nav')].map(el => {
            const r = el.getBoundingClientRect();
            return {kind: el.className, left: r.left, right: r.right, top: r.top, bottom: r.bottom};
          })})
        """
        webView?.evaluateJavaScript(script) { [weak self] result, _ in
            guard let self, let text = result as? String,
                  let data = text.data(using: .utf8),
                  var report = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let cache = FileManager.default.urls(for: .cachesDirectory, in: .userDomainMask).first else { return }
            report["nativeWidth"] = self.view.bounds.width
            report["nativeHeight"] = self.view.bounds.height
            report["safeTop"] = self.view.safeAreaInsets.top
            report["safeBottom"] = self.view.safeAreaInsets.bottom
            if let encoded = try? JSONSerialization.data(withJSONObject: report, options: [.sortedKeys]) {
                try? encoded.write(to: cache.appendingPathComponent("ios-viewport.json"), options: .atomic)
            }
        }
    }
    #endif
}
