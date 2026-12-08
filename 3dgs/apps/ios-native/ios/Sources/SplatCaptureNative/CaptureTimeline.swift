import Foundation

/// All reasons must clear before capture resumes; confirmation and a camera
/// interruption may overlap. Only timestamps change, never camera pixel data.
struct CaptureTimeline {
    enum PauseReason: Hashable { case confirmation, review, interruption, inactive }
    private(set) var reasons = Set<PauseReason>()
    private var pausedAt: Double?
    private var excluded: Double = 0
    private var firstPresentation: Double?
    private(set) var lastPresentation: Double?
    private(set) var latestSource: Double = 0

    var isPaused: Bool { !reasons.isEmpty }
    var duration: Double { max(0, (lastPresentation ?? 0) - (firstPresentation ?? lastPresentation ?? 0)) }

    mutating func observeSource(_ time: Double) {
        if time.isFinite { latestSource = max(latestSource, time) }
    }

    mutating func pause(_ reason: PauseReason) {
        if reasons.isEmpty { pausedAt = latestSource }
        reasons.insert(reason)
    }

    mutating func resume(_ reason: PauseReason, at sourceTime: Double) {
        guard sourceTime.isFinite else { return }
        observeSource(sourceTime)
        reasons.remove(reason)
        if reasons.isEmpty, let pausedAt {
            excluded += max(0, sourceTime - pausedAt)
            self.pausedAt = nil
        }
    }

    func presentation(for sourceTime: Double) -> Double? {
        guard !isPaused, sourceTime.isFinite else { return nil }
        let result = sourceTime - excluded
        guard lastPresentation == nil || result > lastPresentation! + 0.000_001 else { return nil }
        return result
    }

    mutating func encoded(sourceTime: Double, presentation: Double) {
        observeSource(sourceTime)
        if firstPresentation == nil { firstPresentation = presentation }
        lastPresentation = presentation
    }
}
