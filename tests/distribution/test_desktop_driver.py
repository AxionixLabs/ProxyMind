import json
import plistlib
import sys
import zipfile
from pathlib import Path
from unittest.mock import (
    AsyncMock,
    Mock,
    patch,
)

import pytest

from infrastructure.errors import AppError
from infrastructure.sidecars.assets import (
    MACOS_DESKTOP_BUNDLE_ID,
    MACOS_DESKTOP_EXECUTABLE,
    desktop_runtime_files,
)
from tools import (
    desktop_candidate,
    desktop_macos as macos,
    runtime_release,
    sky_source,
)


def test_macos_build_runs_sky_tests_then_signs_original_bundle(tmp_path):
    destination = tmp_path / "release"
    source = f"{sky_source.SKY_REPOSITORY}\n{sky_source.SKY_REVISION}"
    identity = "Developer ID Application: Pika (TEAMID)"
    commands = []

    checkout = tmp_path / "Sky"
    package = checkout / "drivers/computer"
    package.mkdir(parents=True)
    (package / "LICENSE.md").write_bytes(b"license")
    (package / "Package.swift").write_bytes(b"source")

    def run(*args):
        commands.append(args)
        if args[:2] in {("swift", "test"), ("swift", "build")}:
            assert Path(args[args.index("--package-path") + 1]) == package
            assert args[args.index("--arch") + 1] == "arm64"
            if args[-1] == "--show-bin-path":
                (tmp_path / "desktop-sidecar").write_bytes(b"driver")
                return str(tmp_path)
        if args[:2] == ("/usr/bin/codesign", "--force"):
            contents = Path(args[-1]) / "Contents"
            assert args[args.index("--sign") + 1] == identity and "--timestamp" in args
            assert (contents / "Resources/LICENSE.md").read_bytes() == b"license"
            assert (contents / "Resources/SOURCE.txt").read_text(encoding="utf-8") == source + "\n"
            with zipfile.ZipFile(contents / "Resources/SkyComputer-source.zip") as archive:
                assert archive.read("drivers/computer/Package.swift") == b"source"
                assert archive.comment == source.encode("ascii")
            assert plistlib.loads((contents / "Info.plist").read_bytes())["CFBundleIdentifier"] == MACOS_DESKTOP_BUNDLE_ID
            (contents / "_CodeSignature").mkdir()
            (contents / "_CodeSignature/CodeResources").write_bytes(b"signature")
        return "tool version"

    with (
        patch.object(sky_source, "checkout", return_value=checkout),
        patch.object(macos, "run", side_effect=run),
        patch.object(sys, "platform", "darwin"),
        patch.object(sys, "argv", ["build.py", "--output", str(destination), "--version", "0.1.0",
                                   "--identity", identity, "--notary-profile", "profile"]),
    ):
        macos.main()
    assert commands[0][:2] == ("swift", "test")
    assert commands[1][-2:] == ("--product", "desktop-sidecar")
    assert [command[:3] for command in commands if command[0] == "xcrun"] == [
        ("xcrun", "notarytool", "submit"), ("xcrun", "stapler", "staple"), ("xcrun", "stapler", "validate"),
    ]
    metadata = json.loads((destination / "artifact.json").read_text(encoding="utf-8"))
    assert metadata["notarized"] and metadata["signature"] == identity
    with zipfile.ZipFile(destination / metadata["filename"]) as archive:
        assert archive.read(MACOS_DESKTOP_EXECUTABLE) == b"driver"
        assert set(archive.namelist()) == set(metadata["files"])
        assert not any(name.endswith(".swift") for name in archive.namelist())


@pytest.mark.parametrize("station", ["darwin", "win32"])
def test_production_build_uses_macos_packager_or_dotnet_only(tmp_path, station):
    with (
        patch.object(runtime_release, "OUTPUT", tmp_path),
        patch.object(runtime_release.subprocess, "run") as run,
        patch.object(runtime_release, "package"),
        patch.object(runtime_release, "validate"),
        patch.object(runtime_release, "commit_build"),
    ):
        runtime_release.build(runtime_release.Target("cua", station, "0.1.0"), "-", None)
    run.assert_called_once()
    command = run.call_args.args[0]
    if station == "darwin":
        assert command[:2] == [sys.executable, "sidecars/cua_macos/build.py"]
    else:
        assert command[:3] == ["dotnet", "publish", "DesktopSidecar.csproj"]
        assert "-p:RestoreLockedMode=true" in command


@pytest.mark.parametrize("failure", [None, "missing_runtime", "partial", "stopped", "handshake"])
def test_windows_candidate_uses_private_protocol_and_never_publishes(tmp_path, failure):
    destination = tmp_path / "candidate"
    checkout = tmp_path / "Sky"
    session = Mock(end_activity=AsyncMock(return_value=failure == "stopped"), close=AsyncMock())
    session.capabilities = Mock(coordinate_space="physical_screen_pixels", input_supported=failure != "partial",
                                capture_supported=True)

    def run(package, python, isolated, script, option, output):
        assert package == checkout / "drivers/computer"
        assert (python, isolated, script, option) == (sys.executable, "-I", "build_windows.py", "--output")
        stage = Path(output)
        assert stage.is_dir() and not list(stage.iterdir())
        (stage / "desktop-sidecar.exe").write_bytes(b"driver")
        (stage / "LICENSE.md").write_bytes(b"license")
        if failure != "missing_runtime":
            (stage / "swiftCore.dll").write_bytes(b"runtime")

    with (
        patch.object(sky_source, "checkout", return_value=checkout),
        patch.object(desktop_candidate, "run", side_effect=run),
        patch.object(desktop_candidate, "create_desktop_session", return_value=session) as start,
    ):
        if failure:
            if failure == "handshake":
                start.side_effect = AppError("protocol mismatch")
            with pytest.raises(AppError):
                desktop_candidate.build(destination)
            assert not destination.exists()
            if failure in {"partial", "stopped"}:
                session.close.assert_awaited_once()
            return
        executable = desktop_candidate.build(destination)
        with pytest.raises(FileExistsError):
            desktop_candidate.build(destination)
    assert executable == destination / "desktop-sidecar.exe" and executable.is_file()
    start.assert_awaited_once()
    assert start.await_args.kwargs == {"platform": "win32"}
    session.end_activity.assert_awaited_once()
    session.close.assert_awaited_once()
    assert not (destination / "artifact.json").exists()
    with pytest.raises(ValueError, match="self-contained"):
        desktop_runtime_files(destination, platform="win32")
