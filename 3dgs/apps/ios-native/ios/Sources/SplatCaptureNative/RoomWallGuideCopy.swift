import Foundation

/// English equivalents of the prompts in the reference walkthrough.
enum RoomWallGuideCopy: String {
    case panorama, coverage, detail, panHint, position, positioned, tilt, shift, repeatWalls, detailHint, next, finish

    var text: String {
        switch self {
        case .panorama: return "Pan in place"
        case .coverage: return "Wide-area coverage"
        case .detail: return "Detail pass"
        case .panHint: return "Pan in place. Touch each ring in order."
        case .position: return "Step back slowly until your back is near a wall."
        case .positioned: return "In position"
        case .tilt: return "Tilt the phone up and down to capture the space opposite you."
        case .shift: return "Move sideways a short distance."
        case .repeatWalls: return "Repeat to cover all the walls."
        case .detailHint: return "Do not get too close. Stay at least 50 cm from the object."
        case .next: return "Next (%d/3)"
        case .finish: return "Finish (3/3)"
        }
    }
    static func title(_ phase: RoomCapturePhase) -> String {
        switch phase { case .panorama: return panorama.text; case .detail: return detail.text; default: return coverage.text }
    }
    static var help: String {
        [panorama, panHint, coverage, position, tilt, shift, repeatWalls, detail, detailHint].map(\.text).joined(separator: "\n\n")
    }
}
