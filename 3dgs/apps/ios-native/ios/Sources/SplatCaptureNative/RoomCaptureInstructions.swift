import Foundation

/// User-facing copy for the standard five-pass guide.
enum RoomCaptureInstructions {
    static let preparation = "Hold the phone in landscape at chest height. Keep the lens level before you start."
    static let hints = [
        "Turn slowly in place. Align the center ball with each ring.",
        "Keep the phone level at chest height and walk slowly along the room perimeter.",
        "Raise the phone to eye level and point down about 45 degrees.",
        "Lower the phone near knee height and point up about 45 degrees.",
        "Capture missed details from another position. Include areas you have already scanned.",
    ]
    static let details = [
        "Hold the phone in landscape and turn slowly in place. Align the solid ball with each ring. This overview does not replace translated views.",
        "Walk slowly along the perimeter at chest height, facing into the room. Keep furniture, door frames, and corners in view so adjacent frames overlap.",
        "Follow a safe path at eye level, pointing down about 45 degrees. Keep furniture and corners in view rather than pointing straight at the floor.",
        "Hold the phone near knee height, or higher if needed for safety. Point up about 45 degrees and include furniture or door frames, not just the ceiling.",
        "Move to a different position or height to capture occlusions, doorways, and missed details. Start with familiar views and move gradually into the missing area.",
    ]
    static let quality = "Clean the lens, keep lighting stable, and use the same lens and zoom. Move slowly and keep visible details in frame."
    static let rooms = "For multiple rooms, capture each room before moving through a doorway. Capture the door frame and nearby areas from both sides."
    static let coverage = "The rings and live preview are guides and do not prove complete surface coverage."
    static var helpText: String {
        let steps = RoomCapturePhase.allCases.map {
            "\($0.rawValue + 1). \($0.title): \(details[$0.rawValue])"
        }.joined(separator: "\n\n")
        return preparation + "\n\n" + steps + "\n\n" + quality + "\n\n" + rooms + "\n\n" + coverage
    }
}
