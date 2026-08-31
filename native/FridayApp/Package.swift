// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "FridayApp",
    platforms: [.macOS(.v15)],
    products: [
        .executable(name: "FridayApp", targets: ["FridayApp"]),
        .executable(name: "FridayNativeAcceptance", targets: ["FridayNativeAcceptance"]),
        .executable(name: "FridayVoiceProbe", targets: ["FridayVoiceProbe"]),
        .library(name: "FridayCore", targets: ["FridayCore"]),
        .library(name: "FridayVoice", targets: ["FridayVoice"]),
        .library(name: "FridayRealtime", targets: ["FridayRealtime"]),
        .library(name: "FridayAutomation", targets: ["FridayAutomation"]),
        .library(name: "FridayPersistence", targets: ["FridayPersistence"]),
    ],
    dependencies: [
        .package(
            url: "https://github.com/soniqo/speech-swift.git",
            exact: "0.0.23"
        ),
    ],
    targets: [
        .target(name: "FridayCore"),
        .target(
            name: "FridayVoice",
            dependencies: [
                "FridayCore",
                .product(name: "SpeechWakeWord", package: "speech-swift"),
            ],
            linkerSettings: [
                .linkedFramework("AVFoundation"),
                .linkedFramework("CoreAudio"),
                .linkedFramework("CoreGraphics"),
            ]
        ),
        .target(
            name: "FridayRealtime",
            dependencies: ["FridayCore"]
        ),
        .target(
            name: "FridayAutomation",
            dependencies: ["FridayCore"],
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("ApplicationServices"),
                .linkedFramework("AVFoundation"),
                .linkedFramework("Carbon"),
                .linkedFramework("CoreGraphics"),
                .linkedFramework("ScreenCaptureKit"),
            ]
        ),
        .target(
            name: "FridayPersistence",
            dependencies: ["FridayCore"],
            linkerSettings: [
                .linkedFramework("CryptoKit"),
                .linkedFramework("Security"),
                .linkedLibrary("sqlite3"),
            ]
        ),
        .executableTarget(
            name: "FridayApp",
            dependencies: [
                "FridayCore",
                "FridayVoice",
                "FridayRealtime",
                "FridayAutomation",
                "FridayPersistence",
            ],
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("SwiftUI"),
            ]
        ),
        .executableTarget(
            name: "FridayNativeAcceptance",
            dependencies: ["FridayCore", "FridayAutomation"]
        ),
        .executableTarget(
            name: "FridayVoiceProbe",
            dependencies: ["FridayCore", "FridayVoice"]
        ),
        .testTarget(
            name: "FridayNativeTests",
            dependencies: [
                "FridayCore",
                "FridayVoice",
                "FridayRealtime",
                "FridayAutomation",
                "FridayPersistence",
            ]
        ),
    ]
)
