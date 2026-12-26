/// 一段指针移动使用同一个单调时钟原点。校验和投递占用本帧时间，错过的采样不补发。
struct PointerMotion {
    private static let rate = 120
    private let duration: Duration

    init(milliseconds: Int) {
        duration = .milliseconds(milliseconds)
    }

    func progress(at elapsed: Duration) -> Double {
        guard elapsed < duration else { return 1 }
        let t = elapsed / duration
        return t * t * (3 - 2 * t)
    }

    func nextDeadline(after elapsed: Duration) -> Duration? {
        guard elapsed < duration else { return nil }
        // 从整帧号计算绝对时间，避免累计取整误差，恰好落在边界时必须前进一帧。
        let frame = Int((elapsed / Duration.seconds(1)) * Double(Self.rate)) + 1
        let next = Duration.seconds(frame) / Self.rate
        return min(duration, next > elapsed ? next : Duration.seconds(frame + 1) / Self.rate)
    }

    /// 每个实际投递的位置都先通过实时校验。即使最后一帧超时也只提交一次精确终点。
    @MainActor
    func run(check: () throws -> Void, submit: (Double) throws -> Void) async throws {
        let clock = ContinuousClock()
        let start = clock.now
        while true {
            try Task.checkCancellation()
            try check()
            let elapsed = start.duration(to: clock.now)
            try submit(progress(at: elapsed))
            if elapsed >= duration { return }
            if let deadline = nextDeadline(after: start.duration(to: clock.now)) {
                try await clock.sleep(until: start.advanced(by: deadline), tolerance: .zero)
            }
        }
    }
}
