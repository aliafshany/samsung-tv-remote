// Draws the app icon into the .iconset folder given as the first argument.
import AppKit
for (px, name) in [(16, "16x16"), (32, "16x16@2x"), (32, "32x32"), (64, "32x32@2x"), (128, "128x128"), (256, "128x128@2x"), (256, "256x256"), (512, "256x256@2x"), (512, "512x512"), (1024, "512x512@2x")] {
    let rep = NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: px, pixelsHigh: px, bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false, colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0)!
    NSGraphicsContext.current = NSGraphicsContext(bitmapImageRep: rep)
    let s = CGFloat(px) / 1024
    func box(_ x: CGFloat, _ y: CGFloat, _ w: CGFloat, _ h: CGFloat, _ r: CGFloat, _ c: NSColor) {
        c.setFill(); NSBezierPath(roundedRect: NSRect(x: x * s, y: y * s, width: w * s, height: h * s), xRadius: r * s, yRadius: r * s).fill()
    }
    box(100, 100, 824, 824, 185, NSColor(srgbRed: 0.04, green: 0.34, blue: 0.82, alpha: 1))
    box(230, 380, 564, 350, 44, .white)
    box(266, 416, 492, 278, 18, NSColor(srgbRed: 0.07, green: 0.12, blue: 0.24, alpha: 1))
    box(400, 290, 224, 40, 20, .white)
    NSColor.white.setFill()
    let t = NSBezierPath()
    t.move(to: NSPoint(x: 462 * s, y: 475 * s)); t.line(to: NSPoint(x: 462 * s, y: 635 * s)); t.line(to: NSPoint(x: 592 * s, y: 555 * s)); t.close(); t.fill()
    try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1] + "/icon_\(name).png"))
}
