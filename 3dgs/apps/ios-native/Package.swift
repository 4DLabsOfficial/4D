// swift-tools-version: 5.9
import PackageDescription
import Foundation

let mediaPath = "VendorCanonicalMedia/CanonicalMediaKit.xcframework"
let mediaURL = URL(fileURLWithPath: #filePath).deletingLastPathComponent().appendingPathComponent(mediaPath)
let hasCanonicalMedia = FileManager.default.fileExists(atPath: mediaURL.path)
let canonicalDependency: [Target.Dependency] = hasCanonicalMedia ? ["CanonicalMediaKit"] : []
let canonicalTargets: [Target] = hasCanonicalMedia ? [.binaryTarget(name: "CanonicalMediaKit", path: mediaPath)] : []

let package = Package(
    name: "SplatCaptureNative",
    platforms: [.iOS(.v15)],
    products: [.library(name: "SplatCaptureNative", targets: ["SplatCaptureNative"])],
    dependencies: [
        .package(url: "https://github.com/ionic-team/capacitor-swift-pm.git", exact: "8.5.2"),
        .package(url: "https://github.com/weichsel/ZIPFoundation.git", exact: "0.9.20")
    ],
    targets: [
        .target(name: "SplatCaptureNative", dependencies: [
            .product(name: "Capacitor", package: "capacitor-swift-pm"),
            .product(name: "Cordova", package: "capacitor-swift-pm"),
            .product(name: "ZIPFoundation", package: "ZIPFoundation")
        ] + canonicalDependency, path: "ios/Sources/SplatCaptureNative", resources: [.process("PrivacyInfo.xcprivacy"), .copy("RoomDepth")]),
        .testTarget(name: "SplatCaptureNativeTests", dependencies: ["SplatCaptureNative"], path: "ios/Tests")
    ] + canonicalTargets
)
