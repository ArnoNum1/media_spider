"""Pre-launch Chrome session restore cleanup that strictly preserves Cookies & login state."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from backend.app.core.logging import get_logger

logger = get_logger("browser.session_cleaner")

# Legacy Chrome session restore files inside <user_data_dir>/<profile_name>/
SESSION_RESTORE_FILES = (
    "Current Session",
    "Current Tabs",
    "Last Session",
    "Last Tabs",
)

# Modern Chrome (90+) stores session & tab restore snapshots inside <profile>/Sessions/
SESSION_RESTORE_DIRS = ("Sessions",)

# Stale singleton locks left behind after hard crash (inside <user_data_dir>/)
STALE_LOCK_FILES = (
    "SingletonLock",
    "SingletonSocket",
    "SingletonCookie",
)


def cleanup_session_restore_files(
    user_data_dir: Path,
    profile_name: str = "Default",
) -> list[str]:
    """Delete Chrome session/tab restore artifacts while keeping Cookies and storage intact.

    Guarantees Chrome starts cleanly on a blank tab with no "Restore pages?" popup,
    while preserving Cookies, Network/Cookies, Local Storage, IndexedDB, Login Data, etc.
    """
    cleaned: list[str] = []
    profile_dir = user_data_dir / profile_name

    # 1. Remove stale root singleton locks if present (safe because caller holds exclusive lock)
    for lock_name in STALE_LOCK_FILES:
        lock_path = user_data_dir / lock_name
        if lock_path.exists() or lock_path.is_symlink():
            try:
                lock_path.unlink()
                cleaned.append(lock_name)
            except OSError as exc:
                logger.warning("清理残留锁文件失败 %s: %s", lock_name, exc)

    if not profile_dir.exists():
        return cleaned

    # 2. Remove Sessions/ directory (Session_* / Tabs_*)
    for dir_name in SESSION_RESTORE_DIRS:
        target_dir = profile_dir / dir_name
        if target_dir.is_dir():
            try:
                shutil.rmtree(target_dir)
                cleaned.append(f"{profile_name}/{dir_name}/")
            except OSError as exc:
                logger.warning("清理会话目录失败 %s: %s", target_dir.name, exc)

    # 3. Remove legacy Last Session / Current Session / Last Tabs / Current Tabs files
    for file_name in SESSION_RESTORE_FILES:
        target_file = profile_dir / file_name
        if target_file.is_file():
            try:
                target_file.unlink()
                cleaned.append(f"{profile_name}/{file_name}")
            except OSError as exc:
                logger.warning("清理会话文件失败 %s: %s", file_name, exc)

    # 4. Patch Preferences so Chrome marks previous exit clean and disables restore-on-startup
    prefs_path = profile_dir / "Preferences"
    if prefs_path.is_file():
        if _patch_preferences(prefs_path):
            cleaned.append(f"{profile_name}/Preferences(reset_exit_state)")

    if cleaned:
        logger.info("已清理 Chrome 会话恢复文件（保留 Cookies）: %s", ", ".join(cleaned))
    return cleaned


def _patch_preferences(prefs_path: Path) -> bool:
    try:
        raw = prefs_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if not isinstance(data, dict):
            return False

        profile_section = data.setdefault("profile", {})
        if isinstance(profile_section, dict):
            profile_section["exit_type"] = "Normal"
            profile_section["exited_cleanly"] = True

        session_section = data.setdefault("session", {})
        if isinstance(session_section, dict):
            # 5 = Open the New Tab / blank page (1 = Continue where you left off)
            session_section["restore_on_startup"] = 5

        prefs_path.write_text(
            json.dumps(data, ensure_ascii=False, separators=(",", ":")),
            encoding="utf-8",
        )
        return True
    except Exception as exc:
        logger.warning("修补 Chrome Preferences 退出状态失败（已跳过）: %s", exc)
        return False
