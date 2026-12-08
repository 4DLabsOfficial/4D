import AppKit
import Foundation

guard CommandLine.arguments.count == 2,
      let data = try? Data(contentsOf: URL(fileURLWithPath: CommandLine.arguments[1])),
      let bitmap = NSBitmapImageRep(data: data) else {
    fputs("Cannot read simulator screenshot\n", stderr)
    exit(1)
}

// Sample the app content, excluding the status bar and home indicator. This is
// a white/solid-screen smoke check, not a replacement for visual or device QA.
var colors = Set<Int>()
var nonWhite = 0
for row in 0..<40 {
    for column in 0..<24 {
        let x = Int(Double(bitmap.pixelsWide) * (0.05 + 0.9 * (Double(column) + 0.5) / 24))
        let y = Int(Double(bitmap.pixelsHigh) * (0.1 + 0.8 * (Double(row) + 0.5) / 40))
        guard let color = bitmap.colorAt(x: x, y: y)?.usingColorSpace(.deviceRGB) else { continue }
        let r = color.redComponent
        let g = color.greenComponent
        let b = color.blueComponent
        colors.insert(Int(r * 15) * 256 + Int(g * 15) * 16 + Int(b * 15))
        if min(r, g, b) < 0.95 { nonWhite += 1 }
    }
}
guard colors.count >= 6, nonWhite >= 30 else {
    fputs("Simulator app content is blank or solid: \(CommandLine.arguments[1]) (colors=\(colors.count), nonWhite=\(nonWhite))\n", stderr)
    exit(1)
}
print("Simulator screen content PASS: \(CommandLine.arguments[1]) (colors=\(colors.count), nonWhite=\(nonWhite))")
