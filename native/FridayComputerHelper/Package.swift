// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "FridayComputerHelper",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "FridayComputerHelper", targets: ["FridayComputerHelper"])
    ],
    dependencies: [
        .package(
            url: "https://github.com/actuallyepic/background-computer-use.git",
            revision: "52116acfe0f2f57174f5e0166881abe944cb6eeb"
        )
    ],
    targets: [
        .executableTarget(
            name: "FridayComputerHelper",
            dependencies: [
                .product(
                    name: "BackgroundComputerUseKit",
                    package: "background-computer-use"
                )
            ],
            linkerSettings: [
                .linkedFramework("AppKit"),
                .linkedFramework("ApplicationServices"),
                .linkedFramework("CoreGraphics"),
                .linkedFramework("ScreenCaptureKit"),
            ]
        )
    ]
)
