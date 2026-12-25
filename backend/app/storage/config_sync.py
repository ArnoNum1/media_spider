"""Configuration directory synchronisation (restored from the original build).

The packaged original shipped a read-only ``configs/`` bundle inside the executable and copied
it next to the binary on first start. This module reproduces that contract:

* ``platforms.json`` - always overwritten, so newly shipped platforms reach the user.
* every other file - only filled in when missing, so user edits survive.
"""

from __future__ import annotations

import shutil
from pathlib import Path

OVERWRITE_ALWAYS = ("platforms.json",)


def ensure_configs_complete(bundled_dir: Path | str, user_dir: Path | str) -> int:
    """同步用户 configs/ 目录，返回变更文件数"""
    bundled = Path(bundled_dir)
    target = Path(user_dir)
    if not bundled.is_dir():
        return 0
    target.mkdir(parents=True, exist_ok=True)
    changed = 0
    for source in sorted(bundled.rglob("*")):
        if source.is_dir():
            continue
        relative = source.relative_to(bundled)
        destination = target / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        try:
            if source.resolve() == destination.resolve():
                continue
        except OSError:
            pass
        if destination.exists() and relative.name not in OVERWRITE_ALWAYS:
            continue
        if destination.exists() and relative.name in OVERWRITE_ALWAYS:
            if destination.read_bytes() == source.read_bytes():
                continue
        shutil.copy2(source, destination)
        changed += 1
    return changed
