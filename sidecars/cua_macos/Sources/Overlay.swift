import AppKit
import QuartzCore

final class PassivePanel: NSPanel {
    override var canBecomeKey: Bool { false }
    override var canBecomeMain: Bool { false }

    /// 活动覆盖层不取得焦点或命中鼠标，只有独立视觉预览允许被捕获。
    convenience init(title: String, frame: NSRect, preview: Bool = false) {
        self.init(contentRect: frame, styleMask: [.borderless, .nonactivatingPanel], backing: .buffered, defer: false)
        self.title = title
        // AppKit 的窗口出入场动画会临时缩放整个面板。只有面板内的流光和指针反馈需要动画。
        animationBehavior = .none
        isOpaque = false; backgroundColor = .clear; hasShadow = false
        ignoresMouseEvents = true; hidesOnDeactivate = false
        level = .statusBar; sharingType = preview ? .readOnly : .none
        collectionBehavior = [.canJoinAllSpaces, .fullScreenAuxiliary, .stationary, .ignoresCycle]
        isReleasedWhenClosed = false
    }

    /// 首帧和换屏时都先确定视图尺寸，再以该尺寸计算边光图层。
    func prepareFrame(_ target: NSRect) {
        if frame != target { setFrame(target, display: false, animate: false) }
        layoutIfNeeded()
    }
}

/// 悬浮提示避开菜单栏与刘海，窗口边缘留给投影，主体距可用屏幕上缘 18 点。
final class ExitHintView: NSView {
    private static let padding = NSSize(width: 16, height: 12)
    static let size = NSSize(width: 124 + 2 * padding.width, height: 34 + 2 * padding.height)

    static func frame(on screen: NSScreen) -> NSRect {
        let available = min(screen.frame.maxY - screen.safeAreaInsets.top, screen.visibleFrame.maxY)
        let top = available - 18 + padding.height
        return NSRect(x: (screen.frame.midX - size.width / 2).rounded(), y: top - size.height,
                      width: size.width, height: size.height)
    }

    private func color(_ r: CGFloat, _ g: CGFloat, _ b: CGFloat, _ a: CGFloat = 255) -> NSColor {
        NSColor(srgbRed: r / 255, green: g / 255, blue: b / 255, alpha: a / 255)
    }

    /// 按左上角坐标绘制分区；左侧贴合胶囊，右侧两段圆弧的半径分别为 7 和 23 点。
    private func section(in body: NSRect) -> NSBezierPath {
        func point(_ x: CGFloat, _ y: CGFloat) -> NSPoint { NSPoint(x: body.minX + x, y: body.maxY - y) }
        let path = NSBezierPath()
        path.move(to: point(17, 1))
        path.line(to: point(40, 1))
        path.appendArc(withCenter: point(40, 8), radius: 7, startAngle: 90, endAngle: 0, clockwise: true)
        path.line(to: point(47, 10))
        path.appendArc(withCenter: point(24, 10), radius: 23, startAngle: 0, endAngle: -90, clockwise: true)
        path.line(to: point(17, 33))
        path.appendArc(withCenter: point(17, 17), radius: 16, startAngle: 270, endAngle: 90, clockwise: true)
        path.close()
        return path
    }

    private func drawShadow(in frame: NSRect, tint: NSColor, depth: CGFloat, blur: CGFloat) {
        NSGraphicsContext.saveGraphicsState()
        defer { NSGraphicsContext.restoreGraphicsState() }
        let shadow = NSShadow()
        shadow.shadowColor = tint
        shadow.shadowOffset = NSSize(width: 0, height: -depth)
        shadow.shadowBlurRadius = blur
        shadow.set()
        NSColor.white.setFill()
        let radius = frame.height / 2
        NSBezierPath(roundedRect: frame, xRadius: radius, yRadius: radius).fill()
    }

    override func draw(_ dirtyRect: NSRect) {
        let body = bounds.insetBy(dx: Self.padding.width, dy: Self.padding.height)
        drawShadow(in: body.insetBy(dx: 2, dy: 2), tint: color(23, 49, 94, 43), depth: 4, blur: 12)
        drawShadow(in: body, tint: color(25, 47, 84, 18), depth: 1, blur: 3)
        let interior = NSBezierPath(roundedRect: body.insetBy(dx: 1, dy: 1), xRadius: 16, yRadius: 16)
        NSGradient(colorsAndLocations: (color(247, 250, 255), 0), (color(255, 255, 255), 1))?.draw(in: interior, angle: 90)

        color(182, 210, 252, 140).setFill()
        section(in: body.offsetBy(dx: 1, dy: 0)).fill()
        let blue = section(in: body)
        // 设计稿从正上方顺时针 140°，AppKit 从正右方逆时针度量。
        NSGradient(colorsAndLocations: (color(230, 244, 255), 0), (color(204, 222, 253), 1))?.draw(in: blue, angle: 310)
        NSGraphicsContext.saveGraphicsState()
        blue.addClip()
        let sheen = NSGradient(colorsAndLocations: (color(255, 255, 255, 170), 0), (color(255, 255, 255, 0), 1))
        sheen?.draw(from: NSPoint(x: body.midX, y: blue.bounds.maxY),
                    to: NSPoint(x: body.midX, y: blue.bounds.maxY - 1.5), options: [])
        NSGraphicsContext.restoreGraphicsState()

        func label(_ text: String, x: CGFloat, font: NSFont, tint: NSColor) {
            let value = NSAttributedString(string: text, attributes: [.font: font, .foregroundColor: tint])
            let size = value.size()
            value.draw(at: NSPoint(x: (body.minX + x - size.width / 2).rounded(), y: (body.midY - size.height / 2).rounded()))
        }
        label("Esc", x: 23, font: .systemFont(ofSize: 12, weight: .semibold), tint: color(34, 89, 177))
        label("退出控制", x: 83, font: .systemFont(ofSize: 13, weight: .regular), tint: color(37, 49, 67))
    }
}

@MainActor
private final class DisplayOverlay {
    let glow: PassivePanel
    let hint: PassivePanel?
    let edges: EdgeGlowView

    init(on screen: NSScreen, preview: Bool, escapeAvailable: Bool) {
        glow = PassivePanel(title: "Desktop activity glow", frame: screen.frame, preview: preview)
        hint = escapeAvailable ? PassivePanel(title: "Esc 退出控制", frame: ExitHintView.frame(on: screen), preview: preview) : nil
        edges = EdgeGlowView(frame: NSRect(origin: .zero, size: screen.frame.size))
        glow.contentView = edges
        edges.wantsLayer = true
        hint?.contentView = ExitHintView(frame: NSRect(origin: .zero, size: ExitHintView.size))
    }

    /// 同一显示器的两个面板跨调用保留，显示器布局改变时才重定位。
    func show(on screen: NSScreen, animated: Bool) {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        glow.prepareFrame(screen.frame)
        hint?.prepareFrame(ExitHintView.frame(on: screen))
        edges.setMotion(enabled: animated)
        glow.displayIfNeeded()
        hint?.displayIfNeeded()
        CATransaction.commit()
        if !glow.isVisible || hint?.isVisible == false {
            glow.orderFrontRegardless()
            hint?.orderFrontRegardless()
        }
    }

    func close() {
        edges.setMotion(enabled: false)
        hint?.close(); glow.close()
    }
}

/// 一段活动共用一个穿透面板和一个显示时钟，目标切换只影响光晕大小。
@MainActor
private final class CursorOverlay: NSObject {
    private let panel: PassivePanel
    private let view: CursorFeedbackView
    private var clock: CADisplayLink?
    private var lastLocation: CGPoint?
    private var targetSize: CGSize?
    var isVisible: Bool { panel.isVisible && clock != nil }

    init(preview: Bool) {
        let view = CursorFeedbackView(frame: .zero)
        self.view = view
        panel = PassivePanel(title: "Desktop cursor feedback", frame: view.frame(at: NSEvent.mouseLocation), preview: preview)
        super.init()
        panel.contentView = view
        view.wantsLayer = true
    }

    /// 首次显示按指针所在屏幕定尺寸。休眠、拔屏后恢复时保留上次操作的目标尺寸。
    func sync(screens: [NSScreen], awake: Bool) {
        guard awake, let first = screens.first else {
            stopTracking()
            panel.orderOut(nil)
            return
        }
        let location = NSEvent.mouseLocation
        if targetSize == nil {
            let screen = screens.first { $0.frame.contains(location) } ?? first
            _ = view.fit(to: screen.frame.size)
        }
        follow(location, resize: true)
        if !panel.isVisible { panel.orderFrontRegardless() }
        guard clock == nil else { return }
        clock = panel.displayLink(target: self, selector: #selector(update(_:)))
        clock?.add(to: .main, forMode: .common)
    }

    /// 一次更新尺寸和原点，避免短暂偏离系统指针。
    func fit(to size: CGSize) {
        guard size != targetSize else { return }
        targetSize = size
        if view.fit(to: size) { follow(NSEvent.mouseLocation, resize: true) }
    }

    @objc private func update(_ link: CADisplayLink) {
        guard link === clock else { return }
        let location = NSEvent.mouseLocation
        follow(location)
        view.track(location, at: link.timestamp)
    }

    private func follow(_ location: CGPoint, resize: Bool = false) {
        guard resize || location != lastLocation else { return }
        lastLocation = location
        let frame = view.frame(at: location)
        if resize { panel.setFrame(frame, display: true, animate: false) }
        else { panel.setFrameOrigin(frame.origin) }
    }

    func setMotion(enabled: Bool) { view.setMotion(enabled: enabled) }

    func feedback(_ event: CursorInteraction) {
        guard isVisible else { view.resetFeedback(); return }
        follow(NSEvent.mouseLocation)
        view.feedback(event)
    }

    private func stopTracking() {
        clock?.invalidate(); clock = nil
        view.resetFeedback()
    }

    func close() {
        stopTracking()
        panel.close()
    }
}

/// 每屏蓝光和退出提示以及跟随系统指针的光晕共用桌面活动生命周期。
@MainActor
final class Overlay: NSObject {
    private let isPreview: Bool
    private let escapeAvailable: Bool
    private var displays: [UInt32: DisplayOverlay] = [:]
    private var screensAwake = true
    private var animateEdges: Bool { screensAwake && !NSWorkspace.shared.accessibilityDisplayShouldReduceMotion }
    private var cursor: CursorOverlay?

    init(preview: Bool = false) {
        isPreview = preview
        escapeAvailable = !preview || CGPreflightListenEventAccess()
        super.init()
    }

    func beginActivity() throws {
        guard cursor == nil else { try requireVisible(); return }
        cursor = CursorOverlay(preview: isPreview)
        NotificationCenter.default.addObserver(self, selector: #selector(updateScreens(_:)),
            name: NSApplication.didChangeScreenParametersNotification, object: nil)
        NotificationCenter.default.addObserver(self, selector: #selector(updatePower(_:)),
            name: .NSProcessInfoPowerStateDidChange, object: nil)
        for name in [NSWorkspace.accessibilityDisplayOptionsDidChangeNotification,
                     NSWorkspace.screensDidSleepNotification, NSWorkspace.screensDidWakeNotification] {
            NSWorkspace.shared.notificationCenter.addObserver(self, selector: #selector(updateMotion(_:)), name: name, object: nil)
        }
        syncScreens()
        try requireVisible()
    }

    func requireVisible() throws {
        guard !displays.isEmpty, cursor?.isVisible == true,
              displays.values.allSatisfy({ $0.glow.isVisible && (!escapeAvailable || $0.hint?.isVisible == true) }) else {
            throw DesktopFailure("overlay_unavailable", "The desktop glow, Escape hint or cursor feedback is unavailable.")
        }
    }

    @objc private func updateScreens(_ notification: Notification) { syncScreens() }

    @objc nonisolated private func updatePower(_ notification: Notification) {
        DispatchQueue.main.async { [weak self] in self?.refreshPointerMotion() }
    }

    private func refreshPointerMotion() {
        cursor?.setMotion(enabled: animateEdges && !ProcessInfo.processInfo.isLowPowerModeEnabled)
    }

    /// 减少动态效果时仍跟随指针，只有屏幕休眠才暂停显示时钟。
    @objc private func updateMotion(_ notification: Notification) {
        guard let cursor else { return }
        if notification.name == NSWorkspace.screensDidWakeNotification {
            screensAwake = true
            syncScreens()
            return
        }
        if notification.name == NSWorkspace.screensDidSleepNotification {
            screensAwake = false
            cursor.sync(screens: NSScreen.screens, awake: false)
        }
        refreshPointerMotion()
        for panels in displays.values { panels.edges.setMotion(enabled: animateEdges) }
    }

    private func syncScreens() {
        guard let cursor else { return }
        var next: [UInt32: DisplayOverlay] = [:]
        let screens = NSScreen.screens
        for screen in screens {
            let id = DesktopEnvironment.displayID(screen)
            let panels = displays.removeValue(forKey: id) ?? DisplayOverlay(on: screen, preview: isPreview, escapeAvailable: escapeAvailable)
            panels.show(on: screen, animated: animateEdges)
            next[id] = panels
        }
        for panels in displays.values { panels.close() }
        displays = next
        refreshPointerMotion()
        cursor.sync(screens: screens, awake: screensAwake)
    }

    func endActivity() {
        NotificationCenter.default.removeObserver(self, name: NSApplication.didChangeScreenParametersNotification, object: nil)
        NotificationCenter.default.removeObserver(self, name: .NSProcessInfoPowerStateDidChange, object: nil)
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        screensAwake = true
        cursor?.close(); cursor = nil
        for panels in displays.values { panels.close() }
        displays.removeAll()
    }

    func fitPointer(to size: CGSize) { cursor?.fit(to: size) }
    func feedback(_ event: CursorInteraction) { cursor?.feedback(event) }

    /// 视觉预览不发出输入事件；未授权监听时只展示定时蓝光和指针。
    static func preview(seconds: Int) async -> Int32 {
        let overlay = Overlay(preview: true)
        let timeout = Task { try await Task.sleep(nanoseconds: UInt64(seconds) * 1_000_000_000) }
        let monitor = EscapeMonitor(tag: Int64.random(in: 1...Int64.max)) { _ in timeout.cancel() }
        defer { timeout.cancel(); _ = monitor.finish(); overlay.endActivity() }
        do {
            if overlay.escapeAvailable { try monitor.start() }
            try overlay.beginActivity()
            do { try await timeout.value }
            catch is CancellationError { try monitor.check() }
            return 0
        } catch let failure as DesktopFailure where failure.code == "user_interrupted" { return 0 }
        catch { return 1 }
    }
}
