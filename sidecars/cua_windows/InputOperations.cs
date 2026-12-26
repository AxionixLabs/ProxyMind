using System;
using System.Linq;
using System.Text.Json;

namespace DesktopSidecar;

/// <summary>在输入发生前严格解析动作形状和边界，不接受可执行代码或开放式原生消息。</summary>
internal static class InputOperations
{
    internal sealed record ControlRequest(string Kind, int Index, string? Value);

    /// <summary>控件动作只接受观察索引，不接受屏幕坐标或隐式降级。</summary>
    internal static ControlRequest? Control(JsonElement operation)
    {
        string kind = Program.RequiredString(operation, "kind", 32);
        if (kind is not ("invoke" or "set_value")) return null;
        if (kind == "invoke") Program.ValidateFields(operation, "kind", "target");
        else Program.ValidateFields(operation, "kind", "target", "text");
        JsonElement target = operation.GetProperty("target");
        Program.ValidateFields(target, "element");
        int index = Integer(target, "element", 0, 255);
        return new ControlRequest(kind, index, kind == "set_value" ? Text(operation, true) : null);
    }

    private static string Text(JsonElement operation, bool allowEmpty)
    {
        string? text = operation.GetProperty("text").GetString();
        if (text is null || (!allowEmpty && text.Length == 0) || text.Length > 2048 || text.Contains('\0'))
            throw new DesktopError("invalid_request", "Invalid input text or UTF-16 length.");
        return text;
    }

    internal static Action Prepare(JsonElement operation, NativeInput input,
        Func<JsonElement, NativeInput.Point> resolve, Action<int, int> hit, Action checkFocus)
    {
        string kind = Program.RequiredString(operation, "kind", 32);
        switch (kind)
        {
            case "click":
            {
                Program.ValidateFields(operation, "kind", "target", "button", "count");
                NativeInput.Point point = resolve(operation.GetProperty("target"));
                string button = Program.RequiredString(operation, "button", 8);
                if (button is not ("left" or "right" or "middle")) throw new DesktopError("invalid_request", "Invalid mouse button.");
                int count = Integer(operation, "count", 1, 2);
                return () => { input.Move(point.X, point.Y, 160); input.Click(button, count, point, hit); };
            }
            case "move":
            {
                Program.ValidateFields(operation, "kind", "target", "durationMs");
                Program.ValidateFields(operation.GetProperty("target"), "x", "y");
                NativeInput.Point point = resolve(operation.GetProperty("target"));
                int duration = Integer(operation, "durationMs", 0, 1200);
                return () => { input.Move(point.X, point.Y, duration); hit(point.X, point.Y); };
            }
            case "drag":
            {
                Program.ValidateFields(operation, "kind", "start", "end", "durationMs");
                Program.ValidateFields(operation.GetProperty("start"), "x", "y");
                Program.ValidateFields(operation.GetProperty("end"), "x", "y");
                NativeInput.Point start = resolve(operation.GetProperty("start")), end = resolve(operation.GetProperty("end"));
                int duration = Integer(operation, "durationMs", 50, 1200);
                return () => input.Drag(start, end, duration, hit);
            }
            case "scroll":
            {
                Program.ValidateFields(operation, "kind", "target", "deltaX", "deltaY");
                Program.ValidateFields(operation.GetProperty("target"), "x", "y");
                NativeInput.Point point = resolve(operation.GetProperty("target"));
                int x = Integer(operation, "deltaX", -20, 20), y = Integer(operation, "deltaY", -20, 20);
                if (x == 0 && y == 0) throw new DesktopError("invalid_request", "Scroll must have a nonzero delta.");
                return () => { input.Move(point.X, point.Y, 160); input.Scroll(x, y, point, hit); };
            }
            case "press_key":
            {
                Program.ValidateFields(operation, "kind", "keys");
                JsonElement keys = operation.GetProperty("keys");
                if (keys.ValueKind != JsonValueKind.Array || keys.GetArrayLength() is < 1 or > 4)
                    throw new DesktopError("invalid_request", "Expected one to four named keys.");
                ushort[] codes = keys.EnumerateArray().Select(key => NativeInput.KeyCode(key.GetString() ?? "")).ToArray();
                if (codes.Distinct().Count() != codes.Length) throw new DesktopError("invalid_request", "Duplicate key.");
                return () => { checkFocus(); input.Keys(codes); };
            }
            case "type_text":
            {
                Program.ValidateFields(operation, "kind", "text");
                string text = Text(operation, false);
                return () => input.Text(text, checkFocus);
            }
            default: throw new DesktopError("unsupported_action", "Unsupported input operation.");
        }
    }

    private static int Integer(JsonElement value, string field, int minimum, int maximum)
    {
        int result = value.GetProperty(field).GetInt32();
        if (result < minimum || result > maximum) throw new DesktopError("invalid_request", "Input integer is outside its bounds.");
        return result;
    }
}
