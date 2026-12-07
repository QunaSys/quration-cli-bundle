"""Download qret CLI for the current platform and expose it via PATH on import."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import shutil
import stat
import subprocess
import tarfile
import tempfile
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

API_BASE = "https://api.github.com"
DEFAULT_REPO = "QunaSys/quration-cli-bundle"
QURI_COMPILER_REPO = "QunaSys/quri-compiler"

# Set QRET_CLI_BUNDLE_SOURCE=quri-compiler to use qret from the releases of
# QunaSys/quri-compiler instead of the default bundle. Each source gets its own
# install directory next to this file.
SOURCE_ENV = "QRET_CLI_BUNDLE_SOURCE"
SOURCE_DIRS = {"default": "bundle", "quri-compiler": "bundle-quri-compiler"}
PACKAGE_DIR = Path(__file__).parent

# The quri-compiler Linux archive is built on Ubuntu 24.04.
QURI_COMPILER_MIN_GLIBC = (2, 39)
# quri-compiler archives are named quri-compiler-<version>-<platform>, where
# <platform> is given here for each (platform.system(), platform.machine()).
QURI_COMPILER_PLATFORMS = {
    ("Linux", "x86_64"): "linux-x86_64.tar.gz",
    ("Linux", "amd64"): "linux-x86_64.tar.gz",
    ("Darwin", "arm64"): "darwin-arm64.tar.gz",
    ("Windows", "amd64"): "windows-x86_64.zip",
}


class QretBundleError(RuntimeError):
    """Raised when qret bundle resolution or download fails."""


def _platform_asset_name() -> str:
    system = platform.system()
    machine = platform.machine().lower()

    if system == "Darwin":
        if machine in {"x86_64", "amd64"}:
            return "qret-macos-15-intel.tar.gz"
        return "qret-macos-latest.tar.gz"
    if system == "Linux":
        return "qret-ubuntu-latest.tar.gz"
    if system == "Windows":
        return "qret-windows-latest.zip"

    raise QretBundleError(f"Unsupported platform: {system} ({machine})")


def _github_token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN")


def _github_headers(accept: str) -> dict[str, str]:
    headers = {"Accept": accept}
    # Use a token in CI to avoid GitHub API rate limits; local environments can
    # continue to fall back to unauthenticated requests when no token is set.
    github_token = _github_token()
    if github_token:
        headers["Authorization"] = f"Bearer {github_token}"
    return headers


def _release_json(repo: str = DEFAULT_REPO) -> dict:
    url = f"{API_BASE}/repos/{repo}/releases/latest"
    req = urllib.request.Request(url, headers=_github_headers("application/vnd.github+json"))
    with urllib.request.urlopen(req, timeout=60) as response:
        return json.load(response)


def _repo_visible(repo: str) -> bool:
    req = urllib.request.Request(f"{API_BASE}/repos/{repo}", headers=_github_headers("application/vnd.github+json"))
    try:
        with urllib.request.urlopen(req, timeout=60):
            return True
    except urllib.error.HTTPError as error:
        if error.code == 404:
            return False
        raise


def _download_file(url: str, path: Path) -> None:
    req = urllib.request.Request(url, headers=_github_headers("application/octet-stream"))
    with urllib.request.urlopen(req, timeout=300) as response:
        path.write_bytes(response.read())


def _extract_archive(archive_path: Path, out_dir: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="qret-extract-") as tmp_dir:
        extract_tmp = Path(tmp_dir)

        if archive_path.suffix == ".zip":
            with zipfile.ZipFile(archive_path) as zf:
                zf.extractall(extract_tmp)
        elif archive_path.name.endswith(".tar.gz"):
            with tarfile.open(archive_path, mode="r:gz") as tf:
                tf.extractall(extract_tmp)
        else:
            raise QretBundleError(f"Unsupported archive format: {archive_path.name}")

        payload_root = extract_tmp
        while True:
            entries = [p for p in payload_root.iterdir()]
            dirs = [p for p in entries if p.is_dir()]
            files = [p for p in entries if p.is_file()]
            # Collapse redundant wrapper directories (e.g., qret-*/qret-*/...).
            if len(dirs) == 1 and len(files) == 0:
                payload_root = dirs[0]
                continue
            break

        for path in payload_root.iterdir():
            target = out_dir / path.name
            if target.exists():
                if target.is_dir():
                    shutil.rmtree(target)
                else:
                    target.unlink()
            shutil.move(str(path), str(target))


def _append_env_path(var_name: str, entry: str) -> None:
    current = os.environ.get(var_name, "")
    os.environ[var_name] = current + os.pathsep + entry if current else entry


def _find_executable(bin_dir: Path, *names: str) -> Path | None:
    for name in names:
        candidate = bin_dir / name
        if candidate.exists():
            return candidate
    return None


def _install_default(install_root: Path) -> None:
    asset_name = _platform_asset_name()
    release = _release_json()
    assets = {asset["name"]: asset["browser_download_url"] for asset in release.get("assets", [])}
    if asset_name not in assets:
        available = ", ".join(sorted(assets.keys()))
        raise QretBundleError(
            f"Asset {asset_name!r} not found in release. Available assets: {available}"
        )

    if install_root.exists():
        shutil.rmtree(install_root)
    install_root.mkdir(parents=True, exist_ok=True)

    archive_path = install_root / asset_name
    _download_file(assets[asset_name], archive_path)
    _extract_archive(archive_path, install_root)
    archive_path.unlink(missing_ok=True)


def _check_glibc() -> None:
    if platform.system() != "Linux":
        return
    libc, version = platform.libc_ver()
    if libc != "glibc" or not version:
        return
    found = tuple(int(part) for part in version.split(".")[:2])
    if found < QURI_COMPILER_MIN_GLIBC:
        needed = ".".join(map(str, QURI_COMPILER_MIN_GLIBC))
        raise QretBundleError(
            f"qret from {QURI_COMPILER_REPO} needs glibc {needed} or later, but this system has glibc {version}."
        )


def _quri_compiler_release() -> dict:
    try:
        return _release_json(QURI_COMPILER_REPO)
    except urllib.error.HTTPError as error:
        if error.code not in (401, 403, 404):
            raise
        # GitHub also answers 404 for a private repository the token cannot read.
        if error.code == 404 and _repo_visible(QURI_COMPILER_REPO):
            raise QretBundleError(
                f"{QURI_COMPILER_REPO} has no release yet. Unset {SOURCE_ENV} to use the default qret."
            ) from error
        if not _github_token():
            hint = "set GITHUB_TOKEN or GH_TOKEN to a token that can read this private repository"
        else:
            hint = "check that the token in GITHUB_TOKEN or GH_TOKEN can read this repository"
        raise QretBundleError(
            f"Cannot read releases of {QURI_COMPILER_REPO} (HTTP {error.code}): {hint}."
        ) from error


def _quri_compiler_platform() -> str:
    system = platform.system()
    machine = platform.machine()
    suffix = QURI_COMPILER_PLATFORMS.get((system, machine.lower()))
    if suffix is None:
        raise QretBundleError(
            f"There is no quri-compiler build for this platform ({system} {machine}). "
            f"Unset {SOURCE_ENV} to use the default qret."
        )
    return suffix


def _quri_compiler_asset(assets: dict[str, dict], suffix: str) -> dict:
    for name in sorted(assets):
        if name.startswith("quri-compiler-") and name.endswith(f"-{suffix}"):
            return assets[name]
    available = ", ".join(sorted(assets)) or "none"
    raise QretBundleError(
        f"The latest {QURI_COMPILER_REPO} release has no quri-compiler-*-{suffix} archive. "
        f"Available assets: {available}"
    )


def _verify_sha256(archive_path: Path, checksum_url: str) -> None:
    checksum_path = archive_path.with_name(archive_path.name + ".sha256")
    _download_file(checksum_url, checksum_path)
    expected = (checksum_path.read_text().split() or [""])[0].lower()
    checksum_path.unlink()
    actual = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if actual != expected:
        archive_path.unlink()
        raise QretBundleError(f"Checksum mismatch for {archive_path.name}: expected {expected}, got {actual}")


def _install_quri_compiler(install_root: Path) -> None:
    suffix = _quri_compiler_platform()
    _check_glibc()
    release = _quri_compiler_release()
    assets = {asset["name"]: asset for asset in release.get("assets", [])}
    asset = _quri_compiler_asset(assets, suffix)

    if install_root.exists():
        shutil.rmtree(install_root)
    install_root.mkdir(parents=True, exist_ok=True)

    # Use the API URL, which also works for private repositories.
    archive_path = install_root / asset["name"]
    _download_file(asset["url"], archive_path)
    checksum = assets.get(asset["name"] + ".sha256")
    if checksum is not None:
        _verify_sha256(archive_path, checksum["url"])
    _extract_archive(archive_path, install_root)
    archive_path.unlink(missing_ok=True)


def ensure_qret_on_path() -> None:
    source = os.environ.get(SOURCE_ENV) or "default"
    if source not in SOURCE_DIRS:
        choices = ", ".join(SOURCE_DIRS)
        raise QretBundleError(f"Unknown {SOURCE_ENV} value {source!r}. Use one of: {choices}")

    install_root = PACKAGE_DIR / SOURCE_DIRS[source]
    bin_dir = install_root / "bin"
    lib_dir = install_root / "lib"
    _append_env_path("PATH", str(bin_dir))
    if platform.system() == "Linux":
        _append_env_path("LD_LIBRARY_PATH", str(lib_dir))
    elif platform.system() == "Darwin":
        _append_env_path("DYLD_FALLBACK_LIBRARY_PATH", str(lib_dir))
    if _find_executable(bin_dir, "qret", "qret.exe", "qret.cmd") is None or _find_executable(bin_dir, "gridsynth", "gridsynth.exe", "gridsynth.cmd") is None:
        if source == "quri-compiler":
            _install_quri_compiler(install_root)
        else:
            _install_default(install_root)

    gridsynth_path = _find_executable(bin_dir, "gridsynth", "gridsynth.exe", "gridsynth.cmd")
    if gridsynth_path is not None:
        os.environ["GRIDSYNTH_PATH"] = str(gridsynth_path)


ensure_qret_on_path()


def _run_streamlit(script_name: str, *streamlit_args: str) -> subprocess.CompletedProcess[bytes]:
    streamlit_cmd = shutil.which("streamlit")
    if streamlit_cmd is None:
        msg = "streamlit command was not found in PATH. Please install streamlit."
        raise QretBundleError(msg)

    script_path = Path(__file__).resolve().parent / "visualizer" / script_name
    if not script_path.is_file():
        msg = f"Bundled visualizer script not found: {script_path}"
        raise QretBundleError(msg)

    cmd = [streamlit_cmd, "run", str(script_path), *streamlit_args]
    return subprocess.run(cmd, check=False)


def visualize_compile_info(*streamlit_args: str) -> subprocess.CompletedProcess[bytes]:
    """Run streamlit visualizer for compile information."""
    return _run_streamlit("visualize_compile_info.py", *streamlit_args)


def visualize_computational_process(*streamlit_args: str) -> subprocess.CompletedProcess[bytes]:
    """Run streamlit visualizer for computational process."""
    return _run_streamlit("visualize_computational_process.py", *streamlit_args)


__all__ = [
    "QretBundleError",
    "ensure_qret_on_path",
    "visualize_compile_info",
    "visualize_computational_process",
]
