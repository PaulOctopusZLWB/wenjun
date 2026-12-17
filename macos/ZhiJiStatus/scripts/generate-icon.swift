#!/usr/bin/env swift
// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
import AppKit
import Foundation

guard CommandLine.arguments.count >= 2 else {
    fputs("Usage: generate-icon.swift <output-iconset-dir>\n", stderr)
    exit(1)
}

let iconsetURL = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
try FileManager.default.createDirectory(at: iconsetURL, withIntermediateDirectories: true)

/// Draw the canonical WenJun (闻君) "松烟闻印" icon on a 64x64 design grid:
/// Matte Deep Celadon squircle + Warm Ivory architectural 门 (Gate) + 3 acoustic voiceprint bars + Seal Vermilion chop.
func drawIcon(pixelSize: Int) -> Data {
    let size = CGFloat(pixelSize)
    let scale = size / 64.0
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

    // Convert top-down 64x64 SVG coordinates into bottom-up CoreGraphics coordinates.
    func svgRect(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat) -> CGRect {
        CGRect(x: x * scale, y: (64.0 - (y + h)) * scale, width: w * scale, height: h * scale)
    }

    func fillRoundedRect(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ rx: CGFloat, color: CGColor) {
        let r = svgRect(x, y, w, h)
        let rad = rx * scale
        let path = CGPath(roundedRect: r, cornerWidth: rad, cornerHeight: rad, transform: nil)
        ctx.setFillColor(color)
        ctx.addPath(path)
        ctx.fillPath()
    }

    let colorSpace = CGColorSpaceCreateDeviceRGB()
    let ivory = CGColor(red: 250.0 / 255.0, green: 248.0 / 255.0, blue: 243.0 / 255.0, alpha: 1.0)
    let ivorySoft = CGColor(red: 250.0 / 255.0, green: 248.0 / 255.0, blue: 243.0 / 255.0, alpha: 0.92)
    let vermilion = CGColor(red: 212.0 / 255.0, green: 76.0 / 255.0, blue: 56.0 / 255.0, alpha: 1.0)

    // Matte Deep Celadon squircle backdrop
    let tileRect = svgRect(2.0, 2.0, 60.0, 60.0)
    let tileRadius = 14.0 * scale
    let rounded = CGPath(roundedRect: tileRect, cornerWidth: tileRadius, cornerHeight: tileRadius, transform: nil)

    ctx.saveGState()
    ctx.addPath(rounded)
    ctx.clip()
    let bgColors = [
        CGColor(red: 53.0 / 255.0, green: 105.0 / 255.0, blue: 89.0 / 255.0, alpha: 1.0),
        CGColor(red: 35.0 / 255.0, green: 72.0 / 255.0, blue: 60.0 / 255.0, alpha: 1.0),
    ] as CFArray
    if let grad = CGGradient(colorsSpace: colorSpace, colors: bgColors, locations: [0.0, 1.0]) {
        ctx.drawLinearGradient(
            grad,
            start: CGPoint(x: 10.0 * scale, y: 60.0 * scale),
            end: CGPoint(x: 54.0 * scale, y: 4.0 * scale),
            options: [.drawsBeforeStartLocation, .drawsAfterEndLocation]
        )
    }
    ctx.restoreGState()

    // Subtle ivory hairline inner frame
    let innerRect = svgRect(3.0, 3.0, 58.0, 58.0)
    let innerPath = CGPath(roundedRect: innerRect, cornerWidth: 13.0 * scale, cornerHeight: 13.0 * scale, transform: nil)
    ctx.addPath(innerPath)
    ctx.setStrokeColor(CGColor(red: 250.0 / 255.0, green: 248.0 / 255.0, blue: 243.0 / 255.0, alpha: 0.14))
    ctx.setLineWidth(max(1.0, 1.0 * scale))
    ctx.strokePath()

    // Architectural 门 (Gate): slanted top-left dot
    ctx.saveGState()
    let dotCx = 18.1 * scale
    let dotCy = (64.0 - 16.15) * scale
    ctx.translateBy(x: dotCx, y: dotCy)
    ctx.rotate(by: -42.0 * .pi / 180.0)
    let dotLocal = CGRect(x: -4.3 * scale, y: -1.95 * scale, width: 8.6 * scale, height: 3.9 * scale)
    let dotPath = CGPath(roundedRect: dotLocal, cornerWidth: 1.2 * scale, cornerHeight: 1.2 * scale, transform: nil)
    ctx.setFillColor(ivory)
    ctx.addPath(dotPath)
    ctx.fillPath()
    ctx.restoreGState()

    // Left pillar
    fillRoundedRect(15.0, 22.8, 3.9, 27.4, 1.1, color: ivory)

    // Top lintel + right pillar (┐)
    fillRoundedRect(24.5, 15.2, 24.5, 3.9, 1.1, color: ivory)
    fillRoundedRect(45.1, 15.2, 3.9, 27.3, 1.1, color: ivory)

    // Inner Acoustic Voiceprint (3 rhythmic voice bars = 闻)
    fillRoundedRect(25.0, 31.2, 3.5, 12.8, 1.75, color: ivorySoft)
    fillRoundedRect(31.3, 24.6, 3.7, 23.4, 1.85, color: ivory)
    fillRoundedRect(37.8, 29.0, 3.5, 16.4, 1.75, color: ivorySoft)

    // Signature Seal Vermilion square chop anchoring the right pillar baseline
    fillRoundedRect(44.4, 45.0, 5.2, 5.2, 1.2, color: vermilion)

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
