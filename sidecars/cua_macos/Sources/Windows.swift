import AppKit
import ApplicationServices

struct WindowSnapshot: Equatable {
    let bounds: CGRect
    let scale: CGFloat
    let minimized: Bool
    let visible: Bool
    let applicationActive: Bool
    let revision: UInt64
    let permissions: Permissions
    let displays: [DisplayIdentity]
    let allowsControlActions: Bool
}

final class WindowReference {
    let reference = UUID().uuidString
    let element: AXUIElement
    let application: AXUIElement
    let id: CGWindowID
    let pid: pid_t
    let launched: Date?
    var revision: UInt64 = 0
    init(element: AXUIElement, info: WindowInfo, launched: Date?) {
        self.element = element; id = info.id; pid = info.pid; self.launched = launched
        application = AXUIElementCreateApplication(info.pid)
    }
}

struct Observation {
    let reference = UUID().uuidString
    let window: String
    let snapshot: WindowSnapshot
    let controls: [ControlReference]
    let imageWidth: Int
    let imageHeight: Int
    let created = ProcessInfo.processInfo.systemUptime
}

@MainActor
final class Windows {
    /// 与握手一致，运行中新增的输入权限由下一次会话声明，权限撤销则立即生效。
    let inputSupported: Bool
    private(set) var references: [String: WindowReference] = [:]
    private var observations: [String: Observation] = [:]
    private var observers: [pid_t: AXObserver] = [:]
    private var displayObserver: NSObjectProtocol?
    private var workspaceObservers: [NSObjectProtocol] = []
    init(inputSupported: Bool) {
        self.inputSupported = inputSupported
        displayObserver = NotificationCenter.default.addObserver(forName: NSApplication.didChangeScreenParametersNotification,
            object: nil, queue: .main) { [weak self] _ in MainActor.assumeIsolated { self?.reviseAll() } }
        for name in [NSWorkspace.activeSpaceDidChangeNotification, NSWorkspace.didActivateApplicationNotification,
                     NSWorkspace.didHideApplicationNotification, NSWorkspace.didUnhideApplicationNotification,
                     NSWorkspace.didTerminateApplicationNotification] {
            workspaceObservers.append(NSWorkspace.shared.notificationCenter.addObserver(forName: name, object: nil, queue: .main) {
                [weak self] _ in MainActor.assumeIsolated { self?.reviseAll() }
            })
        }
    }
    func close() {
        for observer in observers.values { CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode) }
        observers.removeAll(); references.removeAll(); observations.removeAll()
        if let displayObserver { NotificationCenter.default.removeObserver(displayObserver) }
        displayObserver = nil
        for observer in workspaceObservers { NSWorkspace.shared.notificationCenter.removeObserver(observer) }
        workspaceObservers.removeAll()
    }
    private func reviseAll() { for window in references.values { window.revision &+= 1 } }
    func changed(_ element: AXUIElement) {
        var pid: pid_t = 0
        guard AXUIElementGetPid(element, &pid) == .success else { reviseAll(); return }
        for window in references.values where window.pid == pid { window.revision &+= 1 }
    }
    private func track(_ window: WindowReference) throws {
        let pid = window.pid
        if observers[pid] == nil {
            var value: AXObserver?
            let status = AXObserverCreate(pid, { _, element, _, context in
                guard let context else { return }
                let owner = Unmanaged<Windows>.fromOpaque(context).takeUnretainedValue()
                MainActor.assumeIsolated { owner.changed(element) }
            }, &value)
            guard status == .success, let value else { throw DesktopFailure("window_unavailable", "Window event observation is unavailable.") }
            observers[pid] = value
            CFRunLoopAddSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(value), .defaultMode)
        }
        guard let observer = observers[pid] else { return }
        let context = Unmanaged.passUnretained(self).toOpaque()
        for name in [kAXUIElementDestroyedNotification, kAXWindowMovedNotification, kAXWindowResizedNotification,
                     kAXWindowMiniaturizedNotification, kAXWindowDeminiaturizedNotification,
                     kAXTitleChangedNotification, kAXValueChangedNotification] {
            let status = AXObserverAddNotification(observer, window.element, name as CFString, context)
            if ![AXError.success, .notificationAlreadyRegistered, .notificationUnsupported].contains(status) {
                throw DesktopFailure("window_unavailable", "Cannot register window lifecycle notifications.")
            }
        }
    }
    private func untrack(_ window: WindowReference) {
        guard let observer = observers[window.pid] else { return }
        for name in [kAXUIElementDestroyedNotification, kAXWindowMovedNotification, kAXWindowResizedNotification,
                     kAXWindowMiniaturizedNotification, kAXWindowDeminiaturizedNotification,
                     kAXTitleChangedNotification, kAXValueChangedNotification] {
            AXObserverRemoveNotification(observer, window.element, name as CFString)
        }
    }
    func list(checkActivity: @MainActor () throws -> Void) throws -> JSON {
        guard Permissions.current().accessibility else { throw DesktopFailure("accessibility_denied", "Grant Accessibility to Desktop Sidecar, then reset the desktop session.") }
        expire()
        let native = WindowInfo.all()
        let frontmost = NSWorkspace.shared.frontmostApplication?.processIdentifier
        var kept: [String: WindowReference] = [:], result: [JSON] = [], truncated = false
        defer {
            // Esc 中断枚举时保留旧窗口身份，撤销尚未提交到引用表的新观察器。
            for (reference, window) in kept where references[reference] == nil { untrack(window) }
            let active = Set(references.values.map(\.pid))
            for pid in Array(observers.keys) where !active.contains(pid) {
                if let observer = observers.removeValue(forKey: pid) {
                    CFRunLoopRemoveSource(CFRunLoopGetMain(), AXObserverGetRunLoopSource(observer), .defaultMode)
                }
            }
        }
        for app in NSWorkspace.shared.runningApplications where app.processIdentifier != getpid() && app.activationPolicy == .regular {
            try checkActivity()
            let root = AXUIElementCreateApplication(app.processIdentifier)
            AXUIElementSetMessagingTimeout(root, 0.2)
            guard let windows = try? AX.elements(root, kAXWindowsAttribute, limit: 129) else { truncated = true; continue }
            let focused = frontmost == app.processIdentifier ? AX.element(root, kAXFocusedWindowAttribute) : nil
            truncated = truncated || windows.truncated
            for element in windows.items {
                try checkActivity()
                guard let bounds = AX.bounds(element), bounds.width > 0, bounds.height > 0 else { continue }
                let candidates = native.filter { $0.pid == app.processIdentifier && $0.layer == 0 && $0.bounds == bounds }
                guard candidates.count == 1, let info = candidates.first else { truncated = true; continue }
                guard result.count < 128 else { truncated = true; break }
                let previous = references.values.first { $0.id == info.id && $0.pid == info.pid && $0.launched == app.launchDate && CFEqual($0.element, element) }
                let window = previous ?? WindowReference(element: element, info: info, launched: app.launchDate)
                kept[window.reference] = window
                if previous == nil { try track(window) }
                let minimized = AX.bool(element, kAXMinimizedAttribute)
                let foreground = !minimized && info.visible && focused.map { CFEqual(element, $0) } == true
                result.append(.object(["window": .string(window.reference), "title": .string(AX.string(element, kAXTitleAttribute)),
                    "pid": .integer(Int(window.pid)), "bounds": Coordinates.json(bounds),
                    "displayScale": .number(DesktopEnvironment.scale(for: bounds)),
                    "foreground": .bool(foreground), "minimized": .bool(minimized)]))
            }
        }
        try checkActivity()
        for (reference, window) in references where kept[reference] == nil { untrack(window); observations.removeValue(forKey: reference) }
        references = kept
        return .object(["windows": .array(result), "truncated": .bool(truncated)])
    }
    func lookup(_ reference: String) throws -> WindowReference {
        guard Permissions.current().accessibility else {
            observations.removeAll()
            throw DesktopFailure("accessibility_denied", "Accessibility is unavailable; grant permission and reset the session.")
        }
        guard let window = references[reference], let app = NSRunningApplication(processIdentifier: window.pid),
              !app.isTerminated, app.launchDate == window.launched,
              let live = try? AX.elements(window.application, kAXWindowsAttribute, limit: 256),
              live.items.contains(where: { CFEqual($0, window.element) }),
              WindowInfo.current(id: window.id, pid: window.pid) != nil else {
            observations.removeValue(forKey: reference)
            throw DesktopFailure("stale_window", "Window identity expired; enumerate again.")
        }
        return window
    }
    func snapshot(_ window: WindowReference, requireVisible: Bool = true) throws -> WindowSnapshot {
        let permissions = Permissions.current()
        guard permissions.accessibility else { throw DesktopFailure("accessibility_denied", "Accessibility permission was revoked; reset after granting it.") }
        guard let bounds = AX.bounds(window.element), bounds.width > 0, bounds.height > 0,
              let native = WindowInfo.current(id: window.id, pid: window.pid),
              native.bounds == bounds else { throw DesktopFailure("window_changed", "Window geometry changed.") }
        let minimized = AX.bool(window.element, kAXMinimizedAttribute)
        let app = NSRunningApplication(processIdentifier: window.pid)
        let visible = native.visible && app?.isHidden == false
        if requireVisible && (minimized || !visible) { throw DesktopFailure("window_unavailable", "Window is hidden, minimized or on another Space.") }
        return WindowSnapshot(bounds: bounds, scale: DesktopEnvironment.scale(for: bounds), minimized: minimized,
                              visible: visible, applicationActive: app?.isActive == true, revision: window.revision,
                              permissions: permissions, displays: DesktopEnvironment.displays(),
                              allowsControlActions: inputSupported && permissions.input && app.map { DesktopEnvironment.permitsInput($0) } == true)
    }
    /// 首尾完整校验之间只查目标窗口。屏幕、Space 或应用切换都会推进修订号，即使随后恢复也会失效。
    func checkMotion(_ window: WindowReference, observation: Observation, permissions: Permissions) throws {
        let recorded = observation.snapshot
        guard references[window.reference] === window, observations[window.reference]?.reference == observation.reference,
              window.revision == recorded.revision, recorded.permissions == permissions,
              let app = NSWorkspace.shared.frontmostApplication, app.processIdentifier == window.pid,
              !app.isTerminated, !app.isHidden, app.launchDate == window.launched,
              let native = WindowInfo.current(id: window.id, pid: window.pid),
              native.visible, native.bounds == recorded.bounds else {
            throw DesktopFailure("window_changed", "Window, display or permission state changed during movement.")
        }
    }

    func observe(_ reference: String, screenshot: Bool, checkActivity: @MainActor () throws -> Void) async throws -> JSON {
        observations.removeValue(forKey: reference); expire()
        let window = try lookup(reference), before = try snapshot(window)
        let tree = try controls(window, snapshot: before, checkActivity: checkActivity)
        try checkActivity()
        let image = screenshot ? try await Capture.window(window.id, bounds: before.bounds) : nil
        try checkActivity()
        guard before == (try snapshot(lookup(reference))) else { throw DesktopFailure("window_changed", "Window changed while observing.") }
        let observation = Observation(window: reference, snapshot: before, controls: tree.controls,
                                      imageWidth: image?.width ?? 0, imageHeight: image?.height ?? 0)
        observations[reference] = observation
        return .object(["window": .string(reference), "observation": .string(observation.reference),
            "capturedAt": .string(ISO8601DateFormatter().string(from: Date())), "bounds": Coordinates.json(before.bounds),
            "displayScale": .number(before.scale), "coordinateSpace": .string("logical_screen_points"),
            "tree": .object(["nodes": .array(tree.nodes), "truncated": .bool(tree.truncated), "error": tree.error.map(JSON.string) ?? .null]),
            "image": image?.json ?? .null])
    }
    private func controls(_ window: WindowReference, snapshot: WindowSnapshot, checkActivity: @MainActor () throws -> Void) throws
        -> (controls: [ControlReference], nodes: [JSON], truncated: Bool, error: String?) {
        var controls: [ControlReference] = [], nodes: [JSON] = [], truncated = false, failure: String?
        let deadline = ProcessInfo.processInfo.systemUptime + 3
        @MainActor func visit(_ element: AXUIElement, parent: Int, path: [Int], visible: Bool, protected: Bool) throws {
            try checkActivity()
            guard controls.count < 256 else { truncated = true; return }
            guard ProcessInfo.processInfo.systemUptime < deadline else { truncated = true; failure = "accessibility_timeout"; return }
            let control = ControlReference(element, window: window, snapshot: snapshot, path: path,
                                           visible: visible, protectedAncestor: protected)
            let index = controls.count
            controls.append(control)
            nodes.append(control.node(index: index, parent: parent, origin: snapshot.bounds.origin))
            let children: (items: [AXUIElement], truncated: Bool)
            do { children = try AX.elements(element, kAXChildrenAttribute, limit: path.count < 8 ? 256 - controls.count : 1) }
            catch { truncated = true; failure = "accessibility_unavailable"; return }
            if path.count == 8 { truncated = truncated || !children.items.isEmpty || children.truncated; return }
            truncated = truncated || children.truncated
            guard !children.items.isEmpty else { return }
            let visibleChildren = AX.visibleChildren(element)
            for (position, child) in children.items.enumerated() {
                let exposed = visible && visibleChildren?.contains(where: { CFEqual(child, $0) }) != false
                try visit(child, parent: index, path: path + [position], visible: exposed, protected: control.password)
            }
        }
        try visit(window.element, parent: -1, path: [], visible: true, protected: false)
        return (controls, nodes, truncated, failure)
    }
    func validate(_ reference: String, observation: String) throws -> Observation {
        expire()
        guard let recorded = observations[reference], recorded.reference == observation else {
            throw DesktopFailure("stale_observation", "Observation expired, was consumed or belongs to another session.")
        }
        do {
            guard recorded.snapshot == (try snapshot(lookup(reference))) else {
                throw DesktopFailure("window_changed", "Window, display or permission state changed; observe again.")
            }
        } catch { observations.removeValue(forKey: reference); throw error }
        return recorded
    }
    func invalidate(_ reference: String) { observations.removeValue(forKey: reference) }
    /// 活动结束后保留窗口身份，新一段操作必须重新观察。
    func invalidateObservations() { observations.removeAll() }
    private func expire() {
        let now = ProcessInfo.processInfo.systemUptime
        observations = observations.filter { now - $0.value.created < 120 && references[$0.key] != nil }
    }
}
