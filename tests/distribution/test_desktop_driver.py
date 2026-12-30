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
from tests.fixtures.desktop_assets import windows_driver
from tools import (
    desktop_macos as macos,
    desktop_windows as windows,
    runtime_release,
    sky_source,
)


@pytest.fixture
def driver_tools():
    def invoke(package, python, isolated, script, *args):
        assert (python, isolated) == (sys.executable, "-I")
        if script == "verify_protocol.py":
            assert Path(args[0]).is_file()
            return
        assert script == "contract.py"
        assert args[0] == "python" and args[2] == "--archive" and args[4:] == ("--revision", sky_source.SKY_REVISION)
        assert (Path(args[1]) / "agent/ports/desktop_contract.py").is_file()
        with zipfile.ZipFile(args[3], "x") as output:
            output.comment = f"{sky_source.SKY_REPOSITORY}\n{args[-1]}".encode("ascii")
            output.write(package / "Package.swift", "drivers/computer/Package.swift")

    with patch.object(sky_source, "run", side_effect=invoke) as tools:
        yield tools


def test_macos_build_runs_sky_tests_then_signs_original_bundle(tmp_path, driver_tools):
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
    assert driver_tools.call_args.args[3] == "verify_protocol.py"
    assert commands[0][:2] == ("swift", "test")
    assert commands[1][-2:] == ("--product", "desktop-sidecar")
    target = commands[1].index("-target")
    assert commands[1][target - 1:target + 3] == ("-Xswiftc", "-target", "-Xswiftc", "arm64-apple-macosx14.2")
    assert [command[:3] for command in commands if command[0] == "xcrun"] == [
        ("xcrun", "notarytool", "submit"), ("xcrun", "stapler", "staple"), ("xcrun", "stapler", "validate"),
    ]
    metadata = json.loads((destination / "artifact.json").read_text(encoding="utf-8"))
    assert metadata["notarized"] and metadata["signature"] == identity
    with zipfile.ZipFile(destination / metadata["filename"]) as archive:
        assert archive.read(MACOS_DESKTOP_EXECUTABLE) == b"driver"
        assert set(archive.namelist()) == set(metadata["files"])
        assert not any(name.endswith(".swift") for name in archive.namelist())


def test_production_build_invokes_macos_packager_directly(tmp_path):
    with (
        patch.object(runtime_release, "OUTPUT", tmp_path),
        patch.object(runtime_release.subprocess, "run") as run,
        patch.object(runtime_release, "validate"),
        patch.object(runtime_release, "commit_build"),
    ):
        runtime_release.build(runtime_release.Target("cua", "darwin", runtime_release.CUA_VERSION), "Developer ID", "profile")
    run.assert_called_once()
    command = run.call_args.args[0]
    assert command[:6] == [sys.executable, "-m", "tools.desktop_macos", "--version", runtime_release.CUA_VERSION, "--output"]
    assert Path(command[6]).is_relative_to(tmp_path)
    assert command[7:] == ["--identity", "Developer ID", "--notary-profile", "profile"]
    assert run.call_args.kwargs["cwd"] == runtime_release.ROOT


@pytest.mark.parametrize("failure", [None, "license", "missing_runtime", "partial", "stopped", "handshake"])
def test_windows_release_requires_checked_sky_driver_and_protocol(tmp_path, failure, driver_tools):
    checkout = tmp_path / "Sky"
    package = checkout / "drivers/computer"
    package.mkdir(parents=True)
    (package / "LICENSE.md").write_bytes(b"license")
    (package / "Package.swift").write_bytes(b"package")
    session = Mock(end_activity=AsyncMock(return_value=failure == "stopped"), close=AsyncMock())
    session.capabilities = Mock(coordinate_space="physical_screen_pixels", input_supported=failure != "partial",
                                capture_supported=True)

    def run(directory, python, isolated, script, option, output):
        assert directory == package
        assert (python, isolated, script, option) == (sys.executable, "-I", "build_windows.py", "--output")
        stage = Path(output)
        assert stage.is_dir() and not list(stage.iterdir())
        for name, content in windows_driver().items():
            (stage / name).write_bytes(content)
        if failure == "missing_runtime":
            (stage / "swiftCore.dll").unlink()
        if failure == "license":
            (stage / "LICENSE.md").write_bytes(b"other")

    with (
        patch.object(runtime_release, "OUTPUT", tmp_path / "runtimes"),
        patch.object(sky_source, "checkout", return_value=checkout),
        patch.object(windows, "run", side_effect=run),
        patch.object(windows, "create_desktop_session", return_value=session) as start,
    ):
        target = runtime_release.Target("cua", "win32", runtime_release.CUA_VERSION)
        if failure:
            if failure == "handshake":
                start.side_effect = AppError("protocol mismatch")
            with pytest.raises((AppError, ValueError)):
                runtime_release.build(target, "-", None)
            assert not target.folder.exists()
            if failure in {"partial", "stopped"}:
                session.close.assert_awaited_once()
            if failure in {"license", "missing_runtime"}:
                start.assert_not_called()
            return
        result = runtime_release.build(target, "-", None)
        assert result == runtime_release.validate(target, target.folder)
        assert result.version == "0.2.0" and result.arch == "x64"
        runtime = target.folder / "runtime"
        assert (runtime / "SOURCE.txt").read_text().splitlines() == [sky_source.SKY_REPOSITORY, sky_source.SKY_REVISION]
        with zipfile.ZipFile(runtime / "SkyComputer-source.zip") as archive:
            assert archive.read("drivers/computer/Package.swift") == b"package"
        assert set(result.files) == {path.name for path in desktop_runtime_files(runtime)}
    assert driver_tools.call_args.args[3] == "verify_protocol.py"
    start.assert_awaited_once()
    assert start.await_args.kwargs == {"platform": "win32"}
    session.end_activity.assert_awaited_once()
    session.close.assert_awaited_once()
