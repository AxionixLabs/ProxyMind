#!/bin/bash

EXE_PATH="$(cd "$(dirname "$0")" && pwd)/$(basename "$0" .sh)"

if [ ! -x "$EXE_PATH" ]; then
    osascript - "$EXE_PATH" <<'APPLESCRIPT'
on run argv
    display alert "Cannot launch application" message (item 1 of argv)
end run
APPLESCRIPT
    exit 1
fi

# 通过参数传递路径，保留应用名里的空格和 shell 特殊字符。
exec osascript - "$EXE_PATH" <<'APPLESCRIPT'
on run argv
    set launchCommand to quoted form of (item 1 of argv)
    tell application "Terminal"
        do script launchCommand
    activate
    end tell
end run
APPLESCRIPT
