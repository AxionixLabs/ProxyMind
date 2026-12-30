from pathlib import Path

import pytest

from infrastructure.sidecars.assets import desktop_runtime_files
from tests.fixtures.desktop_assets import (
    windows_image,
    windows_runtime,
)


@pytest.fixture
def assets(tmp_path: Path) -> Path:
    publish = tmp_path / "runtime"
    publish.mkdir()
    for name, content in windows_runtime().items():
        (publish / name).write_bytes(content)
    return publish


def test_release_inventory_excludes_sources_caches_and_installer_receipt(assets: Path) -> None:
    (assets.parent / "Program.swift").write_bytes(b"source")
    (assets.parent / "cache.dll").write_bytes(b"cache")
    (assets / ".installed.json").write_bytes(b"{}")
    files = desktop_runtime_files(assets)
    assert {path.name for path in files} == set(windows_runtime())
    assert len(files) == 20


@pytest.mark.parametrize("name", ["swiftCore.dll", "msvcp140.dll", "swift_Concurrency.dll", "LICENSE.md",
                                  "SkyComputer-source.zip", "SOURCE.txt"])
def test_release_fails_when_swift_assets_are_missing(assets: Path, name: str) -> None:
    (assets / name).unlink()
    with pytest.raises(ValueError, match=name):
        desktop_runtime_files(assets)


@pytest.mark.parametrize("name", ["coreclr.dll", "desktop-sidecar.pdb", "user32.dll", "extra.exe"])
def test_windows_rejects_additional_files(assets: Path, name: str) -> None:
    (assets / name).write_bytes(windows_image(dll=True))
    with pytest.raises(ValueError, match="Unexpected"):
        desktop_runtime_files(assets)


@pytest.mark.parametrize("image", [
    b"", b"MZ", windows_image(dll=True), windows_image(machine=0xAA64), windows_image(managed=True),
    windows_image()[:340],
])
def test_windows_requires_native_x64_pe(assets: Path, image: bytes) -> None:
    (assets / "desktop-sidecar.exe").write_bytes(image)
    with pytest.raises(ValueError):
        desktop_runtime_files(assets)


def test_windows_rejects_linked_runtime(assets: Path) -> None:
    library = assets / "swiftCore.dll"
    target = library.rename(assets.parent / "outside.dll")
    try:
        library.symlink_to(target)
    except OSError as exc:
        pytest.skip(f"Cannot create a symlink: {exc}")
    with pytest.raises(ValueError, match="swiftCore.dll"):
        desktop_runtime_files(assets)


def test_main_distribution_does_not_bundle_private_runtime_sources(repository_root: Path) -> None:
    for name in ("setup.py", "build.py", "MANIFEST.in"):
        source = (repository_root / name).read_text(encoding="utf-8")
        assert "sidecars/js_repl" not in source
        assert "runtime_asset_files" not in source
