import AppKit
import QuartzCore

/// 只有原生输入已提交的动作会改变光晕的按压状态。
enum CursorInteraction: Equatable {
    case click, dragStarted, dragReleased, dragCancelled
    case scroll(horizontal: Int, vertical: Int)
}

final class CursorFeedbackView: NSView {
    private let halo = NSGradient(colorsAndLocations:
        (NSColor(srgbRed: 112/255, green: 206/255, blue: 1, alpha: 0.29), 0),
        (NSColor(srgbRed: 70/255, green: 160/255, blue: 1, alpha: 0.19), 0.31),
        (NSColor(srgbRed: 55/255, green: 125/255, blue: 1, alpha: 0.065), 0.64),
        (NSColor(srgbRed: 64/255, green: 117/255, blue: 1, alpha: 0), 1))
    private let ripple = CAShapeLayer()
    private var visualScale: CGFloat = 0.42
    private var motionEnabled = true
    private var dragging = false
    private var previous: (location: CGPoint, time: CFTimeInterval)?
    private(set) var haloTransform = CGAffineTransform.identity
    var extent: CGFloat { 144 * visualScale }
    var hotspot: CGPoint { CGPoint(x: extent / 2, y: extent / 2) }

    /// 目标边界已经是逻辑点，backing scale 由 AppKit 应用一次。
    func fit(to size: CGSize) -> Bool {
        let shorter = max(1, min(size.width, size.height))
        let scale = (min(0.448, max(0.378, 0.42 * sqrt(shorter / 720))) * 1000).rounded() / 1000
        guard visualScale != scale else { return false }
        visualScale = scale
        if ripple.superlayer != nil { updateRipple() }
        needsDisplay = true
        return true
    }

    /// 系统指针和面板都使用 AppKit 全局坐标，跨屏时允许负原点。
    func frame(at location: CGPoint) -> CGRect {
        CGRect(x: location.x - hotspot.x, y: location.y - hotspot.y, width: extent, height: extent)
    }

    func setMotion(enabled: Bool) {
        guard motionEnabled != enabled else { return }
        motionEnabled = enabled
        resetFeedback()
    }

    /// 只平滑光晕的形变。真实指针的位置未经插值，快速掉头时同一轴向也不发生翻转。
    func track(_ location: CGPoint, at time: CFTimeInterval) {
        guard motionEnabled else { return }
        defer { self.previous = (location, time) }
        guard let previous, time > previous.time else { return }
        let rest: CGFloat = dragging ? 0.84 : 1
        let stationary = CGAffineTransform(scaleX: rest, y: rest)
        guard location != previous.location || haloTransform != stationary else { return }
        let elapsed = CGFloat(time - previous.time)
        guard elapsed < 0.20 else {
            setShape(stationary)
            return
        }
        let dx = location.x - previous.location.x, dy = location.y - previous.location.y
        let distance = hypot(dx, dy)
        let speed = max(0, distance / elapsed - 20)
        let stretch = (dragging ? 0.05 : 0.16) * min(1, speed / 900)
        let x = dx / max(0.001, distance), y = dy / max(0.001, distance)
        // 沿运动方向延展，垂直方向只略微舒展。最大半径为 60 × 1.16，留在 72 点半幅内。
        let base = rest + 0.30 * stretch
        let response: CGFloat = dragging ? 0.045 : (speed > 0 ? 0.060 : 0.10)
        let gain = 1 - exp(-elapsed / response)
        func ease(_ current: CGFloat, _ target: CGFloat) -> CGFloat {
            let value = current + (target - current) * gain
            return abs(value - target) < 0.001 ? target : value
        }
        let cross = ease(haloTransform.b, 0.70 * stretch * x * y)
        setShape(CGAffineTransform(a: ease(haloTransform.a, base + 0.70 * stretch * x * x),
                                   b: cross, c: cross, d: ease(haloTransform.d, base + 0.70 * stretch * y * y),
                                   tx: 0, ty: 0))
    }

    private func setShape(_ value: CGAffineTransform) {
        guard value != haloTransform else { return }
        haloTransform = value
        needsDisplay = true
    }

    override func draw(_ dirtyRect: NSRect) {
        // 系统光标由前台应用拥有，背景面板只绘制透明光晕。
        guard let context = NSGraphicsContext.current?.cgContext else { return }
        context.saveGState()
        defer { context.restoreGState() }
        context.clear(dirtyRect)
        context.translateBy(x: hotspot.x, y: hotspot.y)
        context.concatenate(haloTransform)
        halo?.draw(fromCenter: .zero, radius: 0, toCenter: .zero, radius: 60 * visualScale, options: [])
    }

    private func updateRipple() {
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        ripple.bounds = CGRect(x: -46, y: -46, width: 92, height: 92)
        ripple.position = hotspot
        ripple.setAffineTransform(CGAffineTransform(scaleX: visualScale, y: visualScale))
        ripple.opacity = 0
    }

    /// 点按和成功放下各触发一次涟漪。中断时立即恢复，不给出成功放下的反馈。
    func feedback(_ event: CursorInteraction) {
        guard motionEnabled else { return }
        switch event {
        case .dragStarted:
            clearRipple()
            dragging = true
            return
        case .dragCancelled:
            resetFeedback()
            return
        case .dragReleased:
            guard dragging else { return }
            dragging = false
        case .click, .scroll: break
        }
        guard let layer else { return }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        ripple.removeAllAnimations()
        if ripple.superlayer == nil {
            updateRipple()
            layer.addSublayer(ripple)
        }
        if case .scroll(let x, let y) = event {
            scrollArc(horizontal: x, vertical: y)
            return
        }
        ripple.path = CGPath(ellipseIn: ripple.bounds, transform: nil)
        ripple.fillColor = NSColor(srgbRed: 93/255, green: 180/255, blue: 1, alpha: 0.045).cgColor
        ripple.strokeColor = NSColor(srgbRed: 129/255, green: 206/255, blue: 1, alpha: 1).cgColor
        ripple.lineWidth = 1.7
        let release = event == .dragReleased
        let expansion = CABasicAnimation(keyPath: "transform.scale")
        expansion.fromValue = visualScale * (release ? 0.53 : 0.18)
        expansion.toValue = visualScale * (release ? 0.98 : 1.13)
        expansion.duration = release ? 0.42 : 0.62
        expansion.timingFunction = CAMediaTimingFunction(name: .easeOut)
        ripple.add(expansion, forKey: "expansion")
        let fade = CAKeyframeAnimation(keyPath: "opacity")
        fade.values = [0, release ? 0.46 : 0.74, release ? 0.19 : 0.32, 0]
        fade.keyTimes = [0, 0.08, 0.5, 1]
        fade.duration = expansion.duration
        ripple.add(fade, forKey: "feedback")
    }

    /// 滚动方向以右、上为正。短弧两端逐渐收细，沿方向移动，图层中心保持在热点。
    private func scrollArc(horizontal: Int, vertical: Int) {
        let angle = atan2(-CGFloat(horizontal), CGFloat(vertical))
        let rotation = CGAffineTransform(rotationAngle: angle)
        func arc(offset: CGFloat) -> CGPath {
            let path = CGMutablePath()
            path.move(to: CGPoint(x: -21, y: 19 + offset), transform: rotation)
            path.addQuadCurve(to: CGPoint(x: 21, y: 19 + offset), control: CGPoint(x: 0, y: 38 + offset), transform: rotation)
            path.addQuadCurve(to: CGPoint(x: -21, y: 19 + offset), control: CGPoint(x: 0, y: 32 + offset), transform: rotation)
            path.closeSubpath()
            return path
        }
        let end = arc(offset: 14)
        ripple.path = end
        ripple.strokeColor = nil
        ripple.fillColor = NSColor(srgbRed: 75/255, green: 182/255, blue: 1, alpha: 1).cgColor
        let travel = CABasicAnimation(keyPath: "path")
        travel.fromValue = arc(offset: -6)
        travel.toValue = end
        travel.duration = 0.38
        travel.timingFunction = CAMediaTimingFunction(name: .linear)
        ripple.add(travel, forKey: "scroll")
        let fade = CAKeyframeAnimation(keyPath: "opacity")
        fade.values = [0, 0.67, 0.95, 0.67, 0]
        fade.calculationMode = .cubic
        fade.duration = travel.duration
        ripple.add(fade, forKey: "feedback")
    }

    private func clearRipple() {
        ripple.removeAllAnimations()
        ripple.removeFromSuperlayer()
    }

    /// 清理未完成的反馈与速度采样，唤醒后的第一帧不会把休眠前的位置当作起点。
    func resetFeedback() {
        dragging = false
        previous = nil
        setShape(.identity)
        clearRipple()
    }
}
