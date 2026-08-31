// swift-tools-version: 6.2
import PackageDescription

let package = Package(
    name: "FridaySwiftUIFixture",
    platforms: [.macOS(.v15)],
    products: [
        .executable(name: "FridaySwiftUIFixture", targets: ["FridaySwiftUIFixture"]),
    ],
    targets: [
        .executableTarget(name: "FridaySwiftUIFixture"),
    ]
)
