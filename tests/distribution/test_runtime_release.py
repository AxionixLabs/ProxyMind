import hashlib
import io
import json
import plistlib
import stat
import struct
import sys
import zipfile
from unittest.mock import (
    Mock,
    patch,
)

import pytest

from infrastructure.errors import AppError
from metadata import const
from tools import runtime_release as release
from tools import runtime_storage as storage
from tools.runtime_storage import (
    ReleaseBucket,
    publish,
)


@pytest.fixture(autouse=True)
def output(tmp_path):
    with patch.object(release, "OUTPUT", tmp_path):
        yield tmp_path


@pytest.fixture
def tool():
    target = release.Target(const.TOOL_SERVICE_COMPONENT, "win32", "0.1.0")
    folder = target.folder / "runtime" / f"{target.name}.dist"
    folder.mkdir(parents=True)
    (folder / f"{target.name}.exe").write_bytes(b"runtime")
    (folder / "debug.pdb").touch()
    release.package(target, target.folder)
    return target, release.validate(target, target.folder)


def test_archive_reproducible_with_fixed_root_and_no_symbols(tool, tmp_path):
    target, artifact = tool
    path = target.folder / artifact.filename
    original = path.read_bytes()
    with zipfile.ZipFile(path) as archive:
        assert archive.namelist() == [f"{target.name}.dist/{target.name}.exe"]
    path.unlink()
    release.package(target, target.folder)
    assert path.read_bytes() == original
    with pytest.raises(FileExistsError):
        release.build(target, "-", None)
    assert path.read_bytes() == original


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


@pytest.mark.parametrize("mode", ["--upload", "--upload-only", ""])
def test_explicit_publish_only_after_build_or_validation(tool, mode):
    target, artifact = tool
    argv = ["build.py", target.name, "--station", "win32"] + ([mode] if mode else [])
    if mode != "--upload-only":
        target.folder.rename(target.folder.with_name("prior"))
    with (
        patch.object(sys, "argv", argv),
        patch.object(sys, "platform", "win32"),
        patch.object(release.platform, "machine", return_value="AMD64"),
        patch.object(release, "build", return_value=artifact) as build,
        patch.object(storage, "publish") as send,
    ):
        release.main()
    assert build.called == (mode != "--upload-only")
    assert send.called == bool(mode)
    if mode:
        send.assert_called_once_with([(target, artifact)])


def test_bad_second_archive_prevents_all_uploads(tool):
    with (
        patch.object(sys, "argv", ["build.py", "runtimes", "--upload-only", "--station", "win32"]),
        patch.object(storage, "publish") as send,
        pytest.raises(FileNotFoundError),
    ):
        release.main()
    send.assert_not_called()


def test_missing_release_credentials_rejected():
    with pytest.raises(ValueError, match="RUNTIME_R2"):
        ReleaseBucket({})


@pytest.mark.parametrize("remote", ["missing", "existing", "damaged"])
def test_archive_upload_readback_and_conditional_activation(tool, remote):
    target, artifact = tool
    body = (target.folder / artifact.filename).read_bytes()
    storage = ReleaseBucket.__new__(ReleaseBucket)
    storage.bucket = "test"
    storage.client = Mock()
    stream = io.BytesIO(b"0" * len(body) if remote == "damaged" else body)
    storage.client.get_object.return_value = {"Body": stream}
    with patch.object(storage, "revision", side_effect=[None, None] if remote == "missing" else ["old", "object"]):
        if remote == "damaged":
            with pytest.raises(ValueError, match="verification"):
                publish([tool], storage)
            storage.client.put_object.assert_not_called()
            assert stream.closed
            return
        publish([tool], storage)
    prefix = f"runtimes/{target.name}/win-x64"
    key = f"{prefix}/0.1.0/{artifact.hash}.zip"
    storage.client.get_object.assert_called_once_with(Bucket="test", Key=key)
    assert stream.closed
    writes = storage.client.put_object.call_args_list
    if remote == "missing":
        assert len(writes) == 2 and writes[0].kwargs["IfNoneMatch"] == "*" and writes[0].kwargs["Key"] == key
        assert writes[-1].kwargs["IfNoneMatch"] == "*"
    else:
        assert len(writes) == 1 and writes[-1].kwargs["IfMatch"] == "old"
    assert writes[-1].kwargs["Key"] == f"{prefix}/stable.json"
    stable = json.loads(writes[-1].kwargs["Body"])
    assert stable["host"] == const.SERVICE_NAME
    assert stable["hash"] == artifact.hash and stable["service"] == target.name
    assert stable["arch"] == "x64" and stable["size"] == len(body)


def test_second_upload_failure_keeps_both_stable_versions(tool):
    bucket = Mock()
    bucket.revision.return_value = None
    bucket.ensure_archive.side_effect = [None, OSError("upload failed")]
    other = release.Target("cua", "darwin", "0.1.0")
    create_macos_release(other.folder)
    with patch.object(release.subprocess, "run"):
        artifact = release.validate(other, other.folder)
    with pytest.raises(OSError):
        publish([tool, (other, artifact)], bucket)
    bucket.activate.assert_not_called()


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


def test_signed_archive_bytes_preserved():
    target = release.Target("cua", "darwin", "0.1.0")
    body = create_macos_release(target.folder)
    with patch.object(release.subprocess, "run"):
        artifact = release.validate(target, target.folder)
    bucket = Mock()
    bucket.revision.return_value = "current"
    publish([(target, artifact)], bucket)
    assert bucket.ensure_archive.call_args.args[1].read_bytes() == body
    assert "not notarized" in json.loads(bucket.activate.call_args.args[2])["notes"]


@pytest.mark.parametrize("failure", [None, "incomplete", "swapped", "missing", "conflict", "malformed"])
def test_only_complete_matrix_activates(failure):
    results = {}
    bucket = Mock()
    bucket.revision.return_value = "old"
    for station in release.PLATFORMS:
        items = [
            storage.Staged(
                service=target.name, station=station, version=target.version, revision="old",
                size=123, hash="c" * 64, notarized=False if station == "darwin" and target.name == "cua" else None,
            )
            for target in storage.native_targets(station)
        ]
        if failure == "incomplete" and station == "win32":
            items.pop()
        results[station] = storage.STAGED.dump_json(items).decode()
    if failure == "swapped":
        results["win32"] = results["darwin"]
    if failure == "malformed":
        results["win32"] = "[{}]"
    if failure in ("missing", "conflict"):
        bucket.revision.side_effect = ["old"] * 6 + ([None] if failure == "missing" else ["old", "new"])
    if failure:
        with pytest.raises(ValueError):
            storage.activate_matrix(results, bucket)
        bucket.activate.assert_not_called()
    else:
        storage.activate_matrix(results, bucket)
        keys = set()
        for call in bucket.activate.call_args_list:
            key, revision, document = call.args
            assert revision == "old"
            manifest = json.loads(document)
            assert manifest["hash"] == "c" * 64
            assert key == f"runtimes/{manifest['service']}/{release.PLATFORMS[manifest['station']]}/stable.json"
            keys.add(key)
        assert len(keys) == 4


def test_stage_emits_metadata_without_switching_manifests(tool, tmp_path):
    target, artifact = tool
    output = tmp_path / "output"
    bucket = Mock()
    bucket.revision.return_value = None
    with (
        patch.object(sys, "argv", ["tools.runtime_storage", "stage"]),
        patch.object(storage, "os", environ={"GITHUB_OUTPUT": str(output)}),
        patch.object(storage, "sys", platform=target.station),
        patch.object(storage, "ReleaseBucket", return_value=bucket),
        patch.object(storage, "native_targets", return_value=(target,)),
    ):
        storage.main()
    bucket.activate.assert_not_called()
    bucket.ensure_archive.assert_called_once()
    platform, data = output.read_text().strip().split("=", 1)
    assert platform == target.station
    item, = storage.STAGED.validate_json(data)
    assert item.hash == artifact.hash
    assert "files" not in json.loads(data)[0]


@pytest.mark.parametrize("invalid", ["archive_size", "archive_hash", "file_hash", "inventory", "traversal", "symlink",
                                     "permissions", "header", "architecture", "deployment", "identity", "bundle_version",
                                     "version", "notarized"])
def test_invalid_mac_archive_rejected(invalid):
    target = release.Target("cua", "darwin", "0.1.0")
    create_macos_release(target.folder, invalid=invalid)
    with patch.object(release.subprocess, "run"), pytest.raises((ValueError, AppError)):
        release.validate(target, target.folder)
