using System;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;
using System.Windows.Threading;
using Samples = System.Numerics.Vector<float>;
using Vectors = System.Numerics.Vector;

namespace DesktopSidecar;

/// <summary>每屏一条闭合的流光。仅更新边缘的四条低分辨率纹理，提示和指针各自独立绘制。</summary>
internal sealed class EdgeGlow : FrameworkElement
{
    private static readonly DependencyProperty MotionEnabledProperty = DependencyProperty.Register(
        "MotionEnabled", typeof(bool), typeof(EdgeGlow),
        new PropertyMetadata(true, (owner, _) => ((EdgeGlow)owner).UpdateClock()));
    private readonly Motion motion = new();
    private readonly DispatcherTimer? softwareClock;
    private readonly long start = Stopwatch.GetTimestamp();
    private readonly VisualCollection edges;
    private Strip[] strips = [];
    private bool animating;
    private TimeSpan nextFrame;

    internal EdgeGlow()
    {
        edges = new VisualCollection(this);
        IsHitTestVisible = false;
        if (RenderCapability.Tier == 0)
        {
            // 软件合成没有可靠的垂直同步回调。给计算和提交留出余量，避免错过下一次系统时钟。
            softwareClock = new DispatcherTimer(DispatcherPriority.Render) { Interval = TimeSpan.FromMilliseconds(25) };
            softwareClock.Tick += (_, _) => Refresh();
            RenderOptions.SetBitmapScalingMode(this, BitmapScalingMode.NearestNeighbor);
        }
        else RenderOptions.SetBitmapScalingMode(this, BitmapScalingMode.Linear);
        Loaded += (_, _) => UpdateClock();
        Unloaded += (_, _) => SetAnimating(false);
        IsVisibleChanged += (_, _) => UpdateClock();
        SetResourceReference(MotionEnabledProperty, SystemParameters.ClientAreaAnimationKey);
    }

    /// <summary>窗口隐藏或系统关闭动态效果时保留最后一帧，不再调度。</summary>
    private void UpdateClock()
    {
        SetAnimating(IsLoaded && IsVisible && (bool)GetValue(MotionEnabledProperty));
    }

    private void SetAnimating(bool enabled)
    {
        if (enabled == animating) return;
        animating = enabled;
        if (softwareClock is not null)
        {
            softwareClock.IsEnabled = enabled;
            return;
        }
        nextFrame = TimeSpan.Zero;
        if (enabled) CompositionTarget.Rendering += OnFrame;
        else CompositionTarget.Rendering -= OnFrame;
    }

    /// <summary>跟随合成帧，保留不足一帧的计时余量，长时间阻塞后跳到当前相位。</summary>
    private void OnFrame(object? sender, EventArgs args)
    {
        if (!animating || args is not RenderingEventArgs frame || frame.RenderingTime + TimeSpan.FromMilliseconds(1) < nextFrame) return;
        TimeSpan interval = TimeSpan.FromSeconds(1.0 / 60);
        if (frame.RenderingTime - nextFrame >= interval) nextFrame = frame.RenderingTime;
        nextFrame += interval;
        Refresh();
    }

    protected override int VisualChildrenCount => edges.Count;
    protected override Visual GetVisualChild(int index) => edges[index];

    protected override void OnRenderSizeChanged(SizeChangedInfo sizeInfo)
    {
        base.OnRenderSizeChanged(sizeInfo);
        edges.Clear();
        strips = [];
        double width = ActualWidth, height = ActualHeight;
        if (width < 2 || height < 2) return;
        double shorter = Math.Min(width, height);
        double depth = Math.Min(Math.Clamp(Math.Round(shorter * 0.25), 188, 312), shorter * 0.32);
        int rows = softwareClock is not null ? (int)Math.Ceiling(depth) : 96;
        strips = [
            new Strip(0, width, depth, rows, Matrix.Identity),
            new Strip(width, height, depth, rows, new Matrix(0, 1, -1, 0, width, 0)),
            new Strip(width + height, width, depth, rows, new Matrix(-1, 0, 0, -1, width, height)),
            new Strip(2 * width + height, height, depth, rows, new Matrix(0, -1, 1, 0, 0, height)),
        ];
        foreach (Strip strip in strips) edges.Add(strip);
        Refresh();
    }

    private void Refresh()
    {
        double perimeter = 2 * (RenderSize.Width + RenderSize.Height);
        Flow flow = motion.At(Stopwatch.GetElapsedTime(start).TotalSeconds);
        foreach (Strip strip in strips) strip.Update(flow, perimeter);
    }

    /// <summary>每层独立选取初相和速度，连续调速，不在每帧引入随机跳变或共同的循环周期。</summary>
    private sealed class Current(double rate)
    {
        private readonly double origin = Random.Shared.NextDouble() * Math.Tau;
        private readonly double speed = rate * (0.95 + 0.10 * Random.Shared.NextDouble());
        private readonly double cycle = 0.32 + 0.36 * Random.Shared.NextDouble();
        private readonly double shift = Random.Shared.NextDouble() * Math.Tau;

        internal double At(double t) => origin + speed * (t + 0.24 * Math.Sin(cycle * t + shift));
    }

    private sealed class Motion
    {
        private readonly Current bend = new(-0.68);
        private readonly Current fold = new(0.49);
        private readonly Current tide = new(-1.68);
        private readonly Current crest = new(-2.72);
        private readonly Current drift = new(1.05);
        private readonly Current ripple = new(-3.85);

        internal Flow At(double t) => new(bend.At(t), fold.At(t), tide.At(t), crest.At(t), drift.At(t), ripple.At(t));
    }

    /// <summary>同一帧的四条边共用相位。用周长的整数倍频保证末端和起点的颜色、亮度与流速连续。</summary>
    private readonly record struct Flow(double Bend, double Fold, double Tide, double Crest, double Drift, double Ripple)
    {
        internal Profile Sample(double angle, double waves)
        {
            double warp = 1.12 * Math.Sin(2 * angle + Bend) + 0.55 * Math.Sin(5 * angle + Fold);
            double phase = waves * angle + warp + Tide;
            var (main, lead) = Math.SinCos(phase);
            double advance = Math.Sin((waves + 3) * angle - 0.62 * warp + Crest);
            double reverse = Math.Sin((waves - 1) * angle + 0.46 * warp + Drift);
            double detail = Math.Sin((2 * waves + 1) * angle + warp + Ripple);
            double swell = Smooth(0.5 + 0.31 * main + 0.12 * advance + 0.07 * reverse);
            double peak = Smooth(0.5 + 0.26 * advance + 0.14 * detail + 0.10 * lead);
            double sky = 0.5 + 0.23 * reverse + 0.18 * lead + 0.09 * detail;
            // 亮脊与外侧扩散光错开相位，沿周长移动时向内翻卷，再收回边缘。
            return new Profile(
                (float)(1 / (0.53 + 0.41 * swell + 0.06 * reverse)),
                (float)(0.035 + 0.29 * swell),
                (float)(0.09 + 0.14 * swell + 0.045 * advance + 0.035 * detail),
                (float)(1 / (0.13 + 0.08 * peak + 0.04 * reverse)),
                (float)(0.035 + 0.26 * peak), (float)((81 - 49 * sky) / 255), (float)((91 + 63 * sky) / 255));
        }

        private static double Smooth(double x) => x * x * (3 - 2 * x);
    }

    /// <summary>宽幅扩散光与较窄的天蓝高光独立衰减，始终保留底光。</summary>
    private readonly record struct Profile(float SpreadScale, float Body, float Ridge, float RidgeScale,
                                           float Highlight, float Red, float Green);

    private sealed class Strip : DrawingVisual
    {
        private readonly double offset;
        private readonly Rect bounds;
        private readonly WriteableBitmap image;
        private readonly int[] pixels;
        private readonly int stride;

        internal Strip(double offset, double length, double depth, int rows, Matrix transform)
        {
            this.offset = offset;
            bounds = new Rect(0, 0, length, depth);
            // 将同一位置从边缘向内的样本连续存放，绘制时再把纹理转到对应边。
            Transform = new MatrixTransform(new Matrix(0, 1, 1, 0, 0, 0) * transform);
            int columns = Math.Clamp((int)Math.Ceiling(length / 2), 2, 2048);
            rows = (rows + Samples.Count - 1) / Samples.Count * Samples.Count;
            image = new WriteableBitmap(rows, columns, 96, 96, PixelFormats.Pbgra32, null);
            stride = image.BackBufferStride / sizeof(int);
            pixels = new int[stride * columns];
            using DrawingContext context = RenderOpen();
            context.DrawImage(image, new Rect(0, 0, depth, length));
        }

        internal void Update(Flow flow, double perimeter)
        {
            double waves = Math.Clamp(Math.Round(perimeter / 940), 4, 20);
            int rows = image.PixelWidth, columns = image.PixelHeight;
            var half = new Samples(0.5f);
            Samples first = (Samples.Indices + half) / rows;
            var step = new Samples((float)Samples.Count / rows);
            for (int x = 0; x < columns; x++)
            {
                double distance = bounds.Width * (x + 0.5) / columns;
                Profile light = flow.Sample(Math.Tau * (offset + distance) / perimeter, waves);
                // 相邻光带在转角叠加，平滑降低两端的光量，避免四角过曝。
                float corner = (float)Math.Max(0, 1 - Math.Min(distance, bounds.Width - distance) / (0.72 * bounds.Height));
                corner *= corner * (3 - 2 * corner);
                float gain = 255 * (1 - 0.28f * corner);
                float ridge = light.Ridge * (1 - 0.96f * corner);
                float ridgeScale = light.RidgeScale * (1 - 0.34f * corner);
                float brightness = gain * light.Highlight * (1 - 0.45f * corner);
                Samples d = first;
                for (int y = 0; y < rows; y += Samples.Count, d += step)
                {
                    Samples distanceIn = d * light.SpreadScale;
                    Samples diffuse = Vectors.Max(Samples.Zero, Samples.One - distanceIn * distanceIn);
                    Samples fade = Samples.One - d;
                    Samples body = gain * (0.26f * fade * fade + diffuse * diffuse * diffuse * light.Body);
                    Samples band = (d - new Samples(ridge)) * ridgeScale;
                    Samples halo = Vectors.Max(Samples.Zero, Samples.One - band * band);
                    Samples core = Vectors.Max(Samples.Zero, Samples.One - 5 * band * band);
                    Samples highlight = brightness * (0.72f * halo * halo + 0.28f * core * core);
                    var a = Vectors.ConvertToInt32(body + highlight + half);
                    var r = Vectors.ConvertToInt32(body * light.Red + highlight * 0.28f + half);
                    var g = Vectors.ConvertToInt32(body * light.Green + highlight * 0.90f + half);
                    ((a << 24) | (r << 16) | (g << 8) | a).CopyTo(pixels, x * stride + y);
                }
            }
            // 慢合成器尚未读完上一帧时跳过更新，避免让各屏后续的绘制排队。
            if (!image.TryLock(new Duration(TimeSpan.Zero))) return;
            try
            {
                Marshal.Copy(pixels, 0, image.BackBuffer, pixels.Length);
                image.AddDirtyRect(new Int32Rect(0, 0, rows, columns));
            }
            finally { image.Unlock(); }
        }
    }
}
