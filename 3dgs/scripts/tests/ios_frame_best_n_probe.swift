import Foundation

@main struct IOSFrameBestNProbe {
    struct Fixture: Decodable {
        let label: String
        let scores: [Double]
        let expected: [Int]
    }

    static func main() throws {
        let fixtures = try JSONDecoder().decode([Fixture].self, from: FileHandle.standardInput.readDataToEndOfFile())
        precondition(!fixtures.isEmpty)
        for fixture in fixtures {
            let actual = VideoFrameBestN.choose(fixture.scores)
            precondition(actual == fixture.expected, "Best-N mismatch: \(fixture.label)")
            precondition(actual.count <= 1200)
            precondition(zip(actual, actual.dropFirst()).allSatisfy { $1 - $0 >= 4 })
        }
        let flat = [UInt8](repeating: 127, count: 64)
        let edge = (0..<64).map { UInt8($0 % 8 < 4 ? 0 : 255) }
        precondition(VideoFrameBestN.focus(flat, width: 8, height: 8) == 0)
        precondition(VideoFrameBestN.focus(edge, width: 8, height: 8) > 0)
        print("\(fixtures.count) Sharp Frames index parity vectors and 2 focus checks passed")
    }
}
