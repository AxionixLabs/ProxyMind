import hashlib
import io
import json
import plistlib
import stat
import struct
import sys
import zipfile
from pathlib import Path
from unittest.mock import (
    Mock,
    patch,
)

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from infrastructure.errors import AppError
from metadata import const
from tools import runtime_feed as feed
from tools import runtime_release as release
from tools import runtime_storage as storage
from tools.runtime_storage import ReleaseBucket

BASE = "https://cdn.invalid/runtimes"


@pytest.fixture
def publisher():
    return feed.Publisher(BASE, Ed25519PrivateKey.generate())


@pytest.fixture
def public():
    def readback(url, timeout):
        stream = io.BytesIO(objects[url])
        stream.url = url
        return stream

    objects = {}
    with patch.object(storage, "urlopen", side_effect=readback):
        yield objects


def publish(releases, bucket, publisher):
    with patch.object(storage, "verify_public"):
        pending = storage.stage(releases, bucket, publisher.base)
    storage.activate(pending, bucket, publisher)


@pytest.fixture(autouse=True)
def output(tmp_path):
    with patch.object(release, "OUTPUT", tmp_path):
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
        release.build(target, "-", None, replace_existing=False)
    assert path.read_bytes() == original


def test_local_rebuild_replaces_only_validated_output(tool):
    target, previous = tool
    old_archive = target.folder / previous.filename

    def compile_service(command, **kwargs):
        assert kwargs["cwd"] == release.ROOT and kwargs["check"]
        assert not any(key.startswith(("RUNTIME_R2_", "PUBLIC_RUNTIME_")) for key in kwargs["env"])
        assert command[1:3] == ["-m", "nuitka"]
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
        release.commit_build(target, missing, replace_existing=True)
    assert release.validate(target, target.folder) == previous
    extra = target.folder / "unrelated"
    extra.write_bytes(b"keep")
    with pytest.raises(FileExistsError, match="Unexpected files"):
        release.commit_build(target, missing, replace_existing=True)
    assert extra.read_bytes() == b"keep"


def test_build_and_publish_refuses_existing_output(tool):
    target, _ = tool
    with (
        patch.object(sys, "argv", ["build.py", target.name, "--upload"]),
        patch.object(sys, "platform", "win32"),
        patch.object(release.platform, "machine", return_value="AMD64"),
        patch.object(release, "build") as build,
        patch.object(storage, "publish") as send,
        pytest.raises(SystemExit),
    ):
        release.main()
    build.assert_not_called()
    send.assert_not_called()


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
    if mode == "--upload":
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
    if build.called:
        assert build.call_args.kwargs["replace_existing"] == (mode == "")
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
def test_archive_upload_readback_and_conditional_activation(tool, remote, publisher, public):
    target, artifact = tool
    body = (target.folder / artifact.filename).read_bytes()
    bucket = ReleaseBucket.__new__(ReleaseBucket)
    bucket.bucket = "test"
    bucket.client = Mock()
    stream = io.BytesIO(b"0" * len(body) if remote == "damaged" else body)
    marker = json.dumps({"sha256": artifact.hash}).encode()
    channel = feed.Channel(BASE, target.name, "win32-x64")
    entry = channel.entry(target.version, len(body), artifact.hash, storage.manifest_digest(artifact))
    public[entry.url] = body
    previous = publisher.issue(channel, entry, None)
    bucket.client.list_objects_v2.return_value = {}
    bucket.client.get_object.side_effect = lambda **kwargs: {
        "Body": stream if kwargs["Key"].endswith(".zip") else io.BytesIO(
            previous if kwargs["Key"] == channel.key else marker
        )
    }

    def remember(**kwargs):
        if kwargs["Key"] == channel.key:
            public[channel.url] = kwargs["Body"]

    bucket.client.put_object.side_effect = remember
    revision = None if remote == "missing" else "old"
    with patch.object(bucket, "revision", side_effect=[revision, revision, revision, "archive", revision, revision]):
        if remote == "damaged":
            with pytest.raises(ValueError, match="verification"):
                publish([tool], bucket, publisher)
            bucket.client.put_object.assert_not_called()
            assert stream.closed
            return
        pending = storage.stage([tool], bucket, BASE)
        storage.activate(pending, bucket, publisher)
    prefix = f"runtimes/{target.name}/win32-x64/{target.version}"
    key = f"{prefix}/{artifact.hash}.zip"
    bucket.client.get_object.assert_any_call(Bucket="test", Key=key)
    assert stream.closed
    writes = bucket.client.put_object.call_args_list
    if remote == "missing":
        assert len(writes) == 3 and writes[0].kwargs["IfNoneMatch"] == "*" and writes[0].kwargs["Key"] == key
        assert writes[1].kwargs["Key"] == f"{prefix}/version.json"
        assert writes[1].kwargs["IfNoneMatch"] == "*"
        assert json.loads(writes[1].kwargs["Body"]) == {"sha256": artifact.hash}
        assert writes[-1].kwargs["IfNoneMatch"] == "*"
    else:
        assert len(writes) == 1 and writes[-1].kwargs["IfMatch"] == "old"
        bucket.client.get_object.assert_any_call(Bucket="test", Key=channel.key, IfMatch="old")
    assert writes[-1].kwargs["Key"] == channel.key
    stable = publisher.authenticate(channel, writes[-1].kwargs["Body"])
    assert stable.catalog.releases == (entry,)


@pytest.mark.parametrize("recorded", [True, False])
def test_same_version_with_different_bytes_cannot_be_published(tool, recorded, publisher):
    target, artifact = tool
    prefix = f"runtimes/{target.name}/win32-x64/{target.version}"
    bucket = ReleaseBucket.__new__(ReleaseBucket)
    bucket.bucket = "test"
    bucket.client = Mock()
    other = "0" * 64
    bucket.client.get_object.return_value = {"Body": io.BytesIO(json.dumps({"sha256": other}).encode())}
    bucket.client.list_objects_v2.return_value = {"Contents": [{"Key": f"{prefix}/{other}.zip"}]}
    with patch.object(bucket, "revision", return_value="old" if recorded else None):
        with pytest.raises(ValueError, match="Immutable"):
            publish([(target, artifact)], bucket, publisher)
    bucket.client.put_object.assert_not_called()


def test_concurrent_version_claim_blocks_stable_change(tool, publisher):
    target, artifact = tool
    bucket = ReleaseBucket.__new__(ReleaseBucket)
    bucket.bucket = "test"
    bucket.client = Mock()
    bucket.client.list_objects_v2.return_value = {}
    bucket.client.put_object.side_effect = OSError("precondition failed")
    with (
        patch.object(bucket, "revision", side_effect=[None, None, "staged", None, None]),
        patch.object(bucket, "ensure_archive"),
        pytest.raises(OSError, match="precondition"),
    ):
        publish([(target, artifact)], bucket, publisher)
    bucket.client.put_object.assert_called_once()
    assert bucket.client.put_object.call_args.kwargs["Key"].endswith("/version.json")


def test_second_upload_failure_keeps_both_stable_versions(tool, publisher):
    bucket = Mock()
    bucket.revision.return_value = None
    bucket.ensure_archive.side_effect = [None, OSError("upload failed")]
    other = release.Target("cua", "darwin", "0.1.0")
    create_macos_release(other.folder)
    with patch.object(release.subprocess, "run"):
        artifact = release.validate(other, other.folder)
    with pytest.raises(OSError):
        publish([tool, (other, artifact)], bucket, publisher)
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
    bucket.revision.return_value = None
    with patch.object(storage, "verify_public"):
        pending = storage.stage([(target, artifact)], bucket, BASE)
    assert bucket.ensure_archive.call_args.args[1].read_bytes() == body
    assert pending[0].notarized is False and pending[0].manifest == storage.manifest_digest(artifact)


@pytest.mark.parametrize("failure", [None, "incomplete", "swapped", "missing", "conflict", "malformed", "immutable"])
def test_only_complete_matrix_activates(failure, publisher):
    results = {}
    bucket = Mock()
    bucket.revision.side_effect = lambda key: None if key.endswith(".json") else "archive"
    for station in release.PLATFORMS:
        items = [
            storage.Staged(
                service=target.name, station=station, version=target.version, revision=None, manifest="a" * 64,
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
    if failure == "immutable":
        bucket.verify_version.side_effect = [None, None, None, ValueError("Immutable runtime version")]
    if failure in ("missing", "conflict"):
        bucket.revision.side_effect = ["archive", None] * 3 + ([None] if failure == "missing" else ["archive", "new"])
    if failure:
        with pytest.raises(ValueError):
            storage.activate_matrix(results, bucket, publisher)
        bucket.activate.assert_not_called()
    else:
        with patch.object(storage, "switch") as switch:
            storage.activate_matrix(results, bucket, publisher)
        keys = set()
        for call in switch.call_args_list:
            _, channel, revision, document = call.args
            assert revision is None
            manifest = publisher.authenticate(channel, document)
            assert manifest.catalog.releases[0].sha256 == "c" * 64
            assert channel.key == f"runtimes/{channel.component}/{channel.target}/stable.signed.json"
            keys.add(channel.key)
        assert len(keys) == 4


def test_stage_emits_metadata_without_switching_manifests(tool, tmp_path):
    target, artifact = tool
    output = tmp_path / "output"
    bucket = Mock()
    bucket.revision.return_value = None
    with (
        patch.object(sys, "argv", ["tools.runtime_storage", "stage"]),
        patch.object(storage, "os", environ={"GITHUB_OUTPUT": str(output), "PUBLIC_RUNTIME_BASE_URL": BASE}),
        patch.object(storage, "verify_public"),
        patch.object(storage, "sys", platform=target.station),
        patch.object(storage, "ReleaseBucket", return_value=bucket),
        patch.object(storage, "native_targets", return_value=(target,)),
    ):
        storage.main()
    bucket.activate.assert_not_called()
    bucket.ensure_archive.assert_called_once()
    bucket.verify_version.assert_called_once_with(
        f"runtimes/{target.name}/win32-x64/{target.version}", artifact.hash, bind=False,
    )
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
