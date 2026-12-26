using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json;
using System.Windows.Forms;
using System.Windows.Media.Imaging;
using System.Threading.Tasks;
using DesktopSidecar;

internal static class Program
{
    [STAThread]
    private static void Main()
    {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        using var window = new VerificationWindow
        {
            Text = "Desktop sidecar verification fixture",
            ClientSize = new Size(600, 320), StartPosition = FormStartPosition.CenterScreen,
            BackColor = Color.FromArgb(22, 38, 65),
        };
        var heading = new Label
        {
            Text = "Desktop observation fixture", Name = "heading", ForeColor = Color.White,
            Location = new Point(28, 24), AutoSize = true, Font = new Font("Segoe UI", 18),
        };
        var counter = new Label
        {
            Text = "Count: 0", Name = "counter", ForeColor = Color.White,
            Location = new Point(28, 90), AutoSize = true,
        };
        var button = new Button
        {
            Text = "Increment counter", Name = "increment", AccessibleName = "Increment counter",
            Location = new Point(28, 130), Size = new Size(180, 44),
        };
        int count = 0;
        button.Click += (sender, args) => counter.Text = $"Count: {++count}";
        var input = new TextBox
        {
            Name = "textInput", AccessibleName = "Text input", Text = "Unicode: 中文",
            Location = new Point(28, 205), Width = 400,
        };
        window.Controls.AddRange(new Control[] { heading, counter, button, input });
        using var witness = new Form { Text = "Desktop focus witness", StartPosition = FormStartPosition.Manual };
        var witnessInput = new TextBox { Name = "witnessInput" };
        witness.Controls.Add(witnessInput);
        bool normalize = false;
        input.TextChanged += (sender, args) =>
        {
            if (normalize && input.Text != input.Text.ToUpperInvariant()) input.Text = input.Text.ToUpperInvariant();
        };
        int wheel = 0;
        window.MouseWheel += (sender, args) => wheel += args.Delta;
        window.Shown += (sender, args) =>
        {
            Point original = window.Location;
            Console.WriteLine("ready");
            _ = Task.Run(async () =>
            {
                while (await Console.In.ReadLineAsync() is string command)
                {
                    await window.InvokeAsync(() =>
                    {
                        if (command == "state")
                        {
                            Console.WriteLine(JsonSerializer.Serialize(new { count, text = input.Text,
                                selection = input.SelectionLength, wheel, foreground = GetForegroundWindow() == window.Handle,
                                witnessFocused = witnessInput.Focused, cursor = new[] { Cursor.Position.X, Cursor.Position.Y },
                                held = (GetAsyncKeyState(1) & 0x8000) != 0 || (GetAsyncKeyState(0x11) & 0x8000) != 0 }));
                            return;
                        }
                        if (command == "cursors")
                        {
                            Console.WriteLine(JsonSerializer.Serialize(new
                            {
                                arrow = HasCursorPixels(32512), text = HasCursorPixels(32513),
                            }));
                            return;
                        }
                        if (command == "pointer-frames")
                        {
                            Console.WriteLine(JsonSerializer.Serialize(PointerFrames()));
                            return;
                        }
                        if (command.StartsWith("overlays ", StringComparison.Ordinal))
                        {
                            uint owner = uint.Parse(command[9..]);
                            var overlays = new List<OverlayState>();
                            var allocated = new List<long>();
                            Point cursor = Cursor.Position;
                            EnumWindows((handle, parameter) =>
                            {
                                GetWindowThreadProcessId(handle, out uint pid);
                                if (owner != 0 && pid != owner) return true;
                                var title = new StringBuilder(128);
                                GetWindowText(handle, title, title.Capacity);
                                if (title.ToString() is not ("Desktop visual preview" or "Desktop input pointer")) return true;
                                allocated.Add(handle.ToInt64());
                                if (IsWindowVisible(handle))
                                {
                                    GetWindowDisplayAffinity(handle, out uint affinity);
                                    long styles = GetWindowLongPtr(handle, -20).ToInt64();
                                    GetWindowRect(handle, out Rect rect);
                                    // 同步采样热点和光标，避免随后屏幕像素读取的等待时间被计入跟随误差。
                                    if (title.ToString() == "Desktop input pointer") cursor = Cursor.Position;
                                    overlays.Add(new OverlayState(handle.ToInt64(), rect.Left, rect.Top, affinity,
                                        (styles & 0x08000020) == 0x08000020,
                                        rect.Right - rect.Left, rect.Bottom - rect.Top));
                                }
                                return true;
                            }, nint.Zero);
                            using var pixel = new Bitmap(1, 1);
                            using (Graphics graphics = Graphics.FromImage(pixel))
                                graphics.CopyFromScreen(window.PointToScreen(new Point(4, 290)), Point.Empty, new Size(1, 1));
                            Color color = pixel.GetPixel(0, 0);
                            Console.WriteLine(JsonSerializer.Serialize(new
                            {
                                overlays, allocated, displays = Screen.AllScreens.Length,
                                cursor = new { x = cursor.X, y = cursor.Y },
                                pixel = new[] { (int)color.R, (int)color.G, (int)color.B },
                            }));
                            return;
                        }
                        if (command.StartsWith("metrics ", StringComparison.Ordinal))
                        {
                            using Process process = Process.GetProcessById(int.Parse(command[8..]));
                            process.Refresh();
                            Console.WriteLine(JsonSerializer.Serialize(new
                            {
                                handles = process.HandleCount, threads = process.Threads.Count,
                                privateBytes = process.PrivateMemorySize64,
                                gdi = GetGuiResources(process.Handle, 0), user = GetGuiResources(process.Handle, 1),
                                cpuMs = process.TotalProcessorTime.TotalMilliseconds,
                            }));
                            return;
                        }
                        switch (command)
                        {
                            case "move": window.Location = new Point(original.X + 80, original.Y + 50); break;
                            case "restore": window.Location = original; window.ClientSize = new Size(600, 320); break;
                            case "resize": window.ClientSize = new Size(680, 360); break;
                            case "large": window.ClientSize = new Size(1000, 720); break;
                            case "hide": window.Hide(); break;
                            case "show": window.Show(); break;
                            case "minimize": window.WindowState = FormWindowState.Minimized; break;
                            case "recreate": window.RecreateWindow(); break;
                            case "activate": window.Activate(); break;
                            case "focus-button": button.Focus(); break;
                            case "focus-text": input.Focus(); break;
                            case "cover":
                                witness.Bounds = window.Bounds;
                                witness.Show();
                                witness.Activate();
                                witnessInput.Focus();
                                break;
                            case "edit": input.Text = "External edit"; break;
                            case "normalize": normalize = true; break;
                            case "readonly": input.ReadOnly = true; break;
                            case "password": input.UseSystemPasswordChar = true; break;
                            case "disable": button.Enabled = false; break;
                            case "replace":
                                var replacement = new Button { Text = button.Text, Name = button.Name,
                                    AccessibleName = button.AccessibleName, Bounds = button.Bounds };
                                button.Dispose();
                                replacement.Click += (sender, args) => counter.Text = $"Count: {++count}";
                                window.Controls.Add(replacement);
                                break;
                            case "pointer":
                                Rectangle screen = Screen.FromPoint(Cursor.Position).Bounds;
                                mouse_event(0x0001, Cursor.Position.X < screen.Left + screen.Width / 2 ? 9 : -9, 3, 0, 0);
                                break;
                            case "shift":
                                keybd_event(0x10, 0, 0, 0);
                                keybd_event(0x10, 0, 2, 0);
                                break;
                            case "interrupt":
                                keybd_event(0x1B, 0, 0, 0);
                                keybd_event(0x1B, 0, 2, 0);
                                break;
                            default: throw new InvalidOperationException("Unknown fixture command");
                        }
                        Console.WriteLine("ok");
                    });
                }
                await window.InvokeAsync(window.Close);
            });
        };
        Application.Run(window);
    }

    /// <summary>在同一原生控件上推进确定的时间点，检查按下、松开和取消后的像素，不调整系统设置。</summary>
    private static Dictionary<string, byte[]> PointerFrames()
    {
        var pointer = new AgentPointer();
        var size = new System.Windows.Size(pointer.Extent, pointer.Extent);
        pointer.Measure(size);
        pointer.Arrange(new System.Windows.Rect(size));
        pointer.UpdateLayout();
        var frames = new Dictionary<string, byte[]>();
        void Frame(string name, double time, double x = 50, bool animate = true)
        {
            pointer.Track(new System.Windows.Point(x, 50), new System.Windows.DpiScale(1, 1), time, animate);
            var image = new RenderTargetBitmap(62, 62, 96, 96, System.Windows.Media.PixelFormats.Pbgra32);
            image.Render(pointer);
            var encoder = new PngBitmapEncoder();
            encoder.Frames.Add(BitmapFrame.Create(image));
            using var stream = new MemoryStream();
            encoder.Save(stream);
            frames.Add(name, stream.ToArray());
        }
        Frame("idle", 0);
        Frame("moving", 0.05, 150);
        Frame("settled", 0.5, 150);
        pointer.Feedback(PointerAction.Click);
        Frame("pressed", 0.59, 150);
        Frame("ripple", 0.81, 150);
        Frame("released", 1.3, 150);
        pointer.Feedback(PointerAction.Grab);
        Frame("held", 1.6, 150);
        pointer.Feedback(PointerAction.CancelDrag);
        Frame("cancelled", 1.92, 150);
        pointer.Feedback(PointerAction.Grab);
        Frame("grabbed", 2.2, 150);
        pointer.Feedback(PointerAction.Drop);
        Frame("dropped", 2.48, 150);
        Frame("rest", 3, 150);
        pointer.Scroll(0, 1);
        Frame("up", 3.19, 150);
        pointer.Scroll(0, -1);
        Frame("down", 3.38, 150);
        pointer.Feedback(PointerAction.Click);
        Frame("reduced", 3.45, 200, animate: false);
        return frames;
    }

    /// <summary>将共享系统光标实际画到纯色底上，区分透明方案与线程本身的光标显示计数。</summary>
    private static bool HasCursorPixels(int id)
    {
        nint cursor = LoadCursor(nint.Zero, id);
        if (cursor == nint.Zero) throw new InvalidOperationException("Cannot read the system cursor.");
        using var image = new Bitmap(32, 32);
        var background = Color.FromArgb(36, 92, 158);
        using (Graphics graphics = Graphics.FromImage(image))
        {
            graphics.Clear(background);
            nint dc = graphics.GetHdc();
            try
            {
                if (!DrawIconEx(dc, 0, 0, cursor, 32, 32, 0, nint.Zero, 3))
                    throw new InvalidOperationException("Cannot draw the system cursor.");
            }
            finally { graphics.ReleaseHdc(dc); }
        }
        for (int y = 0; y < 32; y++)
            for (int x = 0; x < 32; x++)
                if (((image.GetPixel(x, y).ToArgb() ^ background.ToArgb()) & 0xffffff) != 0) return true;
        return false;
    }

    [DllImport("user32.dll", EntryPoint = "LoadCursorW")] private static extern nint LoadCursor(nint instance, nint id);
    [DllImport("user32.dll")] private static extern bool DrawIconEx(nint dc, int x, int y, nint icon, int width,
        int height, uint step, nint background, uint flags);
    [DllImport("user32.dll")] private static extern uint GetGuiResources(nint process, uint flags);
    [DllImport("user32.dll")] private static extern nint GetForegroundWindow();
    [DllImport("user32.dll")] private static extern short GetAsyncKeyState(int key);
    [DllImport("user32.dll")] private static extern void keybd_event(byte key, byte scan, uint flags, nuint extra);
    [DllImport("user32.dll")] private static extern void mouse_event(uint flags, int x, int y, uint data, nuint extra);
    [DllImport("user32.dll")] private static extern bool EnumWindows(WindowCallback callback, nint parameter);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(nint window, out uint pid);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(nint window);
    [DllImport("user32.dll", CharSet = CharSet.Unicode)] private static extern int GetWindowText(nint window, StringBuilder text, int capacity);
    [DllImport("user32.dll")] private static extern bool GetWindowDisplayAffinity(nint window, out uint affinity);
    [DllImport("user32.dll", EntryPoint = "GetWindowLongPtrW")] private static extern nint GetWindowLongPtr(nint window, int index);
    [DllImport("user32.dll")] private static extern bool GetWindowRect(nint window, out Rect rect);
    private delegate bool WindowCallback(nint window, nint parameter);
    private sealed record OverlayState(long handle, int x, int y, uint affinity, bool transparent, int width, int height);
    [StructLayout(LayoutKind.Sequential)] private struct Rect { internal int Left, Top, Right, Bottom; }
}

/// <summary>提供同进程销毁重建场景，仅控制专用验收窗口。</summary>
internal sealed class VerificationWindow : Form
{
    protected override bool ShowWithoutActivation => true;

    /// <summary>在保持进程与托管窗口实例的情况下重建原生句柄。</summary>
    internal void RecreateWindow() => RecreateHandle();
}
