import AppKit
import QuartzCore

/// 底光随尺寸和动态效果设置重绘。四边共享流光纹理，位置与纵深由合成器连续插值。
final class EdgeGlowView: NSView {
    private static let blue = NSColor(srgbRed: 56/255, green: 127/255, blue: 1, alpha: 1)
    private static let indigo = NSColor(srgbRed: 64/255, green: 93/255, blue: 1, alpha: 1)
    private static let textures = [
        texture(crest: 0.24, bend: -0.20, lift: 0.22),
        texture(crest: 0.08, bend: 0.12, lift: 0.13),
        texture(crest: 0.31, bend: -0.02, lift: 0.18, reversed: true),
    ].compactMap { $0 }
    private var strips: [CALayer] = []
    private var animatedSize: CGSize?

    private var depth: CGFloat {
        let short = min(bounds.width, bounds.height)
        return min(short * 0.32, min(312, max(188, short * 0.25)))
    }

    /// 四块梯形各填充一次底光。斜边重叠一点并用覆盖混合，避免转角的亮缝和暗缝。
    override func draw(_ dirtyRect: NSRect) {
        let peak: CGFloat = strips.isEmpty ? 0.42 : 0.27
        let tint = strips.isEmpty ? Self.blue : Self.indigo
        let colors = (0...12).map { step in
            let weight = 1 - CGFloat(step) / 12
            return tint.withAlphaComponent(peak * weight * weight).cgColor
        }
        guard depth > 0, let context = NSGraphicsContext.current?.cgContext,
              let gradient = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB),
                                        colors: colors as CFArray, locations: nil) else { return }
        context.saveGState()
        defer { context.restoreGState() }
        context.addPath(CGPath(roundedRect: bounds, cornerWidth: 6, cornerHeight: 6, transform: nil))
        context.clip()
        context.setBlendMode(.copy)
        let origins = [CGPoint(x: bounds.minX, y: bounds.minY), CGPoint(x: bounds.maxX, y: bounds.minY),
                       CGPoint(x: bounds.maxX, y: bounds.maxY), CGPoint(x: bounds.minX, y: bounds.maxY)]
        for (index, origin) in origins.enumerated() {
            let length = index.isMultiple(of: 2) ? bounds.width : bounds.height
            context.saveGState()
            context.translateBy(x: origin.x, y: origin.y)
            context.rotate(by: CGFloat(index) * .pi / 2)
            context.addLines(between: [CGPoint(x: -1, y: 0), CGPoint(x: length + 1, y: 0),
                CGPoint(x: length - depth + 1, y: depth), CGPoint(x: depth - 1, y: depth)])
            context.closePath()
            context.clip()
            context.drawLinearGradient(gradient, start: .zero, end: CGPoint(x: 0, y: depth), options: [])
            context.restoreGState()
        }
    }

    /// 首次使用时烘焙蓝色尾迹和弯向屏内的冰青亮芯。纵向对称，纹理中线始终锚在屏幕边缘。
    private static func texture(crest: Double, bend: Double, lift: Double, reversed: Bool = false) -> CGImage? {
        func falloff(_ distance: Double) -> Double {
            let weight = max(0, 1 - distance * distance)
            return weight * weight
        }
        let width = 384, height = 224
        var pixels = [UInt8](repeating: 0, count: width * height * 4)
        for column in 0..<width {
            let x = (2 * Double(column) / Double(width - 1) - 1) * (reversed ? -1 : 1)
            let plume = falloff((x - 0.08) / (x < 0.08 ? 1.08 : 0.89))
            let leading = falloff((x - crest) / (x < crest ? crest + 0.86 : 0.48))
            let fold = falloff((x - bend) / 0.66)
            let center = 0.02 + lift * fold
            let softness = 0.12 + 0.10 * fold
            for row in 0..<height {
                let inward = abs(2 * Double(row) / Double(height - 1) - 1)
                let distance = inward / (0.76 + 0.24 * plume)
                let fade = max(0, 1 - distance * distance)
                let core = 0.68 * leading * falloff((inward - center) / softness)
                let tail = 0.48 * plume * fade * fade * fade * (1 - core)
                // 按预乘透明度存储，纹理缩放到全透明边缘时不会带出黑边。
                let index = 4 * (row * width + column)
                pixels[index] = UInt8(116 * core + (76 - 34 * leading) * tail + 0.5)
                pixels[index + 1] = UInt8(234 * core + (98 + 58 * leading) * tail + 0.5)
                let alpha = UInt8(255 * (core + tail) + 0.5)
                pixels[index + 2] = alpha
                pixels[index + 3] = alpha
            }
        }
        guard let provider = CGDataProvider(data: Data(pixels) as CFData) else { return nil }
        let layout = CGBitmapInfo(rawValue: CGBitmapInfo.byteOrder32Big.rawValue | CGImageAlphaInfo.premultipliedLast.rawValue)
        return CGImage(width: width, height: height, bitsPerComponent: 8, bitsPerPixel: 32, bytesPerRow: 4 * width,
                       space: CGColorSpace(name: CGColorSpace.sRGB) ?? CGColorSpaceCreateDeviceRGB(),
                       bitmapInfo: layout, provider: provider, decode: nil, shouldInterpolate: true, intent: .defaultIntent)
    }

    /// 同一光晕在四条边使用相同的时间原点、周长相位和扩散曲线。
    private struct Wave {
        let image: CGImage
        let phase: CGFloat
        let speed: CGFloat
        let radius: CGFloat
        let depth: CGFloat
        let intensity: Float
        let spreadDuration = Double.random(in: 1.45...3.8)
        let spreadOffset = Double.random(in: 0...8)

        @MainActor func place(on strip: CALayer, offset: CGFloat, perimeter: CGFloat, start: CFTimeInterval) {
            let glow = CALayer()
            glow.contents = image
            glow.bounds = CGRect(x: 0, y: 0, width: 2 * radius, height: 2 * depth)
            glow.opacity = intensity
            // 循环跳转发生在裁剪区之外；相邻边只相差其起点在周长上的距离。
            let distance = (phase - offset + radius + perimeter).truncatingRemainder(dividingBy: perimeter)
            glow.position = CGPoint(x: distance - radius, y: strip.bounds.height)
            strip.addSublayer(glow)
            let travel = CABasicAnimation(keyPath: "position.x")
            travel.fromValue = speed > 0 ? -radius : perimeter - radius
            travel.toValue = speed > 0 ? perimeter - radius : -radius
            travel.beginTime = start
            travel.timeOffset = Double((speed > 0 ? distance : perimeter - distance) / abs(speed))
            travel.duration = Double(perimeter / abs(speed))
            travel.timingFunction = CAMediaTimingFunction(name: .linear)
            travel.repeatCount = .infinity
            glow.add(travel, forKey: "travel")
            let spread = CABasicAnimation(keyPath: "transform.scale.y")
            spread.fromValue = 0.60; spread.toValue = 1
            spread.beginTime = start
            spread.duration = spreadDuration
            spread.timeOffset = spreadOffset
            spread.autoreverses = true
            spread.timingFunction = CAMediaTimingFunction(name: .easeInEaseOut)
            spread.repeatCount = .infinity
            glow.add(spread, forKey: "spread")
        }
    }

    /// 每屏随机错开起点、长度和速度，两段较短的逆流穿过舒展的主流。
    private func waves(perimeter: CGFloat) -> [Wave] {
        let palette = [0, 1, 2, 0, 0, 1, 2, 1]
        let spacing = perimeter / CGFloat(palette.count)
        let origin = CGFloat.random(in: 0..<perimeter)
        return palette.enumerated().map { index, tint in
            let reverse = tint == 2
            let phase = origin + spacing * (CGFloat(index) + CGFloat.random(in: -0.26...0.26))
            return Wave(image: Self.textures[tint], phase: phase,
                        speed: reverse ? -CGFloat.random(in: 130...190) : CGFloat.random(in: 195...300),
                        radius: spacing * CGFloat.random(in: reverse ? 0.44...0.75 : 0.92...1.42),
                        depth: depth * CGFloat.random(in: 0.78...1),
                        intensity: reverse ? .random(in: 0.51...0.69) : .random(in: 0.84...1))
        }
    }

    /// 两边在角落沿对角线交接。离哪条边更近就保留哪条亮芯，避免横竖亮带交叉。
    private func cornerMask(for bounds: CGRect) -> CALayer {
        let mask = CALayer()
        mask.frame = bounds
        mask.shouldRasterize = true
        let center = CALayer()
        center.frame = bounds.insetBy(dx: bounds.height - 1, dy: 0)
        center.backgroundColor = NSColor.white.cgColor
        mask.addSublayer(center)
        let weights: [CGFloat] = [0, 0.05, 0.26, 0.56, 0.84, 0.97, 1]
        for right in [false, true] {
            let corner = CAGradientLayer()
            corner.frame = CGRect(x: right ? bounds.width - bounds.height : 0, y: 0,
                                  width: bounds.height, height: bounds.height)
            corner.startPoint = CGPoint(x: right ? 1 : 0, y: 0)
            corner.endPoint = CGPoint(x: right ? 0 : 1, y: 1)
            corner.locations = [0.36, 0.40, 0.45, 0.50, 0.55, 0.60, 0.64]
            corner.colors = weights.map { NSColor.white.withAlphaComponent($0).cgColor }
            mask.addSublayer(corner)
        }
        return mask
    }

    /// 每边只合成受裁剪的区域，分组透明度限制多条流光相遇时的亮度。
    private func strip(length: CGFloat, center: CGPoint, rotation: CGFloat) -> CALayer {
        let strip = CALayer()
        strip.bounds = CGRect(x: 0, y: 0, width: length, height: depth)
        strip.position = center
        strip.setAffineTransform(CGAffineTransform(rotationAngle: rotation))
        strip.masksToBounds = true
        strip.allowsGroupOpacity = true
        strip.opacity = 0.63
        strip.mask = cornerMask(for: strip.bounds)
        return strip
    }

    /// 尺寸不变时保留当前相位，休眠、移除显示器和退出活动时立即释放所有循环动画。
    func setMotion(enabled: Bool) {
        let size = enabled && depth > 0 && Self.textures.count == 3 ? bounds.size : nil
        guard animatedSize != size else { return }
        CATransaction.begin()
        CATransaction.setDisableActions(true)
        defer { CATransaction.commit() }
        for strip in strips {
            strip.sublayers?.forEach { $0.removeAllAnimations() }
            strip.removeFromSuperlayer()
        }
        strips.removeAll()
        animatedSize = nil
        needsDisplay = true
        guard let layer, let size else { return }
        animatedSize = size
        let w = size.width, h = size.height, inset = depth / 2
        strips = [
            strip(length: w, center: CGPoint(x: w/2, y: h - inset), rotation: 0),
            strip(length: h, center: CGPoint(x: w - inset, y: h/2), rotation: -.pi/2),
            strip(length: w, center: CGPoint(x: w/2, y: inset), rotation: -.pi),
            strip(length: h, center: CGPoint(x: inset, y: h/2), rotation: -3 * .pi/2),
        ]
        let perimeter = 2 * (w + h)
        let profiles = waves(perimeter: perimeter)
        let start = layer.convertTime(CACurrentMediaTime(), from: nil)
        var offset: CGFloat = 0
        for strip in strips {
            layer.addSublayer(strip)
            for wave in profiles { wave.place(on: strip, offset: offset, perimeter: perimeter, start: start) }
            offset += strip.bounds.width
        }
    }
}
