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
from infrastructure.update.sky_manifest import WORKER
from metadata import const
from tests.fixtures.sky import sky_receipt
from tools import client_release as release
from tools import runtime_feed as feed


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
    with pytest.raises(ValueError):
        feed.download_base(base)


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
        patch.object(release, "ReleaseBucket"),
        patch.object(feed.Publisher, "production"),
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


def test_worker_entry_must_be_pinned_before_packing(tmp_path):
    receipt = sky_receipt(tmp_path)
    dist = release.prepare_script(tmp_path, receipt["root"])
    channel = feed.Channel(feed.PREVIEW, "sky", receipt["target"])
    publisher = feed.Publisher(feed.PREVIEW, release.Ed25519PrivateKey.generate())
    installer = tmp_path / "zyra"
    archive = b"archive"
    digest = hashlib.sha256(archive).hexdigest()
    name = f"sky-{channel.target}-{digest}.zip"
    (tmp_path / name).write_bytes(archive)
    (tmp_path / "sky.json").write_text(json.dumps({
        "schema": 1, "component": "sky", "target": channel.target,
        "releases": [dict(version=receipt["version"], bytes=len(archive), sha256=digest,
                          manifestSha256=receipt["manifestSha256"], url=channel.directory + "/" + name)],
    }))
    with patch.object(release, "run") as pack:
        asset = release.prepare_object(installer, dist, tmp_path, publisher, channel, None)
        assert asset.entry.manifestSha256 == receipt["manifestSha256"]
        pack.assert_called_once_with(release.ROOT, str(installer), "pack", str(dist), str(tmp_path), channel.directory)
        (dist / WORKER).write_bytes(b"tampered")
        with pytest.raises(AppError, match="integrity"):
            release.prepare_object(installer, dist, tmp_path, publisher, channel, None)
        invalid = sky_receipt(tmp_path, extra_worker_field=True)
        with pytest.raises(AppError, match="protocol"):
            release.prepare_object(installer, Path(invalid["root"]), tmp_path, publisher, channel, None)
        assert pack.call_count == 1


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
    stage = tmp_path / "kernel"
    with patch.object(release, "run", return_value="eidos-server 1.0.0"):
        bundle = release.prepare_host(ops, host, stage)
    assert {p.name for p in (stage / release.TARGETS[ops]).iterdir()} == set(build.kernel_programs(ops))
    with patch.object(release, "run", return_value="eidos-server 1.0.1"), pytest.raises(AppError, match="differ"):
        release.prepare_host(ops, host, tmp_path / "wrong")
    client = tmp_path / "artifacts/client"
    root = client if ops == "win32" else client / f"{const.APP_DESC}.app/Contents"
    binary = root / (const.WINDOWS_ENGINE if ops == "win32" else "MacOS")
    kernel = binary / const.SCHEMATIC / const.KERNEL
    kernel.mkdir(parents=True)
    for source, dest in build.KERNEL_NOTICES.items():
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
    assert ("node", "tools/build-runtime.mjs", "kernel", "--release") in [call.args[1:] for call in run.call_args_list]
    assert build.parse_kernel_manifest((stage / "manifest.json").read_bytes()) == bundle
    assert set(bundle.files) == {*build.kernel_assets(ops), "sdk/" + bundle.wheel}


def test_release_upload_uses_new_install_root_and_compares_receipt(tmp_path):
    archive = tmp_path / "sky.zip"
    archive.write_bytes(b"archive")
    entry = release.CatalogEntry(
        url="https://cdn.invalid/sky/sky.zip", version="1.2.3", bytes=7,
        sha256=release.digest(archive), manifestSha256="a" * 64,
    )
    channel = feed.Channel("https://cdn.invalid", "sky", "win32-x64")
    asset = release.Prepared(archive, entry, channel, "old", b"proof", 77)
    runtime = release.Runtime(tmp_path / "zyra", (asset,))
    check = json.dumps({"component": "sky", "target": channel.target, "sequence": 77,
                        "latestManifestSha256": entry.manifestSha256})
    receipt = json.dumps({"component": "sky", "target": channel.target, "version": "1.2.3", "manifestSha256": entry.manifestSha256})
    with (
        patch("tools.runtime_storage.verify_public"),
        patch.object(release, "switch") as activate,
        patch.object(release, "run", side_effect=[check, receipt, receipt, "{}", check, receipt, "{}"]) as run,
    ):
        bucket = Mock()
        release.upload(runtime, bucket)
        assert bucket.ensure_archive.call_args.args[:2] == ("sky/sky.zip", archive)
        activate.assert_called_once_with(bucket, channel, "old", b"proof")
        calls = run.call_args_list
        assert [call.args[2] for call in calls] == ["check", "ensure", "verify"]
        assert calls[0].kwargs["extra"] == calls[1].kwargs["extra"] == calls[2].kwargs["extra"]
        assert not Path(calls[0].kwargs["extra"]["ZYRA_INSTALL_ROOT"]).exists()
        for _ in range(2):
            with pytest.raises(AppError, match="verification failed"):
                release.upload(runtime, bucket)


@pytest.mark.parametrize("ops", ["win32", "darwin"])
def test_kernel_archive_must_match_group_from_sdk_batch(tmp_path, ops):
    stage = tmp_path / "kernel"
    stage.mkdir()
    files = {
        path: {"bytes": 2, "sha256": "a" * 64}
        for path in [*build.kernel_assets(ops), "sdk/agent_runtime_sdk-1.2.3-py3-none-any.whl"]
    }
    raw = json.dumps({"protocolVersion": 1, "revision": "c" * 40, "files": files, "version": "1.2.3"}).encode()
    (stage / "manifest.json").write_bytes(raw)
    expected = build.kernel_digest(ops, build.parse_kernel_manifest(raw))
    publisher = feed.Publisher(feed.PREVIEW, release.Ed25519PrivateKey.generate())
    channel = feed.Channel(feed.PREVIEW, "kernel", feed.TARGETS[ops])
    out = tmp_path / "public"
    out.mkdir()
    data = b"archive"
    sha = hashlib.sha256(data).hexdigest()
    name = f"kernel-{channel.target}-{sha}.zip"
    installer = tmp_path / "zyra"
    for pin in ("b" * 64, expected):
        (out / name).write_bytes(data)
        (out / "kernel.json").write_text(json.dumps({
            "schema": 1, "component": "kernel", "target": channel.target,
            "releases": [dict(version="1.2.3", bytes=len(data), sha256=sha, manifestSha256=pin,
                              url=channel.directory + "/" + name)],
        }))
        with patch.object(release, "sys", platform=ops), patch.object(release, "run") as pack:
            if pin != expected:
                with pytest.raises(AppError, match="disagree"):
                    release.prepare_object(installer, stage, out, publisher, channel, None)
                assert not (out / channel.key).exists()
            else:
                asset = release.prepare_object(installer, stage, out, publisher, channel, None)
                assert publisher.authenticate(channel, asset.signed).catalog.releases[0].manifestSha256 == expected
                assert asset.archive.read_bytes() == data
            pack.assert_called_once_with(release.ROOT, str(installer), "pack-native", "kernel", "1.2.3",
                                         str(stage / release.TARGETS[ops]), str(out), channel.directory)


@pytest.mark.parametrize("publish", [False, True])
@pytest.mark.parametrize("only", ["rg", "sky"])
def test_standalone_does_not_touch_client_or_npm(tmp_path, publish, only):
    with (
        patch.object(release, "ROOT", tmp_path),
        patch.object(release, "run") as run,
        patch.object(release, "build_platform") as platform,
        patch.object(release, "build_runtime") as runtime,
        patch.object(release, "ReleaseBucket") as bucket,
        patch.object(feed.Publisher, "production") as signer,
        patch.object(release, "upload") as upload,
        patch.object(release, "remote_integrity") as registry,
    ):
        release.release("darwin", "arm64", publish=publish, installer=False, launcher_only=False, only=only)
    runtime.assert_called_once()
    assert runtime.call_args.kwargs["only"] == only
    assert signer.called == bucket.called == upload.called == publish
    run.assert_not_called()
    registry.assert_not_called()
    platform.assert_not_called()


@pytest.mark.parametrize("args", [
    ["--sky-only", "--installer"], ["--sky-only", "--launcher-only", "--publish"],
    ["--preview-sidecars", "--publish"],
])
def test_reject_incompatible_modes(args):
    with patch.object(release, "release") as execute, pytest.raises(SystemExit):
        release.main(args)
    execute.assert_not_called()


def test_bundled_feeds_only_contain_pinned_public_parameters(tmp_path):
    issuer = feed.Publisher(feed.PREVIEW, release.Ed25519PrivateKey.generate())
    env = release.feed_configuration(
        issuer, "darwin-arm64", tmp_path, None, preview_sidecars=False, standalone=False, minima={"sky": 42},
    )
    assert set(env) == {"ZYRA_SKY_FEED", "ZYRA_CUA_FEED", "ZYRA_HELIX_FEED", "ZYRA_RG_FEED", "ZYRA_KERNEL_FEED"}
    for component in feed.LIMITS:
        cfg = json.loads(Path(env[f"ZYRA_{component.upper()}_FEED"]).read_bytes())
        assert cfg == {
            "url": f"{feed.PREVIEW}/{component}/darwin-arm64/stable.signed.json",
            "publicKey": issuer.public_key, "minSequence": 42 if component == "sky" else 1,
        }


def test_signing_credentials_do_not_reach_build_tools(tmp_path):
    with (
        patch.object(release, "os", environ={"PUBLIC_RUNTIME_SIGNING_PEM": "example", "PUBLIC_RUNTIME_R2_BUCKET": "test"}),
        patch.object(release.shutil, "which", return_value="/tool"),
        patch.object(release.subprocess, "run") as run,
    ):
        release.run(tmp_path, "tool")
    assert run.call_args.kwargs["env"] == {}


@pytest.mark.parametrize("only", [None, "sky", "rg"])
def test_runtime_inputs_are_independent_and_the_client_gets_pinned_kernel(tmp_path, only):
    with (
        patch.object(release, "prepare_script", return_value=tmp_path / "worker") as sky,
        patch.object(release.runtime_rg, "prepare", return_value=tmp_path / "search") as search,
        patch.object(release, "prepare_installer") as prepare,
    ):
        release.build_runtime("win32", tmp_path, Mock(), None, only=only, preview_sidecars=False)
    assert sky.called == (only != "rg")
    assert search.called == (only != "sky")
    assert set(prepare.call_args.args[1]) == ({only} if only else {"kernel", "rg", "sky"})
    assert prepare.call_args.args[4] == "win32-x64"
