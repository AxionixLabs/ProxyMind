import XCTest
@testable import DesktopSidecar

final class PointerMotionTests: XCTestCase {
    func testDeadlinesStayAnchoredWithVariableWorkPerFrame() throws {
        let motion = PointerMotion(milliseconds: 1200)
        var elapsed = Duration.zero
        for frame in 1...144 {
            let work = Duration.microseconds(300 + frame % 7 * 1100)
            let next = try XCTUnwrap(motion.nextDeadline(startedAt: elapsed, checkedAt: elapsed + work))
            XCTAssertEqual(next, Duration.seconds(frame) / 120)
            elapsed = next
        }
        XCTAssertEqual(elapsed, .milliseconds(1200))
        XCTAssertNil(motion.nextDeadline(startedAt: elapsed, checkedAt: elapsed))
        XCTAssertEqual(motion.progress(at: elapsed), 1)
    }

    func testDroppedFramesJumpToCurrentTimeWithoutReplaying() {
        let motion = PointerMotion(milliseconds: 120)
        let boundary = Duration.seconds(4) / 120
        XCTAssertEqual(motion.nextDeadline(startedAt: .milliseconds(33), checkedAt: .milliseconds(33)), boundary)
        XCTAssertEqual(motion.nextDeadline(startedAt: boundary, checkedAt: boundary), Duration.seconds(5) / 120)
        XCTAssertEqual(motion.progress(at: .milliseconds(60)), 0.5)
        XCTAssertEqual(motion.nextDeadline(startedAt: .milliseconds(118), checkedAt: .milliseconds(119)), .milliseconds(120))
        XCTAssertNil(motion.nextDeadline(startedAt: .milliseconds(118), checkedAt: .milliseconds(135)))
        XCTAssertEqual(motion.progress(at: .milliseconds(135)), 1)
    }

    func testSlowCheckResumesAtCurrentTimeAndKeepsTheOriginalCadence() throws {
        let motion = PointerMotion(milliseconds: 120)
        let late = try XCTUnwrap(motion.nextDeadline(startedAt: .zero, checkedAt: .milliseconds(9)))
        XCTAssertEqual(late, .milliseconds(9))
        XCTAssertEqual(motion.nextDeadline(startedAt: late, checkedAt: .milliseconds(15)), Duration.seconds(2) / 120)
        let stalled = try XCTUnwrap(motion.nextDeadline(startedAt: .milliseconds(17), checkedAt: .milliseconds(51)))
        XCTAssertEqual(stalled, .milliseconds(51))
        XCTAssertEqual(motion.nextDeadline(startedAt: stalled, checkedAt: .milliseconds(57)), Duration.seconds(7) / 120)
    }

    @MainActor
    func testInstantMoveChecksAndSubmitsOnlyTheEndpoint() async throws {
        var checks = 0
        var values: [Double] = []
        try await PointerMotion(milliseconds: 0).run(check: { checks += 1 }, submit: { values.append($0) })
        XCTAssertEqual(checks, 1)
        XCTAssertEqual(values, [1])
    }

    @MainActor
    func testGuardFailureStopsBeforeAnotherSubmission() async throws {
        struct Interrupted: Error {}
        var checks = 0
        var submitted = 0
        do {
            try await PointerMotion(milliseconds: 1200).run(check: {
                checks += 1
                if checks == 2 { throw Interrupted() }
            }, submit: { _ in submitted += 1 })
            XCTFail("Expected interruption")
        } catch is Interrupted {
            XCTAssertEqual(checks, 2)
            XCTAssertEqual(submitted, 1)
        }
    }
}
