using System;
using System.Runtime.InteropServices;
using System.Text.Json.Nodes;
using System.Threading.Tasks;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Graphics.DirectX.Direct3D11;
using Windows.Graphics.Imaging;
using Windows.Storage.Streams;

internal static class Program
{
    private static async Task Main(string[] args)
    {
        if (args.Length != 2 || args[0] != "--sample-glow")
            throw new ArgumentException("Expected --sample-glow <preview pid>.");
        await SampleGlow(uint.Parse(args[1]));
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
            // 只有主屏的泛光层包含顶部双弧与星点。
            if (pid == owner && GetWindowRect(window, out var frame) && frame.Left == 0 && frame.Top == 0) break;
        } while (true);
        if (!SystemParametersInfo(0x1042, 0, out bool motion, 0))
            throw new InvalidOperationException("Cannot read client area animation setting.");
        var contrast = new HighContrast { Size = (uint)Marshal.SizeOf<HighContrast>() };
        if (!SystemParametersInfo(0x42, contrast.Size, ref contrast, 0))
            throw new InvalidOperationException("Cannot read high contrast setting.");
        motion &= (contrast.Flags & 1) == 0;
        using var device = CreateDevice();
        var item = CreateItem(window);
        uint dpi = GetDpiForWindow(window);
        if (dpi == 0 || !GetClientRect(window, out Rect bounds))
            throw new InvalidOperationException("Cannot read preview size.");
        double logicalWidth = (bounds.Right - bounds.Left) * 96.0 / dpi;
        var before = PreviewWindows(owner);
        JsonObject first = await SampleFrame(device, item);
        await Task.Delay(850);
        JsonObject second = await SampleFrame(device, item);
        Console.WriteLine(new JsonObject
        {
            ["before"] = before, ["after"] = PreviewWindows(owner),
            ["motion"] = motion, ["logicalWidth"] = logicalWidth, ["first"] = first, ["second"] = second,
        }.ToJsonString());
    }

    // 预览本身独占视觉反馈。直接读取本次预览的窗口，不发起第二个控制会话。
    private static JsonObject PreviewWindows(uint owner)
    {
        var result = new JsonObject();
        foreach (string kind in new[] { "visual", "pointer" })
        {
            var windows = new JsonObject();
            nint hwnd = nint.Zero;
            while ((hwnd = FindWindowEx(nint.Zero, hwnd, null, $"Desktop {kind} preview")) != nint.Zero)
            {
                GetWindowThreadProcessId(hwnd, out uint pid);
                if (pid != owner) continue;
                uint dpi = GetDpiForWindow(hwnd);
                if (!IsWindowVisible(hwnd) || dpi == 0 || !GetWindowRect(hwnd, out var r))
                    throw new InvalidOperationException("Preview window unavailable.");
                windows[hwnd.ToString()] = new JsonObject {
                    ["x"] = r.Left, ["y"] = r.Top,
                    ["width"] = (r.Right-r.Left)*96.0/dpi, ["height"] = (r.Bottom-r.Top)*96.0/dpi
                };
            }
            result[kind] = windows;
        }
        return result;
    }

    [DllImport("user32.dll")] private static extern bool IsWindowVisible(nint window);

    [StructLayout(LayoutKind.Sequential)]
    private struct Rect { internal int Left, Top, Right, Bottom; }
    [StructLayout(LayoutKind.Sequential)]
    private struct HighContrast { internal uint Size, Flags; internal nint Scheme; }
    [DllImport("user32.dll")] private static extern bool SetProcessDpiAwarenessContext(nint context);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern nint FindWindowEx(nint parent, nint after, string? cls, string title);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint window, out uint pid);
    [DllImport("user32.dll")] private static extern uint GetDpiForWindow(nint window);
    [DllImport("user32.dll")] private static extern bool GetClientRect(nint window, out Rect bounds);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(nint window, out Rect bounds);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool SystemParametersInfo(
        uint action, uint value, ref HighContrast result, uint flags);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern bool SystemParametersInfo(uint action, uint value, out bool result, uint flags);

    // 在独立验收程序中采样允许捕获的视觉预览，不让测试像素依赖被测驱动的编码器。
    private static async Task<JsonObject> SampleFrame(IDirect3DDevice device, GraphicsCaptureItem item)
    {
        using var pool = Direct3D11CaptureFramePool.CreateFreeThreaded(
            device, DirectXPixelFormat.B8G8R8A8UIntNormalized, 1, item.Size);
        using var session = pool.CreateCaptureSession(item);
        session.IsCursorCaptureEnabled = false;
        var ready = new TaskCompletionSource<Direct3D11CaptureFrame>(TaskCreationOptions.RunContinuationsAsynchronously);
        pool.FrameArrived += (sender, _) =>
        {
            var candidate = sender.TryGetNextFrame();
            if (candidate is not null && !ready.TrySetResult(candidate)) candidate.Dispose();
        };
        session.StartCapture();
        using var frame = await ready.Task.WaitAsync(TimeSpan.FromSeconds(3));
        // 分层窗口的 BGRA 已预乘透明度，编码为 PNG 时须还原直通颜色，避免验收再次预乘。
        using var bitmap = await SoftwareBitmap.CreateCopyFromSurfaceAsync(frame.Surface, BitmapAlphaMode.Premultiplied);
        using var stream = new InMemoryRandomAccessStream();
        var encoder = await BitmapEncoder.CreateAsync(BitmapEncoder.PngEncoderId, stream);
        encoder.SetSoftwareBitmap(bitmap);
        await encoder.FlushAsync();
        using var reader = new DataReader(stream.GetInputStreamAt(0));
        await reader.LoadAsync(checked((uint)stream.Size));
        byte[] bytes = new byte[checked((int)stream.Size)];
        reader.ReadBytes(bytes);
        return new JsonObject {
            ["mimeType"] = "image/png", ["width"] = bitmap.PixelWidth, ["height"] = bitmap.PixelHeight,
            ["data"] = Convert.ToBase64String(bytes),
        };
    }

    private static GraphicsCaptureItem CreateItem(nint handle)
    {
        const string name = "Windows.Graphics.Capture.GraphicsCaptureItem";
        Marshal.ThrowExceptionForHR(WindowsCreateString(name, name.Length, out nint hstring));
        try
        {
            Guid factoryId = typeof(ICaptureItemInterop).GUID;
            Marshal.ThrowExceptionForHR(RoGetActivationFactory(hstring, ref factoryId, out ICaptureItemInterop factory));
            try
            {
                Guid itemId = new("79C3F95B-31F7-4EC2-A464-632EF5D30760");
                nint pointer = factory.CreateForWindow(handle, ref itemId);
                try { return WinRT.MarshalInterface<GraphicsCaptureItem>.FromAbi(pointer); }
                finally { Marshal.Release(pointer); }
            }
            finally { Marshal.ReleaseComObject(factory); }
        }
        finally { WindowsDeleteString(hstring); }
    }

    private static IDirect3DDevice CreateDevice()
    {
        Marshal.ThrowExceptionForHR(D3D11CreateDevice(nint.Zero, 1, nint.Zero, 0x20, nint.Zero, 0, 7,
            out nint device, out _, out nint context));
        try
        {
            Guid dxgiId = new("54EC77FA-1377-44E6-8C32-88FD5F44C84C");
            Marshal.ThrowExceptionForHR(Marshal.QueryInterface(device, in dxgiId, out nint dxgi));
            try
            {
                Marshal.ThrowExceptionForHR(CreateDirect3D11DeviceFromDXGIDevice(dxgi, out nint projected));
                try { return WinRT.MarshalInterface<IDirect3DDevice>.FromAbi(projected); }
                finally { Marshal.Release(projected); }
            }
            finally { Marshal.Release(dxgi); }
        }
        finally { Marshal.Release(context); Marshal.Release(device); }
    }

    [ComImport, Guid("3628E81B-3CAC-4C60-B7F4-23CE0E0C3356"), InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    private interface ICaptureItemInterop
    {
        nint CreateForWindow(nint handle, ref Guid iid);
        // 此声明映射系统 COM 接口，保留成员顺序以明确原生 ABI。
        nint CreateForMonitor(nint handle, ref Guid iid);
    }
    [DllImport("combase.dll", CharSet = CharSet.Unicode)] private static extern int WindowsCreateString(string value, int length, out nint hstring);
    [DllImport("combase.dll")] private static extern int WindowsDeleteString(nint hstring);
    [DllImport("combase.dll")] private static extern int RoGetActivationFactory(nint name, ref Guid iid, out ICaptureItemInterop factory);
    [DllImport("d3d11.dll")] private static extern int D3D11CreateDevice(nint adapter, int driverType, nint software, uint flags,
        nint levels, uint levelCount, uint sdkVersion, out nint device, out int level, out nint context);
    [DllImport("d3d11.dll")] private static extern int CreateDirect3D11DeviceFromDXGIDevice(nint dxgi, out nint device);
}
