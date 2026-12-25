"""The everyday Chrome profile: location lookup and running-instance detection.

"Everyday profile" means the profile the user actually logs in with - the one
Chrome uses when it is started by a double click, i.e. the default user data
directory of the bundled Chrome for Testing build.

Why this matters for risk control
---------------------------------
Risk engines bind a login to a *device identity*: the cookie jar (pin / unick /
thor / DeviceSeq ...), the profile directory, the local state, and everything
else that comes with it. A freshly created profile is a brand new device, so a
login that works in the everyday browser can be rejected as "account abnormal"
in a throw-away profile. Driving the everyday profile instead makes the site
see exactly the browser the user already trusts.

This module never launches anything and never touches the network - it only
inspects the local filesystem and the local process table.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import psutil

# Explicit override for the everyday user data directory.
ENV_USER_DATA_DIR = "MEDIA_SPIDER_CHROME_USER_DATA_DIR"

# Product folders Chrome uses for its default user data directory.
_DEFAULT_PRODUCT_DIRS = (
    ("Google", "Chrome for Testing"),
    ("Google", "Chrome"),
)


def _local_app_data() -> Path | None:
    raw = os.environ.get("LOCALAPPDATA", "").strip()
    if not raw:
        return None
    try:
        return Path(raw)
    except OSError:
        return None


def _looks_like_profile_dir(path: Path) -> bool:
    """A real user data directory contains at least the Default profile."""
    try:
        return path.is_dir() and (path / "Default").is_dir()
    except OSError:
        return False


def resolve_everyday_user_data_dir() -> Path | None:
    """Best-effort location of the everyday (double-click) Chrome profile.

    Resolution order:

    1. MEDIA_SPIDER_CHROME_USER_DATA_DIR (explicit override),
    2. %LOCALAPPDATA% / Google / Chrome for Testing / User Data,
    3. %LOCALAPPDATA% / Google / Chrome / User Data,
    4. any %LOCALAPPDATA% / Google / * / User Data folder.

    Returns None when nothing usable is found - the caller then lets Chrome
    pick its own default directory.
    """
    override = os.environ.get(ENV_USER_DATA_DIR, "").strip()
    if override:
        try:
            candidate = Path(override).expanduser()
        except OSError:
            candidate = None
        if candidate is not None and candidate.is_dir():
            return candidate

    base = _local_app_data()
    if base is None:
        return None

    candidates: list[Path] = []
    for parts in _DEFAULT_PRODUCT_DIRS:
        candidates.append(base.joinpath(*parts) / "User Data")

    google_dir = base / "Google"
    if google_dir.is_dir():
        try:
            for entry in sorted(google_dir.glob("*/User Data")):
                if entry not in candidates:
                    candidates.append(entry)
        except OSError:
            pass

    for candidate in candidates:
        if _looks_like_profile_dir(candidate):
            return candidate
    return None


def _same_dir(left: str, right: Path) -> bool:
    try:
        return os.path.normcase(os.path.abspath(left)) == os.path.normcase(
            os.path.abspath(str(right))
        )
    except OSError:
        return False


def _same_binary(argv0: str, chrome_exe: Path) -> bool:
    try:
        return os.path.samefile(argv0, chrome_exe)
    except OSError:
        return os.path.normcase(os.path.abspath(argv0)) == os.path.normcase(
            os.path.abspath(str(chrome_exe))
        )


def is_browser_process(cmdline: list[str]) -> bool:
    """True for the Chrome browser process (renderer/utility children excluded)."""
    return not any(str(part).lower().startswith("--type=") for part in cmdline)


def iter_chrome_browser_processes(
    chrome_exe: Path | None = None,
) -> Iterator[tuple[int, list[str]]]:
    """Yield (pid, cmdline) of running Chrome browser processes.

    When chrome_exe is given only processes started from that exact binary
    are returned, so a different Chrome product installed on the same machine
    never interferes.
    """
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            if not name.startswith("chrome"):
                continue
            cmdline = [str(part) for part in (proc.info.get("cmdline") or [])]
            if not cmdline:
                continue
            if not is_browser_process(cmdline):
                continue
            if chrome_exe is not None and not _same_binary(cmdline[0], chrome_exe):
                continue
            yield int(proc.info["pid"]), cmdline
        except (psutil.Error, OSError):
            continue


def _user_data_dir_arg(cmdline: list[str]) -> str | None:
    for part in cmdline:
        low = part.lower()
        if low.startswith("--user-data-dir="):
            return part.split("=", 1)[1].strip().strip('"')
    return None


def find_everyday_chrome_pid(
    chrome_exe: Path,
    user_data_dir: Path | None = None,
) -> int | None:
    """Find a running Chrome browser process that owns the everyday profile.

    A double-clicked Chrome carries no --user-data-dir at all (it falls back
    to its default directory); one started with an explicit path carries that
    path. Both are matched, so the everyday profile is detected no matter how
    it was opened.
    """
    for pid, cmdline in iter_chrome_browser_processes(chrome_exe):
        explicit = _user_data_dir_arg(cmdline)
        if explicit is None:
            return pid
        if user_data_dir is not None and _same_dir(explicit, user_data_dir):
            return pid
    return None


def find_chrome_pid_by_debug_port(
    port: int,
    chrome_exe: Path | None = None,
) -> int | None:
    """Find the Chrome browser process that listens on the given DevTools port."""
    needle = f"--remote-debugging-port={int(port)}"
    for pid, cmdline in iter_chrome_browser_processes(chrome_exe):
        for part in cmdline:
            if str(part).strip().lower() == needle.lower():
                return pid
    return None
