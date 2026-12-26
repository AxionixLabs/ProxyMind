import AppKit
import QuartzCore
import XCTest
@testable import DesktopSidecar

final class OverlayGeometryTests: XCTestCase {
    @MainActor
    func testGlowHasItsFinalGeometryBeforeOrderingAndAfterResize() throws {
        _ = NSApplication.shared
        guard let screen = NSScreen.screens.first else { throw XCTSkip("Requires an attached display") }
        let initial = screen.frame
        let panel = PassivePanel(title: "Geometry test", frame: initial)
        let edges = EdgeGlowView(frame: NSRect(origin: .zero, size: initial.size))
        panel.contentView = edges
        edges.wantsLayer = true
        defer { edges.setMotion(enabled: false); panel.close() }

        XCTAssertEqual(panel.animationBehavior, .none)
        XCTAssertEqual(panel.frame, initial)
        for frame in [initial, initial.insetBy(dx: 20, dy: 15), initial] {
            panel.prepareFrame(frame)
            edges.setMotion(enabled: true)
            XCTAssertFalse(panel.isVisible)
            XCTAssertEqual(panel.frame, frame)
            XCTAssertEqual(edges.bounds, NSRect(origin: .zero, size: frame.size))
            let strips = try XCTUnwrap(edges.layer?.sublayers)
            XCTAssertEqual(strips.map { $0.bounds.width }, [frame.width, frame.height, frame.width, frame.height])
            for strip in strips {
                XCTAssertNotNil(strip.sublayers?.first?.animation(forKey: "travel"))
            }
        }
    }
}
