using System;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Threading;
using System.Threading.Tasks;
using Windows.Graphics.Imaging;
using Windows.Storage;

internal static class Program
{
    private static async Task Main(string[] args)
    {
        if (args.Length == 2 && args[0] == "--sample-glow")
        {
            await SampleGlow(uint.Parse(args[1]));
            return;
        }
        StorageFile file = await StorageFile.GetFileFromPathAsync(args[0]);
        using var stream = await file.OpenAsync(FileAccessMode.Read);
        BitmapDecoder decoder = await BitmapDecoder.CreateAsync(stream);
        using SoftwareBitmap bitmap = await decoder.GetSoftwareBitmapAsync(BitmapPixelFormat.Bgra8, BitmapAlphaMode.Ignore);
        Console.WriteLine((await DesktopSidecar.CaptureEncoder.Encode(bitmap, CancellationToken.None)).ToJsonString());
    }

    /// <summary>只采集指定预览窗口的连续帧，动态窗口不作为稳定的输入观察目标。</summary>
    private static async Task SampleGlow(uint owner)
    {
        SetProcessDpiAwarenessContext(new nint(-4));
        nint window = nint.Zero;
        do
        {
            window = FindWindowEx(nint.Zero, window, null, "Desktop visual preview");
            if (window == nint.Zero) throw new InvalidOperationException("Missing glow preview.");
            GetWindowThreadProcessId(window, out uint pid);
            if (pid == owner) break;
        } while (true);
        if (!SystemParametersInfo(0x1042, 0, out bool motion, 0))
            throw new InvalidOperationException("Cannot read client area animation setting.");
        using var capture = new DesktopSidecar.WindowCapture();
        uint dpi = GetDpiForWindow(window);
        if (dpi == 0 || !GetClientRect(window, out Rect bounds))
            throw new InvalidOperationException("Cannot read preview size.");
        double logicalWidth = (bounds.Right - bounds.Left) * 96.0 / dpi;
        JsonObject first = await capture.Capture(window, CancellationToken.None);
        await Task.Delay(850);
        JsonObject second = await capture.Capture(window, CancellationToken.None);
        Console.WriteLine(new JsonObject
        {
            ["motion"] = motion, ["logicalWidth"] = logicalWidth, ["first"] = first, ["second"] = second,
        }.ToJsonString());
    }

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { internal int Left, Top, Right, Bottom; }
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(nint context);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern nint FindWindowEx(nint parent, nint after, string? cls, string title);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint window, out uint pid);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(nint window);
    [DllImport("user32.dll")] private static extern bool GetClientRect(nint window, out Rect bounds);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool SystemParametersInfo(uint action, uint value, out bool result, uint flags);
}
