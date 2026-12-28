using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Threading;
using System.Threading.Tasks;

namespace DesktopSidecar;

/// <summary>为单轮桌面活动持有独立的光标守护进程，最后一个活动结束时恢复当前用户的光标方案。</summary>
internal sealed class SystemCursorManager : IDisposable
{
    private const uint SystemParametersSetCursors = 0x0057;
    private const string Owners = @"Local\AgentClient.DesktopCursor.Owners";
    private const string Transition = @"Local\AgentClient.DesktopCursor.Transition";
    private readonly Process process;
    private static readonly uint[] CursorIds =
    [
        32512, 32513, 32514, 32515, 32516,
        32642, 32643, 32644, 32645, 32646,
        32648, 32649, 32650, 32651, 32671, 32672,
    ];

    private SystemCursorManager(Process process) => this.process = process;

    internal bool Exited => process.HasExited;

    /// <summary>等待守护确认替换成功后才交付代理指针，启动失败同样走恢复路径。</summary>
    internal static SystemCursorManager Start()
    {
        string executable = Environment.ProcessPath ??
            throw new DesktopError("cursor_unavailable", "Executable location is unavailable.");
        var start = new ProcessStartInfo(executable)
        {
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardInput = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true,
        };
        if (Path.GetFileNameWithoutExtension(executable).Equals("dotnet", StringComparison.OrdinalIgnoreCase))
            start.ArgumentList.Add(typeof(Program).Assembly.Location);
        start.ArgumentList.Add("--system-cursor-manager");
        start.ArgumentList.Add("--parent-pid");
        start.ArgumentList.Add(Environment.ProcessId.ToString());
        Process child = Process.Start(start) ??
            throw new DesktopError("cursor_unavailable", "Cannot start the system cursor manager.");
        var manager = new SystemCursorManager(child);
        try
        {
            child.StandardInput.WriteLine("suppress");
            child.StandardInput.Flush();
            if (child.StandardOutput.ReadLineAsync().WaitAsync(TimeSpan.FromSeconds(2)).GetAwaiter().GetResult() == "ok")
                return manager;
        }
        catch (Exception error) when (error is IOException or TimeoutException or InvalidOperationException)
        {
            manager.Dispose();
            throw new DesktopError("cursor_unavailable", "The system cursor manager could not start.");
        }
        manager.Dispose();
        throw new DesktopError("cursor_unavailable", "The system cursor manager could not suppress the cursor.");
    }

    /// <summary>管道关闭即结束活动。守护异常退出时，宿主也检查是否仍有其他活动持有方案。</summary>
    public void Dispose()
    {
        using (process)
        {
            process.StandardInput.Close();
            if (!process.WaitForExit(2000))
            {
                process.Kill();
                process.WaitForExit(2000);
            }
            if (!process.HasExited || process.ExitCode != 0) Release(null);
        }
    }

    /// <summary>一个守护只服务一次活动，父进程退出或私有管道 EOF 都释放当前份额。</summary>
    internal static async Task<int> Run(int parentId)
    {
        try
        {
            using Process parent = Process.GetProcessById(parentId);
            using var input = new StreamReader(Console.OpenStandardInput());
            Task parentExit = parent.WaitForExitAsync();
            Task<string?> command = input.ReadLineAsync();
            if (await Task.WhenAny(command, parentExit) != command || await command != "suppress") return 2;
            EventWaitHandle owner = Acquire();
            try
            {
                Console.WriteLine("ok");
                Console.Out.Flush();
                await Task.WhenAny(parentExit, input.ReadLineAsync());
            }
            finally { Release(owner); }
            return 0;
        }
        catch (Exception error) when (error is Win32Exception or InvalidOperationException or IOException or ArgumentException)
        {
            Console.Error.WriteLine(error.Message);
            return 1;
        }
    }

    /// <summary>系统光标为整个登录会话共享。用命名对象的存活期计数，进程崩溃时内核自动释放其句柄。</summary>
    private static EventWaitHandle Acquire()
    {
        using var gate = new Mutex(false, Transition);
        Enter(gate);
        try
        {
            var owner = new EventWaitHandle(false, EventResetMode.ManualReset, Owners, out bool first);
            if (!first) return owner;
            try
            {
                SuppressSystemCursors();
                return owner;
            }
            catch
            {
                owner.Dispose();
                RestoreSystemCursors();
                throw;
            }
        }
        finally { gate.ReleaseMutex(); }
    }

    private static void Release(EventWaitHandle? owner)
    {
        using var gate = new Mutex(false, Transition);
        Enter(gate);
        try
        {
            owner?.Dispose();
            if (EventWaitHandle.TryOpenExisting(Owners, out EventWaitHandle? remaining)) remaining.Dispose();
            else RestoreSystemCursors();
        }
        finally { gate.ReleaseMutex(); }
    }

    private static void Enter(Mutex gate)
    {
        try { gate.WaitOne(); }
        catch (AbandonedMutexException) { /* 上一个守护退出，当前线程已取得锁。 */ }
    }

    /// <summary>只重载当前方案，不改用户配置，也不等待其他应用处理设置广播。</summary>
    private static void RestoreSystemCursors()
    {
        if (!SystemParametersInfo(SystemParametersSetCursors, 0, nint.Zero, 0))
            throw new Win32Exception(Marshal.GetLastWin32Error(), "Cannot restore the Windows cursor scheme.");
    }

    private static void SuppressSystemCursors()
    {
        foreach (uint cursorId in CursorIds)
        {
            nint cursor = CreateBlankCursor();
            if (cursor == nint.Zero)
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Cannot create a blank system cursor.");
            if (!SetSystemCursor(cursor, cursorId))
            {
                _ = DestroyCursor(cursor);
                throw new Win32Exception(Marshal.GetLastWin32Error(), "Cannot replace a Windows system cursor.");
            }
        }
    }

    private static nint CreateBlankCursor()
    {
        byte[] andMask = new byte[128];
        Array.Fill(andMask, byte.MaxValue);
        return CreateCursor(nint.Zero, 0, 0, 32, 32, andMask, new byte[128]);
    }

    [DllImport("user32.dll", SetLastError = true)]
    private static extern nint CreateCursor(nint instance, int xHotSpot, int yHotSpot, int width,
        int height, byte[] andMask, byte[] xorMask);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SetSystemCursor(nint cursor, uint cursorId);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool DestroyCursor(nint cursor);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern bool SystemParametersInfo(uint action, uint parameter, nint value, uint flags);
}
