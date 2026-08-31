// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "ComputerUseFixture",
    platforms: [.macOS(.v14)],
    products: [
        .executable(name: "ComputerUseFixture", targets: ["ComputerUseFixture"])
    ],
    targets: [
        .executableTarget(
            name: "ComputerUseFixture",
            linkerSettings: [.linkedFramework("AppKit")]
        )
    ]
)
