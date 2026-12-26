using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using System.Windows.Automation;
using Interop.UIAutomationClient;

namespace DesktopSidecar;

internal sealed class NativeWindows : IDisposable
{
    private const int WindowLimit = 128;
    private static readonly TimeSpan ObservationLifetime = TimeSpan.FromMinutes(2);
    private readonly Dictionary<string, WindowIdentity> windows = new(StringComparer.Ordinal);
    private readonly Dictionary<string, CachedObservation> observations = new(StringComparer.Ordinal);
    private readonly WindowLifetimes lifetimes = new();
    private readonly WindowCapture capture = new();
    // 观察和执行共享同一个 MTA 客户端。旧托管 UIA 客户端会在调用控件前自动激活后台窗口。
    private readonly Lazy<IUIAutomation2> automation = new(() =>
    {
        var client = (IUIAutomation2)new CUIAutomation8();
        client.AutoSetFocus = 0;
        client.ConnectionTimeout = 1500;
        client.TransactionTimeout = 2000;
        return client;
    });
    private NativeInput? input;

    internal static void EnablePhysicalCoordinates() => SetProcessDpiAwarenessContext(new nint(-4));

    /// <summary>首次桌面请求开始活动，后续请求复用同一组可见窗口和退出监听。</summary>
    internal void EnsureActivity()
    {
        input ??= new NativeInput();
        input.EnsureActivity();
    }

    internal void CheckEscape() => input?.CheckEscape();

    /// <summary>结束本轮活动并作废观察。窗口身份跟踪仍归原生会话持有。</summary>
    internal JsonObject EndActivity()
    {
        NativeInput? current = input;
        input = null;
        observations.Clear();
        current?.Dispose();
        return new JsonObject { ["stopped"] = current?.Stopped ?? false };
    }

    internal JsonObject List()
    {
        var result = new JsonArray();
        var live = new Dictionary<string, WindowIdentity>(StringComparer.Ordinal);
        var references = new Dictionary<WindowIdentity, string>();
        foreach (var existing in windows) references.Add(existing.Value, existing.Key);
        var handles = new List<nint>();
        nint foreground = NativeInput.Foreground;
        bool limited = false;
        EnumWindows((handle, parameter) =>
        {
            if (!IsWindowVisible(handle)) return true;
            if (handles.Count >= 512) { limited = true; return false; }
            handles.Add(handle);
            return true;
        }, nint.Zero);
        foreach (nint handle in handles)
        {
            CheckEscape();
            var title = new StringBuilder(1024);
            GetWindowText(handle, title, title.Capacity);
            if (title.Length == 0) continue;
            uint threadId = GetWindowThreadProcessId(handle, out uint pid);
            if (pid == 0 || pid == Environment.ProcessId) continue;
            _ = DwmGetWindowAttribute(handle, 14, out int cloaked, sizeof(int));
            if (cloaked != 0) continue;
            if (result.Count >= WindowLimit) { limited = true; break; }
            WindowBounds bounds;
            try { bounds = Bounds(handle); }
            catch (DesktopError error) when (error.Code == "window_unavailable") { continue; }
            uint dpi = GetDpiForWindow(handle);
            if (dpi == 0) continue;
            WindowStamp stamp = lifetimes.Track(handle);
            if (GetWindowThreadProcessId(handle, out uint currentPid) != threadId || currentPid != pid) continue;
            var identity = new WindowIdentity(handle, pid, threadId, stamp.Generation);
            if (!references.TryGetValue(identity, out string? reference))
                reference = Guid.NewGuid().ToString("N");
            live[reference] = identity;
            result.Add(new JsonObject
            {
                ["window"] = reference, ["title"] = title.ToString(), ["pid"] = pid,
                ["bounds"] = bounds.ToJson(), ["displayScale"] = dpi / 96.0,
                ["minimized"] = IsIconic(handle), ["foreground"] = handle == foreground,
            });
        }
        windows.Clear();
        foreach (var entry in live) windows.Add(entry.Key, entry.Value);
        var retained = new HashSet<nint>();
        foreach (WindowIdentity identity in live.Values) retained.Add(identity.Handle);
        lifetimes.Retain(retained);
        PruneObservations();
        return new JsonObject { ["windows"] = result, ["truncated"] = limited };
    }

    internal async Task<JsonObject> Observe(string reference, bool screenshot, CancellationToken cancellation)
    {
        PruneObservations();
        observations.Remove(reference);
        if (!windows.TryGetValue(reference, out WindowIdentity? identity))
            throw new DesktopError("stale_window", "List windows again; reference is no longer valid.");
        WindowSnapshot snapshot = Snapshot(identity);
        ControlObservation controls = await Task.Run(() => ReadControls(identity, snapshot.Bounds, cancellation), cancellation);
        CheckEscape();
        JsonObject? image = screenshot ? await capture.Capture(identity.Handle, cancellation) : null;
        CheckEscape();
        if (Snapshot(identity) != snapshot)
            throw new DesktopError("window_changed", "Window changed during observation; observe again.");
        string token = Guid.NewGuid().ToString("N");
        DateTimeOffset captured = DateTimeOffset.UtcNow;
        observations[reference] = new CachedObservation(token, snapshot, Stopwatch.GetTimestamp(), controls.Controls,
            image?["width"]?.GetValue<int>() ?? 0, image?["height"]?.GetValue<int>() ?? 0);
        return new JsonObject
        {
            ["window"] = reference, ["observation"] = token,
            ["capturedAt"] = captured.ToString("O"), ["bounds"] = snapshot.Bounds.ToJson(),
            ["displayScale"] = snapshot.Dpi / 96.0, ["coordinateSpace"] = "physical_screen_pixels",
            ["tree"] = controls.Tree, ["image"] = image,
        };
    }

    /// <summary>只验证最新观察的时间、身份和窗口状态，不授予或执行输入。</summary>
    internal JsonObject ValidateObservation(string reference, string token)
    {
        PruneObservations();
        if (!observations.TryGetValue(reference, out CachedObservation? observation) || observation.Token != token)
            throw new DesktopError("stale_observation", "Observation expired or was replaced; observe again.");
        try
        {
            if (Snapshot(observation.Snapshot.Identity) != observation.Snapshot)
                throw new DesktopError("window_changed", "Window changed after observation; observe again.");
            return new JsonObject();
        }
        catch (DesktopError)
        {
            observations.Remove(reference);
            throw;
        }
    }

    /// <summary>显式激活已枚举窗口；成功仍要求重新观察，不复用激活前的缓存。</summary>
    internal JsonObject Activate(string reference, CancellationToken cancellation)
    {
        if (!windows.TryGetValue(reference, out WindowIdentity? identity))
            throw new DesktopError("stale_window", "List windows again before activating.");
        WindowSnapshot snapshot = Snapshot(identity);
        bool desktopTarget = NativeInput.IsDesktopWindow(identity.Handle);
        NativeInput activity = input ?? throw new DesktopError("input_stopped", "Desktop control is inactive.");
        try
        {
            int submitted = activity.Run(identity.Handle, snapshot.Bounds, () => CheckInputSnapshot(snapshot), () => { },
                cancellation, activate: true, allowBackground: desktopTarget);
            return InputResult(submitted);
        }
        finally { observations.Remove(reference); }
    }

    /// <summary>只执行绑定当前观察的输入；窗口、控件和命中检查留在持有原生引用的一侧。</summary>
    internal JsonObject Input(string reference, string token, JsonElement operation, CancellationToken cancellation)
    {
        ValidateObservation(reference, token);
        CachedObservation observation = observations[reference];
        observations.Remove(reference);
        WindowSnapshot snapshot = observation.Snapshot;
        bool desktopTarget = NativeInput.IsDesktopWindow(snapshot.Identity.Handle);
        NativeInput activity = input ?? throw new DesktopError("input_stopped", "Desktop control is inactive.");
        if (InputOperations.Control(operation) is { } request)
        {
            if (request.Index >= observation.Controls.Count || observation.Controls[request.Index].Action != request.Kind)
                throw new DesktopError("input_rejected", "This control did not offer the requested action. Observe again.");
            string effect = activity.RunControl(() => ResolveControl(observation, request), cancellation);
            return InputResult(1, effect);
        }
        var controlsToCheck = new List<ObservedControl>();

        NativeInput.Point Resolve(JsonElement target)
        {
            if (target.TryGetProperty("element", out JsonElement element))
            {
                Program.ValidateFields(target, "element");
                int index = element.GetInt32();
                if (index < 0 || index >= observation.Controls.Count)
                    throw new DesktopError("invalid_target", "Control index is outside this observation.");
                ObservedControl control = observation.Controls[index];
                ValidateControl(control);
                controlsToCheck.Add(control);
                return new NativeInput.Point { X = (int)Math.Round(control.Bounds.X + control.Bounds.Width / 2),
                    Y = (int)Math.Round(control.Bounds.Y + control.Bounds.Height / 2) };
            }
            Program.ValidateFields(target, "x", "y");
            int x = target.GetProperty("x").GetInt32(), y = target.GetProperty("y").GetInt32();
            if (observation.ImageWidth == 0 || observation.ImageHeight == 0 ||
                x < 0 || y < 0 || x >= observation.ImageWidth || y >= observation.ImageHeight)
                throw new DesktopError("invalid_target", "Coordinates require this observation's screenshot and must be inside it.");
            return new NativeInput.Point
            {
                X = snapshot.Bounds.X + (int)Math.Floor((x + 0.5) * snapshot.Bounds.Width / observation.ImageWidth),
                Y = snapshot.Bounds.Y + (int)Math.Floor((y + 0.5) * snapshot.Bounds.Height / observation.ImageHeight),
            };
        }

        void Hit(int x, int y)
        {
            WindowBounds bounds = snapshot.Bounds;
            if (x < bounds.X || y < bounds.Y || x >= bounds.X + bounds.Width || y >= bounds.Y + bounds.Height ||
                (!desktopTarget && !NativeInput.Hits(snapshot.Identity.Handle, x, y)))
                throw new DesktopError("target_obscured", "Input point does not hit the observed target window.");
        }

        ObservedControl? focused = observation.Controls.Find(control => control.Focused);
        Action execute = InputOperations.Prepare(operation, activity, Resolve, Hit, () => CheckKeyboardFocus(focused));
        int submitted = activity.Run(snapshot.Identity.Handle, snapshot.Bounds, () =>
        {
            CheckInputSnapshot(snapshot);
            foreach (ObservedControl control in controlsToCheck) ValidateControl(control);
        }, execute, cancellation, allowBackground: desktopTarget);
        return InputResult(submitted);
    }

    private void CheckInputSnapshot(WindowSnapshot snapshot)
    {
        WindowSnapshot current = Snapshot(snapshot.Identity);
        if (current.Bounds != snapshot.Bounds || current.Dpi != snapshot.Dpi)
        {
            throw new DesktopError("window_changed", "Window geometry changed during input.");
        }
    }

    /// <summary>部分 UIA 提供方会同时标记窗口及子控件，按实际键盘接收者消除歧义。</summary>
    private int[]? KeyboardFocus(nint window)
    {
        if (NativeInput.Foreground != window) return null;
        try { return automation.Value.GetFocusedElement()?.GetRuntimeId(); }
        catch (Exception error) when (ProviderFailure(error)) { return null; }
    }

    /// <summary>窗口仍在前台时也可能切换了编辑框。只核对观察中明确标记的焦点。</summary>
    private void CheckKeyboardFocus(ObservedControl? focused)
    {
        if (focused is null) return;
        try
        {
            var current = automation.Value.GetFocusedElement();
            if (current is not null && automation.Value.CompareElements(focused.Element, current) != 0 &&
                focused.RuntimeId.SequenceEqual(current.GetRuntimeId())) return;
        }
        catch (Exception error) when (ProviderFailure(error))
        {
            throw new DesktopError("focus_changed", "Cannot revalidate keyboard focus. Observe again.");
        }
        throw new DesktopError("focus_changed", "Keyboard focus moved to another control. Observe again.");
    }

    private static void ValidateControl(ObservedControl control)
    {
        try
        {
            IUIAutomationElement current = control.Element;
            if (current.CurrentIsEnabled == 0)
                throw new DesktopError("control_disabled", "The observed control is disabled. Choose an enabled visible control from a fresh observation.");
            var rect = ControlBounds(current.CurrentBoundingRectangle);
            if (control.Password || current.CurrentIsOffscreen != 0 || current.CurrentIsPassword != 0 || rect.IsEmpty)
                throw new DesktopError("control_unavailable", "The observed control is hidden, protected or has no clickable bounds.");
            if (rect != control.Bounds || (current.CurrentName ?? "") != control.Name ||
                (current.CurrentAutomationId ?? "") != control.AutomationId || !current.GetRuntimeId().SequenceEqual(control.RuntimeId))
                throw new DesktopError("control_changed", "Observed control identity, name or bounds changed; observe again.");
        }
        catch (Exception error) when (ProviderFailure(error))
        {
            throw new DesktopError("control_unavailable", "Observed control is no longer accessible.");
        }
    }

    private static bool ProviderFailure(Exception error) => error is
        InvalidOperationException or COMException or UnauthorizedAccessException or
        NotSupportedException or ArgumentException or TimeoutException;

    private static System.Windows.Rect ControlBounds(tagRECT rect) =>
        rect.right <= rect.left || rect.bottom <= rect.top ? System.Windows.Rect.Empty :
            new System.Windows.Rect(rect.left, rect.top, (double)rect.right - rect.left, (double)rect.bottom - rect.top);

    private static byte[] ValueDigest(string value) => SHA256.HashData(MemoryMarshal.AsBytes(value.AsSpan()));

    /// <summary>只为支持对应 UIA 模式的控件声明动作。源文本不进入观察缓存或协议。</summary>
    private static string? AvailableAction(IUIAutomationElement element, int role, out byte[]? digest)
    {
        digest = null;
        try
        {
            if (role == ControlType.Button.Id && element.GetCurrentPattern(InvokePattern.Pattern.Id)
                is IUIAutomationInvokePattern) return "invoke";
            if (role == ControlType.Edit.Id && element.GetCurrentPattern(ValuePattern.Pattern.Id)
                is IUIAutomationValuePattern value && value.CurrentIsReadOnly == 0 && value.CurrentValue is string text)
            {
                digest = ValueDigest(text);
                return "set_value";
            }
        }
        catch (Exception error) when (ProviderFailure(error)) { return null; }
        return null;
    }

    /// <summary>沿 UIA 控件树核对归属，防止跨窗口重挂或同位置替换后把输入给另一个控件。</summary>
    private bool BelongsToWindow(ObservedControl control, WindowIdentity identity)
    {
        IUIAutomationElement? element = control.Element;
        if (element.CurrentProcessId != identity.Pid || element.CurrentControlType != control.Role) return false;
        IUIAutomation2 client = automation.Value;
        var root = client.ElementFromHandle(identity.Handle);
        var walker = client.ControlViewWalker;
        for (int depth = 0; depth <= 8 && element is not null; depth++)
        {
            if (element.CurrentIsPassword != 0) return false;
            if (client.CompareElements(element, root) != 0) return true;
            element = walker.GetParentElement(element);
        }
        return false;
    }

    private Func<string> ResolveControl(CachedObservation observation, InputOperations.ControlRequest request)
    {
        ObservedControl control = observation.Controls[request.Index];
        WindowIdentity identity = observation.Snapshot.Identity;
        try
        {
            if (!BelongsToWindow(control, identity) || (control.Element.CurrentHasKeyboardFocus != 0) != control.Focused)
                throw new DesktopError("window_changed", "Control ownership or focus changed. Observe again.");
            ValidateControl(control);
            Action submit;
            IUIAutomationValuePattern? readBack = null;
            if (request.Kind == "invoke" && control.Element.GetCurrentPattern(InvokePattern.Pattern.Id)
                is IUIAutomationInvokePattern press)
                submit = press.Invoke;
            else if (request.Kind == "set_value" && request.Value is string text &&
                control.Element.GetCurrentPattern(ValuePattern.Pattern.Id) is IUIAutomationValuePattern value &&
                value.CurrentIsReadOnly == 0 && value.CurrentValue is string current && control.ValueDigest is { } digest &&
                ValueDigest(current).AsSpan().SequenceEqual(digest))
            {
                submit = () => value.SetValue(text);
                readBack = value;
            }
            else throw new DesktopError("window_changed", "Control capability or contents changed. Observe again.");
            if (Snapshot(identity) != observation.Snapshot || Stopwatch.GetElapsedTime(observation.Completed) >= ObservationLifetime)
                throw new DesktopError("window_changed", "Window or observation changed. Observe again.");
            return () => SubmitControl(submit, control, identity, readBack, request.Value);
        }
        catch (Exception error) when (ProviderFailure(error))
        {
            throw new DesktopError("window_changed", "Control is no longer accessible. Observe again.");
        }
    }

    /// <summary>调用返回后单独核对原控件。提供方报错时动作可能已生效，禁止重发。</summary>
    private string SubmitControl(Action submit, ObservedControl control, WindowIdentity identity,
        IUIAutomationValuePattern? readBack, string? expected)
    {
        try { submit(); }
        catch (Exception error) when (ProviderFailure(error))
        {
            throw new DesktopError("input_interrupted", "Control submission outcome is unknown. Observe again. Never replay.");
        }
        if (readBack is null) return "unverifiable";
        try
        {
            if (!BelongsToWindow(control, identity) || control.Element.CurrentIsPassword != 0 ||
                !control.Element.GetRuntimeId().SequenceEqual(control.RuntimeId) || readBack.CurrentValue is not string actual)
                return "unverifiable";
            return string.Equals(expected, actual, StringComparison.Ordinal) ? "confirmed" : "mismatch";
        }
        catch (Exception error) when (ProviderFailure(error)) { return "unverifiable"; }
    }

    private static JsonObject InputResult(int submitted, string effect = "unverifiable") => new()
        { ["eventsSubmitted"] = submitted, ["requiresObservation"] = true, ["effect"] = effect };

    /// <summary>在事件版本前后检查原生身份、可见性、位置和 DPI，拒绝混合状态。</summary>
    private WindowSnapshot Snapshot(WindowIdentity identity)
    {
        WindowStamp? before = lifetimes.Read(identity.Handle);
        if (before is null || before.Generation != identity.Generation || !IsWindow(identity.Handle) ||
            GetWindowThreadProcessId(identity.Handle, out uint pid) != identity.ThreadId || pid != identity.Pid)
            throw new DesktopError("stale_window", "Window lifetime changed; list windows again.");
        _ = DwmGetWindowAttribute(identity.Handle, 14, out int cloaked, sizeof(int));
        if (IsIconic(identity.Handle) || !IsWindowVisible(identity.Handle) || cloaked != 0)
            throw new DesktopError("window_unavailable", "Window is minimized, hidden or cloaked.");
        WindowBounds bounds = Bounds(identity.Handle);
        uint dpi = GetDpiForWindow(identity.Handle);
        if (dpi == 0) throw new DesktopError("window_unavailable", "Window DPI is unavailable.");
        WindowStamp? after = lifetimes.Read(identity.Handle);
        if (after != before) throw new DesktopError("window_changed", "Window changed during validation.");
        return new WindowSnapshot(identity, bounds, dpi, before.Revision);
    }

    /// <summary>按单调时钟淘汰过期观察，每个仍在枚举范围的窗口至多保留一条元数据。</summary>
    private void PruneObservations()
    {
        foreach (var entry in new List<KeyValuePair<string, CachedObservation>>(observations))
            if (!windows.ContainsKey(entry.Key) || Stopwatch.GetElapsedTime(entry.Value.Completed) >= ObservationLifetime)
                observations.Remove(entry.Key);
    }

    /// <summary>释放窗口事件线程与全部会话引用。</summary>
    public void Dispose()
    {
        try { input?.Dispose(); }
        finally
        {
            try { capture.Dispose(); }
            finally
            {
                lifetimes.Dispose();
                observations.Clear();
                windows.Clear();
            }
        }
    }

    private ControlObservation ReadControls(WindowIdentity identity, WindowBounds bounds, CancellationToken cancellation)
    {
        var nodes = new JsonArray();
        var controls = new List<ObservedControl>();
        bool truncated = false;
        try
        {
            IUIAutomation2 client = automation.Value;
            var walker = client.ControlViewWalker;
            var cache = client.CreateCacheRequest();
            foreach (AutomationProperty property in new[] {
                AutomationElement.BoundingRectangleProperty, AutomationElement.NameProperty, AutomationElement.AutomationIdProperty,
                AutomationElement.ControlTypeProperty, AutomationElement.IsEnabledProperty, AutomationElement.IsOffscreenProperty,
                AutomationElement.IsPasswordProperty, AutomationElement.ProcessIdProperty })
                cache.AddProperty(property.Id);
            var root = client.ElementFromHandleBuildCache(identity.Handle, cache);
            int[]? focus = KeyboardFocus(identity.Handle);
            var windowRect = new System.Windows.Rect(bounds.X, bounds.Y, bounds.Width, bounds.Height);
            var queue = new Queue<(IUIAutomationElement Element, int Parent, int Depth)>();
            queue.Enqueue((root, -1, 0));
            var stopwatch = Stopwatch.StartNew();
            while (queue.Count > 0)
            {
                cancellation.ThrowIfCancellationRequested();
                CheckEscape();
                if (nodes.Count >= 256 || stopwatch.Elapsed > TimeSpan.FromSeconds(3)) { truncated = true; break; }
                var (element, parent, depth) = queue.Dequeue();
                var rect = ControlBounds(element.CachedBoundingRectangle);
                int index = nodes.Count;
                bool enabled = element.CachedIsEnabled != 0, offscreen = element.CachedIsOffscreen != 0;
                bool password = element.CachedIsPassword != 0 || (parent >= 0 && controls[parent].Password);
                string name = password ? "" : element.CachedName ?? "", automationId = element.CachedAutomationId ?? "";
                int role = element.CachedControlType;
                string? action = null;
                byte[]? digest = null;
                if (enabled && !offscreen && !password && rect.Width > 0 && rect.Height > 0 &&
                    rect.IntersectsWith(windowRect) && (role == ControlType.Button.Id || role == ControlType.Edit.Id) &&
                    element.CachedProcessId == identity.Pid)
                    action = AvailableAction(element, role, out digest);
                int[] runtimeId = element.GetRuntimeId();
                bool focused = focus is not null && runtimeId.SequenceEqual(focus);
                var control = new ObservedControl(element, runtimeId, rect, name, automationId, role, focused, password, action, digest);
                nodes.Add(new JsonObject
                {
                    ["index"] = index, ["parent"] = parent,
                    ["name"] = Limit(name), ["role"] = ControlType.LookupById(role)?.ProgrammaticName ?? "ControlType.Custom",
                    ["automationId"] = Limit(automationId), ["enabled"] = enabled,
                    ["offscreen"] = offscreen, ["password"] = password, ["focused"] = focused,
                    ["actions"] = action is null ? new JsonArray() : new JsonArray(action),
                    ["bounds"] = rect.IsEmpty ? null : new JsonObject
                    {
                        ["x"] = rect.X - bounds.X, ["y"] = rect.Y - bounds.Y,
                        ["width"] = rect.Width, ["height"] = rect.Height,
                    },
                });
                controls.Add(control);
                if (depth >= 8) { truncated = true; continue; }
                IUIAutomationElement? child = walker.GetFirstChildElementBuildCache(element, cache);
                while (child is not null)
                {
                    cancellation.ThrowIfCancellationRequested();
                    CheckEscape();
                    if (queue.Count + nodes.Count >= 256 || stopwatch.Elapsed > TimeSpan.FromSeconds(3))
                    { truncated = true; break; }
                    queue.Enqueue((child, index, depth + 1));
                    child = walker.GetNextSiblingElementBuildCache(child, cache);
                }
            }
            return new ControlObservation(new JsonObject { ["nodes"] = nodes, ["truncated"] = truncated, ["error"] = null }, controls);
        }
        catch (Exception error) when (ProviderFailure(error))
        {
            return new ControlObservation(new JsonObject { ["nodes"] = nodes, ["truncated"] = true, ["error"] = "accessibility_unavailable" }, controls);
        }
    }

    private static string Limit(string text) => text.Length <= 1024 ? text : text[..1024];

    private static WindowBounds Bounds(nint handle)
    {
        int status = DwmGetWindowAttribute(handle, 9, out Rect rect, Marshal.SizeOf<Rect>());
        if (status < 0 || rect.Right <= rect.Left || rect.Bottom <= rect.Top)
            throw new DesktopError("window_unavailable", "Window bounds are unavailable.");
        return new WindowBounds(rect.Left, rect.Top, rect.Right - rect.Left, rect.Bottom - rect.Top);
    }

    private sealed record WindowIdentity(nint Handle, uint Pid, uint ThreadId, string Generation);
    private sealed record WindowSnapshot(WindowIdentity Identity, WindowBounds Bounds, uint Dpi, long Revision);
    private sealed record ObservedControl(IUIAutomationElement Element, int[] RuntimeId, System.Windows.Rect Bounds,
        string Name, string AutomationId, int Role, bool Focused, bool Password, string? Action, byte[]? ValueDigest);
    private sealed record ControlObservation(JsonObject Tree, List<ObservedControl> Controls);
    private sealed record CachedObservation(string Token, WindowSnapshot Snapshot, long Completed,
        List<ObservedControl> Controls, int ImageWidth, int ImageHeight);
    internal sealed record WindowBounds(int X, int Y, int Width, int Height)
    {
        internal JsonObject ToJson() => new() { ["x"] = X, ["y"] = Y, ["width"] = Width, ["height"] = Height };
    }
    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { internal int Left; internal int Top; internal int Right; internal int Bottom; }
    private delegate bool EnumWindowCallback(nint handle, nint parameter);
    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindowCallback callback, nint parameter);
    [DllImport("user32.dll")] private static extern bool IsWindow(nint handle);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(nint handle);
    [DllImport("user32.dll")] private static extern bool IsIconic(nint handle);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(nint handle, StringBuilder text, int count);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint handle, out uint processId);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(nint handle);
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(nint context);
    [DllImport("dwmapi.dll")] private static extern int DwmGetWindowAttribute(nint handle, int attribute, out int value, int size);
    [DllImport("dwmapi.dll")] private static extern int DwmGetWindowAttribute(nint handle, int attribute, out Rect value, int size);
}
