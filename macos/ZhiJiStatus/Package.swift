// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// swift-tools-version: 6.0
import PackageDescription

let package = Package(
    name: "ZhiJiStatus",
    defaultLocalization: "zh-Hans",
    platforms: [.macOS(.v14)],
    products: [
        .library(name: "ZhiJiCore", targets: ["ZhiJiCore"]),
        .executable(name: "ZhiJiStatus", targets: ["ZhiJiStatus"]),
    ],
    targets: [
        .target(
            name: "ZhiJiCore",
            path: "Sources/ZhiJiCore"
        ),
        .executableTarget(
            name: "ZhiJiStatus",
            dependencies: ["ZhiJiCore"],
            path: "Sources/ZhiJiStatus"
        ),
        .testTarget(
            name: "ZhiJiCoreTests",
            dependencies: ["ZhiJiCore"],
            path: "Tests/ZhiJiCoreTests"
        ),
    ]
)
