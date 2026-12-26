import AppKit
import ApplicationServices
import CryptoKit

/// 只向宿主声明本次观察中实际可用的原生控件动作。
enum ControlAction: String, CaseIterable {
    case invoke
    case setValue = "set_value"

    static func available(input: Bool, role: String, enabled: Bool, password: Bool, visible: Bool) -> ControlAction? {
        guard input, enabled, !password, visible else { return nil }
        switch role {
        case kAXButtonRole: return .invoke
        case kAXTextFieldRole, kAXTextAreaRole: return .setValue
        default: return nil
        }
    }

    func supported(by element: AXUIElement) -> Bool {
        switch self {
        case .invoke:
            var names: CFArray?
            guard AXUIElementCopyActionNames(element, &names) == .success,
                  let actions = names as? [String] else { return false }
            return actions.contains(kAXPressAction)
        case .setValue:
            var writable = DarwinBoolean(false)
            return AXUIElementIsAttributeSettable(element, kAXValueAttribute as CFString, &writable) == .success && writable.boolValue
        }
    }
}

enum ControlRequest {
    case invoke
    case setValue(String)

    var action: ControlAction {
        switch self {
        case .invoke: return .invoke
        case .setValue: return .setValue
        }
    }
}

enum InputEffect: String {
    case unverifiable, confirmed, mismatch

    /// 缺少读回值与读到空字符串含义不同。按原始 UTF-16 序列区分规范等价的不同文本。
    static func compare(_ requested: String, readback: String?) -> InputEffect {
        guard let readback else { return .unverifiable }
        return requested.utf16.elementsEqual(readback.utf16) ? .confirmed : .mismatch
    }
}

extension AX {
    /// 普通控件可以不提供子角色。若查询失败，按受保护控件处理，避免把字段内容作为名称读取。
    static func protected(_ element: AXUIElement) -> Bool {
        AXUIElementSetMessagingTimeout(element, 0.2)
        var value: CFTypeRef?
        switch AXUIElementCopyAttributeValue(element, kAXSubroleAttribute as CFString, &value) {
        case .noValue, .attributeUnsupported: return false
        case .success:
            guard let subrole = value as? String else { return true }
            return subrole == kAXSecureTextFieldSubrole
        default: return true
        }
    }

    /// 部分容器只在可见子集里列出未被滚出视口的控件。缺省时使用窗口和屏幕几何。
    static func visibleChildren(_ parent: AXUIElement) -> [AXUIElement]? {
        var array: CFArray?
        switch AXUIElementCopyAttributeValues(parent, kAXVisibleChildrenAttribute as CFString, 0, 256, &array) {
        case .attributeUnsupported, .noValue: return nil
        case .success: return array as? [AXUIElement] ?? []
        default: return []
        }
    }

    static func belongs(_ element: AXUIElement, to window: WindowReference) -> Bool {
        var pid: pid_t = 0
        guard AXUIElementGetPid(element, &pid) == .success, pid == window.pid,
              let owner = AX.element(element, kAXWindowAttribute) else { return false }
        return CFEqual(window.element, owner)
    }
}

/// 控件只属于生成它的观察。保存原始 AX 身份以及从窗口开始的子节点路径，不按名称重新搜索。
struct ControlReference {
    let element: AXUIElement
    let path: [Int]
    let name: String
    let role: String
    let identifier: String
    let bounds: CGRect?
    let enabled: Bool
    let password: Bool
    let focused: Bool
    let offscreen: Bool
    let action: ControlAction?
    private let valueDigest: SHA256.Digest?

    /// 完整值只在比较时短暂使用。不能读到旧值时不得宣告覆盖能力。
    static func digest(_ value: String?) -> SHA256.Digest? {
        guard let data = value?.data(using: .utf16LittleEndian) else { return nil }
        return SHA256.hash(data: data)
    }

    init(_ element: AXUIElement, window: WindowReference, snapshot: WindowSnapshot,
         path: [Int], visible: Bool, protectedAncestor: Bool, readActions: Bool = true) {
        self.element = element
        self.path = path
        role = AX.string(element, kAXRoleAttribute, limit: 128)
        password = protectedAncestor || AX.protected(element)
        if password { name = "" }
        else {
            let title = AX.string(element, kAXTitleAttribute), description = AX.string(element, kAXDescriptionAttribute)
            if !title.isEmpty { name = title }
            else if !description.isEmpty || role == kAXTextFieldRole || role == kAXTextAreaRole { name = description }
            else { name = AX.string(element, kAXValueAttribute) }
        }
        identifier = AX.string(element, kAXIdentifierAttribute)
        bounds = AX.bounds(element)
        let state = AX.value(element, kAXEnabledAttribute) as? Bool
        enabled = state ?? true
        focused = snapshot.applicationActive && AX.bool(element, kAXFocusedAttribute)
        let clipped = bounds?.intersection(snapshot.bounds) ?? .null
        offscreen = !visible || clipped.isEmpty || !snapshot.displays.contains(where: { $0.bounds.intersects(clipped) })
        let candidate = ControlAction.available(input: readActions && snapshot.allowsControlActions, role: role, enabled: state == true,
                                                password: password, visible: !offscreen)
        guard let candidate, AX.belongs(element, to: window), candidate.supported(by: element) else {
            valueDigest = nil
            action = nil
            return
        }
        if candidate == .setValue {
            valueDigest = Self.digest(AX.value(element, kAXValueAttribute) as? String)
            action = valueDigest == nil ? nil : candidate
        } else {
            valueDigest = nil
            action = candidate
        }
    }

    private func matches(_ other: ControlReference) -> Bool {
        CFEqual(element, other.element) && name == other.name && role == other.role && identifier == other.identifier &&
        bounds == other.bounds && enabled == other.enabled && password == other.password && offscreen == other.offscreen
    }

    private func permits(_ request: ControlRequest, current: ControlReference) -> Bool {
        action == request.action && current.action == action && current.focused == focused && current.valueDigest == valueDigest
    }

    /// 从窗口重新解析同一条路径，拒绝仅名称、位置或自动化标识相同的替代控件。
    @MainActor
    func resolve(in window: WindowReference, snapshot: WindowSnapshot, request: ControlRequest? = nil,
                 checkActivity: @MainActor () throws -> Void) throws -> ControlReference {
        var current = window.element
        let changed = DesktopFailure("window_changed", "The observed control or its visibility changed.")
        for index in path {
            try checkActivity()
            var values: CFArray?
            guard !AX.protected(current),
                  AXUIElementCopyAttributeValues(current, kAXChildrenAttribute as CFString, index, 1, &values) == .success,
                  let child = (values as? [AXUIElement])?.first,
                  AX.visibleChildren(current)?.contains(where: { CFEqual($0, child) }) != false else { throw changed }
            current = child
        }
        try checkActivity()
        guard CFEqual(element, current) else { throw changed }
        let live = ControlReference(current, window: window, snapshot: snapshot, path: path, visible: true,
                                    protectedAncestor: false, readActions: request != nil)
        guard matches(live), live.enabled, !live.offscreen else { throw changed }
        if let request, !permits(request, current: live) { throw changed }
        return live
    }

    func node(index: Int, parent: Int, origin: CGPoint) -> JSON {
        let relative = bounds?.offsetBy(dx: -origin.x, dy: -origin.y)
        return .object(["index": .integer(index), "parent": .integer(parent), "name": .string(name),
            "role": .string(role), "automationId": .string(identifier), "enabled": .bool(enabled),
            "offscreen": .bool(offscreen), "password": .bool(password), "focused": .bool(focused),
            "actions": .array(action.map { [.string($0.rawValue)] } ?? []),
            "bounds": relative.map(Coordinates.json) ?? .null])
    }
}
