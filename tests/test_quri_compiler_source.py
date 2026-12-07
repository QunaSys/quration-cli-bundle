from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import tarfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import pytest

import qret_cli_bundle as bundle

REPO_URL = f"{bundle.API_BASE}/repos/{bundle.QURI_COMPILER_REPO}"
ARCHIVE = "quri-compiler-0.1.0-linux-x86_64.tar.gz"


def make_archive(top: str) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tf:
        for name in ("bin/qret", "bin/gridsynth", "lib/libqret-core.so.1"):
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = 4
            info.mode = 0o755
            tf.addfile(info, io.BytesIO(b"stub"))
    return buffer.getvalue()


def make_zip(top: str) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name in ("bin/qret.exe", "bin/gridsynth.exe", "bin/qret-core.dll", "licenses/LICENSE"):
            zf.writestr(f"{top}/{name}", "stub")
    return buffer.getvalue()


class FakeGitHub:
    """Answer urlopen() from a dict of URL -> body, or an HTTP error code."""

    def __init__(self) -> None:
        self.routes: dict[str, bytes | int] = {REPO_URL: b"{}"}
        self.requests: list[urllib.request.Request] = []

    def release(self, assets: dict[str, bytes]) -> None:
        entries = []
        for index, (name, data) in enumerate(assets.items()):
            url = f"{REPO_URL}/releases/assets/{index}"
            self.routes[url] = data
            entries.append({"name": name, "url": url, "browser_download_url": f"https://github.com/{name}"})
        self.routes[f"{REPO_URL}/releases/latest"] = json.dumps({"assets": entries}).encode()

    def urlopen(self, req: urllib.request.Request, timeout: float | None = None) -> io.BytesIO:
        self.requests.append(req)
        body = self.routes.get(req.full_url, 404)
        if isinstance(body, int):
            raise urllib.error.HTTPError(req.full_url, body, "error", {}, None)
        return io.BytesIO(body)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeGitHub:
    fake = FakeGitHub()
    monkeypatch.setattr(urllib.request, "urlopen", fake.urlopen)
    monkeypatch.setattr(bundle, "PACKAGE_DIR", tmp_path)
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(platform, "machine", lambda: "x86_64")
    monkeypatch.setattr(platform, "libc_ver", lambda: ("glibc", "2.39"))
    monkeypatch.setenv(bundle.SOURCE_ENV, "quri-compiler")
    monkeypatch.setenv("GITHUB_TOKEN", "test-token")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    # ensure_qret_on_path() edits these; monkeypatch restores them afterwards.
    monkeypatch.setenv("PATH", os.environ.get("PATH", ""))
    for name in ("LD_LIBRARY_PATH", "DYLD_FALLBACK_LIBRARY_PATH", "GRIDSYNTH_PATH"):
        monkeypatch.delenv(name, raising=False)
    return fake


def test_quri_compiler_install(github: FakeGitHub, tmp_path: Path) -> None:
    archive = make_archive("quri-compiler-0.1.0-linux-x86_64")
    github.release({
        "quri-compiler-0.1.0-darwin-arm64.tar.gz": b"wrong platform",
        ARCHIVE: archive,
        f"{ARCHIVE}.sha256": f"{hashlib.sha256(archive).hexdigest()}  {ARCHIVE}\n".encode(),
    })

    bundle.ensure_qret_on_path()

    install_root = tmp_path / "bundle-quri-compiler"
    assert (install_root / "bin" / "qret").is_file()
    assert (install_root / "lib" / "libqret-core.so.1").is_file()
    assert not (install_root / ARCHIVE).exists()
    assert not (tmp_path / "bundle").exists()
    assert os.environ["PATH"].split(os.pathsep)[-1] == str(install_root / "bin")
    assert os.environ["GRIDSYNTH_PATH"] == str(install_root / "bin" / "gridsynth")

    downloads = [req for req in github.requests if "/releases/assets/" in req.full_url]
    assert [req.full_url for req in downloads] == [f"{REPO_URL}/releases/assets/1", f"{REPO_URL}/releases/assets/2"]
    for req in downloads:
        assert req.get_header("Accept") == "application/octet-stream"
        assert req.get_header("Authorization") == "Bearer test-token"


def test_quri_compiler_install_windows(github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Windows")
    monkeypatch.setattr(platform, "machine", lambda: "AMD64")
    name = "quri-compiler-0.1.0-windows-x86_64.zip"
    github.release({ARCHIVE: b"wrong platform", name: make_zip(name.removesuffix(".zip"))})

    bundle.ensure_qret_on_path()

    bin_dir = tmp_path / "bundle-quri-compiler" / "bin"
    assert (bin_dir / "qret-core.dll").is_file()
    assert os.environ["PATH"].split(os.pathsep)[-1] == str(bin_dir)
    assert os.environ["GRIDSYNTH_PATH"] == str(bin_dir / "gridsynth.exe")


@pytest.mark.parametrize(
    ("system", "machine", "expected"),
    [
        ("Linux", "x86_64", "quri-compiler-1.0-linux-x86_64.tar.gz"),
        ("Linux", "AMD64", "quri-compiler-1.0-linux-x86_64.tar.gz"),
        ("Darwin", "arm64", "quri-compiler-1.0-darwin-arm64.tar.gz"),
        ("Windows", "AMD64", "quri-compiler-1.0-windows-x86_64.zip"),
    ],
)
def test_quri_compiler_asset_for_platform(
    monkeypatch: pytest.MonkeyPatch, system: str, machine: str, expected: str
) -> None:
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    names = [
        "quri-compiler-1.0-linux-x86_64.tar.gz",
        "quri-compiler-1.0-linux-x86_64.tar.gz.sha256",
        "quri-compiler-1.0-darwin-arm64.tar.gz",
        "quri-compiler-1.0-darwin-arm64.tar.gz.sha256",
        "quri-compiler-1.0-windows-x86_64.zip",
        "quri-compiler-1.0-windows-x86_64.zip.sha256",
    ]
    assets = {name: {"name": name} for name in names}
    assert bundle._quri_compiler_asset(assets, bundle._quri_compiler_platform())["name"] == expected


@pytest.mark.parametrize(("system", "machine"), [("Linux", "aarch64"), ("Darwin", "x86_64"), ("Windows", "ARM64")])
def test_quri_compiler_unsupported_platform(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, system: str, machine: str
) -> None:
    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(platform, "machine", lambda: machine)
    with pytest.raises(bundle.QretBundleError, match="no quri-compiler build for this platform"):
        bundle.ensure_qret_on_path()
    assert github.requests == []


def test_quri_compiler_no_asset_in_release(github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "system", lambda: "Darwin")
    monkeypatch.setattr(platform, "machine", lambda: "arm64")
    github.release({ARCHIVE: b""})
    with pytest.raises(bundle.QretBundleError, match="no quri-compiler-\\*-darwin-arm64.tar.gz archive"):
        bundle.ensure_qret_on_path()


def test_quri_compiler_checksum_mismatch(github: FakeGitHub, tmp_path: Path) -> None:
    github.release({ARCHIVE: make_archive("top"), f"{ARCHIVE}.sha256": b"0" * 64})
    with pytest.raises(bundle.QretBundleError, match="Checksum mismatch"):
        bundle.ensure_qret_on_path()
    assert not (tmp_path / "bundle-quri-compiler" / "bin").exists()


def test_quri_compiler_no_release(github: FakeGitHub) -> None:
    with pytest.raises(bundle.QretBundleError, match="has no release yet"):
        bundle.ensure_qret_on_path()


@pytest.mark.parametrize(("token", "message"), [(None, "set GITHUB_TOKEN or GH_TOKEN"), ("bad", "check that the token")])
def test_quri_compiler_not_visible(
    github: FakeGitHub, monkeypatch: pytest.MonkeyPatch, token: str | None, message: str
) -> None:
    del github.routes[REPO_URL]
    if token is None:
        monkeypatch.delenv("GITHUB_TOKEN")
    else:
        monkeypatch.setenv("GITHUB_TOKEN", token)
    with pytest.raises(bundle.QretBundleError, match=message):
        bundle.ensure_qret_on_path()


def test_quri_compiler_old_glibc(github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(platform, "libc_ver", lambda: ("glibc", "2.35"))
    with pytest.raises(bundle.QretBundleError, match="needs glibc 2.39 or later"):
        bundle.ensure_qret_on_path()
    assert github.requests == []


def test_unknown_source(github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(bundle.SOURCE_ENV, "nope")
    with pytest.raises(bundle.QretBundleError, match="Unknown QRET_CLI_BUNDLE_SOURCE"):
        bundle.ensure_qret_on_path()
