import hashlib
import io
import json
import plistlib
import stat
import struct
import sys
import zipfile
from pathlib import Path
from unittest.mock import patch

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from infrastructure.errors import AppError
from metadata import const
from tools import runtime_feed as feed
from tools import runtime_release as release
from tools import runtime_export as export

BASE = "https://cdn.invalid/runtimes"


@pytest.fixture
def publisher():
    return feed.Publisher(BASE, Ed25519PrivateKey.generate())


@pytest.fixture(autouse=True)
def output(tmp_path):
    with patch.object(release, "OUTPUT", tmp_path / "runtimes"):
        yield tmp_path


@pytest.fixture
def tool():
    target = release.Target(const.TOOL_SERVICE_COMPONENT, "win32", release.service.APP_VERSION)
    folder = target.folder / "runtime" / f"{target.name}.dist"
    folder.mkdir(parents=True)
    (folder / f"{target.name}.exe").write_bytes(b"runtime")
    (folder / "debug.pdb").touch()
    release.package(target, target.folder)
    return target, release.validate(target, target.folder)


@pytest.mark.skipif(sys.platform == "win32", reason="ZIP executable modes need a POSIX filesystem")
@pytest.mark.parametrize("executable", [True, False])
def test_service_rechecks_portable_signature_and_inner_program_after_extraction(executable):
    target = release.Target(const.TOOL_SERVICE_COMPONENT, "darwin", "0.2.1")
    bundle = target.folder / "runtime" / f"{target.name}.app"
    contents = bundle / "Contents"
    native = contents / "MacOS" / target.name
    native.parent.mkdir(parents=True)
    native.write_bytes(b"service")
    native.chmod(0o755 if executable else 0o644)
    (contents / "MacOS/web").mkdir()
    (contents / "MacOS/web/index.html").write_bytes(b"web")
    (contents / "Resources").mkdir()
    (contents / "Info.plist").write_bytes(plistlib.dumps({
        "CFBundleExecutable": target.name, "CFBundleShortVersionString": target.version,
    }))
    with patch.object(release, "sys", platform="darwin"), patch.object(release.subprocess, "run") as sign:
        release.seal_macos_service(bundle)
        assert native.read_bytes().startswith(b"#!/bin/sh")
        assert (contents / "Resources/runtime/web/index.html").read_bytes() == b"web"
        assert [Path(call.args[0][-1]) for call in sign.call_args_list] == [
            contents / "Resources/runtime" / target.name, bundle,
        ]
        release.package(target, target.folder)
        sign.reset_mock()
        if not executable:
            with pytest.raises(ValueError, match="service executable"):
                release.validate(target, target.folder)
            sign.assert_not_called()
            return
        release.validate(target, target.folder)
        assert sign.call_count == 2
        for call in sign.call_args_list:
            assert "--verify" in call.args[0] and call.kwargs["check"]
            assert not Path(call.args[0][-1]).is_relative_to(target.folder)


def test_archive_reproducible_with_fixed_root_and_no_symbols(tool, tmp_path):
    target, artifact = tool
    path = target.folder / artifact.filename
    original = path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == [f"{target.name}.dist/{target.name}.exe"]
    path.unlink()
    release.package(target, target.folder)
    assert path.read_bytes() == original


def test_local_rebuild_replaces_only_validated_output(tool):
    target, previous = tool
    old_archive = target.folder / previous.filename

    def compile_service(command, **kwargs):
        assert kwargs["cwd"] == release.ROOT and kwargs["check"]
        assert not any(key.startswith(("RUNTIME_R2_", "PUBLIC_RUNTIME_")) for key in kwargs["env"])
        assert command[1:3] == ["-m", "nuitka"]
        assert all(f"--nofollow-import-to={name}" in command for name in ("boto3", "botocore", "s3transfer"))
        assert command[-1] == "sidecars/helix/service.py"
        output = next(arg.split("=", 1)[1] for arg in command if arg.startswith("--output-dir="))
        root = Path(output) / "helix.dist"
        root.mkdir()
        (root / "helix.exe").write_bytes(b"new executable")
        assert old_archive.is_file()

    with patch.object(release.subprocess, "run", side_effect=compile_service) as run:
        current = release.build(target, "-", None)
    run.assert_called_once()
    assert current.hash != previous.hash
    assert not old_archive.exists()
    assert release.validate(target, target.folder) == current
    assert list(target.folder.parent.iterdir()) == [target.folder]


@pytest.mark.parametrize("relative", ["requires/windows/extra.dll", "tools/ADB.EXE", "ffmpeg", "ffprobe.exe", "k6"])
def test_service_rejects_bundled_utilities(tool, relative):
    target, previous = tool
    file = target.folder / "runtime" / f"{target.name}.dist" / relative
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_bytes(b"old program")
    with pytest.raises(ValueError, match="Unexpected bundled tool"):
        release.package(target, target.folder)
    assert release.validate(target, target.folder) == previous
    with patch.object(release, "verify_service_contents"):
        release.package(target, target.folder)
    with pytest.raises(ValueError, match="Unexpected bundled tool"):
        release.validate(target, target.folder)


def test_failed_rebuild_keeps_previous_release(tool):
    target, previous = tool
    with patch.object(release.subprocess, "run"), pytest.raises(ValueError):
        release.build(target, "-", None)
    assert release.validate(target, target.folder) == previous
    missing = target.folder.parent / "missing"
    with pytest.raises(FileNotFoundError):
        release.commit_build(target, missing)
    assert release.validate(target, target.folder) == previous
    extra = target.folder / "unrelated"
    extra.write_bytes(b"keep")
    with pytest.raises(FileExistsError, match="Unexpected files"):
        release.commit_build(target, missing)
    assert extra.read_bytes() == b"keep"


@pytest.mark.parametrize("action", ["--upload", "--upload-only", "--up", "--publish", "--r2"])
def test_no_upload_command(action):
    with pytest.raises(SystemExit), patch.object(release, "build") as build:
        release.main(["runtimes", action])
    build.assert_not_called()


def test_archive_missing_executable_never_published(tool):
    target, artifact = tool
    bundle = target.folder / "runtime" / f"{target.name}.dist"
    (bundle / f"{target.name}.exe").unlink()
    (bundle / "unrelated").touch()
    release.package(target, target.folder)
    with pytest.raises(ValueError, match="layout"):
        release.validate(target, target.folder)


def test_runtime_version_is_not_a_path():
    with pytest.raises(ValueError):
        release.Target("cua", "win32", "../escape")


@pytest.mark.parametrize("mode", [[], ["--export-only"]])
def test_default_and_reexport_write_only_public_files(tool, publisher, tmp_path, mode):
    target, artifact = tool
    with (
        patch.object(release, "sys", platform="win32"),
        patch.object(release.platform, "machine", return_value="AMD64"),
        patch.object(release, "build", return_value=artifact) as build,
        patch.object(export, "local_publisher", return_value=publisher),
        patch.object(export, "read_public", return_value=None),
    ):
        release.main([target.name, *mode])
    assert build.called == (not mode)
    batch, = (tmp_path / "r2").iterdir()
    channel = feed.Channel(BASE, target.name, "win32-x64")
    doc = publisher.authenticate(channel, (batch / channel.key).read_bytes())
    expected = channel.entry(target.version, artifact.size, artifact.hash, release.manifest_digest(artifact))
    assert doc.catalog.releases == (expected,)
    folder = (batch / channel.key).parent / artifact.version
    archive = folder / f"{artifact.hash}.zip"
    assert archive.read_bytes() == (target.folder / artifact.filename).read_bytes()
    assert json.loads((folder / "version.json").read_bytes()) == {"sha256": artifact.hash}
    assert {p for p in batch.rglob("*") if p.is_file()} == {archive, folder / "version.json", batch / channel.key}


def test_missing_second_archive_leaves_no_batch(tool, publisher, tmp_path):
    with (
        patch.object(release, "sys", platform="win32"),
        patch.object(release.platform, "machine", return_value="AMD64"),
        patch.object(export, "local_publisher", return_value=publisher),
        patch.object(export, "read_public", return_value=None),
        pytest.raises(AppError),
    ):
        release.main(["runtimes", "--export-only"])
    assert not (tmp_path / "r2").exists()


def create_macos_release(folder, *, invalid=None):
    folder.mkdir(parents=True, exist_ok=True)
    command = struct.pack("<6I", 0x32, 24, 1, 0x000F0000 if invalid == "deployment" else 0x000E0200, 0x001A0000, 0)
    binary = struct.pack("<8I", 0xFEEDFACF, 0x01000007 if invalid == "architecture" else 0x0100000C,
                         0, 2, 1, len(command), 0, 0) + command
    info = {
        "CFBundleIdentifier": "wrong" if invalid == "identity" else "com.axionixlabs.desktop-sidecar",
        "CFBundleExecutable": "desktop-sidecar", "CFBundlePackageType": "APPL", "LSUIElement": True,
        "CFBundleVersion": "0.1.0", "CFBundleShortVersionString": "0.2.0" if invalid == "bundle_version" else "0.1.0",
        "LSMinimumSystemVersion": "14.2",
    }
    executable = "DesktopSidecar.app/Contents/MacOS/desktop-sidecar"
    files = {
        executable: b"short" if invalid == "header" else binary,
        "DesktopSidecar.app/Contents/Info.plist": plistlib.dumps(info),
        "DesktopSidecar.app/Contents/_CodeSignature/CodeResources": b"fixture-signature-inventory",
    }
    if invalid == "traversal":
        files["DesktopSidecar.app/../../escape"] = b"escape"
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, data in files.items():
            entry = zipfile.ZipInfo(name)
            entry.create_system = 3
            mode = 0o755 if name == executable and invalid != "permissions" else 0o644
            entry.external_attr = ((stat.S_IFLNK if invalid == "symlink" and name == executable else stat.S_IFREG) | mode) << 16
            archive.writestr(entry, data)
    data = output.getvalue()
    digest = hashlib.sha256(data).hexdigest()
    filename = f"cua-macos-arm64-0.1.0-{digest[:16]}.zip"
    artifact = {
        "service": "cua",
        "version": "0.2.0" if invalid == "version" else "0.1.0", "station": "darwin", "arch": "arm64",
        "bundleIdentifier": "com.axionixlabs.desktop-sidecar", "minimumOS": "14.2", "signature": "-",
        "notarized": invalid == "notarized", "filename": filename, "size": len(data), "hash": digest,
        "files": {name: {"size": len(body), "hash": hashlib.sha256(body).hexdigest()} for name, body in files.items()},
        "swift": "fixture", "xcode": "fixture",
    }
    if invalid == "file_hash":
        artifact["files"][executable]["hash"] = "0" * 64
    elif invalid == "inventory":
        artifact["files"]["DesktopSidecar.app/extra"] = {"size": 1, "hash": "0" * 64}
    (folder / filename).write_bytes(data + b"corrupted" if invalid == "archive_size" else data)
    if invalid == "archive_hash":
        (folder / filename).write_bytes(data[:-1] + bytes([data[-1] ^ 1]))
    (folder / "artifact.json").write_text(json.dumps(artifact), encoding="utf-8")
    return data


def test_signed_archive_bytes_preserved(publisher, tmp_path):
    target = release.Target("cua", "darwin", "0.1.0")
    body = create_macos_release(target.folder)
    with (
        patch.object(release, "sys", platform="darwin"),
        patch.object(release.platform, "machine", return_value="arm64"),
        patch.object(release.subprocess, "run"),
        patch.object(export, "local_publisher", return_value=publisher),
        patch.object(export, "read_public", return_value=None),
    ):
        release.main(["cua", "--export-only", "--cua-version", target.version])
    batch, = (tmp_path / "r2").iterdir()
    channel = feed.Channel(BASE, "cua", "darwin-arm64")
    doc = publisher.authenticate(channel, (batch / channel.key).read_bytes())
    entry, = doc.catalog.releases
    assert entry.sha256 == hashlib.sha256(body).hexdigest()
    assert (batch / channel.key).with_name(entry.version).joinpath(entry.sha256 + ".zip").read_bytes() == body


@pytest.mark.parametrize("invalid", ["archive_size", "archive_hash", "file_hash", "inventory", "traversal", "symlink",
                                     "permissions", "header", "architecture", "deployment", "identity", "bundle_version",
                                     "version", "notarized"])
def test_invalid_mac_archive_rejected(invalid):
    target = release.Target("cua", "darwin", "0.1.0")
    create_macos_release(target.folder, invalid=invalid)
    with patch.object(release.subprocess, "run"), pytest.raises((ValueError, AppError)):
        release.validate(target, target.folder)
