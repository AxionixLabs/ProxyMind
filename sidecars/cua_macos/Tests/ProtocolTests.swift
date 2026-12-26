import AppKit
import ApplicationServices
import QuartzCore
import XCTest
@testable import DesktopSidecar

final class ProtocolTests: XCTestCase {
    func testStrictJSON() throws {
        for text in [#"{"v":1,"v":1}"#, #"{"a":{"b":0,"b":1}}"#, #"{"a":NaN}"#, #"{"a":01}"#,
                     #"{"a":1e999}"#, #"{"a":"\ud800"}"#, #"{"a":true,}"#] {
            var parser = try JSONParser(Data(text.utf8))
            XCTAssertThrowsError(try parser.parse(), text)
        }
        var parser = try JSONParser(Data(#"{"text":"中文🙂","n":-1,"b":true}"#.utf8))
        XCTAssertEqual(try parser.parse()["text"], .string("中文🙂"))
        XCTAssertThrowsError(try JSON.bool(true).integer(0...1))
    }
    func testFrameBoundaries() throws {
        var decoder = FrameDecoder()
        XCTAssertEqual(try decoder.append(Data("one\ntw".utf8)), [Data("one".utf8)])
        XCTAssertThrowsError(try decoder.finish())
        XCTAssertEqual(try decoder.append(Data("o\n".utf8)), [Data("two".utf8)])
        XCTAssertNoThrow(try decoder.finish())
        XCTAssertNoThrow(try decoder.append(Data(repeating: 32, count: Wire.requestLimit - 1)))
        XCTAssertEqual(try decoder.append(Data([10])).first?.count, Wire.requestLimit - 1)
        XCTAssertThrowsError(try decoder.append(Data(repeating: 32, count: Wire.requestLimit)))
    }
    func testRetinaNegativeCoordinates() throws {
        let bounds = CGRect(x: -1400, y: -300, width: 800, height: 600)
        XCTAssertEqual(try Coordinates.imagePoint(x: 800, y: 600, width: 1600, height: 1200, bounds: bounds),
                       CGPoint(x: -1000, y: 0))
        XCTAssertThrowsError(try Coordinates.imagePoint(x: 1600, y: 0, width: 1600, height: 1200, bounds: bounds))
        let converted = Coordinates.appKitRect(bounds, primaryTop: 900)
        XCTAssertEqual(Coordinates.appKitRect(converted, primaryTop: 900), bounds)
    }
    func testRequestAndInputRejectUnknownAndMissingFields() throws {
        for text in [#"{"v":1,"id":"a","action":"hello"}"#, #"{"v":true,"id":"a","action":"hello","parameters":{}}"#,
                     #"{"v":1,"id":"a","action":"hello","parameters":{},"extra":1}"#] {
            var parser = try JSONParser(Data(text.utf8))
            XCTAssertThrowsError(try Request(parser.parse()))
        }
        for text in [#"{"kind":"press_key","keys":["A","A"]}"#, #"{"kind":"type_text","text":"\u0000"}"#,
                     #"{"kind":"scroll","target":{"x":1,"y":1},"deltaX":0,"deltaY":0}"#,
                     #"{"kind":"move","target":{"element":1},"durationMs":10}"#] {
            var parser = try JSONParser(Data(text.utf8))
            XCTAssertThrowsError(try InputOperation(parser.parse()))
        }
        XCTAssertEqual(try KeyMap.code("WIN"), 55)
        XCTAssertThrowsError(try KeyMap.code("F24"))
    }

    func testControlRequestsAreElementOnlyAndLimitUTF16WithoutDiscardingEmptyStrings() throws {
        let target: JSON = .object(["element": .integer(255)])
        let invoke = try InputOperation(.object(["kind": .string("invoke"), "target": target]))
        guard case .control(255, .invoke) = invoke else { return XCTFail("Expected AXPress") }
        let limit = String(repeating: "🙂", count: 1024)
        for text in ["", " ", "中文🙂", limit] {
            let operation = try InputOperation(.object(["kind": .string("set_value"), "target": target, "text": .string(text)]))
            guard case .control(255, .setValue(let parsed)) = operation else { return XCTFail("Expected AXValue") }
            XCTAssertEqual(parsed, text)
        }
        for text in ["\0", "x\0\u{301}", limit + "x"] {
            XCTAssertThrowsError(try InputOperation(.object(["kind": .string("set_value"), "target": target, "text": .string(text)])))
        }
        for invalid in [#"{"kind":"invoke","target":{"x":2,"y":3}}"#,
                        #"{"kind":"invoke","target":{"element":-1}}"#,
                        #"{"kind":"invoke","target":{"element":256}}"#,
                        #"{"kind":"invoke","target":{"element":1},"text":"x"}"#,
                        #"{"kind":"set_value","target":{"element":2}}"#,
                        #"{"kind":"set_value","target":{"element":2,"x":1},"text":""}"#,
                        #"{"kind":"set_value","target":{"element":false},"text":""}"#] {
            var parser = try JSONParser(Data(invalid.utf8))
            XCTAssertThrowsError(try InputOperation(parser.parse())) {
                XCTAssertEqual(($0 as? DesktopFailure)?.code, "invalid_request")
            }
        }
    }

    func testControlActionsRequireEligibleRoleAndLiveInputPermission() {
        XCTAssertEqual(ControlAction.allCases.map(\.rawValue), ["invoke", "set_value"])
        let roles: [(String, ControlAction)] = [(kAXButtonRole, .invoke), (kAXTextFieldRole, .setValue), (kAXTextAreaRole, .setValue)]
        for (role, expected) in roles {
            XCTAssertEqual(ControlAction.available(input: true, role: role, enabled: true, password: false, visible: true), expected)
            XCTAssertNil(ControlAction.available(input: false, role: role, enabled: true, password: false, visible: true))
            XCTAssertNil(ControlAction.available(input: true, role: role, enabled: false, password: false, visible: true))
            XCTAssertNil(ControlAction.available(input: true, role: role, enabled: true, password: true, visible: true))
            XCTAssertNil(ControlAction.available(input: true, role: role, enabled: true, password: false, visible: false))
        }
        XCTAssertNil(ControlAction.available(input: true, role: kAXStaticTextRole, enabled: true, password: false, visible: true))
    }

    func testControlValueChecksUseCompleteUTF16AndDistinguishMissingFromEmpty() {
        let prefix = String(repeating: "a", count: 1024)
        XCTAssertNil(ControlReference.digest(nil))
        XCTAssertNotNil(ControlReference.digest(""))
        XCTAssertNotEqual(ControlReference.digest("é"), ControlReference.digest("e\u{301}"))
        XCTAssertNotEqual(ControlReference.digest(prefix + "x"), ControlReference.digest(prefix + "y"))
        XCTAssertEqual(InputEffect.compare("", readback: nil), .unverifiable)
        XCTAssertEqual(InputEffect.compare("", readback: ""), .confirmed)
        XCTAssertEqual(InputEffect.compare("中文🙂", readback: "中文🙂"), .confirmed)
        XCTAssertEqual(InputEffect.compare("é", readback: "e\u{301}"), .mismatch)
        XCTAssertEqual(InputEffect.compare(prefix + "x", readback: prefix + "y"), .mismatch)
    }

    @MainActor
    func testOnlyExternalEscapeStopsActivityAndTheStopIsLatched() throws {
        let monitor = EscapeMonitor(tag: 17) { _ in }
        let escape = Int64(try KeyMap.code("ESC"))
        for type: CGEventType in [.mouseMoved, .leftMouseDragged, .leftMouseDown, .scrollWheel, .keyUp, .flagsChanged] {
            monitor.receive(type: type, key: escape, sourceTag: 0)
        }
        monitor.receive(type: .keyDown, key: escape, sourceTag: 17)
        monitor.receive(type: .keyDown, key: Int64(try KeyMap.code("A")), sourceTag: 0)
        XCTAssertNoThrow(try monitor.check())
        monitor.receive(type: .keyDown, key: escape, sourceTag: 0)
        monitor.receive(type: .tapDisabledByTimeout, key: 0, sourceTag: 0)
        XCTAssertThrowsError(try monitor.check()) { XCTAssertEqual(($0 as? DesktopFailure)?.code, "user_interrupted") }
        XCTAssertThrowsError(try monitor.check(newRequest: true)) { XCTAssertEqual(($0 as? DesktopFailure)?.code, "input_stopped") }
        XCTAssertTrue(monitor.finish())
        monitor.receive(type: .keyDown, key: escape, sourceTag: 0)
        XCTAssertFalse(monitor.finish())
    }

    @MainActor
    func testLostMonitorFailsClosedWithoutForgingUserEscape() {
        let monitor = EscapeMonitor(tag: 29) { _ in }
        monitor.receive(type: .tapDisabledByTimeout, key: 0, sourceTag: 0)
        XCTAssertThrowsError(try monitor.check()) { XCTAssertEqual(($0 as? DesktopFailure)?.code, "input_monitor_unavailable") }
        XCTAssertFalse(monitor.finish())
    }

    @MainActor
    func testExitHintHasCurvedEscapeSectionAndLegibleCaption() throws {
        let view = ExitHintView(frame: NSRect(origin: .zero, size: ExitHintView.size))
        let bitmap = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: Int(view.bounds.width), pixelsHigh: Int(view.bounds.height),
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        let pixels = try XCTUnwrap(bitmap.bitmapData)
        pixels.initialize(repeating: 0, count: bitmap.bytesPerRow * bitmap.pixelsHigh)
        let context = try XCTUnwrap(NSGraphicsContext(bitmapImageRep: bitmap))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        view.draw(view.bounds)
        NSGraphicsContext.restoreGraphicsState()
        for y in [0, 57] {
            XCTAssertLessThan(try XCTUnwrap(bitmap.colorAt(x: 78, y: y)).alphaComponent, 0.12)
        }
        for y in [12, 45] {
            XCTAssertGreaterThan(try XCTUnwrap(bitmap.colorAt(x: 78, y: y)).alphaComponent, 0.8)
        }
        XCTAssertLessThan(try XCTUnwrap(bitmap.colorAt(x: 17, y: 13)).alphaComponent, 0.35)
        let background = try XCTUnwrap(bitmap.colorAt(x: 68, y: 29))
        XCTAssertGreaterThan(background.alphaComponent, 0.9)
        XCTAssertGreaterThan(min(background.redComponent, background.greenComponent, background.blueComponent), 0.94)
        let left = try XCTUnwrap(bitmap.colorAt(x: 21, y: 29))
        XCTAssertGreaterThan(left.redComponent, 0.75)
        XCTAssertGreaterThan(left.blueComponent - left.redComponent, 0.07)
        // 大小不同的右侧圆弧让同一横坐标下的两个采样点分别落在蓝色区域和白色区域。
        let a = try XCTUnwrap(bitmap.colorAt(x: 58, y: 18))
        let b = try XCTUnwrap(bitmap.colorAt(x: 58, y: 39))
        XCTAssertGreaterThan(abs(a.redComponent - b.redComponent), 0.08)
        for range in [28..<51, 73..<126] {
            var foreground = 0
            for x in range {
                for y in 21..<37 {
                    let color = try XCTUnwrap(bitmap.colorAt(x: x, y: y))
                    if color.redComponent < 0.55 && color.greenComponent < 0.58 && color.alphaComponent > 0.9 { foreground += 1 }
                }
            }
            XCTAssertGreaterThan(foreground, 12)
        }
    }

    @MainActor
    func testGlowCornersRemainSoftWithoutCrossingBands() throws {
        let view = EdgeGlowView(frame: NSRect(x: 0, y: 0, width: 320, height: 240))
        let bitmap = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: 320, pixelsHigh: 240,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        let pixels = try XCTUnwrap(bitmap.bitmapData)
        pixels.initialize(repeating: 0, count: bitmap.bytesPerRow * bitmap.pixelsHigh)
        let context = try XCTUnwrap(NSGraphicsContext(bitmapImageRep: bitmap))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        view.draw(view.bounds)
        NSGraphicsContext.restoreGraphicsState()
        let edge = try XCTUnwrap(bitmap.colorAt(x: 160, y: 0)).alphaComponent
        XCTAssertGreaterThan(edge, 0.35)
        XCTAssertLessThan(edge, 0.5)
        let diffusion = try XCTUnwrap(bitmap.colorAt(x: 160, y: 30)).alphaComponent
        XCTAssertGreaterThan(diffusion, 0.12)
        XCTAssertLessThan(diffusion, edge)
        XCTAssertEqual(try XCTUnwrap(bitmap.colorAt(x: 160, y: 120)).alphaComponent, 0)
        for x in 0..<60 {
            for y in 0..<60 {
                let alpha = try XCTUnwrap(bitmap.colorAt(x: x, y: y)).alphaComponent
                XCTAssertLessThanOrEqual(alpha, edge + 0.03, "Corner opacity spike at \(x),\(y)")
            }
        }
        let outsideCorner = try XCTUnwrap(bitmap.colorAt(x: 0, y: 0)).alphaComponent
        let besideEdge = try XCTUnwrap(bitmap.colorAt(x: 0, y: 120)).alphaComponent
        XCTAssertLessThan(outsideCorner, besideEdge)
    }

    @MainActor
    func testGlowTravelsContinuouslyAroundFourClippedEdges() throws {
        let view = EdgeGlowView(frame: NSRect(x: 0, y: 0, width: 1440, height: 900))
        view.wantsLayer = true
        view.setMotion(enabled: true)
        defer { view.setMotion(enabled: false) }
        let strips = try XCTUnwrap(view.layer?.sublayers)
        XCTAssertEqual(strips.map { $0.bounds.width }, [1440, 900, 1440, 900])
        let origin = try XCTUnwrap(strips.first?.sublayers)
        XCTAssertEqual(origin.count, 8)
        let perimeter = 2 * (view.bounds.width + view.bounds.height)
        var offset: CGFloat = 0
        for strip in strips {
            XCTAssertTrue(strip.masksToBounds)
            let mask = try XCTUnwrap(strip.mask)
            let corners = (mask.sublayers ?? []).compactMap { $0 as? CAGradientLayer }
            XCTAssertEqual(corners.map(\.startPoint), [CGPoint(x: 0, y: 0), CGPoint(x: 1, y: 0)])
            XCTAssertEqual(corners.map(\.endPoint), [CGPoint(x: 1, y: 1), CGPoint(x: 0, y: 1)])
            for corner in corners {
                XCTAssertEqual(corner.bounds.width, strip.bounds.height)
                let weights = try XCTUnwrap(corner.colors as? [CGColor]).map(\.alpha)
                XCTAssertEqual(weights.first, 0)
                XCTAssertEqual(weights.last, 1)
                // 两个相邻遮罩在同一点的权重相反。叠加后，亮芯过角不应突然加亮或断开。
                for (a, b) in zip(weights, weights.reversed()) {
                    for intensity in [CGFloat(0.15), 0.40, CGFloat(strip.opacity)] {
                        let blended = 1 - (1 - a * intensity) * (1 - b * intensity)
                        XCTAssertEqual(blended, intensity, accuracy: 0.055)
                    }
                }
            }
            XCTAssertEqual(strip.bounds.height, 225)
            XCTAssertFalse(strip.frame.contains(CGPoint(x: view.bounds.midX, y: view.bounds.midY)))
            let waves = try XCTUnwrap(strip.sublayers)
            XCTAssertEqual(waves.count, origin.count)
            var reverseCount = 0
            for (wave, reference) in zip(waves, origin) {
                XCTAssertNotNil(wave.contents)
                XCTAssertEqual(wave.bounds, reference.bounds)
                XCTAssertEqual(wave.position.y, strip.bounds.height)
                let distance = wave.position.x + offset - reference.position.x
                XCTAssertEqual(distance, perimeter * (distance / perimeter).rounded(), accuracy: 0.001)
                let travel = try XCTUnwrap(wave.animation(forKey: "travel") as? CABasicAnimation)
                let from = try XCTUnwrap(travel.fromValue as? NSNumber).doubleValue
                let to = try XCTUnwrap(travel.toValue as? NSNumber).doubleValue
                let speed = (to - from) / travel.duration
                XCTAssertEqual(abs(to - from), Double(perimeter), accuracy: 0.001)
                XCTAssertEqual(from + speed * travel.timeOffset, Double(wave.position.x), accuracy: 0.001)
                XCTAssertEqual(min(from, to), -Double(wave.bounds.width) / 2, accuracy: 0.001)
                XCTAssertGreaterThan(max(from, to), Double(strip.bounds.width + wave.bounds.width / 2))
                if speed < 0 {
                    reverseCount += 1
                    XCTAssertTrue((129.9...190.1).contains(abs(speed)))
                    XCTAssertLessThan(wave.opacity, 0.70)
                    XCTAssertLessThan(wave.bounds.width, perimeter / 5)
                } else {
                    XCTAssertTrue((194.9...300.1).contains(speed))
                    XCTAssertGreaterThan(wave.opacity, 0.8)
                    XCTAssertGreaterThan(wave.bounds.width, perimeter / 5)
                }
                for key in ["travel", "spread"] {
                    let animation = try XCTUnwrap(wave.animation(forKey: key))
                    let initial = try XCTUnwrap(reference.animation(forKey: key))
                    XCTAssertEqual(animation.beginTime, initial.beginTime)
                    XCTAssertEqual(animation.duration, initial.duration)
                    XCTAssertTrue(animation.repeatCount.isInfinite)
                    if key == "spread" {
                        let spread = try XCTUnwrap(animation as? CABasicAnimation)
                        XCTAssertEqual(spread.keyPath, "transform.scale.y")
                        XCTAssertEqual(try XCTUnwrap(spread.fromValue as? NSNumber).doubleValue, 0.60, accuracy: 0.001)
                        XCTAssertTrue(animation.autoreverses)
                        XCTAssertEqual(animation.timeOffset, initial.timeOffset)
                    }
                }
            }
            XCTAssertEqual(reverseCount, 2)
            offset += strip.bounds.width
        }
    }

    @MainActor
    func testGlowKeepsPhaseUntilResizeAndRemovesAnimationsWhenDisabled() throws {
        let view = EdgeGlowView(frame: NSRect(x: 0, y: 0, width: 1280, height: 720))
        view.wantsLayer = true
        view.setMotion(enabled: true)
        let original = try XCTUnwrap(view.layer?.sublayers?.first)
        XCTAssertEqual(original.bounds.height, 188)
        view.setMotion(enabled: true)
        XCTAssertTrue(view.layer?.sublayers?.first === original)
        view.setFrameSize(NSSize(width: 2560, height: 1440))
        view.setMotion(enabled: true)
        XCTAssertNil(original.superlayer)
        XCTAssertTrue(original.sublayers?.allSatisfy { ($0.animationKeys() ?? []).isEmpty } == true)
        let resized = try XCTUnwrap(view.layer?.sublayers)
        XCTAssertEqual(resized.map { $0.bounds.width }, [2560, 1440, 2560, 1440])
        XCTAssertEqual(resized.map { $0.bounds.height }, [312, 312, 312, 312])
        view.setMotion(enabled: false)
        view.setMotion(enabled: false)
        XCTAssertTrue((view.layer?.sublayers ?? []).isEmpty)
        for strip in resized {
            XCTAssertNil(strip.superlayer)
            XCTAssertTrue(strip.sublayers?.allSatisfy { ($0.animationKeys() ?? []).isEmpty } == true)
        }
        view.setMotion(enabled: true)
        XCTAssertEqual(view.layer?.sublayers?.count, 4)
        view.setMotion(enabled: false)
    }

    @MainActor
    func testCursorFeedbackIsTranslucentAndCentered() throws {
        let view = CursorFeedbackView(frame: .zero)
        view.setFrameSize(NSSize(width: view.extent, height: view.extent))
        let size = Int(ceil(view.extent))
        let bitmap = try XCTUnwrap(NSBitmapImageRep(bitmapDataPlanes: nil, pixelsWide: size, pixelsHigh: size,
            bitsPerSample: 8, samplesPerPixel: 4, hasAlpha: true, isPlanar: false,
            colorSpaceName: .deviceRGB, bytesPerRow: 0, bitsPerPixel: 0))
        let pixels = try XCTUnwrap(bitmap.bitmapData)
        pixels.initialize(repeating: 0, count: bitmap.bytesPerRow * bitmap.pixelsHigh)
        let context = try XCTUnwrap(NSGraphicsContext(bitmapImageRep: bitmap))
        NSGraphicsContext.saveGraphicsState()
        NSGraphicsContext.current = context
        view.draw(view.bounds)
        NSGraphicsContext.restoreGraphicsState()
        let center = try XCTUnwrap(bitmap.colorAt(x: size / 2, y: size / 2)).alphaComponent
        XCTAssertGreaterThan(center, 0.2)
        for x in 0..<size {
            for y in 0..<size {
                XCTAssertLessThanOrEqual(try XCTUnwrap(bitmap.colorAt(x: x, y: y)).alphaComponent, 0.3)
            }
        }
        XCTAssertEqual(try XCTUnwrap(bitmap.colorAt(x: 0, y: 0)).alphaComponent, 0)
    }

    @MainActor
    func testCursorFollowsNegativeScreenPositionsAndReusesOneClickRipple() throws {
        let view = CursorFeedbackView(frame: .zero)
        view.wantsLayer = true
        let point = CGPoint(x: -1127.5, y: -91)
        let small = CGSize(width: 640, height: 380)
        XCTAssertTrue(view.fit(to: small))
        XCTAssertFalse(view.fit(to: small))
        let frame = view.frame(at: point)
        XCTAssertEqual(frame.midX, point.x, accuracy: 0.001)
        XCTAssertEqual(frame.midY, point.y, accuracy: 0.001)
        XCTAssertTrue((view.layer?.sublayers ?? []).isEmpty)
        view.feedback(.click)
        let ripple = try XCTUnwrap(view.layer?.sublayers?.first as? CAShapeLayer)
        XCTAssertEqual(ripple.position, view.hotspot)
        XCTAssertEqual(ripple.opacity, 0)
        XCTAssertTrue(view.fit(to: CGSize(width: 1440, height: 900)))
        XCTAssertGreaterThan(view.extent, frame.width)
        XCTAssertEqual(view.frame(at: point).midX, point.x, accuracy: 0.001)
        XCTAssertEqual(view.frame(at: point).midY, point.y, accuracy: 0.001)
        XCTAssertEqual(ripple.position, view.hotspot)
        for _ in 0..<20 { view.feedback(.click) }
        XCTAssertEqual(view.layer?.sublayers?.count, 1)
        XCTAssertTrue(view.layer?.sublayers?.first === ripple)
        XCTAssertEqual(Set(ripple.animationKeys() ?? []), ["expansion", "feedback"])
        let fade = try XCTUnwrap(ripple.animation(forKey: "feedback") as? CAKeyframeAnimation)
        let values = try XCTUnwrap(fade.values as? [NSNumber])
        XCTAssertEqual(values.first?.doubleValue, 0)
        XCTAssertEqual(values.last?.doubleValue, 0)
        view.resetFeedback()
        view.resetFeedback()
        XCTAssertNil(ripple.superlayer)
        XCTAssertTrue((ripple.animationKeys() ?? []).isEmpty)
    }

    @MainActor
    func testCursorStretchesAlongMotionWithoutMovingTheHotspotAndSettlesAtRest() {
        let normal = CursorFeedbackView(frame: .zero)
        let fast = CursorFeedbackView(frame: .zero)
        for (view, rate) in [(normal, 60), (fast, 120)] {
            for step in 0...(rate / 4) {
                let elapsed = Double(step) / Double(rate)
                view.track(CGPoint(x: 960 * elapsed, y: 0), at: elapsed)
            }
        }
        let stretched = normal.haloTransform
        XCTAssertEqual(stretched.a, fast.haloTransform.a, accuracy: 0.001)
        XCTAssertGreaterThan(stretched.a, 1.12)
        XCTAssertLessThanOrEqual(stretched.a, 1.16)
        XCTAssertGreaterThan(stretched.a, stretched.d)
        XCTAssertEqual(CGPoint.zero.applying(stretched), .zero)
        let location = CGPoint(x: 224, y: 0)
        normal.track(location, at: 16.0 / 60)
        XCTAssertGreaterThanOrEqual(normal.haloTransform.a, stretched.a)
        normal.track(location, at: 17.0 / 60)
        XCTAssertGreaterThan(normal.haloTransform.a, 1)
        XCTAssertLessThan(normal.haloTransform.a, stretched.a)
        for step in 18...60 { normal.track(location, at: Double(step) / 60) }
        XCTAssertEqual(normal.haloTransform, .identity)
        normal.needsDisplay = false
        normal.track(location, at: 61.0 / 60)
        XCTAssertFalse(normal.needsDisplay)
        normal.track(CGPoint(x: -1200, y: 600), at: 10)
        XCTAssertEqual(normal.haloTransform, .identity)
    }

    @MainActor
    func testScrollArcUsesTheSubmittedDirectionAndSharesTheRippleLayer() throws {
        let view = CursorFeedbackView(frame: .zero)
        view.wantsLayer = true
        view.feedback(.click)
        let ripple = try XCTUnwrap(view.layer?.sublayers?.first as? CAShapeLayer)
        for (x, y) in [(0, 1), (1, 0), (0, -1), (-1, 0), (1, -1)] {
            view.feedback(.scroll(horizontal: x, vertical: y))
            XCTAssertTrue(view.layer?.sublayers?.first === ripple)
            XCTAssertEqual(view.layer?.sublayers?.count, 1)
            XCTAssertEqual(ripple.position, view.hotspot)
            XCTAssertEqual(ripple.opacity, 0)
            XCTAssertEqual(Set(ripple.animationKeys() ?? []), ["scroll", "feedback"])
            let travel = try XCTUnwrap(ripple.animation(forKey: "scroll") as? CABasicAnimation)
            XCTAssertEqual(travel.keyPath, "path")
            XCTAssertEqual(travel.duration, 0.38, accuracy: 0.001)
            let arc = try XCTUnwrap(ripple.path).boundingBoxOfPath
            let dx = CGFloat(x), dy = CGFloat(y)
            XCTAssertGreaterThan(dx * arc.midX + dy * arc.midY, 30 * hypot(dx, dy))
            XCTAssertEqual(dx * arc.midY - dy * arc.midX, 0, accuracy: 0.01)
        }
        view.feedback(.click)
        XCTAssertNil(ripple.animation(forKey: "scroll"))
        XCTAssertEqual(ripple.path?.boundingBoxOfPath, ripple.bounds)
        view.setMotion(enabled: false)
        view.feedback(.scroll(horizontal: 1, vertical: 0))
        XCTAssertTrue((view.layer?.sublayers ?? []).isEmpty)
    }

    @MainActor
    func testDragCancellationAndReducedMotionRestoreTheRestingHalo() throws {
        let view = CursorFeedbackView(frame: .zero)
        view.wantsLayer = true
        view.track(.zero, at: 0)
        view.feedback(.dragStarted)
        for step in 1...10 { view.track(.zero, at: Double(step) / 60) }
        XCTAssertLessThan(view.haloTransform.a, 0.90)
        view.feedback(.dragCancelled)
        XCTAssertEqual(view.haloTransform, .identity)
        view.feedback(.dragReleased)
        XCTAssertTrue((view.layer?.sublayers ?? []).isEmpty)

        view.track(.zero, at: 1)
        view.feedback(.dragStarted)
        view.track(CGPoint(x: 0, y: 60), at: 1.1)
        let held = view.haloTransform
        XCTAssertLessThan(held.d, 1)
        XCTAssertGreaterThan(held.d, held.a)
        view.feedback(.dragReleased)
        view.track(CGPoint(x: 0, y: 60), at: 1.15)
        XCTAssertGreaterThan(view.haloTransform.a, held.a)
        let ripple = try XCTUnwrap(view.layer?.sublayers?.first)
        XCTAssertNotNil(ripple.animation(forKey: "feedback"))
        view.setMotion(enabled: false)
        XCTAssertNil(ripple.superlayer)
        XCTAssertTrue((ripple.animationKeys() ?? []).isEmpty)
        view.feedback(.click)
        view.feedback(.dragStarted)
        view.track(.zero, at: 1.18)
        XCTAssertEqual(view.haloTransform, .identity)
        XCTAssertTrue((view.layer?.sublayers ?? []).isEmpty)
        view.setMotion(enabled: true)
        view.track(CGPoint(x: 700, y: -200), at: 1.20)
        XCTAssertEqual(view.haloTransform, .identity)
    }
}
