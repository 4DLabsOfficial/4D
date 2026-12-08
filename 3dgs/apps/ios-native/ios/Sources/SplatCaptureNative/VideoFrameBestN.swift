import Foundation

/// Single-source port of the pinned Sharp Frames Best-N selection core.
enum VideoFrameBestN {
    static let maximum = 1200
    static let minimumGap = 4 // Three intervening decoded frames.

    static func choose(_ scores: [Double], limit: Int = maximum) -> [Int] {
        let count = scores.count
        guard count > 0, limit > 0, let low = scores.min(), let high = scores.max() else { return [] }
        let quota = min(limit, 1 + (count - 1) / minimumGap)
        let range = high - low
        var selected = [Int]()
        selected.reserveCapacity(quota)
        for slot in 0..<quota {
            let start = slot * count / quota
            let end = (slot + 1) * count / quota - 1
            let feasibleStart = selected.last.map { $0 + minimumGap } ?? 0
            let feasibleEnd = count - 1 - (quota - slot - 1) * minimumGap
            var first = max(start, feasibleStart), last = min(end, feasibleEnd)
            if first > last { (first, last) = (feasibleStart, feasibleEnd) }
            let center = Double(start + end) / 2
            let scale = max(1, Double(end - start + 1) / 2)
            var best = first, bestValue = -Double.infinity
            for frame in first...last {
                let sharpness = range == 0 ? 1 : (scores[frame] - low) / range
                let distribution = max(0, 1 - abs(Double(frame) - center) / scale)
                let value = 0.7 * sharpness + 0.3 * distribution
                if value > bestValue || (value == bestValue && scores[frame] > scores[best]) {
                    best = frame
                    bestValue = value
                }
            }
            selected.append(best)
        }
        return selected
    }

    /// Focus score on an already denoised, tightly packed gray plane. We evaluate
    /// only interior pixels, so tap padding at the edges cannot inflate scores.
    static func focus(_ gray: [UInt8], width: Int, height: Int) -> Double {
        guard width >= 3, height >= 3, gray.count == width * height else { return 0 }
        var sum: Int64 = 0, sumSquared: Int64 = 0, gradient: Int64 = 0
        gray.withUnsafeBufferPointer { p in
            for y in 1..<(height - 1) {
                for x in 1..<(width - 1) {
                    let i = y * width + x
                    let nw = Int(p[i-width-1]), n = Int(p[i-width]), ne = Int(p[i-width+1])
                    let w = Int(p[i-1]), c = Int(p[i]), e = Int(p[i+1])
                    let sw = Int(p[i+width-1]), s = Int(p[i+width]), se = Int(p[i+width+1])
                    let lap = n + s + w + e - 4 * c
                    let gx = ne + 2 * e + se - nw - 2 * w - sw
                    let gy = sw + 2 * s + se - nw - 2 * n - ne
                    sum += Int64(lap)
                    sumSquared += Int64(lap * lap)
                    gradient += Int64(gx * gx + gy * gy)
                }
            }
        }
        let pixels = Double((width - 2) * (height - 2))
        let mean = Double(sum) / pixels
        let variance = max(0, Double(sumSquared) / pixels - mean * mean)
        return expm1(0.5 * log1p(variance) + 0.5 * log1p(Double(gradient) / pixels))
    }
}
