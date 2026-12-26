"""Remote auto-update for the TallyFlow Windows desktop app.

Updates are published as GitHub Releases on the ``main``
branch of the GitHub repo. Each release carries:

* ``TallyFlow_Universal_Setup_v<version>.exe`` - the Inno Setup installer
* ``update.json`` - ``{"version", "sha256", "mandatory", "notes"}`` (optional;
  without it the update is treated as optional and the checksum comes from the
  GitHub asset digest when available)

Flow: check_for_update() -> download_update() -> apply_update().
Every failure is logged and swallowed so the app always starts normally.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import sqlite3
import subprocess
import sys
import threading
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

from src.app_paths import get_data_dir, get_state_dir, is_frozen
from src.version import __version__

GITHUB_REPO = "thooriga-pravina/TallyFlow"
RELEASE_BRANCH = "main"
API_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases?per_page=20"
ALLOWED_DOWNLOAD_HOSTS = ("https://github.com/", "https://objects.githubusercontent.com/",
                          "https://release-assets.githubusercontent.com/")

# Test hooks: TALLYFLOW_UPDATE_API points the updater at a local mock of the
# GitHub releases API (downloads are then allowed from that same origin only).
# TALLYFLOW_DISABLE_UPDATES=1 turns update checks off entirely.
_override = os.environ.get("TALLYFLOW_UPDATE_API")
if _override:
    API_URL = _override
    ALLOWED_DOWNLOAD_HOSTS = ("/".join(_override.split("/")[:3]) + "/",)
USER_AGENT = f"TallyFlow-Updater/{__version__}"

logger = logging.getLogger("tallyflow_updater")


def _updates_dir() -> Path:
    d = get_data_dir() / "updates"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _setup_logging() -> None:
    if logger.handlers:
        return
    handler = logging.FileHandler(_updates_dir() / "update.log", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)


def parse_version(v: str) -> tuple[int, ...]:
    """'v2.0.10' -> (2, 0, 10). Non-numeric parts are ignored."""
    nums = re.findall(r"\d+", v or "")
    return tuple(int(n) for n in nums[:4]) or (0,)


def is_newer(remote: str, local: str = __version__) -> bool:
    return parse_version(remote) > parse_version(local)


@dataclass
class UpdateInfo:
    version: str
    download_url: str
    file_name: str
    size: int
    sha256: Optional[str]
    mandatory: bool
    notes: str


def _get_json(url: str, timeout: float) -> object:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                               "Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def check_for_update(timeout: float = 6.0) -> Optional[UpdateInfo]:
    """Return info about a newer release, or None (also on any error)."""
    _setup_logging()
    if os.environ.get("TALLYFLOW_DISABLE_UPDATES") == "1":
        return None
    try:
        releases = _get_json(API_URL, timeout)
        candidates = [
            r for r in releases
            if not r.get("draft") and not r.get("prerelease")
            and r.get("target_commitish") == RELEASE_BRANCH
        ]
        if not candidates:
            return None
        latest = max(candidates, key=lambda r: parse_version(r.get("tag_name", "")))
        version = latest["tag_name"].lstrip("vV")
        if not is_newer(version):
            logger.info("Up to date (local %s, latest %s)", __version__, version)
            return None

        assets = latest.get("assets", [])
        exe = next((a for a in assets if a["name"].lower().endswith(".exe")), None)
        if not exe:
            logger.warning("Release %s has no .exe asset", version)
            return None

        manifest: dict = {}
        mf = next((a for a in assets if a["name"] == "update.json"), None)
        if mf:
            manifest = _get_json(mf["browser_download_url"], timeout)  # type: ignore[assignment]

        sha = manifest.get("sha256")
        digest = exe.get("digest") or ""
        if not sha and digest.startswith("sha256:"):
            sha = digest.split(":", 1)[1]

        info = UpdateInfo(
            version=version,
            download_url=exe["browser_download_url"],
            file_name=exe["name"],
            size=int(exe.get("size", 0)),
            sha256=(sha or None) and sha.lower(),
            mandatory=bool(manifest.get("mandatory", False)),
            notes=str(manifest.get("notes") or latest.get("body") or "")[:2000],
        )
        logger.info("Update available: %s -> %s (mandatory=%s)", __version__, version, info.mandatory)
        return info
    except Exception as e:  # offline, rate limited, bad JSON...
        logger.info("Update check skipped: %s", e)
        return None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


_download_lock = threading.Lock()


def download_update(info: UpdateInfo,
                    progress: Optional[Callable[[int, int], None]] = None) -> Path:
    """Download (or reuse a cached copy of) the installer and verify it.

    Serialized: if the background pre-download is still running when the user
    clicks "Install now", this waits for it and then reuses the cached file
    instead of writing the same .part file twice.
    """
    with _download_lock:
        return _download_update_locked(info, progress)


def _download_update_locked(info: UpdateInfo,
                            progress: Optional[Callable[[int, int], None]] = None) -> Path:
    _setup_logging()
    if not info.download_url.startswith(ALLOWED_DOWNLOAD_HOSTS):
        raise RuntimeError(f"Refusing download from untrusted URL: {info.download_url}")
    if not info.sha256:
        raise RuntimeError("Release has no SHA-256 checksum; refusing to install it.")

    target = _updates_dir() / info.file_name
    if target.exists() and _sha256(target) == info.sha256:
        logger.info("Using cached installer %s", target)
        if progress:
            progress(info.size, info.size)
        return target

    part = target.with_suffix(".part")
    req = urllib.request.Request(info.download_url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=30) as resp, open(part, "wb") as out:
        total = int(resp.headers.get("Content-Length") or info.size or 0)
        done = 0
        while True:
            chunk = resp.read(256 * 1024)
            if not chunk:
                break
            out.write(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)

    actual = _sha256(part)
    if actual != info.sha256:
        part.unlink(missing_ok=True)
        raise RuntimeError(f"Checksum mismatch (expected {info.sha256}, got {actual})")
    part.replace(target)
    logger.info("Downloaded and verified %s", target)
    return target


def backup_database() -> Optional[Path]:
    """Copy the SQLite database before installing an update."""
    db = get_state_dir() / "tallyflow_system.db"
    if not db.exists():
        return None
    backup_dir = get_data_dir() / "backups"
    backup_dir.mkdir(parents=True, exist_ok=True)
    dest = backup_dir / f"tallyflow_system_v{__version__}_{datetime.now():%Y%m%d_%H%M%S}.db"
    src = sqlite3.connect(str(db))
    try:
        dst = sqlite3.connect(str(dest))
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    # keep the 5 most recent backups
    for old in sorted(backup_dir.glob("tallyflow_system_v*.db"))[:-5]:
        old.unlink(missing_ok=True)
    logger.info("Database backed up to %s", dest)
    backup_attachments(backup_dir)
    return dest


def backup_attachments(backup_dir: Path) -> int:
    """Copy bill images / PDFs that are not in the backup yet (files never change, so
    only new ones are copied). Returns how many files were copied."""
    import shutil
    src = get_data_dir() / "attachments"
    if not src.exists():
        return 0
    dst_root = backup_dir / "attachments"
    copied = 0
    for f in src.rglob("*"):
        if not f.is_file():
            continue
        target = dst_root / f.relative_to(src)
        if target.exists() and target.stat().st_size == f.stat().st_size:
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, target)
            copied += 1
        except OSError as exc:
            logger.warning("Could not back up %s: %s", f, exc)
    if copied:
        logger.info("Backed up %d new attachment file(s) to %s", copied, dst_root)
    return copied


def apply_update(installer: Path) -> None:
    """Back up data, launch the installer detached, and exit this process.

    The installer runs with /SILENT (progress bar only, no questions), closes
    TallyFlow if still running, and relaunches it when done.
    """
    _setup_logging()
    try:
        backup_database()
    except Exception as e:
        logger.warning("Database backup failed (continuing): %s", e)

    if not is_frozen():
        logger.info("Dev mode: would run %s", installer)
        return

    flags = 0x00000008 | 0x00000200  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    subprocess.Popen(
        [str(installer), "/SILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
         "/CLOSEAPPLICATIONS", "/FORCECLOSEAPPLICATIONS",
         f"/LOG={_updates_dir() / 'install.log'}"],
        creationflags=flags, close_fds=True,
    )
    logger.info("Installer started; exiting app for update")
    os._exit(0)


def ask_native(info: UpdateInfo) -> bool:
    """Fallback Yes/No dialog when the webview window is unavailable."""
    import ctypes
    text = f"A new version of TallyFlow is available.\n\nInstalled: v{__version__}\nNew: v{info.version}\n\n"
    if info.mandatory:
        text += "This update is required. Click OK to install it now."
        flags = 0x00000040 | 0x00040000  # MB_ICONINFORMATION | MB_TOPMOST (OK only)
        ctypes.windll.user32.MessageBoxW(None, text, "TallyFlow Update", flags)
        return True
    text += "Install now?  (Yes = Install now, No = Later)"
    flags = 0x00000004 | 0x00000040 | 0x00040000  # MB_YESNO | MB_ICONINFORMATION | MB_TOPMOST
    return ctypes.windll.user32.MessageBoxW(None, text, "TallyFlow Update", flags) == 6
