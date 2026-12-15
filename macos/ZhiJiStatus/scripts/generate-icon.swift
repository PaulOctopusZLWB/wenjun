// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
#!/usr/bin/env swift
import AppKit
import Foundation

guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: generate-icon.swift <output-iconset-dir>\n", stderr)
    exit(1)
}

let iconsetURL = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: iconsetURL, withIntermediateDirectories: true)

func drawIcon(pixelSize: Int) -> Data {
    let size = CGFloat(pixelSize)
    guard let rep = NSBitmapImageRep(
        bitmapDataPlanes: nil,
        pixelsWide: pixelSize,
        pixelsHigh: pixelSize,
        bitsPerSample: 8,
        samplesPerPixel: 4,
        hasAlpha: true,
        isPlanar: false,
        colorSpaceName: .deviceRGB,
        bytesPerRow: 0,
        bitsPerPixel: 0
    ) else {
        fatalError("Failed to allocate bitmap")
    }
    rep.size = NSSize(width: size, height: size)

    NSGraphicsContext.saveGraphicsState()
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    guard let ctx = NSGraphicsContext.current?.cgContext else {
        fatalError("No CGContext")
    }

    ctx.setAllowsAntialiasing(true)
    ctx.setShouldAntialias(true)

    let inset = size * 0.08
    let rect = CGRect(x: inset, y: inset, width: size - inset * 2, height: size - inset * 2)
    let cornerRadius = rect.width * 0.225
    let rounded = CGPath(roundedRect: rect, cornerWidth: cornerRadius, cornerHeight: cornerRadius, transform: nil)

    // Deep obsidian squircle backdrop
    ctx.saveGState()
    ctx.addPath(rounded)
    ctx.clip()
    let bgColors = [
        CGColor(red: 0.09, green: 0.12, blue: 0.18, alpha: 1.0),
        CGColor(red: 0.04, green: 0.05, blue: 0.09, alpha: 1.0),
    ] as CFArray
    let colorSpace = CGColorSpaceCreateDeviceRGB()
    if let grad = CGGradient(colorsSpace: colorSpace, colors: bgColors, locations: [0.0, 1.0]) {
        ctx.drawLinearGradient(
            grad,
            start: CGPoint(x: size * 0.5, y: size),
            end: CGPoint(x: size * 0.5, y: 0),
            options: []
        )
    }

    // Soft radial ambient glow behind the ring
    let center = CGPoint(x: size * 0.5, y: size * 0.5)
    let glowColors = [
        CGColor(red: 0.16, green: 0.74, blue: 0.96, alpha: 0.28),
        CGColor(red: 0.42, green: 0.34, blue: 0.96, alpha: 0.10),
        CGColor(red: 0.0, green: 0.0, blue: 0.0, alpha: 0.0),
    ] as CFArray
    if let radial = CGGradient(colorsSpace: colorSpace, colors: glowColors, locations: [0.0, 0.55, 1.0]) {
        ctx.drawRadialGradient(
            radial,
            startCenter: center,
            startRadius: size * 0.04,
            endCenter: center,
            endRadius: size * 0.46,
            options: []
        )
    }
    ctx.restoreGState()

    // Crisp hairline border
    ctx.addPath(rounded)
    ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.16))
    ctx.setLineWidth(max(1.0, size * 0.012))
    ctx.strokePath()

    // 28 segmented glowing LED ticks (matching the HUD dial)
    let segments = 28
    let litSegments = 22
    let ringRadius = size * 0.295
    let tickLength = size * 0.072
    let tickWidth = max(1.2, size * 0.022)
    ctx.setLineCap(.round)
    ctx.setLineWidth(tickWidth)

    for i in 0..<segments {
        let frac = CGFloat(i) / CGFloat(segments)
        let angle = (.pi / 2.0) - frac * 2.0 * .pi
        let innerR = ringRadius - tickLength * 0.5
        let outerR = ringRadius + tickLength * 0.5
        let p1 = CGPoint(x: center.x + cos(angle) * innerR, y: center.y + sin(angle) * innerR)
        let p2 = CGPoint(x: center.x + cos(angle) * outerR, y: center.y + sin(angle) * outerR)

        if i < litSegments {
            let t = CGFloat(i) / CGFloat(max(1, litSegments - 1))
            let r = 0.14 + (0.58 - 0.14) * t
            let g = 0.84 + (0.42 - 0.84) * t
            let b = 0.94 + (0.98 - 0.94) * t
            ctx.setStrokeColor(CGColor(red: r, green: g, blue: b, alpha: 0.96))
        } else {
            ctx.setStrokeColor(CGColor(red: 1, green: 1, blue: 1, alpha: 0.16))
        }
        ctx.beginPath()
        ctx.move(to: p1)
        ctx.addLine(to: p2)
        ctx.strokePath()
    }

    // Center minimalist 5-bar audio waveform glyph
    let barHeights: [CGFloat] = [0.10, 0.20, 0.28, 0.18, 0.11]
    let barWidth = max(1.4, size * 0.036)
    let barSpacing = size * 0.064
    let startX = center.x - CGFloat(barHeights.count - 1) * barSpacing * 0.5
    ctx.setFillColor(CGColor(red: 0.96, green: 0.98, blue: 1.0, alpha: 0.96))
    for (idx, hFrac) in barHeights.enumerated() {
        let h = size * hFrac
        let x = startX + CGFloat(idx) * barSpacing - barWidth * 0.5
        let y = center.y - h * 0.5
        let barRect = CGRect(x: x, y: y, width: barWidth, height: h)
        let barPath = CGPath(roundedRect: barRect, cornerWidth: barWidth * 0.5, cornerHeight: barWidth * 0.5, transform: nil)
        ctx.addPath(barPath)
        ctx.fillPath()
    }

    NSGraphicsContext.restoreGraphicsState()
    guard let png = rep.representation(using: .png, properties: [:]) else {
        fatalError("Failed to encode PNG")
    }
    return png
}

let specs: [(String, Int)] = [
    ("icon_16x16.png", 16),
    ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32),
    ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128),
    ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256),
    ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512),
    ("icon_512x512@2x.png", 1024),
]

for (filename, px) in specs {
    let data = drawIcon(pixelSize: px)
    try data.write(to: iconsetURL.appendingPathComponent(filename))
}
