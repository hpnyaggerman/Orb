"""Download and unpack prebuilt runtime archives from GitHub releases."""

from __future__ import annotations

import logging
import os
import platform
import sys
import tarfile
import zipfile
from pathlib import Path

import httpx

from ...core.outbound import outbound_proxy

logger = logging.getLogger(__name__)

IS_WINDOWS = os.name == "nt"
EXE = ".exe" if IS_WINDOWS else ""


class RuntimeMissing(RuntimeError):
    """No usable runtime binary. Carries the message the panel shows."""


def system() -> str:
    """``darwin``, ``windows`` or ``linux``."""
    if sys.platform == "darwin":
        return "darwin"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def arch() -> str:
    """``x64`` or ``arm64``; any other machine has no prebuilt binary."""
    machine = platform.machine().lower()
    if machine in ("x86_64", "amd64"):
        return "x64"
    if machine in ("arm64", "aarch64"):
        return "arm64"
    raise RuntimeMissing(f"No prebuilt binary for {machine}.")


def executable(path: Path) -> bool:
    """Whether *path* names a program that can be run; on Windows, which has no execute bit, by its extension."""
    if not path.is_file():
        return False
    if not IS_WINDOWS:
        return os.access(path, os.X_OK)
    suffixes = os.environ.get("PATHEXT", ".COM;.EXE;.BAT;.CMD").split(os.pathsep)
    return path.suffix.lower() in {s.strip().lower() for s in suffixes if s.strip()}


def _fetching(url: str, timeout: float) -> httpx.Client:
    """The client for one fetch of *url*; GitHub answers a release asset with a redirect to its store."""
    return httpx.Client(timeout=timeout, follow_redirects=True, proxy=outbound_proxy(url))


def github_api(url: str, user_agent: str):
    """One GitHub API document."""
    try:
        with _fetching(url, 30) as client:
            response = client.get(url, headers={"User-Agent": user_agent, "Accept": "application/vnd.github+json"})
            response.raise_for_status()
            return response.json()
    except httpx.HTTPError as exc:
        # Callers treat a failed fetch as the OSError the standard library raised for one.
        raise OSError(f"{url} could not be read: {exc}") from exc


def download_asset(release: dict, wanted: str, into: Path, user_agent: str) -> Path:
    """One release asset onto disk, or ``RuntimeMissing`` naming what the tag does publish."""
    asset = next((a for a in release.get("assets", []) if a.get("name") == wanted), None)
    if asset is None:
        published = ", ".join(sorted(a["name"] for a in release.get("assets", []))) or "nothing"
        raise RuntimeMissing(f"{release['tag_name']} does not publish {wanted}. It publishes: {published}")
    logger.info("Fetching %s (%.0f MB)", wanted, asset.get("size", 0) / 1e6)
    archive = into / wanted
    url = asset["browser_download_url"]
    try:
        with _fetching(url, 120) as client, client.stream("GET", url, headers={"User-Agent": user_agent}) as response:
            response.raise_for_status()
            with open(archive, "wb") as fh:
                for chunk in response.iter_bytes():
                    fh.write(chunk)
    except httpx.HTTPError as exc:
        raise OSError(f"{wanted} could not be downloaded: {exc}") from exc
    return archive


def unpack(archive: Path, into: Path) -> None:
    """Unpack a zip or tar archive, refusing entries that leave *into*."""
    if archive.name.endswith(".zip"):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(into)  # nosec B202 -- official release archive; zipfile strips absolute and .. paths
        return
    with tarfile.open(archive) as tf:
        # The `filter` keyword arrived in 3.11.4; the three 3.11 releases before it raise TypeError on it.
        if hasattr(tarfile, "data_filter"):
            tf.extractall(into, filter="data")  # nosec B202 -- data filter refuses escapes and links
            return
        base = into.resolve()
        for member in tf.getmembers():
            member_path = Path(member.name)
            if member_path.is_absolute() or ".." in member_path.parts:
                raise RuntimeMissing(f"Illegal tar archive entry: {member.name}")
            target = (base / member_path).resolve()
            if os.path.commonpath([str(base), str(target)]) != str(base):
                raise RuntimeMissing(f"Illegal tar archive entry: {member.name}")
            tf.extract(member, into)  # nosec B202 -- validated member path


def dir_bytes(root: str) -> int:
    """Total size of the files under *root*."""
    total = 0
    for dirpath, _dirs, files in os.walk(root):
        for name in files:
            path = os.path.join(dirpath, name)
            if os.path.isfile(path):
                total += os.path.getsize(path)
    return total
