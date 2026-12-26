using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Threading;
using Microsoft.Win32.SafeHandles;

namespace DesktopSidecar;

/// <summary>活动持有独立的指针消息循环。整屏柔光由另一条线程绘制，不能阻塞定位和 Esc。</summary>
internal sealed class InputSurface : IDisposable
{
    private readonly Thread thread;
    private readonly Dispatcher dispatcher;
    private readonly HookCallback keyboardCallback;
    private readonly CursorCallback cursorCallback;
    private nint keyboard;
    private nint cursorEvents;
    private ScreenGlows? glows;
    private OperationPointerWindow? pointer;
    private SystemCursorManager? cursors;
    private DispatcherTimer? pointerClock;
    private MotionSampler? sampler;
    private nint target;
    private int samplePending;
    private int stopped;
    private bool allowBackground;
    private int cursorHideAdjustments;
    private uint attachedCursorThread;
    private nint previousCursor;
    private DesktopError? visualError;

    internal InputSurface()
    {
        keyboardCallback = KeyboardHook;
        cursorCallback = OnCursorMoved;
        var ready = new TaskCompletionSource<Dispatcher>(TaskCreationOptions.RunContinuationsAsynchronously);
        thread = new Thread(() =>
        {
            Dispatcher loop = Dispatcher.CurrentDispatcher;
            nint module = GetModuleHandle(null);
            keyboard = SetWindowsHookEx(13, keyboardCallback, module, 0);
            if (keyboard == nint.Zero)
            {
                ready.SetException(new DesktopError("input_monitor_unavailable", "Cannot monitor Esc."));
                return;
            }
            ready.SetResult(loop);
            try { Dispatcher.Run(); }
            finally { StopListening(); }
        }) { IsBackground = true, Name = "Desktop pointer and Escape" };
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        dispatcher = ready.Task.GetAwaiter().GetResult();
    }

    internal bool Stopped => Volatile.Read(ref stopped) != 0;

    /// <summary>仅在首次请求或显示器拓扑变化时重建屏幕覆盖层。Esc 后禁止后续请求重新亮起。</summary>
    internal void EnsureActivity()
    {
        if (Stopped) throw new DesktopError("input_stopped", "Esc stopped desktop control for this turn.");
        dispatcher.Invoke(() =>
        {
            CheckEscape();
            try
            {
                glows ??= new ScreenGlows(OnDisplayFailure);
                glows.Show(GlowPreview.Displays());
                if (pointer is null)
                {
                    pointer = new OperationPointerWindow();
                    SamplePointer(true);
                    cursors = SystemCursorManager.Start();
                    SamplePointer();
                    pointer.Show();
                    Volatile.Write(ref visualError, null);
                    // 位置通知不拦截输入。时钟只负责补齐系统合并的移动、姿态回弹及守护检查。
                    cursorEvents = SetWinEventHook(0x800B, 0x800B, nint.Zero, cursorCallback, 0, 0, 0);
                    sampler = new MotionSampler(RequestPointerSample);
                    pointerClock = new DispatcherTimer(TimeSpan.FromMilliseconds(10), DispatcherPriority.Render,
                        (_, _) => RefreshPointer(true), dispatcher);
                }
            }
            catch (Exception error) when (error is Win32Exception or InvalidOperationException or DesktopError)
            {
                CloseVisuals();
                if (error is DesktopError) throw;
                throw new DesktopError("overlay_unavailable", "Cannot show the desktop control indicator.");
            }
        });
        CheckEscape();
    }

    /// <summary>仅响应 OBJID_CURSOR 的位置变化，回调不读取、拦截或重放鼠标输入。</summary>
    private void OnCursorMoved(nint hook, uint kind, nint window, int objectId, int childId, uint eventThread, uint time)
    {
        if (objectId == -9 && childId == 0 && hook == cursorEvents && !Stopped) RequestPointerSample();
    }

    /// <summary>先停采样，再交还系统光标。Esc 在没有后续请求时也会立即走到这里。</summary>
    private void CloseVisuals()
    {
        if (cursorEvents != nint.Zero) UnhookWinEvent(cursorEvents);
        cursorEvents = nint.Zero;
        pointerClock?.Stop();
        pointerClock = null;
        sampler?.Dispose();
        sampler = null;
        try { cursors?.Dispose(); }
        finally
        {
            cursors = null;
            try { pointer?.Dispose(); }
            finally
            {
                pointer = null;
                glows?.Dispose();
                glows = null;
            }
        }
    }

    internal void BeginInput(nint window, NativeWindows.WindowBounds bounds, bool permitBackground = false)
    {
        CheckEscape();
        target = window;
        allowBackground = permitBackground;
        dispatcher.Invoke(() =>
        {
            CheckEscape();
            if (pointer is null) throw new DesktopError("overlay_unavailable", "The operation pointer is unavailable.");
            pointer.SetTargetSize(bounds.Width, bounds.Height);
            SamplePointer(true);
        });
    }

    internal void CheckEscape()
    {
        if (Stopped) throw new DesktopError("user_interrupted", "Esc interrupted desktop control. Do not retry.");
    }

    private void OnDisplayFailure(ScreenGlows failed)
    {
        dispatcher.BeginInvoke(DispatcherPriority.Send, new Action(() =>
        {
            if (glows != failed) return;
            Volatile.Write(ref visualError, new DesktopError("overlay_unavailable", "Cannot update the display layout."));
            CloseVisuals();
        }));
    }

    internal void CheckActivity()
    {
        CheckEscape();
        if (Volatile.Read(ref visualError) is DesktopError error) throw error;
    }

    internal void Check()
    {
        CheckActivity();
        if (!allowBackground && NativeInput.Foreground != target)
            throw new DesktopError("focus_changed", "Target lost foreground focus; input stopped.");
    }

    /// <summary>反馈只在成功提交后异步绘制，拖拽释放和下一次输入都无需等待画面。</summary>
    internal void Feedback(PointerAction action)
    {
        if (Stopped) return;
        dispatcher.BeginInvoke(DispatcherPriority.Send, new Action(() =>
        {
            if (Stopped) return;
            RefreshPointer();
            pointer?.Feedback(action);
        }));
    }

    internal void Scroll(int horizontal, int vertical)
    {
        dispatcher.BeginInvoke(DispatcherPriority.Send, new Action(() =>
        {
            if (Stopped) return;
            RefreshPointer();
            pointer?.Scroll(horizontal, vertical);
        }));
    }

    /// <summary>低刷新率下也跟随已经提交的移动。最多保留一次待执行采样，不跨线程传递旧坐标。</summary>
    internal void RequestPointerSample()
    {
        if (Interlocked.Exchange(ref samplePending, 1) != 0) return;
        dispatcher.BeginInvoke(DispatcherPriority.Send, new Action(() =>
        {
            Volatile.Write(ref samplePending, 0);
            RefreshPointer();
        }));
    }

    /// <summary>等待模型期间仍跟随用户移动，若指针或守护失效则立即交还系统光标。</summary>
    private void RefreshPointer(bool draw = false)
    {
        if (pointer is null || Stopped) return;
        try
        {
            if (draw && cursors is not { Exited: false })
                throw new DesktopError("cursor_unavailable", "The system cursor manager stopped.");
            SamplePointer(draw);
        }
        catch (Exception error) when (error is Win32Exception or DesktopError)
        {
            Volatile.Write(ref visualError, new DesktopError("overlay_unavailable", "Cannot update the operation pointer."));
            CloseVisuals();
        }
    }

    /// <summary>代理指针仅展示系统已经到达的位置，不预测或重放移动。</summary>
    private void SamplePointer(bool draw = false)
    {
        if (!GetCursorPos(out NativeInput.Point position))
            throw new DesktopError("overlay_unavailable", "Cannot read the operation pointer position.");
        pointer?.MoveTo(position.X, position.Y, draw);
        sampler?.Observe(position);
    }

    /// <summary>在目标窗口的输入线程隐藏系统光标，并记录需要恢复的显示计数。</summary>
    internal void HideNativeCursor(nint window)
    {
        if (cursorHideAdjustments != 0) return;
        uint currentThread = GetCurrentThreadId();
        uint targetThread = GetWindowThreadProcessId(window, out _);
        if (targetThread == 0)
            throw new DesktopError("cursor_unavailable", "Cannot identify the target input thread.");
        if (targetThread != currentThread)
        {
            // ShowCursor 的可见计数按输入线程维护；加入目标队列后才会影响目标窗口的原生指针。
            if (!AttachThreadInput(currentThread, targetThread, true))
                throw new DesktopError("cursor_unavailable", "Cannot join the target input thread.");
            attachedCursorThread = targetThread;
        }
        try
        {
            int count = ShowCursor(false);
            cursorHideAdjustments = 1;
            while (count >= 0 && cursorHideAdjustments < 64)
            {
                count = ShowCursor(false);
                cursorHideAdjustments++;
            }
            if (count >= 0)
                throw new DesktopError("cursor_unavailable", "Cannot hide the native cursor for the input operation.");
            previousCursor = SetCursor(nint.Zero);
        }
        catch
        {
            RestoreNativeCursor();
            throw;
        }
    }

    /// <summary>仅撤销本次隐藏产生的显示计数，保留用户或其他线程原有状态。</summary>
    internal void RestoreNativeCursor()
    {
        for (int index = 0; index < cursorHideAdjustments; index++) ShowCursor(true);
        cursorHideAdjustments = 0;
        if (previousCursor != nint.Zero)
        {
            _ = SetCursor(previousCursor);
            previousCursor = nint.Zero;
        }
        if (attachedCursorThread != 0)
        {
            _ = AttachThreadInput(GetCurrentThreadId(), attachedCursorThread, false);
            attachedCursorThread = 0;
        }
    }

    /// <summary>只响应外部 Esc 按下，钩子不等待渲染；自身发往目标应用的 Esc 正常透传。</summary>
    private nint KeyboardHook(int code, nint message, nint data)
    {
        if (code >= 0 && (message == 0x0100 || message == 0x0104))
        {
            KeyEvent key = Marshal.PtrToStructure<KeyEvent>(data);
            if (key.Key == 0x1B && key.Extra != NativeInput.InjectionTag && Interlocked.Exchange(ref stopped, 1) == 0)
            {
                Dispatcher.CurrentDispatcher.BeginInvoke(DispatcherPriority.Send, new Action(() =>
                {
                    StopListening();
                    CloseVisuals();
                }));
            }
        }
        return CallNextHookEx(nint.Zero, code, message, data);
    }

    /// <summary>在安装线程上注销；用户退出后，即使宿主仍在等待模型也不再监听键盘。</summary>
    private void StopListening()
    {
        if (keyboard == nint.Zero) return;
        UnhookWindowsHookEx(keyboard);
        keyboard = nint.Zero;
    }

    public void Dispose()
    {
        try
        {
            dispatcher.Invoke(CloseVisuals);
        }
        finally
        {
            dispatcher.BeginInvoke(new Action(dispatcher.InvokeShutdown), DispatcherPriority.Send);
            thread.Join();
        }
        GC.KeepAlive(keyboardCallback);
        GC.KeepAlive(cursorCallback);
    }

    [StructLayout(LayoutKind.Sequential)] private struct KeyEvent
    { internal uint Key, Scan, Flags, Time; internal nuint Extra; }
    private delegate nint HookCallback(int code, nint message, nint data);
    private delegate void CursorCallback(nint hook, uint kind, nint window, int objectId, int childId, uint eventThread, uint time);
    [DllImport("user32.dll")] private static extern nint SetWinEventHook(uint first, uint last, nint module,
        CursorCallback callback, uint process, uint thread, uint flags);
    [DllImport("user32.dll")] private static extern bool UnhookWinEvent(nint hook);
    [DllImport("user32.dll", SetLastError = true)] private static extern nint SetWindowsHookEx(int kind, HookCallback callback, nint module, uint thread);
    [DllImport("user32.dll")] private static extern bool UnhookWindowsHookEx(nint hook);
    [DllImport("user32.dll")] private static extern nint CallNextHookEx(nint hook, int code, nint message, nint data);
    [DllImport("user32.dll")] private static extern int ShowCursor(bool show);
    [DllImport("user32.dll")] private static extern nint SetCursor(nint cursor);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint window, out uint process);
    [DllImport("user32.dll")] private static extern bool AttachThreadInput(uint current, uint target, bool attach);
    [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode)] private static extern nint GetModuleHandle(string? module);
    [DllImport("user32.dll")] private static extern bool GetCursorPos(out NativeInput.Point point);

    /// <summary>系统可合并直接定位产生的通知。仅在连续移动期间短时补采样，不更改系统定时器精度。</summary>
    private sealed class MotionSampler : MotionTimer
    {
        private readonly RegisteredWaitHandle registration;
        private NativeInput.Point? previous;
        private long lastMotion;

        internal MotionSampler(Action sample)
        {
            registration = ThreadPool.RegisterWaitForSingleObject(this, (_, _) => sample(), null, Timeout.Infinite, false);
        }

        internal void Observe(NativeInput.Point position)
        {
            if (previous is not NativeInput.Point last || position.X != last.X || position.Y != last.Y)
            {
                previous = position;
                if (lastMotion == 0) Arm(TimeSpan.FromMilliseconds(2), 2);
                lastMotion = Stopwatch.GetTimestamp();
            }
            else if (lastMotion != 0 && Stopwatch.GetElapsedTime(lastMotion).TotalMilliseconds >= 150)
            {
                Cancel();
                lastMotion = 0;
            }
        }

        protected override void Dispose(bool disposing)
        {
            if (disposing) registration.Unregister(null);
            base.Dispose(disposing);
        }

    }
}

/// <summary>用独立的高精度等待句柄调度指针，输入和位置采样各自持有，不改变系统时钟分辨率。</summary>
internal class MotionTimer : WaitHandle
{
    internal MotionTimer()
    {
        SafeWaitHandle = CreateWaitableTimerEx(nint.Zero, null, 2, 0x00100002);
        if (SafeWaitHandle.IsInvalid) throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    protected void Arm(TimeSpan delay, int period)
    {
        long due = -delay.Ticks;
        if (!SetWaitableTimer(SafeWaitHandle, ref due, period, nint.Zero, nint.Zero, false))
            throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    protected void Cancel()
    {
        if (!CancelWaitableTimer(SafeWaitHandle)) throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    /// <summary>以起点为基准等待下一帧。校验耗时跨帧时跳过旧帧，最后一次精确等待终点。</summary>
    internal void WaitNext(Stopwatch elapsed, int? durationMs = null)
    {
        const int framesPerSecond = 120;
        long now = elapsed.Elapsed.Ticks;
        long frame = now * framesPerSecond / TimeSpan.TicksPerSecond + 1;
        long deadline = frame * TimeSpan.TicksPerSecond / framesPerSecond;
        if (durationMs is int limit) deadline = Math.Min(deadline, limit * TimeSpan.TicksPerMillisecond);
        if (deadline <= now) return;
        Arm(TimeSpan.FromTicks(deadline - now), 0);
        WaitOne();
    }

    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    private static extern SafeWaitHandle CreateWaitableTimerEx(nint attributes, string? name, uint flags, uint access);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool SetWaitableTimer(SafeWaitHandle timer, ref long due, int period, nint callback, nint state, bool resume);
    [DllImport("kernel32.dll", SetLastError = true)]
    private static extern bool CancelWaitableTimer(SafeWaitHandle timer);
}

/// <summary>所有屏幕共用一个柔光调度线程。屏幕布局不变时，输入线程不等待任何绘制。</summary>
internal sealed class ScreenGlows : IDisposable
{
    private readonly Thread thread;
    private readonly Dispatcher dispatcher;
    private readonly Dictionary<GlowPreview.ScreenBounds, GlowWindow> windows = new();
    private readonly Action<ScreenGlows> reportFailure;
    private List<GlowPreview.ScreenBounds> displays = new();
    private bool refreshQueued;
    private bool closed;

    internal ScreenGlows(Action<ScreenGlows> reportFailure)
    {
        this.reportFailure = reportFailure;
        var ready = new TaskCompletionSource<Dispatcher>(TaskCreationOptions.RunContinuationsAsynchronously);
        thread = new Thread(() =>
        {
            ready.SetResult(Dispatcher.CurrentDispatcher);
            Dispatcher.Run();
        }) { IsBackground = true, Name = "Desktop edge glow" };
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        dispatcher = ready.Task.GetAwaiter().GetResult();
    }

    internal void Show(List<GlowPreview.ScreenBounds> screens)
    {
        if (!Volatile.Read(ref displays).SequenceEqual(screens) || screens.Count == 0)
            dispatcher.Invoke(() => Apply(screens));
    }

    /// <summary>合并各屏广播，在 WPF 处理完 DPI 变化后重新定位，等待下一次工具请求期间也生效。</summary>
    private void QueueRefresh()
    {
        if (closed || refreshQueued) return;
        refreshQueued = true;
        dispatcher.BeginInvoke(DispatcherPriority.Loaded, new Action(() =>
        {
            refreshQueued = false;
            if (closed) return;
            try { Apply(GlowPreview.Displays()); }
            catch (Exception error) when (error is DesktopError or Win32Exception or InvalidOperationException)
            {
                reportFailure(this);
            }
        }));
    }

    private void Apply(List<GlowPreview.ScreenBounds> screens)
    {
        if (screens.Count == 0)
            throw new DesktopError("overlay_unavailable", "No interactive display is available.");
        foreach (GlowPreview.ScreenBounds screen in screens)
        {
            if (windows.TryGetValue(screen, out GlowWindow? retained))
            {
                retained.FitDisplay();
                continue;
            }
            var window = new GlowWindow(screen) { ExcludeFromCapture = true, DisplayChanged = QueueRefresh };
            windows.Add(screen, window);
            window.Show();
            window.Opacity = 1;
        }
        foreach (var screen in windows.Keys.Except(screens).ToArray())
        {
            windows[screen].Close();
            windows.Remove(screen);
        }
        Volatile.Write(ref displays, screens);
    }

    private void CloseWindows()
    {
        closed = true;
        foreach (GlowWindow window in windows.Values) window.Close();
        windows.Clear();
    }

    public void Dispose()
    {
        try { dispatcher.Invoke(CloseWindows); }
        finally
        {
            dispatcher.BeginInvokeShutdown(DispatcherPriority.Send);
            thread.Join();
        }
    }
}
