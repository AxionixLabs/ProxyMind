using System;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Media;
using System.Windows.Media.Effects;
using System.Windows.Shapes;

namespace DesktopSidecar;

internal enum PointerAction { Click, Grab, Drop, CancelDrag }

/// <summary>绘制由独立透明窗口承载的代理指针与点击反馈，不操作系统鼠标。</summary>
internal sealed class AgentPointer : Canvas
{
    private const double DrawingHotspot = 48;
    private readonly ScaleTransform visualScale = new(0.42, 0.42);
    internal double Hotspot => DrawingHotspot * visualScale.ScaleX;
    internal double Extent => 144 * visualScale.ScaleX;
    private readonly MatrixTransform haloShape = new();
    private readonly MatrixTransform arrowShape = new();
    private readonly MatrixTransform scrollShape = new();
    private readonly ScaleTransform ringScale = new();
    private readonly Ellipse halo;
    private readonly Ellipse ring;
    private readonly Ellipse grip;
    private readonly Path scroll;
    private Point previous;
    private Vector drift;
    private double lastSample = double.NegativeInfinity;
    private double pulseAt = double.NegativeInfinity;
    private double scrollAt = double.NegativeInfinity;
    private double scrollAngle;
    private double pressure;
    private bool dragging;
    private bool click;
    private bool settling;

    /// <summary>缓存指针的冰白切面、反光、柔影和反馈层。</summary>
    internal AgentPointer()
    {
        Width = 144;
        Height = 144;
        HorizontalAlignment = HorizontalAlignment.Left;
        VerticalAlignment = VerticalAlignment.Top;
        IsHitTestVisible = false;
        LayoutTransform = visualScale;

        var haloBrush = new RadialGradientBrush();
        haloBrush.GradientStops.Add(new GradientStop(Color.FromArgb(78, 112, 206, 255), 0));
        haloBrush.GradientStops.Add(new GradientStop(Color.FromArgb(50, 70, 160, 255), 0.31));
        haloBrush.GradientStops.Add(new GradientStop(Color.FromArgb(18, 55, 125, 255), 0.64));
        haloBrush.GradientStops.Add(new GradientStop(Color.FromArgb(0, 64, 117, 255), 1));
        haloBrush.Freeze();
        halo = new Ellipse
        {
            Width = 80, Height = 80, Fill = haloBrush, RenderTransform = haloShape,
            RenderTransformOrigin = new Point(0.5, 0.5), Opacity = 0.8,
        };
        SetLeft(halo, DrawingHotspot - 40);
        SetTop(halo, DrawingHotspot - 40);
        Children.Add(halo);

        ring = new Ellipse
        {
            Width = 92, Height = 92, Opacity = 0,
            Stroke = new LinearGradientBrush(Color.FromRgb(152, 234, 255), Color.FromRgb(60, 135, 252), 55),
            StrokeThickness = 2.2,
            Fill = new SolidColorBrush(Color.FromArgb(10, 93, 180, 255)),
            RenderTransform = ringScale, RenderTransformOrigin = new Point(0.5, 0.5),
        };
        SetLeft(ring, DrawingHotspot - 46);
        SetTop(ring, DrawingHotspot - 46);
        Children.Add(ring);

        grip = new Ellipse
        {
            Width = 36, Height = 36, Opacity = 0, Stroke = ring.Stroke, StrokeThickness = 2.5,
            Fill = new SolidColorBrush(Color.FromArgb(38, 71, 160, 255)),
        };
        SetLeft(grip, DrawingHotspot - 18);
        SetTop(grip, DrawingHotspot - 18);
        Children.Add(grip);

        var arc = new LinearGradientBrush();
        arc.GradientStops.Add(new GradientStop(Color.FromArgb(0, 43, 135, 253), 0));
        arc.GradientStops.Add(new GradientStop(Color.FromRgb(75, 182, 255), 0.5));
        arc.GradientStops.Add(new GradientStop(Color.FromArgb(0, 43, 135, 253), 1));
        arc.Freeze();
        scroll = new Path
        {
            Data = Geometry.Parse("M -21,-19 Q 0,-35 21,-19"), Stroke = arc, StrokeThickness = 3,
            Opacity = 0, RenderTransform = scrollShape,
        };
        SetLeft(scroll, DrawingHotspot);
        SetTop(scroll, DrawingHotspot);
        Children.Add(scroll);

        var glyph = new Canvas { Width = 40, Height = 48, RenderTransform = arrowShape };
        var fill = new LinearGradientBrush { StartPoint = new Point(0.18, 0), EndPoint = new Point(0.72, 1) };
        fill.GradientStops.Add(new GradientStop(Colors.White, 0.10));
        fill.GradientStops.Add(new GradientStop(Color.FromRgb(238, 251, 255), 0.46));
        fill.GradientStops.Add(new GradientStop(Color.FromRgb(173, 222, 255), 0.76));
        fill.GradientStops.Add(new GradientStop(Color.FromRgb(239, 251, 255), 1));
        fill.Freeze();
        var body = new Path
        {
            Data = Geometry.Parse(
                "M 0,2 Q -0.3,-1.3 2.5,0.4 L 33.5,19.6 Q 36.7,21.8 32.9,22.6 " +
                "L 23,24.7 Q 21.8,25 22.4,26.2 L 29,39 Q 30.1,41.2 28.1,42.2 " +
                "L 23,44.8 Q 21.1,45.7 20,43.6 L 13.7,30.3 Q 13.1,29 12.1,30 " +
                "L 5.3,37.1 Q 2.9,39.4 2.7,36 Z"),
            Fill = fill, Stroke = new LinearGradientBrush(Color.FromRgb(99, 171, 231), Color.FromRgb(43, 95, 174), 65),
            StrokeThickness = 1.85, StrokeLineJoin = PenLineJoin.Round,
            Effect = new DropShadowEffect
            {
                Color = Color.FromRgb(8, 32, 79), Opacity = 0.48,
                BlurRadius = 8, ShadowDepth = 3.2, Direction = 284,
                RenderingBias = RenderingBias.Quality,
            },
        };
        glyph.Children.Add(body);
        glyph.Children.Add(new Path
        {
            Data = Geometry.Parse("M 2.1,2.4 L 31.7,21.1 L 15.4,20.9 Z"),
            Fill = new LinearGradientBrush(Colors.White, Color.FromRgb(181, 231, 255), 88),
        });
        glyph.Children.Add(new Path
        {
            Data = Geometry.Parse("M 4.8,34.8 L 15.4,20.9 L 21.5,24 L 13.3,27 Z M 15.4,20.9 L 27.9,40.1 L 24.9,41.7 Z"),
            Fill = new LinearGradientBrush(Color.FromArgb(125, 93, 163, 233), Color.FromRgb(126, 195, 251), 75),
        });
        glyph.Children.Add(new Path
        {
            Data = Geometry.Parse("M 4.6,33.5 L 2.1,3 L 30.4,20.5 M 15.4,20.9 L 22.8,42"),
            Stroke = new SolidColorBrush(Color.FromArgb(235, 255, 255, 255)), StrokeThickness = 1.6,
            StrokeStartLineCap = PenLineCap.Round, StrokeEndLineCap = PenLineCap.Round,
        });
        glyph.CacheMode = new BitmapCache(2);
        SetLeft(glyph, DrawingHotspot);
        SetTop(glyph, DrawingHotspot);
        Children.Add(glyph);
    }

    /// <summary>按目标逻辑短边温和缩放，限制小窗口可读性与大窗口遮挡范围。</summary>
    internal bool FitTo(double width, double height)
    {
        double shorter = Math.Max(1, Math.Min(width, height));
        double scale = Math.Round(Math.Clamp(0.42 * Math.Sqrt(shorter / 720), 0.378, 0.448), 3);
        if (visualScale.ScaleX == scale) return false;
        visualScale.ScaleX = scale;
        visualScale.ScaleY = scale;
        return true;
    }

    /// <summary>只平滑姿态和光晕。窗口的实际热点由调用方同步定位，始终不参与插值。</summary>
    internal bool Track(Point position, DpiScale dpi, double seconds, bool animate)
    {
        double dt = seconds - lastSample;
        if (dt < 0.004) return false;
        Vector delta = position - previous;
        previous = position;
        lastSample = seconds;
        if (delta == default && !settling) return false;
        delta.X /= dpi.DpiScaleX;
        delta.Y /= dpi.DpiScaleY;
        // 长停顿或跨屏跳转不制造速度冲击。快移时略为舒展，减速后按真实经过时间收拢。
        if (!animate || dt > 0.18 || delta.Length > 240) drift = default;
        else drift += (delta / (delta.Length + 410 * dt) - drift) * (1 - Math.Exp(-dt * 22));
        if (drift.LengthSquared < 0.00001) drift = default;
        double target = dragging ? 1 : 0;
        pressure += (target - pressure) * (animate ? 1 - Math.Exp(-dt * 30) : 1);
        if (Math.Abs(target - pressure) < 0.002) pressure = target;
        double speed = drift.Length;
        double age = seconds - pulseAt;
        double wheel = seconds - scrollAt;
        double ripple = age / (click ? 0.68 : 0.46);
        bool pulse = animate && ripple < 1;
        bool scrolling = animate && wheel < 0.38;
        settling = speed > 0 || pressure != target || pulse || scrolling;

        double press = pulse && click ? Math.Sin(Math.Min(1, age / 0.18) * Math.PI) : 0;
        double rebound = age - (click ? 0.18 : 0);
        double spring = pulse && rebound >= 0 ? Math.Sin(Math.Min(1, rebound / 0.18) * Math.PI) : 0;
        double size = 1 - 0.115 * press + 0.038 * spring - 0.09 * pressure;
        var arrow = Matrix.Identity;
        arrow.Scale(size, size * (1 + 0.058 * speed));
        arrow.Rotate(10 * drift.X - 4 * drift.Y);
        arrowShape.Matrix = arrow;

        double focus = 1 - 0.23 * pressure - 0.11 * press;
        var aura = Matrix.Identity;
        // 40 的半径加上最多 4 的延展与 4 的偏移，始终留在距左上角 48 的画布中。
        aura.Scale(focus * (1 + 0.10 * speed), focus * (1 - 0.20 * speed));
        aura.Rotate(Math.Atan2(drift.Y, drift.X) * 180 / Math.PI);
        aura.Translate(-4 * drift.X, -4 * drift.Y);
        haloShape.Matrix = aura;
        halo.Opacity = 0.8 + 0.2 * Math.Max(speed, pressure);
        grip.Opacity = 0.92 * pressure;
        ring.Opacity = pulse ? (click ? 0.85 : 0.55) * Math.Min(1, age / 0.045) * (1 - ripple) : 0;
        if (pulse)
            ringScale.ScaleX = ringScale.ScaleY = 1 - (click ? 0.83 : 0.60) * Math.Pow(1 - ripple, 3);
        scroll.Opacity = scrolling ? 0.95 * Math.Sin(Math.PI * wheel / 0.38) : 0;
        if (scrolling)
        {
            var arc = Matrix.Identity;
            arc.Translate(0, 6 - 20 * wheel / 0.38);
            arc.Rotate(scrollAngle);
            scrollShape.Matrix = arc;
        }
        return true;
    }

    /// <summary>快速连按复用波纹，拖拽时收紧光晕，只有成功放下才显示释放反馈。</summary>
    internal void Feedback(PointerAction action)
    {
        dragging = action == PointerAction.Grab;
        click = action == PointerAction.Click;
        pulseAt = action is PointerAction.Click or PointerAction.Drop ? lastSample : double.NegativeInfinity;
        settling = true;
    }

    /// <summary>滚动沿实际提交的方向点亮短弧。</summary>
    internal void Scroll(int horizontal, int vertical)
    {
        scrollAt = lastSample;
        scrollAngle = Math.Atan2(horizontal, vertical) * 180 / Math.PI;
        settling = true;
    }
}
