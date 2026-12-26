using System;
using System.ComponentModel;
using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Windows;
using System.Windows.Media;
using System.Windows.Media.Imaging;

namespace DesktopSidecar;

/// <summary>指针消息线程独占的小型分层窗口。位置更新直接搬移已有像素，姿态改变时才提交新图像。</summary>
internal sealed class OperationPointerWindow : IDisposable
{
    private const uint Styles = 0x08000000 | 0x00080000 | 0x00000080 | 0x00000020 | 0x00000008;
    private readonly AgentPointer pointer = new();
    private readonly nint window;
    private readonly nint dc;
    private nint original;
    private nint pixels;
    private nint bitmap;
    private RenderTargetBitmap? image;
    private Position? previous;
    private int targetWidth = 1280;
    private int targetHeight = 720;
    private uint dpi;
    private int hotspot;

    internal OperationPointerWindow()
    {
        // STATIC 仅作为穿透的 HWND，窗口消息不经过整屏 WPF 合成管线。
        window = CreateWindowEx(Styles, "STATIC", "Desktop input pointer", 0x80000000,
            0, 0, 1, 1, nint.Zero, nint.Zero, nint.Zero, nint.Zero);
        if (window == nint.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        try
        {
            if (!SetWindowDisplayAffinity(window, 0x11))
                throw new DesktopError("overlay_unavailable", "Cannot exclude the pointer from capture.");
            dc = CreateCompatibleDC(nint.Zero);
            if (dc == nint.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        catch
        {
            DestroyWindow(window);
            throw;
        }
    }

    internal void Show()
    {
        if (!SetWindowPos(window, new nint(-1), 0, 0, 0, 0, 0x0053))
            throw new Win32Exception(Marshal.GetLastWin32Error());
    }

    internal void SetTargetSize(int width, int height)
    {
        if (width == targetWidth && height == targetHeight) return;
        targetWidth = width;
        targetHeight = height;
        dpi = 0;
    }

    /// <summary>定位与光效分开。原生移动通知只更新坐标，跨 DPI 时在同一次提交中调整尺寸和热点。</summary>
    internal void MoveTo(int x, int y, bool draw)
    {
        uint current = GetDpiForWindow(window);
        if (current == 0) throw new Win32Exception(Marshal.GetLastWin32Error());
        bool resize = current != dpi;
        if (resize) Resize(current);
        var destination = new Position(x - hotspot, y - hotspot);
        if (!resize && destination != previous)
        {
            if (!SetWindowPos(window, nint.Zero, destination.X, destination.Y, 0, 0, 0x0015))
                throw new Win32Exception(Marshal.GetLastWin32Error());
            previous = destination;
        }
        if (!draw && !resize) return;
        double scale = dpi / 96.0;
        if (!pointer.Track(new Point(x, y), new DpiScale(scale, scale),
            Stopwatch.GetTimestamp() / (double)Stopwatch.Frequency, SystemParameters.ClientAreaAnimation) && !resize) return;
        Present(destination);
    }

    /// <summary>尺寸稳定时复用同一张预乘透明位图，坐标以物理像素为准。</summary>
    private void Resize(uint current)
    {
        double scale = current / 96.0;
        bool changed = pointer.FitTo(targetWidth / scale, targetHeight / scale);
        dpi = current;
        if (!changed && image?.DpiX == current) return;
        var size = new Size(pointer.Extent, pointer.Extent);
        pointer.Measure(size);
        pointer.Arrange(new Rect(size));
        pointer.UpdateLayout();
        hotspot = (int)Math.Round(pointer.Hotspot * scale);
        int side = (int)Math.Ceiling(pointer.Extent * scale);
        image = new RenderTargetBitmap(side, side, current, current, PixelFormats.Pbgra32);
        var info = new BitmapHeader { Size = Marshal.SizeOf<BitmapHeader>(), Width = side, Height = -side,
            Planes = 1, Bits = 32 };
        nint next = CreateDIBSection(dc, ref info, 0, out pixels, nint.Zero, 0);
        if (next == nint.Zero) throw new Win32Exception(Marshal.GetLastWin32Error());
        nint prior = SelectObject(dc, next);
        if (prior == nint.Zero)
        {
            DeleteObject(next);
            throw new Win32Exception(Marshal.GetLastWin32Error());
        }
        if (bitmap == nint.Zero) original = prior;
        else DeleteObject(bitmap);
        bitmap = next;
    }

    private void Present(Position destination)
    {
        if (image is null) throw new InvalidOperationException("Pointer bitmap has not been initialized.");
        image.Clear();
        image.Render(pointer);
        int side = image.PixelWidth;
        image.CopyPixels(Int32Rect.Empty, pixels, side * side * 4, side * 4);
        var size = new Position(side, side);
        Position origin = default;
        var blend = new Blend { Alpha = 255, Format = 1 };
        if (!UpdateLayeredWindow(window, nint.Zero, ref destination, ref size, dc, ref origin, 0, ref blend, 2))
            throw new Win32Exception(Marshal.GetLastWin32Error());
        previous = destination;
    }

    internal void Feedback(PointerAction action) => pointer.Feedback(action);
    internal void Scroll(int horizontal, int vertical) => pointer.Scroll(horizontal, vertical);

    public void Dispose()
    {
        DestroyWindow(window);
        if (original != nint.Zero) SelectObject(dc, original);
        if (bitmap != nint.Zero) DeleteObject(bitmap);
        DeleteDC(dc);
    }

    [StructLayout(LayoutKind.Sequential)] private readonly record struct Position(int X, int Y);
    [StructLayout(LayoutKind.Sequential)] private struct Blend { internal byte Operation, Flags, Alpha, Format; }
    [StructLayout(LayoutKind.Sequential)]
    private struct BitmapHeader
    {
        internal int Size, Width, Height;
        internal ushort Planes, Bits;
        internal uint Compression, ImageSize, XResolution, YResolution, Colors, Important;
    }
    [DllImport("user32.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern nint CreateWindowEx(
        uint styles, string name, string title, uint style, int x, int y, int width, int height,
        nint parent, nint menu, nint instance, nint param);
    [DllImport("user32.dll")] private static extern bool DestroyWindow(nint window);
    [DllImport("user32.dll", SetLastError = true)] private static extern uint GetDpiForWindow(nint window);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool SetWindowDisplayAffinity(nint window, uint affinity);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool SetWindowPos(nint window, nint after,
        int x, int y, int width, int height, uint flags);
    [DllImport("user32.dll", SetLastError = true)] private static extern bool UpdateLayeredWindow(nint window, nint dest,
        ref Position position, ref Position size, nint source, ref Position origin, uint key, ref Blend blend, uint flags);
    [DllImport("gdi32.dll", SetLastError = true)] private static extern nint CreateCompatibleDC(nint screen);
    [DllImport("gdi32.dll", SetLastError = true)] private static extern nint CreateDIBSection(nint dc, ref BitmapHeader info,
        uint usage, out nint bits, nint section, uint offset);
    [DllImport("gdi32.dll", SetLastError = true)] private static extern nint SelectObject(nint dc, nint bitmap);
    [DllImport("gdi32.dll")] private static extern bool DeleteObject(nint bitmap);
    [DllImport("gdi32.dll")] private static extern bool DeleteDC(nint dc);
}
