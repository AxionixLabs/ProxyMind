using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Text.Json;
using System.Threading;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Animation;
using System.Windows.Media.Effects;
using System.Windows.Threading;

namespace DesktopSidecar;

/// <summary>在独立 STA 消息循环中展示有时间上限的原生蓝光预览。</summary>
internal static class GlowPreview
{
    private static readonly JsonSerializerOptions PreviewJsonOptions = new()
    {
        PropertyNamingPolicy = JsonNamingPolicy.CamelCase,
    };

    /// <summary>隔离 WPF 消息循环与现有观察进程的 MTA 执行路径。</summary>
    internal static int Run(int seconds)
    {
        int result = 0;
        var thread = new Thread(() => result = RunOnUiThread(seconds));
        thread.SetApartmentState(ApartmentState.STA);
        thread.Start();
        thread.Join();
        return result;
    }

    /// <summary>显示各显示器的边缘蓝光，并在超时或 Esc 后淡出回收。</summary>
    private static int RunOnUiThread(int seconds)
    {
        NativeWindows.EnablePhysicalCoordinates();
        nint previousForeground = GetForegroundWindow();
        var app = new Application { ShutdownMode = ShutdownMode.OnExplicitShutdown };
        var windows = new List<PreviewOverlayWindow>();
        var pointers = new List<PointerPreviewWindow>();
        List<ScreenBounds> screens = Displays();
        if (screens.Count == 0)
        {
            Console.Error.WriteLine("No interactive display is available.");
            return 1;
        }
        try
        {
            foreach (ScreenBounds screen in screens)
            {
                var window = new GlowWindow(screen);
                windows.Add(window);
            }
            foreach (ScreenBounds screen in screens)
            {
                var pointer = new PointerPreviewWindow(screen);
                pointers.Add(pointer);
                windows.Add(pointer);
            }
            foreach (PreviewOverlayWindow window in windows)
            {
                window.Show();
                window.BeginAnimation(UIElement.OpacityProperty,
                    new DoubleAnimation(0, 1, TimeSpan.FromMilliseconds(450)));
            }
            Console.WriteLine(JsonSerializer.Serialize(new
            {
                @event = "glow_started", monitors = screens.Count, durationSeconds = seconds,
                pointerWindows = pointers.Count,
                foregroundUnchanged = GetForegroundWindow() == previousForeground,
                visibleWindows = windows.FindAll(window => window.IsVisible).Count,
                clickThrough = windows.TrueForAll(window => window.HasPassThroughStyles),
            }, PreviewJsonOptions));
            var elapsed = Stopwatch.StartNew();
            var frameTiming = new PreviewFrameTiming();
            TimeSpan? fadeStarted = null;
            TimeSpan lastRender = TimeSpan.MinValue;
            EventHandler renderPointer = (sender, args) =>
            {
                if (fadeStarted is not null || args is not RenderingEventArgs rendering || rendering.RenderingTime == lastRender) return;
                lastRender = rendering.RenderingTime;
                frameTiming.Record(elapsed.Elapsed.TotalMilliseconds);
                double time = elapsed.Elapsed.TotalSeconds;
                foreach (PointerPreviewWindow window in pointers)
                    window.AnimatePointer(time);
            };
            CompositionTarget.Rendering += renderPointer;
            var timer = new DispatcherTimer { Interval = TimeSpan.FromMilliseconds(50) };
            string reason = "timeout";
            timer.Tick += (sender, args) =>
            {
                bool escape = (GetAsyncKeyState(0x1B) & 0x8000) != 0;
                if (fadeStarted is null && (escape || elapsed.Elapsed.TotalSeconds >= seconds))
                {
                    reason = escape ? "escape" : "timeout";
                    fadeStarted = elapsed.Elapsed;
                    foreach (PreviewOverlayWindow window in windows)
                        window.BeginAnimation(UIElement.OpacityProperty,
                            new DoubleAnimation(0, TimeSpan.FromMilliseconds(400)));
                }
                if (fadeStarted is TimeSpan start && elapsed.Elapsed - start >= TimeSpan.FromMilliseconds(450))
                {
                    app.Shutdown(0);
                }
            };
            timer.Start();
            try
            {
                int result = app.Run();
                Console.WriteLine(JsonSerializer.Serialize(new
                {
                    @event = "glow_stopped", reason,
                    visibleWindows = windows.FindAll(window => window.IsVisible).Count,
                    frameTiming = frameTiming.Summarize(),
                }, PreviewJsonOptions));
                return result;
            }
            finally
            {
                timer.Stop();
                CompositionTarget.Rendering -= renderPointer;
            }
        }
        finally
        {
            foreach (PreviewOverlayWindow window in windows)
                if (window.IsVisible) window.Close();
        }
    }

    /// <summary>枚举当前交互桌面的各显示器物理边界，保留负坐标。</summary>
    internal static List<ScreenBounds> Displays()
    {
        var screens = new List<ScreenBounds>();
        EnumDisplayMonitors(nint.Zero, nint.Zero,
            (nint monitor, nint context, ref ScreenBounds bounds, nint parameter) =>
            {
                screens.Add(bounds);
                return true;
            }, nint.Zero);
        return screens;
    }

    [StructLayout(LayoutKind.Sequential)]
    internal struct ScreenBounds
    {
        internal int Left;
        internal int Top;
        internal int Right;
        internal int Bottom;
    }

    private delegate bool MonitorCallback(nint monitor, nint context, ref ScreenBounds bounds, nint parameter);
    [DllImport("user32.dll")] private static extern bool EnumDisplayMonitors(nint context, nint clip, MonitorCallback callback, nint parameter);
    [DllImport("user32.dll")] private static extern nint GetForegroundWindow();
    [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int key);
}

/// <summary>记录预览调度的帧间隔，排除启动首秒与退出淡出，不代表实际呈现帧率。</summary>
internal sealed class PreviewFrameTiming
{
    private readonly List<double> intervals = new();
    private double previous;

    /// <summary>收集去重后的渲染回调间隔。</summary>
    internal void Record(double milliseconds)
    {
        if (previous >= 1000) intervals.Add(milliseconds - previous);
        previous = milliseconds;
    }

    /// <summary>输出稳定段的调度诊断，空样本保持明确的零值。</summary>
    internal FrameTimingSummary Summarize()
    {
        if (intervals.Count == 0) return new(0, 0, 0, 0, 0, 0);
        intervals.Sort();
        double sum = 0;
        int delayed = 0;
        foreach (double interval in intervals)
        {
            sum += interval;
            if (interval > 34) delayed++;
        }
        return new(intervals.Count, Math.Round(sum / intervals.Count, 2),
            Math.Round(intervals[(int)Math.Ceiling(intervals.Count * 0.95) - 1], 2),
            Math.Round(intervals[(int)Math.Ceiling(intervals.Count * 0.99) - 1], 2),
            Math.Round(intervals[^1], 2), delayed);
    }
}

/// <summary>保存预览调度间隔的统计结果，供退出诊断使用。</summary>
internal sealed record FrameTimingSummary(int Samples, double MeanMs, double P95Ms, double P99Ms, double MaximumMs, int Over34Ms);

/// <summary>承载蓝光绘制，不取得焦点，不参与鼠标命中或任务栏。</summary>
internal sealed class GlowWindow : PreviewOverlayWindow
{
    private readonly GlowPreview.ScreenBounds screen;

    /// <summary>创建透明窗口，随后使用物理显示器边界定位。</summary>
    internal GlowWindow(GlowPreview.ScreenBounds screen) : base("Desktop visual preview")
    {
        this.screen = screen;
        Width = screen.Right - screen.Left;
        Height = screen.Bottom - screen.Top;
        var surface = new Grid { IsHitTestVisible = false, UseLayoutRounding = true };
        surface.Children.Add(new EdgeGlow());
        surface.Children.Add(new ActivityHint());
        Content = surface;
    }

    /// <summary>在句柄就绪时铺满物理显示器。</summary>
    protected override void OnSourceInitialized(EventArgs args)
    {
        base.OnSourceInitialized(args);
        FitDisplay();
    }

    internal void FitDisplay() =>
        SetPhysicalBounds(screen.Left, screen.Top, screen.Right - screen.Left, screen.Bottom - screen.Top);
}

/// <summary>与柔光共用穿透窗口的退出提示，按逻辑尺寸绘制，静止时不调度动画。</summary>
internal sealed class ActivityHint : FrameworkElement
{
    internal ActivityHint()
    {
        Width = 124;
        Height = 34;
        Margin = new Thickness(0, 18, 0, 0);
        HorizontalAlignment = HorizontalAlignment.Center;
        VerticalAlignment = VerticalAlignment.Top;
        Effect = new DropShadowEffect
        {
            Color = Color.FromRgb(23, 49, 94), Opacity = 0.20, BlurRadius = 12, ShadowDepth = 4, Direction = 270,
        };
    }

    protected override void OnRender(DrawingContext context)
    {
        var bounds = new Rect(0.5, 0.5, Width - 1, Height - 1);
        double radius = bounds.Height / 2;
        var background = new LinearGradientBrush(Colors.White, Color.FromRgb(247, 250, 255), 90);
        context.DrawRoundedRectangle(background, new Pen(Brushes.White, 1), bounds, radius, radius);

        // 左侧贴合外轮廓，右上和右下分别使用 7 和 23 的圆角形成弧面。
        Geometry section = Geometry.Parse("M 17,1 H 40 A 7,7 0 0 1 47,8 V 10 A 23,23 0 0 1 24,33 H 17 A 16,16 0 0 1 17,1 Z");
        context.PushTransform(new TranslateTransform(1, 0));
        context.DrawGeometry(new SolidColorBrush(Color.FromArgb(140, 182, 210, 252)), null, section);
        context.Pop();
        var blue = new LinearGradientBrush(Color.FromRgb(230, 244, 255), Color.FromRgb(204, 222, 253), 50);
        context.DrawGeometry(blue, null, section);

        Label(context, "Esc", 23, 12, "Segoe UI", FontWeights.SemiBold, Color.FromRgb(34, 89, 177));
        Label(context, "退出控制", 83, 13, "Microsoft YaHei UI, Microsoft YaHei, Segoe UI", FontWeights.Normal, Color.FromRgb(37, 49, 67));
    }

    private void Label(DrawingContext context, string text, double center, double size, string family, FontWeight weight, Color color)
    {
        var face = new Typeface(new FontFamily(family), FontStyles.Normal, weight, FontStretches.Normal);
        double scale = VisualTreeHelper.GetDpi(this).PixelsPerDip;
        var brush = new SolidColorBrush(color);
        var label = new FormattedText(text, CultureInfo.GetCultureInfo("zh-CN"), FlowDirection.LeftToRight,
            face, size, brush, scale);
        // 直接绘制字形轮廓，避免透明窗口在关闭字体平滑的桌面上退化成锯齿位图。
        Geometry glyphs = label.BuildGeometry(new Point(0, 0));
        Rect ink = glyphs.Bounds;
        context.PushTransform(new TranslateTransform(center - ink.X - ink.Width / 2, (Height - ink.Height) / 2 - ink.Y));
        context.DrawGeometry(brush, null, glyphs);
        context.Pop();
    }
}

/// <summary>在独立小窗口中展示指针，移动时不使整屏蓝光重新绘制。</summary>
internal sealed class PointerPreviewWindow : PreviewOverlayWindow
{
    private readonly GlowPreview.ScreenBounds screen;
    private readonly AgentPointer pointer = new();
    private int previousStop;

    /// <summary>为当前显示器创建局部指针画布。</summary>
    internal PointerPreviewWindow(GlowPreview.ScreenBounds screen) : base("Desktop pointer preview")
    {
        this.screen = screen;
        Width = pointer.Extent;
        Height = pointer.Extent;
        Content = pointer;
    }

    /// <summary>在淡入前把指针定位到演示路径起点。</summary>
    protected override void OnSourceInitialized(EventArgs args)
    {
        base.OnSourceInitialized(args);
        AnimatePointer(0);
    }

    /// <summary>仅演示代理指针的运动与反馈，不生成系统鼠标输入。</summary>
    internal void AnimatePointer(double seconds)
    {
        ReadOnlySpan<Point> stops =
        [
            new Point(0.28, 0.35), new Point(0.66, 0.40),
            new Point(0.57, 0.69), new Point(0.35, 0.59),
        ];
        double segment = seconds / 2.6;
        int index = (int)Math.Floor(segment) % stops.Length;
        double progress = Math.Min(1, (segment - Math.Floor(segment)) * 1.45);
        double eased = progress * progress * progress * (progress * (progress * 6 - 15) + 10);
        Point start = stops[index];
        Point end = stops[(index + 1) % stops.Length];
        double x = start.X + (end.X - start.X) * eased;
        double y = start.Y + (end.Y - start.Y) * eased;
        double arc = Math.Sin(eased * Math.PI) * 0.035;
        DpiScale dpi = VisualTreeHelper.GetDpi(this);
        if (pointer.FitTo((screen.Right - screen.Left) / dpi.DpiScaleX,
            (screen.Bottom - screen.Top) / dpi.DpiScaleY))
        {
            Width = pointer.Extent;
            Height = pointer.Extent;
        }
        var point = new Point(screen.Left + x * (screen.Right - screen.Left),
            screen.Top + (y - arc) * (screen.Bottom - screen.Top));
        MovePhysical((int)Math.Round(point.X - pointer.Hotspot * dpi.DpiScaleX),
            (int)Math.Round(point.Y - pointer.Hotspot * dpi.DpiScaleY));
        pointer.Track(point, dpi, seconds, SystemParameters.ClientAreaAnimation);
        int stop = progress == 1 ? (index + 1) % stops.Length : index;
        if (stop == previousStop) return;
        previousStop = stop;
        switch (stop)
        {
            case 1: pointer.Feedback(PointerAction.Click); break;
            case 2: pointer.Feedback(PointerAction.Grab); break;
            case 3: pointer.Feedback(PointerAction.Drop); break;
            case 0: pointer.Scroll(0, -1); break;
        }
    }
}
