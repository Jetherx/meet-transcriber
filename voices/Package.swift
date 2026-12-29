// swift-tools-version: 6.1
import PackageDescription

// Builds `meet-voices` (see build.sh). FluidAudio is pinned to an exact version: a different one could
// change the embeddings, and people's saved voices would stop matching.
let package = Package(
    name: "meet-voices",
    platforms: [.macOS(.v14)],
    dependencies: [
        .package(url: "https://github.com/FluidInference/FluidAudio.git", exact: "0.18.8", traits: ["Diarizer"])
    ],
    targets: [
        .executableTarget(
            name: "meet-voices",
            dependencies: [.product(name: "FluidAudio", package: "FluidAudio")],
            swiftSettings: [.swiftLanguageMode(.v5)]
        )
    ]
)
