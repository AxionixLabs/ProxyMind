import AppKit
import ApplicationServices

enum InputOperation {
    enum Physical {
        case click(JSON, CGMouseButton, Int), move(JSON, Int), drag(JSON, JSON, Int), scroll(JSON, Int, Int)
        case keys([CGKeyCode]), text(String)
    }
    case physical(Physical)
    case control(Int, ControlRequest)

    init(_ value: JSON) throws {
        let kind = try value["kind"].string(limit: 32)
        if let action = ControlAction(rawValue: kind) {
            _ = try value["target"].fields("element")
            let index = try value["target"]["element"].integer(0...255)
            switch action {
            case .invoke:
                _ = try value.fields("kind", "target")
                self = .control(index, .invoke)
            case .setValue:
                _ = try value.fields("kind", "target", "text")
                let text = try value["text"].string(limit: 2048, empty: true)
                guard !text.utf16.contains(0) else { throw DesktopFailure("invalid_request", "Invalid text field.") }
                self = .control(index, .setValue(text))
            }
            return
        }
        switch kind {
        case "click":
            _ = try value.fields("kind", "target", "button", "count")
            let name = try value["button"].string(limit: 8)
            guard let button = ["left": CGMouseButton.left, "right": .right, "middle": .center][name] else {
                throw DesktopFailure("invalid_request", "Invalid mouse button.")
            }
            self = .physical(.click(value["target"], button, try value["count"].integer(1...2)))
        case "move":
            _ = try value.fields("kind", "target", "durationMs"); _ = try value["target"].fields("x", "y")
            self = .physical(.move(value["target"], try value["durationMs"].integer(0...1200)))
        case "drag":
            _ = try value.fields("kind", "start", "end", "durationMs")
            _ = try value["start"].fields("x", "y"); _ = try value["end"].fields("x", "y")
            self = .physical(.drag(value["start"], value["end"], try value["durationMs"].integer(50...1200)))
        case "scroll":
            _ = try value.fields("kind", "target", "deltaX", "deltaY"); _ = try value["target"].fields("x", "y")
            let x = try value["deltaX"].integer(-20...20), y = try value["deltaY"].integer(-20...20)
            guard x != 0 || y != 0 else { throw DesktopFailure("invalid_request", "Scroll delta cannot be zero.") }
            self = .physical(.scroll(value["target"], x, y))
        case "press_key":
            _ = try value.fields("kind", "keys")
            guard case .array(let keys) = value["keys"], (1...4).contains(keys.count) else {
                throw DesktopFailure("invalid_request", "Expected one to four keys.")
            }
            let codes = try keys.map { try KeyMap.code($0.string(limit: 16)) }
            guard Set(codes).count == codes.count else { throw DesktopFailure("invalid_request", "Duplicate key.") }
            self = .physical(.keys(codes))
        case "type_text":
            _ = try value.fields("kind", "text")
            let text = try value["text"].string(limit: 2048, empty: true)
            guard !text.isEmpty, !text.contains("\0") else { throw DesktopFailure("invalid_request", "Text must contain 1..2048 UTF-16 units without NUL.") }
            self = .physical(.text(text))
        default: throw DesktopFailure("unsupported_action", "Unknown input operation.")
        }
    }
}

enum KeyMap {
    static let escape: CGKeyCode = 53

    static func code(_ name: String) throws -> CGKeyCode {
        let keys: [String: CGKeyCode] = [
            "A":0,"S":1,"D":2,"F":3,"H":4,"G":5,"Z":6,"X":7,"C":8,"V":9,"B":11,
            "Q":12,"W":13,"E":14,"R":15,"Y":16,"T":17,"1":18,"2":19,"3":20,"4":21,"6":22,"5":23,
            "9":25,"7":26,"8":28,"0":29,"O":31,"U":32,"I":34,"P":35,"L":37,"J":38,"K":40,"N":45,"M":46,
            "ENTER":36,"TAB":48,"SPACE":49,"BACKSPACE":51,"ESC":escape,"WIN":55,"SHIFT":56,"ALT":58,"CTRL":59,
            "F1":122,"F2":120,"F3":99,"F4":118,"F5":96,"F6":97,"F7":98,"F8":100,"F9":101,"F10":109,
            "F11":103,"F12":111,"F13":105,"F14":107,"F15":113,"F16":106,"F17":64,"F18":79,"F19":80,"F20":90,
            "HOME":115,"PAGEUP":116,"DELETE":117,"END":119,"PAGEDOWN":121,"LEFT":123,"RIGHT":124,"DOWN":125,"UP":126,
        ]
        guard let code = keys[name] else { throw DesktopFailure("input_rejected", "The named key is unavailable on macOS.") }
        return code
    }
    static func flags(_ codes: [CGKeyCode]) -> CGEventFlags {
        var value: CGEventFlags = []
        if codes.contains(55) { value.insert(.maskCommand) }
        if codes.contains(56) { value.insert(.maskShift) }
        if codes.contains(58) { value.insert(.maskAlternate) }
        if codes.contains(59) { value.insert(.maskControl) }
        return value
    }
}

/// 每段桌面活动独占一次监听。AX 查询可能阻塞主线程，独立事件循环先锁停发送，再由主线程撤下提示。
final class EscapeMonitor: @unchecked Sendable {
    private enum State { case active, escaped, disabled, closed }
    private let lock = NSLock()
    private var state = State.active
    private let tag: Int64
    private let onStop: @MainActor @Sendable (EscapeMonitor) -> Void
    private var tap: CFMachPort?

    init(tag: Int64, onStop: @escaping @MainActor @Sendable (EscapeMonitor) -> Void) {
        self.tag = tag; self.onStop = onStop
    }

    /// 先确认专属线程已能接收 Esc，再允许主线程显示退出提示。
    @MainActor func start() throws {
        let ready = DispatchSemaphore(value: 0)
        Thread.detachNewThread { [self] in listen(ready) }
        guard ready.wait(timeout: .now() + 2) == .success, lock.withLock({ tap != nil }) else {
            _ = finish()
            throw DesktopFailure("input_monitor_unavailable", "Cannot attach the Escape key monitor.")
        }
    }

    /// 只订阅按键按下，代理发出的 Esc 按键照常交给目标应用。
    private func listen(_ ready: DispatchSemaphore) {
        let mask = CGEventMask(1) << CGEventType.keyDown.rawValue
        guard let tap = CGEvent.tapCreate(tap: .cgSessionEventTap, place: .headInsertEventTap, options: .listenOnly,
            eventsOfInterest: mask, callback: { _, type, event, context in
                if let context {
                    let owner = Unmanaged<EscapeMonitor>.fromOpaque(context).takeUnretainedValue()
                    owner.receive(type: type, key: type == .keyDown ? event.getIntegerValueField(.keyboardEventKeycode) : 0,
                                  sourceTag: type == .keyDown ? event.getIntegerValueField(.eventSourceUserData) : 0)
                }
                return Unmanaged.passUnretained(event)
            }, userInfo: Unmanaged.passUnretained(self).toOpaque()) else {
            ready.signal()
            return
        }
        defer { CFMachPortInvalidate(tap) }
        guard let source = CFMachPortCreateRunLoopSource(kCFAllocatorDefault, tap, 0) else {
            ready.signal()
            return
        }
        let loop = CFRunLoopGetCurrent()
        CFRunLoopAddSource(loop, source, .defaultMode)
        defer { CFRunLoopRemoveSource(loop, source, .defaultMode) }
        CGEvent.tapEnable(tap: tap, enable: true)
        guard CGEvent.tapIsEnabled(tap: tap) else { ready.signal(); return }
        lock.withLock { self.tap = tap }
        ready.signal()
        while lock.withLock({ state == .active }) {
            guard CFMachPortIsValid(tap), CGEvent.tapIsEnabled(tap: tap) else {
                stop(.disabled)
                return
            }
            CFRunLoopRunInMode(.defaultMode, 1, true)
        }
    }

    func receive(type: CGEventType, key: Int64, sourceTag: Int64) {
        if type == .tapDisabledByTimeout || type == .tapDisabledByUserInput {
            stop(.disabled)
        } else if type == .keyDown && key == Int64(KeyMap.escape) && sourceTag != tag {
            stop(.escaped)
        }
    }

    private func stop(_ reason: State) {
        let changed = lock.withLock {
            guard state == .active else { return false }
            state = reason
            return true
        }
        if changed { DispatchQueue.main.async { [self] in onStop(self) } }
    }

    func check(newRequest: Bool = false) throws {
        switch lock.withLock({ state }) {
        case .active: return
        case .escaped:
            throw DesktopFailure(newRequest ? "input_stopped" : "user_interrupted",
                                 "Escape stopped desktop control for this turn. Do not retry or reset.")
        case .disabled, .closed:
            throw DesktopFailure("input_monitor_unavailable", "The Escape key monitor is unavailable.")
        }
    }

    /// 关闭和外部按键在同一把锁下结算，过期回调不能停止下一段活动。
    @MainActor func finish() -> Bool {
        let (escaped, port) = lock.withLock {
            let escaped = state == .escaped
            state = .closed
            return (escaped, tap)
        }
        if let port { CFMachPortInvalidate(port) }
        return escaped
    }
}

@MainActor
final class Input {
    private let windows: Windows
    private let lifetime: Lifetime
    private let overlay = Overlay()
    private var monitor: EscapeMonitor?
    private let tag = Int64.random(in: 1...Int64.max)
    private var submitted = 0
    init(windows: Windows, lifetime: Lifetime) { self.windows = windows; self.lifetime = lifetime }

    /// 同一个原生会话可依次承载多段活动。没有输入授权时保留只读观察，不显示不可用的 Esc 提示。
    func beginActivity() throws {
        if let monitor {
            try monitor.check(newRequest: true)
            try overlay.requireVisible()
            return
        }
        guard windows.inputSupported, Permissions.current().input else { return }
        try DesktopEnvironment.requireInteractive()
        let monitor = EscapeMonitor(tag: tag) { [weak self] sender in
            guard let self, self.monitor === sender else { return }
            self.hideActivity()
        }
        try monitor.start()
        self.monitor = monitor
        do { try overlay.beginActivity() }
        catch { _ = endActivity(); throw error }
        try checkActivity()
    }

    func checkActivity() throws {
        do { try monitor?.check() }
        catch { hideActivity(); throw error }
    }

    private func hideActivity() {
        overlay.endActivity()
        windows.invalidateObservations()
    }

    func endActivity() -> Bool {
        let escaped = monitor?.finish() ?? false
        monitor = nil
        hideActivity()
        return escaped
    }

    func close() { _ = endActivity() }

    @discardableResult
    private func permission() throws -> Permissions {
        try checkActivity()
        guard !lifetime.inputCancelled else { throw DesktopFailure("input_interrupted", "Desktop input was cancelled.") }
        let permissions = Permissions.current()
        guard monitor != nil, permissions.input else {
            throw DesktopFailure("input_guard_unavailable", "Accessibility, event posting and input monitoring permissions are required.")
        }
        try overlay.requireVisible()
        try DesktopEnvironment.requireInteractive()
        return permissions
    }
    private func idle() throws {
        for code in 0..<128 where CGEventSource.keyState(.combinedSessionState, key: CGKeyCode(code)) {
            throw DesktopFailure("input_busy", "A keyboard key is already pressed (key code \(code)).")
        }
        for button in [CGMouseButton.left, .right, .center] where CGEventSource.buttonState(.combinedSessionState, button: button) {
            throw DesktopFailure("input_busy", "A mouse button is already pressed.")
        }
    }
    private func focused(_ window: WindowReference) throws {
        guard NSWorkspace.shared.frontmostApplication?.processIdentifier == window.pid,
              let focused = AX.element(window.application, kAXFocusedWindowAttribute),
              CFEqual(focused, window.element) else { throw DesktopFailure("focus_changed", "Target window is not focused.") }
    }

    /// 只锁定明确观察到的焦点，不比较文本内容，允许同一控件在逐字输入时更新自己的值。
    private func keyboardFocus(_ control: ControlReference?, in window: WindowReference) throws {
        guard let control else { return }
        guard let current = AX.element(window.application, kAXFocusedUIElementAttribute),
              CFEqual(current, control.element), AX.belongs(current, to: window), AX.bool(current, kAXFocusedAttribute) else {
            throw DesktopFailure("focus_changed", "Keyboard focus changed or is unavailable. Observe again.")
        }
    }

    private func hit(_ point: CGPoint, window: WindowReference) throws {
        let desktop = AXUIElementCreateSystemWide()
        AXUIElementSetMessagingTimeout(desktop, 0.2)
        var element: AXUIElement?, pid: pid_t = 0
        // 窗口层级含点击穿透的系统浮层；AX 命中检测按实际可接收输入的元素判断。
        guard AXUIElementCopyElementAtPosition(desktop, Float(point.x), Float(point.y), &element) == .success,
              let element, AXUIElementGetPid(element, &pid) == .success, pid == window.pid,
              CFEqual(element, window.element) || AX.element(element, kAXWindowAttribute).map({ CFEqual($0, window.element) }) == true else {
            throw DesktopFailure("target_obscured", "Target point does not hit the observed window.")
        }
    }
    private func point(_ value: JSON, observation: Observation) throws -> CGPoint {
        if case .object(let fields) = value, fields.keys.contains("element") {
            _ = try value.fields("element")
            let index = try value["element"].integer(0...255)
            guard index < observation.controls.count else { throw DesktopFailure("invalid_request", "Unknown control index.") }
            guard let window = windows.references[observation.window] else {
                throw DesktopFailure("stale_window", "Window identity expired; enumerate again.")
            }
            let current = try observation.controls[index].resolve(in: window, snapshot: observation.snapshot, checkActivity: checkActivity)
            guard let bounds = current.bounds,
                  observation.snapshot.bounds.contains(CGPoint(x: bounds.midX, y: bounds.midY)) else {
                throw DesktopFailure("window_changed", "Observed control identity or availability changed.")
            }
            return CGPoint(x: bounds.midX, y: bounds.midY)
        }
        _ = try value.fields("x", "y")
        return try Coordinates.imagePoint(x: value["x"].integer(0...16_000_000), y: value["y"].integer(0...16_000_000),
            width: observation.imageWidth, height: observation.imageHeight, bounds: observation.snapshot.bounds)
    }
    private func post(_ event: CGEvent?) throws {
        guard let event else { throw DesktopFailure("input_rejected", "Cannot create a Quartz input event.") }
        // 守护进程的登记和 AX 命中检查可能阻塞，提交前再检查一次 Esc。
        try monitor?.check()
        guard !lifetime.inputCancelled else { throw DesktopFailure("input_interrupted", "Desktop input was cancelled.") }
        event.setIntegerValueField(.eventSourceUserData, value: tag)
        event.post(tap: .cghidEventTap); submitted += 1
    }
    private func check(_ window: WindowReference, observation: Observation) throws {
        try permission(); try focused(window)
        let current = try windows.snapshot(windows.lookup(window.reference))
        guard current == observation.snapshot else { throw DesktopFailure("window_changed", "Window or display state changed during input.") }
    }
    private func move(to target: CGPoint, duration: Int, dragFrom origin: CGPoint? = nil,
                      window: WindowReference, observation: Observation, lease: GuardClient) async throws {
        // 拖拽始终从经过验证的按下位置插值，用户移动系统鼠标不会改变后续提交的轨迹。
        let start = origin ?? CGEvent(source: nil)?.location ?? target
        try await PointerMotion(milliseconds: duration).run(check: {
            let permissions = try permission()
            try focused(window)
            try windows.checkMotion(window, observation: observation, permissions: permissions)
        }, submit: { fraction in
            let position = fraction == 1 ? target : CGPoint(x: start.x + (target.x - start.x) * fraction,
                                                           y: start.y + (target.y - start.y) * fraction)
            if origin != nil { try hit(position, window: window) }
            try lease.requireRunning()
            try post(CGEvent(mouseEventSource: nil, mouseType: origin != nil ? .leftMouseDragged : .mouseMoved,
                             mouseCursorPosition: position, mouseButton: .left))
        })
        try check(window, observation: observation)
        try hit(target, window: window)
    }
    func activate(_ reference: String) async throws -> JSON {
        defer { windows.invalidate(reference) }
        try permission(); try idle()
        let window = try windows.lookup(reference), snapshot = try windows.snapshot(window)
        let guardProcess = try GuardClient(tag: tag); defer { guardProcess.close() }
        overlay.fitPointer(to: snapshot.bounds.size)
        try permission()
        guard let app = NSRunningApplication(processIdentifier: window.pid), app.activate(options: []) else {
            throw DesktopFailure("input_rejected", "The application rejected activation.")
        }
        try checkActivity()
        guard AXUIElementPerformAction(window.element, kAXRaiseAction as CFString) == .success else {
            throw DesktopFailure("input_rejected", "The application rejected activation.")
        }
        let deadline = ProcessInfo.processInfo.systemUptime + 1
        while ProcessInfo.processInfo.systemUptime < deadline {
            try permission()
            if (try? focused(window)) != nil { return result(1) }
            try await Task.sleep(nanoseconds: 20_000_000)
        }
        throw DesktopFailure("focus_changed", "The target did not become the focused window.")
    }

    /// 后台控件操作只交给已观察的 AX 对象，租约内再次核对窗口、控件路径、能力及未被改写的旧值。
    private func submitControl(_ command: ControlRequest, index: Int, window: WindowReference,
                               observation: Observation) throws -> JSON {
        guard observation.controls.indices.contains(index) else {
            throw DesktopFailure("invalid_request", "Unknown control index.")
        }
        let recorded = observation.controls[index]
        guard recorded.action == command.action else {
            throw DesktopFailure("input_rejected", "The observed control did not offer this action.")
        }
        let guardProcess = try GuardClient(tag: tag)
        defer { guardProcess.close() }
        try permission()
        _ = try windows.validate(window.reference, observation: observation.reference)
        let current = try recorded.resolve(in: window, snapshot: observation.snapshot, request: command, checkActivity: checkActivity)
        try permission()
        try idle()
        try guardProcess.requireRunning()
        try checkActivity()
        let status: AXError
        switch command {
        case .invoke: status = AXUIElementPerformAction(current.element, kAXPressAction as CFString)
        case .setValue(let text):
            status = AXUIElementSetAttributeValue(current.element, kAXValueAttribute as CFString, text as CFString)
        }
        try checkActivity()
        // AX 超时也可能已送达，禁止再次提交或回退到鼠标键盘。
        guard status == .success else {
            throw DesktopFailure("input_interrupted", "Control delivery is uncertain. Observe again and do not replay it.")
        }
        guard case .setValue(let requested) = command, AX.belongs(current.element, to: window),
              !AX.protected(current.element), AX.string(current.element, kAXRoleAttribute, limit: 128) == current.role else {
            return result(1)
        }
        let readback = AX.value(current.element, kAXValueAttribute) as? String
        return result(1, effect: InputEffect.compare(requested, readback: readback))
    }

    func perform(_ reference: String, observation referenceID: String, operation value: JSON) async throws -> JSON {
        defer { windows.invalidate(reference) }
        let observation = try windows.validate(reference, observation: referenceID)
        let request = try InputOperation(value), window = try windows.lookup(reference)
        try permission(); try idle()
        let operation: InputOperation.Physical
        switch request {
        case .control(let index, let command):
            return try submitControl(command, index: index, window: window, observation: observation)
        case .physical(let physical): operation = physical
        }
        try focused(window)
        let keyboardTarget = observation.controls.last { $0.focused && !$0.path.isEmpty }
        // 所有坐标和控件在持有输入租约之前校验。
        switch operation {
        case .click(let target, _, _), .move(let target, _), .scroll(let target, _, _): try hit(point(target, observation: observation), window: window)
        case .drag(let start, let end, _): try hit(point(start, observation: observation), window: window); try hit(point(end, observation: observation), window: window)
        case .keys, .text: try keyboardFocus(keyboardTarget, in: window)
        }
        let guardProcess = try GuardClient(tag: tag)
        defer { guardProcess.close() }
        overlay.fitPointer(to: observation.snapshot.bounds.size)
        try check(window, observation: observation)
        submitted = 0
        do {
            switch operation {
            case .move(let target, let duration):
                try await move(to: point(target, observation: observation), duration: duration, window: window,
                               observation: observation, lease: guardProcess)
            case .click(let target, let button, let count):
                let position = try point(target, observation: observation)
                try await move(to: position, duration: 120, window: window, observation: observation, lease: guardProcess)
                for click in 1...count {
                    try check(window, observation: observation)
                    try hit(point(target, observation: observation), window: window)
                    try guardProcess.command("hold mouse:\(button.rawValue)")
                    let event = CGEvent(mouseEventSource: nil, mouseType: button == .left ? .leftMouseDown : button == .right ? .rightMouseDown : .otherMouseDown,
                                        mouseCursorPosition: position, mouseButton: button)
                    event?.setIntegerValueField(.mouseEventClickState, value: Int64(click)); try post(event)
                    try guardProcess.releaseMouse(button, at: position, clicks: click); submitted += 1
                    overlay.feedback(.click); try await Task.sleep(nanoseconds: 25_000_000)
                }
            case .drag(let start, let end, let duration):
                let origin = try point(start, observation: observation), destination = try point(end, observation: observation)
                try await move(to: origin, duration: 120, window: window, observation: observation, lease: guardProcess)
                try guardProcess.command("hold mouse:0")
                try post(CGEvent(mouseEventSource: nil, mouseType: .leftMouseDown,
                                 mouseCursorPosition: origin, mouseButton: .left))
                overlay.feedback(.dragStarted)
                var released = false
                defer { overlay.feedback(released ? .dragReleased : .dragCancelled) }
                try await move(to: destination, duration: duration, dragFrom: origin, window: window,
                               observation: observation, lease: guardProcess)
                try checkActivity()
                try guardProcess.releaseMouse(.left, at: destination); submitted += 1
                released = true
            case .scroll(let target, let x, let y):
                let position = try point(target, observation: observation)
                try await move(to: position, duration: 120, window: window, observation: observation, lease: guardProcess)
                let event = CGEvent(scrollWheelEvent2Source: nil, units: .line, wheelCount: 2, wheel1: Int32(y), wheel2: Int32(-x), wheel3: 0)
                event?.location = position
                try post(event)
                overlay.feedback(.scroll(horizontal: x, vertical: y))
            case .keys(let codes):
                for (index, code) in codes.enumerated() {
                    // Tab 等按键可主动切换焦点，只在按下前确认，不为抬起事件追加约束。
                    try check(window, observation: observation)
                    try keyboardFocus(keyboardTarget, in: window)
                    try guardProcess.command("hold key:\(code)")
                    let event = CGEvent(keyboardEventSource: nil, virtualKey: code, keyDown: true)
                    event?.flags = KeyMap.flags(Array(codes.prefix(index + 1))); try post(event)
                }
                for code in codes.reversed() { try guardProcess.command("release key:\(code)"); submitted += 1 }
            case .text(let text):
                for scalar in text.unicodeScalars {
                    try check(window, observation: observation)
                    try keyboardFocus(keyboardTarget, in: window)
                    try guardProcess.command("hold key:0")
                    let event = CGEvent(keyboardEventSource: nil, virtualKey: 0, keyDown: true)
                    let units = Array(String(scalar).utf16)
                    units.withUnsafeBufferPointer { event?.keyboardSetUnicodeString(stringLength: units.count, unicodeString: $0.baseAddress) }
                    try post(event); try guardProcess.command("release key:0"); submitted += 1
                    try await Task.sleep(nanoseconds: 2_000_000)
                }
            }
            try checkActivity()
            return result(submitted)
        } catch let error as DesktopFailure {
            if submitted > 0 && !["user_interrupted", "input_stopped"].contains(error.code) {
                throw DesktopFailure("input_interrupted", "Input stopped after submitting \(submitted) events (\(error.code)); observe before deciding another action.")
            }
            throw error
        } catch { throw DesktopFailure("input_interrupted", "Input was cancelled; submitted events must not be replayed.") }
    }
    private func result(_ count: Int, effect: InputEffect = .unverifiable) -> JSON {
        .object(["eventsSubmitted": .integer(count), "requiresObservation": .bool(true), "effect": .string(effect.rawValue)])
    }
}
