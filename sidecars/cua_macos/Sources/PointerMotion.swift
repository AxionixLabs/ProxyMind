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

    /// 校验跨过帧边界时，下一轮已到期。按本轮开始时间选取帧号，避免额外空等一个周期。
    func nextDeadline(startedAt start: Duration, checkedAt elapsed: Duration) -> Duration? {
        guard elapsed < duration else { return nil }
        let frame = Int((start / Duration.seconds(1)) * Double(Self.rate)) + 1
        let next = Duration.seconds(frame) / Self.rate
        let boundary = next > start ? next : Duration.seconds(frame + 1) / Self.rate
        return min(duration, max(elapsed, boundary))
    }

    /// 每个实际投递的位置都先通过实时校验。即使最后一帧超时也只提交一次精确终点。
    @MainActor
    func run(check: () throws -> Void, submit: (Double) throws -> Void) async throws {
        let clock = ContinuousClock()
        let start = clock.now
        while true {
            try Task.checkCancellation()
            let frameStart = start.duration(to: clock.now)
            try check()
            let elapsed = start.duration(to: clock.now)
            try submit(progress(at: elapsed))
            guard let next = nextDeadline(startedAt: frameStart, checkedAt: elapsed) else { return }
            let deadline = start.advanced(by: next)
            if deadline > clock.now {
                try await clock.sleep(until: deadline, tolerance: .zero)
            } else {
                await Task.yield()
            }
        }
    }
}
