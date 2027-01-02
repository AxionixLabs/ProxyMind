# -*- coding: utf-8 -*-

import hashlib
import json
import shutil
import sys
from pathlib import Path
from unittest.mock import (
    Mock,
    patch,
)

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

import build
from infrastructure.errors import AppError
from infrastructure.update.sky_manifest import WORKER
from metadata import const
from tests.fixtures.sky import sky_receipt
from tools import client_release as release
from tools import runtime_feed as feed
from tools import sky_source


BASE = "https://downloads.invalid"
PIN = "a" * 40


@pytest.fixture(autouse=True)
def public_metadata():
    with patch.object(release.runtime_export, "read_public", return_value=None) as get:
        yield get


@pytest.mark.parametrize("args", [["release"], ["--publish"], ["release", "--publish"], ["runtimes", "--upload"]])
def test_removed_delivery_modes_never_publish(args):
    with patch.object(release, "release") as execute, pytest.raises(SystemExit):
        build.main(args)
    execute.assert_not_called()


@pytest.mark.parametrize("base", [
    "", "http://download.invalid", "http://127.0.0.1:48761", "https://token@download.invalid",
    "https://download.invalid/../file", "https://download.invalid/path?key=secret",
])
def test_production_needs_public_base(base):
    with pytest.raises(ValueError):
        feed.download_base(base)


@pytest.mark.parametrize(("ops", "machine"), [("win32", "AMD64"), ("darwin", "arm64")])
def test_default_build_produces_complete_manual_release(tmp_path, ops, machine):
    kernel = build.KernelSource(tmp_path / "kernel", Mock(version=const.KERNEL_VERSION))
    installer = tmp_path / "zyra"
    runtime = release.Runtime(installer, ())
    with (
        patch.object(release, "ROOT", tmp_path),
        patch.object(release.sys, "platform", ops),
        patch.object(release.platform, "machine", return_value=machine),
        patch.object(release.runtime_export, "local_publisher") as publisher,
        patch.object(release, "run") as run,
        patch.object(release, "prepare_kernel", return_value=kernel) as prepare_kernel,
        patch.object(release, "check_server"),
        patch.object(sky_source, "resolve", return_value=PIN) as resolve,
        patch.object(release, "prepare_script", return_value=tmp_path / "sky") as script,
        patch.object(release.runtime_rg, "prepare", return_value=tmp_path / "rg"),
        patch.object(release, "prepare_installer", return_value=runtime) as prepare,
        patch.object(release, "verify_installer", return_value="digest") as verify_installer,
        patch.object(release, "post_build") as compile_client,
        patch.object(release, "client_files"),
        patch.object(release, "digest"),
        patch.object(release, "pack") as pack,
        patch.object(release.runtime_export, "export") as export,
    ):
        build.main([])
    prepare_kernel.assert_called_once_with(tmp_path)
    resolve.assert_called_once_with()
    assert script.call_args.args[2] == PIN
    assert next((tmp_path / "artifacts/release").glob("*/*/sky-revision.txt")).read_text().strip() == PIN
    verify_installer.assert_called_once_with(ops, kernel.bundle, runtime.installer)
    assert set(prepare.call_args.args[1]) == {"kernel", "sky", "rg"}
    assert prepare.call_args.args[3] is publisher.return_value
    compile_client.assert_awaited_once_with(build.KernelBuild(kernel.source, kernel.bundle, installer, "digest"))
    assert [call.args[2] for call in pack.call_args_list] == [f"{release.LAUNCHER}-{ops}", release.LAUNCHER]
    assert all("publish" not in entry.args and "whoami" not in entry.args for entry in run.call_args_list)
    assert any(call.args[1] == ("ISCC.exe" if ops == "win32" else "bash") for call in run.call_args_list)
    export.assert_called_once_with(tmp_path / "artifacts/r2", publisher.return_value, runtime.artifacts)


def test_sky_main_and_explicit_revision():
    with patch.object(sky_source, "run", return_value=PIN + "\trefs/heads/main") as git:
        assert sky_source.resolve({}) == PIN
        git.assert_called_once_with(sky_source.ROOT, "git", "ls-remote", "--exit-code", "--refs",
                                    sky_source.SKY_REPOSITORY, "refs/heads/main", capture=True)
        assert sky_source.resolve({"SKY_REVISION": "f"*40}) == "f"*40
        for bad in ("main", "", "0"*40, "f"*39, "F"*40):
            with pytest.raises(AppError):
                sky_source.resolve({"SKY_REVISION": bad})
        assert git.call_count == 1
        git.return_value = PIN + "\trefs/heads/other"
        with pytest.raises(AppError):
            sky_source.resolve({})


@pytest.mark.parametrize(("revision", "status"), [
    (PIN, ""), ("0" * 40, ""), (PIN, " M package-lock.json"),
])
def test_sky_build_only_runs_on_a_clean_pinned_checkout(tmp_path, revision, status):
    with (
        patch.object(sky_source, "_repository", return_value=tmp_path.as_uri()) as repository,
        patch.object(sky_source, "run", side_effect=["", "", "", "", revision, status, "", revision, status]) as git,
        patch.object(release, "run") as run,
    ):
        if revision == PIN and not status:
            assert release.prepare_script(tmp_path, None, PIN) == tmp_path / "Sky/dist/cua_node"
            assert git.call_args_list[6].args[1:] == ("node", "--no-addons", "drivers/computer/contract.mts", "mcp", str(Path(sky_source.__file__).resolve().parents[1]))
            assert git.call_args.args[1:] == ("git", "status", "--porcelain")
            assert [item.args[1] for item in run.call_args_list] == ["npm", "npm", "node"]
            assert "tests/standalone.test.mjs" in run.call_args.args
        else:
            with pytest.raises(AppError, match="clean Sky checkout"):
                release.prepare_script(tmp_path, None, PIN)
            run.assert_not_called()
    assert all(item.args[0] == tmp_path / "Sky" for item in git.call_args_list + run.call_args_list)
    repository.assert_called_once_with(PIN)
    assert git.call_args_list[1].args[-2:] == (tmp_path.as_uri(), PIN)
    assert git.call_args_list[2].args[2:] == ("fsck", "--strict", "--no-reflogs", PIN)


def test_worker_entry_must_be_pinned_before_packing(tmp_path):
    receipt = sky_receipt(tmp_path)
    with patch.object(release, "run") as prepare:
        dist = release.prepare_script(tmp_path, receipt["root"], None)
        with pytest.raises(AppError, match="absolute"):
            release.prepare_script(tmp_path, "relative", None)
        prepare.assert_not_called()
    channel = feed.Channel(BASE, "sky", receipt["target"])
    publisher = feed.Publisher(BASE, Ed25519PrivateKey.generate())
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
        asset = release.prepare_object(installer, dist, tmp_path, publisher, channel)
        assert asset.entry.manifestSha256 == receipt["manifestSha256"]
        pack.assert_called_once_with(release.ROOT, str(installer), "pack", str(dist), str(tmp_path), channel.directory)
        (dist / WORKER).write_bytes(b"tampered")
        with pytest.raises(AppError, match="integrity"):
            release.prepare_object(installer, dist, tmp_path, publisher, channel)
        invalid = sky_receipt(tmp_path, extra_worker_field=True)
        with pytest.raises(AppError, match="protocol"):
            release.prepare_object(installer, Path(invalid["root"]), tmp_path, publisher, channel)
        legacy = sky_receipt(tmp_path, authorization=None)
        with pytest.raises(AppError, match="host-v1"):
            release.prepare_object(installer, Path(legacy["root"]), tmp_path, publisher, channel)
        assert pack.call_count == 1


@pytest.mark.parametrize("ops", ["darwin", "win32"])
@pytest.mark.skipif(not shutil.which("npm"), reason="npm not installed")
def test_real_workspace_pack_uses_verified_binaries(tmp_path, repository_root, ops):
    if ops == "darwin" and sys.platform == "win32":
        pytest.skip("macOS package verification requires POSIX executable modes")
    npm = tmp_path / "npm"
    shutil.copytree(repository_root / "npm", npm,
                    ignore=shutil.ignore_patterns("node_modules", "applications", "*.tgz"))
    shutil.copytree(repository_root / "metadata", tmp_path / "metadata", ignore=shutil.ignore_patterns("__pycache__"))
    host = tmp_path / "Eidos"
    dist = host / "dist"
    files = {}
    for name in build.kernel_assets(ops):
        path = dist / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
        files[name] = {"sha256": release.digest(path), "bytes": path.stat().st_size}
    (dist / "manifest.json").write_text(json.dumps({
        "protocolVersion": 1, "version": "1.0.0", "revision": "a" * 40, "files": files,
    }))
    with patch.object(build, "sys", platform=ops):
        bundle = build.read_kernel(dist)
    with patch.object(release, "run", return_value="eidos-server 1.0.1"), pytest.raises(AppError, match="differ"):
        release.check_server(ops, dist, bundle.version)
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
    program = binary / (const.APP_NAME + suffix)
    program.write_bytes(b"client")
    if ops == "darwin":
        installer.chmod(0o755)
        program.chmod(0o755)
    if ops == "win32":
        (client / (const.APP_NAME + ".bat")).write_bytes(b"launch")
    with patch.object(release, "ROOT", tmp_path):
        release.run(npm, "node", "scripts/sync-applications.js")
        expected = release.client_files(ops, bundle, installer)
        name = f"{release.LAUNCHER}-{ops}"
        archive = release.pack(tmp_path, "runtime-" + ops, name, expected)
        if ops == "darwin":
            packaged = npm / "packages/runtime-darwin/applications" / const.WINDOWS_ENGINE / installer.name
            packaged.chmod(0o644)
            with pytest.raises(AppError, match="executable permissions"):
                release.pack(tmp_path, "runtime-" + ops, name, expected)
            packaged.chmod(0o755)
            archive = release.pack(tmp_path, "runtime-" + ops, name, expected)
        expected[next(iter(expected))] = "0" * 64
        with pytest.raises(AppError, match="integrity"):
            release.check_package(archive, name, expected)
    (dist / "NOTICE").write_bytes(b"tampered")
    with patch.object(build, "sys", platform=ops), pytest.raises(AppError, match="integrity"):
        build.read_kernel(dist)


@pytest.mark.parametrize("ops", ["darwin", "win32"])
def test_source_build_uses_native_group_and_verified_manifest(tmp_path, ops):
    source = tmp_path / "source"
    stage = tmp_path / "stage"
    (source / "tools").mkdir(parents=True)
    (source / "tools/build-runtime.mjs").touch()
    for name in ("NOTICE", "LICENSE"):
        (source / name).write_bytes(b"license")

    def execute(cwd, *args, **kwargs):
        if args[0] == "git":
            return "a" * 40
        if args[1] == "tools/build-runtime.mjs":
            kernel = source / "dist" / "kernel"
            kernel.mkdir(parents=True)
            for name in build.kernel_programs(ops):
                (kernel / name).write_bytes(b"executable")
        assert "pip" not in args
        if "--version" in args:
            return "eidos-server 1.2.3"
        return ""

    with patch.object(release, "run", side_effect=execute) as run:
        bundle = release.prepare_host(ops, source, stage)
    assert bundle.version == "1.2.3"
    assert ("node", "tools/build-runtime.mjs", "kernel", "--release") in [call.args[1:] for call in run.call_args_list]
    assert build.parse_kernel_manifest((stage / "manifest.json").read_bytes()) == bundle
    assert set(bundle.files) == set(build.kernel_assets(ops))


@pytest.mark.parametrize("ops", ["win32", "darwin"])
def test_kernel_archive_must_match_group_from_release(tmp_path, ops):
    stage = tmp_path / "kernel"
    stage.mkdir()
    files = {
        path: {"bytes": 2, "sha256": "a" * 64}
        for path in build.kernel_assets(ops)
    }
    raw = json.dumps({"protocolVersion": 1, "revision": "c" * 40, "files": files, "version": "1.2.3"}).encode()
    (stage / "manifest.json").write_bytes(raw)
    expected = build.kernel_digest(ops, build.parse_kernel_manifest(raw))
    publisher = feed.Publisher(BASE, Ed25519PrivateKey.generate())
    channel = feed.Channel(BASE, "kernel", feed.TARGETS[ops])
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
                    release.prepare_object(installer, stage, out, publisher, channel)
                assert not (out / channel.key).exists()
            else:
                asset = release.prepare_object(installer, stage, out, publisher, channel)
                assert publisher.authenticate(channel, asset.signed).catalog.releases[0].manifestSha256 == expected
                assert asset.archive.read_bytes() == data
            pack.assert_called_once_with(release.ROOT, str(installer), "pack-native", "kernel", "1.2.3",
                                         str(stage / release.TARGETS[ops]), str(out), channel.directory)


def test_bundled_feeds_only_contain_pinned_public_parameters(tmp_path):
    issuer = feed.Publisher(BASE, Ed25519PrivateKey.generate())
    env = release.feed_configuration(
        issuer, "darwin-arm64", tmp_path, minima={"sky": 42},
    )
    assert set(env) == {"ZYRA_SKY_FEED", "ZYRA_CUA_FEED", "ZYRA_HELIX_FEED", "ZYRA_RG_FEED", "ZYRA_KERNEL_FEED"}
    for component in feed.LIMITS:
        cfg = json.loads(Path(env[f"ZYRA_{component.upper()}_FEED"]).read_bytes())
        assert cfg == {
            "url": f"{BASE}/{component}/darwin-arm64/stable.signed.json",
            "publicKey": issuer.public_key, "minSequence": 42 if component == "sky" else 1,
        }


def test_signing_credentials_do_not_reach_build_tools(tmp_path):
    environment = {"PUBLIC_RUNTIME_SIGNING_PEM": "example", "PUBLIC_RUNTIME_R2_BUCKET": "test"}
    with (
        patch.object(release.runtime_export, "os", environ=environment),
        patch.object(release.runtime_export.shutil, "which", return_value="/tool"),
        patch.object(release.runtime_export.subprocess, "run") as run,
    ):
        release.run(tmp_path, "tool")
    assert set(run.call_args.kwargs["env"]) <= {"PATH"}
