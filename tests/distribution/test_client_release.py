# -*- coding: utf-8 -*-

import base64
import hashlib
import json
import shutil
from pathlib import Path
from unittest.mock import (
    Mock,
    patch,
)

import pytest

import build
from infrastructure.errors import AppError
from metadata import const
from tools import client_release as release


@pytest.mark.parametrize("args", [["--pub"], ["--launcher-only"], ["--publish", "--launcher-only", "--installer"]])
def test_no_implicit_publish(args):
    with patch.object(release, "release") as execute, pytest.raises(SystemExit):
        release.main(args)
    execute.assert_not_called()


@pytest.mark.parametrize("base", [
    "", "http://download.invalid", release.PREVIEW, "https://token@download.invalid",
    "https://download.invalid/../file", "https://download.invalid/path?key=secret",
])
def test_production_needs_public_base(base):
    with pytest.raises(AppError):
        release.download_base(base, True)


@pytest.mark.parametrize(("ops", "machine"), [("win32", "AMD64"), ("darwin", "arm64")])
def test_preview_never_uses_remote_publishing(tmp_path, ops, machine):
    with (
        patch.object(release, "ROOT", tmp_path),
        patch.object(release, "run") as run,
        patch.object(release, "pack"),
        patch.object(release, "digest"),
        patch.object(release, "build_platform", return_value=(Mock(), Mock())) as stage,
        patch.object(release, "remote_integrity") as remote,
        patch.object(release, "upload") as upload,
        patch.object(release, "publish_package") as publish,
    ):
        release.release(ops, machine, publish=False, launcher_only=False, installer=False)
    stage.assert_called_once()
    assert all("publish" not in entry.args and "whoami" not in entry.args for entry in run.call_args_list)
    remote.assert_not_called()
    upload.assert_not_called()
    publish.assert_not_called()


def test_cross_platform_launcher_barrier(tmp_path):
    with (
        patch.object(release, "remote_integrity", side_effect=["ok", None, None, "ok", "ok"]),
        patch.object(release, "publish_package") as publish,
    ):
        release.finish_launcher(tmp_path, require_both=False)
        with pytest.raises(AppError):
            release.finish_launcher(tmp_path, require_both=True)
        publish.assert_not_called()
        release.finish_launcher(tmp_path, require_both=True)
        publish.assert_called_once_with(release.LAUNCHER, tmp_path)


def test_failed_public_download_never_publishes_npm(tmp_path):
    with (
        patch.object(release, "ROOT", tmp_path),
        patch.object(release, "run"),
        patch.object(release, "pack"),
        patch.object(release, "digest"),
        patch.object(release, "download_base", return_value="https://download.invalid/sky"),
        patch.object(release, "storage_config", return_value={}),
        patch.object(release, "build_platform", return_value=(Mock(), Mock())),
        patch.object(release, "remote_integrity", return_value=None),
        patch.object(release, "upload", side_effect=AppError("download failed")),
        patch.object(release, "publish_package") as publish,
        pytest.raises(AppError, match="download failed"),
    ):
        release.release("win32", "AMD64", publish=True, launcher_only=False, installer=False)
    publish.assert_not_called()


def test_publish_uses_checked_tarball_and_remote_hash(tmp_path):
    archive = tmp_path / "local.tgz"
    archive.write_bytes(b"fixture")
    expected = "sha512-" + base64.b64encode(hashlib.sha512(b"fixture").digest()).decode()
    with (
        patch.object(release, "run") as run,
        patch.object(release, "remote_integrity", side_effect=[None, expected, expected, "different"]),
    ):
        release.publish_package("example", archive)
        release.publish_package("example", archive)
        with pytest.raises(AppError, match="integrity"):
            release.publish_package("example", archive)
        run.assert_called_once()
        assert run.call_args.args[1:4] == ("npm", "publish", str(archive))


def test_worker_entry_must_be_pinned(tmp_path):
    path = tmp_path / release.WORKER
    path.parent.mkdir(parents=True)
    path.write_bytes(b"worker")
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({
        "node_repl": {"protocol": 1, "worker": release.WORKER},
        "files": {release.WORKER: release.digest(path)},
    }))
    assert release.prepare_script(tmp_path, str(tmp_path)) == tmp_path
    path.write_bytes(b"tampered")
    with pytest.raises(AppError, match="integrity"):
        release.prepare_script(tmp_path, str(tmp_path))
    manifest.write_text("{}")
    with pytest.raises(AppError, match="protocol"):
        release.prepare_script(tmp_path, str(tmp_path))


@pytest.mark.parametrize("ops", ["darwin", "win32"])
@pytest.mark.skipif(not shutil.which("npm"), reason="npm not installed")
def test_real_workspace_pack_uses_verified_binaries(tmp_path, repository_root, ops):
    npm = tmp_path / "npm"
    shutil.copytree(repository_root / "npm", npm,
                    ignore=shutil.ignore_patterns("node_modules", "applications", "*.tgz"))
    shutil.copytree(repository_root / "metadata", tmp_path / "metadata", ignore=shutil.ignore_patterns("__pycache__"))
    host = tmp_path / "Eidos"
    dist = host / "dist"
    files = {}
    for name in [*build.kernel_assets(ops), "sdk/agent_runtime_sdk-1.0.0-py3-none-any.whl"]:
        path = dist / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        files[name] = {"sha256": release.digest(path), "bytes": path.stat().st_size}
    (dist / "manifest.json").write_text(json.dumps({
        "protocolVersion": 1, "version": "1.0.0", "revision": "a" * 40, "files": files,
    }))
    bundle = release.prepare_host(ops, host, tmp_path / "unused")
    client = tmp_path / "artifacts/client"
    root = client if ops == "win32" else client / f"{const.APP_DESC}.app/Contents"
    (root / const.STRUCTURE / const.WORKSPACE_DIRECTORY).mkdir(parents=True)
    binary = root / (const.WINDOWS_ENGINE if ops == "win32" else "MacOS")
    kernel = binary / const.SCHEMATIC / const.KERNEL / ("windows" if ops == "win32" else "macos")
    kernel.mkdir(parents=True)
    for source, dest in build.kernel_assets(ops).items():
        shutil.copyfile(dist / source, kernel / dest)
    suffix = ".exe" if ops == "win32" else ""
    installer = binary / ("zyra" + suffix)
    installer.write_bytes(b"installer")
    (binary / (const.APP_NAME + suffix)).write_bytes(b"client")
    if ops == "win32":
        (client / (const.APP_NAME + ".bat")).write_bytes(b"launch")
    with patch.object(release, "ROOT", tmp_path):
        release.run(npm, "node", "scripts/sync-applications.js")
        expected = release.client_files(ops, bundle, installer)
        name = f"{release.LAUNCHER}-{ops}"
        archive = release.pack(tmp_path, "runtime-" + ops, name, expected)
        expected[next(iter(expected))] = "0" * 64
        with pytest.raises(AppError, match="integrity"):
            release.check_package(archive, name, expected)
    (dist / "NOTICE").write_bytes(b"tampered")
    with pytest.raises(AppError, match="integrity"):
        release.prepare_host(ops, host, tmp_path / "unused")


@pytest.mark.parametrize("ops", ["darwin", "win32"])
def test_source_build_uses_platform_sdk_and_verified_manifest(tmp_path, ops):
    source = tmp_path / "source"
    stage = tmp_path / "stage"
    (source / "tools").mkdir(parents=True)
    (source / "tools/host_bundle.py").touch()
    for name in ("NOTICE", "LICENSE"):
        (source / name).write_bytes(b"license")

    def execute(cwd, *args, **kwargs):
        if args[0] == "git":
            return "a" * 40
        if args[1] == "tools/host_bundle.py":
            for path in build.kernel_assets(ops):
                if "/" in path:
                    (stage / path).parent.mkdir(parents=True, exist_ok=True)
                    (stage / path).write_bytes(b"executable")
        if "wheel" in args:
            (stage / "sdk").mkdir()
            (stage / "sdk/agent_runtime_sdk-1.2.3-py3-none-any.whl").write_bytes(b"sdk")
        if "--version" in args:
            return "eidos-server 1.2.3"
        return ""

    with patch.object(release, "run", side_effect=execute) as run:
        bundle = release.prepare_host(ops, source, stage)
    assert bundle.version == "1.2.3"
    assert run.call_args.args[-2:] == ("--sha256", release.digest(stage / "manifest.json"))
    assert set(bundle.files) == {*build.kernel_assets(ops), "sdk/" + bundle.wheel}


def test_release_upload_uses_new_install_root_and_compares_receipt(tmp_path):
    archive = tmp_path / "sky.zip"
    archive.write_bytes(b"archive")
    entry = release.CatalogEntry(
        url="https://cdn.invalid/sky/sky.zip", version="1.2.3", bytes=7,
        sha256=release.digest(archive), manifestSha256="a" * 64,
    )
    runtime = release.Runtime(tmp_path / "zyra", archive, entry)
    receipt = json.dumps({"component": "sky", "version": "1.2.3", "manifestSha256": entry.manifestSha256})
    with (
        patch("tools.runtime_storage.ReleaseBucket") as bucket,
        patch.object(release, "run", side_effect=[receipt, receipt, "{}"]) as run,
    ):
        release.upload(runtime, {"test": "fixture"})
        assert bucket.return_value.ensure_archive.call_args.args[:2] == ("sky/sky.zip", archive)
        calls = run.call_args_list
        assert [call.args[2] for call in calls] == ["ensure", "verify"]
        assert calls[0].kwargs["extra"] == calls[1].kwargs["extra"]
        assert not Path(calls[0].kwargs["extra"]["ZYRA_INSTALL_ROOT"]).exists()
        with pytest.raises(AppError, match="verification failed"):
            release.upload(runtime, {"test": "fixture"})
