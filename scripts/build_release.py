r"""Build a clean, distributable MediaSpider release package.

Aligned with the original 20261126-1425 build layout:

    release/MediaSpider-<version>/
        MediaSpider.exe          PyInstaller --onefile --noconsole executable with
                                 frontend/dist + configs bundled inside (_MEIPASS)
        chrome/                  portable Chrome for Testing + ChromeDriver only
        chrome/VERSION.txt

Everything else (data/, profiles/, logs/, exports/, cookies, task DB, dev folders) is created
by the application on first start next to the exe. The release directory is therefore clean by
construction, and a hard gate (verify_clean_release) refuses to produce a package that contains
any leftover user data: browser profiles, cookies, session snapshots, devtools port files,
SQLite databases, logs, exports, reference/scripts/docs or dev caches.

Usage:
    .\.venv\Scripts\python.exe scripts\build_release.py                # full build (needs PyInstaller)
    .\.venv\Scripts\python.exe scripts\build_release.py --skip-frontend
    .\.venv\Scripts\python.exe scripts\build_release.py --exe path\to\MediaSpider.exe  # stage an existing exe
"""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

EXE_NAME = "MediaSpider"

# Names that must never appear in a release package (user data / cookies / dev files).
FORBIDDEN_DIR_NAMES = {
    "profiles",
    "chrome_user_data",
    "cookies",
    "data",
    "logs",
    "exports",
    "reference",
    "scripts",
    "docs",
    "backend",
    "frontend",
    "node_modules",
    "tests",
    ".venv",
    "venv",
    ".git",
    ".pytest_cache",
    "__pycache__",
    "build",
    "dist",
    "plugins",
}
FORBIDDEN_FILE_NAMES = {
    "devtools_port",
    ".browser.lock",
    "cookies",
    "cookies-journal",
    "login data",
    "login data-journal",
    "history",
    "history-journal",
    "local state",
    "web data",
    "preferences",
    "session_cookies.json",
}
FORBIDDEN_FILE_SUFFIXES = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".sqlite",
    ".sqlite3",
    ".xlsx",
    ".log",
    ".pyc",
    ".pyo",
)
# Files inside chrome/ that are runtime leftovers (Chrome writes them on this dev machine).
CHROME_JUNK_NAMES = {"debug.log", "First Run"}


def _get_app_version() -> str:
    try:
        from backend.app.core.config import APP_VERSION

        return str(APP_VERSION)
    except Exception:
        return "0.0.0"


# ---------------------------------------------------------------------------
# Clean gate
# ---------------------------------------------------------------------------
def verify_clean_release(release_dir: Path) -> list[str]:
    """Return a list of problems; empty list means the package is clean."""
    problems: list[str] = []
    if not release_dir.is_dir():
        return [f"发布目录不存在: {release_dir}"]

    for path in sorted(release_dir.rglob("*")):
        rel = path.relative_to(release_dir).as_posix()
        name = path.name
        low = name.lower()
        parts = [p.lower() for p in path.relative_to(release_dir).parts]

        if path.is_dir():
            if low in FORBIDDEN_DIR_NAMES:
                problems.append(f"禁止的目录: {rel}")
            continue

        if "user data" in parts:
            problems.append(f"检测到 Chrome 用户数据目录: {rel}")
        if low in FORBIDDEN_FILE_NAMES:
            problems.append(f"禁止的文件: {rel}")
        elif "cookie" in low:
            problems.append(f"检测到 Cookie 相关文件: {rel}")
        else:
            for suffix in FORBIDDEN_FILE_SUFFIXES:
                if low.endswith(suffix):
                    problems.append(f"禁止的文件类型 ({suffix}): {rel}")
                    break
        if rel.endswith(".shared.json") or rel.endswith("session_cookies.json"):
            if f"禁止的文件: {rel}" not in problems:
                problems.append(f"检测到 Cookie 快照: {rel}")

    return problems


def verify_required_layout(release_dir: Path) -> list[str]:
    """Required files of the aligned release layout."""
    problems: list[str] = []
    required = (
        release_dir / f"{EXE_NAME}.exe",
        release_dir / "chrome" / "chrome-win64" / "chrome.exe",
        release_dir / "chrome" / "chromedriver-win64" / "chromedriver.exe",
    )
    for path in required:
        if not path.is_file():
            problems.append(f"缺少必要文件: {path.relative_to(release_dir).as_posix()}")
    return problems


# ---------------------------------------------------------------------------
# Staging
# ---------------------------------------------------------------------------
def _chrome_ignore(directory: str, names: list[str]) -> set[str]:
    ignored: set[str] = set()
    for name in names:
        low = name.lower()
        if name in CHROME_JUNK_NAMES:
            ignored.add(name)
        elif "cookie" in low or "user data" in low:
            ignored.add(name)
        elif low.endswith((".log", ".tmp")) or low in {"__pycache__"}:
            ignored.add(name)
    return ignored


def stage_release(
    exe_path: Path,
    release_dir: Path,
    chrome_src: Path,
    *,
    version: str,
) -> None:
    """Create a clean release folder: exe + portable chrome only."""
    if not exe_path.is_file():
        raise FileNotFoundError(f"未找到 exe: {exe_path}")
    if not chrome_src.is_dir():
        raise FileNotFoundError(f"未找到内置 chrome 目录: {chrome_src}")

    if release_dir.exists():
        shutil.rmtree(release_dir)
    release_dir.mkdir(parents=True)

    shutil.copy2(exe_path, release_dir / f"{EXE_NAME}.exe")
    shutil.copytree(
        chrome_src,
        release_dir / "chrome",
        ignore=_chrome_ignore,
    )
    (release_dir / "版本.txt").write_text(
        f"舆情采集工作台 MediaSpider\r\n版本: {version}\r\n"
        "使用方式：双击 MediaSpider.exe 启动，浏览器会自动打开工作台页面。\r\n"
        "首次启动会在本目录自动创建 data / logs / exports / profiles 等运行目录。\r\n",
        encoding="utf-8",
    )


# ---------------------------------------------------------------------------
# PyInstaller
# ---------------------------------------------------------------------------
SPEC_TEMPLATE = '''# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_submodules

hiddenimports = (
    collect_submodules("uvicorn")
    + collect_submodules("sqlalchemy")
    + collect_submodules("selenium")
    + ["sqlite3"]
)

a = Analysis(
    [__RUN_PY__],
    pathex=[__REPO_ROOT__],
    binaries=[],
    datas=[
        (__FRONTEND_DIST__, "frontend/dist"),
        (__CONFIGS_DIR__, "configs"),
    ],
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "tkinter", "unittest"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=__EXE_NAME__,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
'''


def write_spec(spec_path: Path, repo_root: Path) -> Path:
    text = (
        SPEC_TEMPLATE.replace("__RUN_PY__", repr(str(repo_root / "run.py")))
        .replace("__REPO_ROOT__", repr(str(repo_root)))
        .replace("__FRONTEND_DIST__", repr(str(repo_root / "frontend" / "dist")))
        .replace("__CONFIGS_DIR__", repr(str(repo_root / "configs")))
        .replace("__EXE_NAME__", repr(EXE_NAME))
    )
    spec_path.parent.mkdir(parents=True, exist_ok=True)
    spec_path.write_text(text, encoding="utf-8")
    return spec_path


def pyinstaller_available() -> bool:
    return importlib.util.find_spec("PyInstaller") is not None


def build_exe(repo_root: Path) -> Path:
    """Run PyInstaller on run.py and return the built onefile exe path."""
    if not pyinstaller_available():
        raise RuntimeError(
            "未安装 PyInstaller。请先确认后安装：.venv\\Scripts\\python.exe -m pip install pyinstaller"
        )
    work_root = repo_root / "build" / "release"
    spec_path = write_spec(work_root / f"{EXE_NAME}.spec", repo_root)
    dist_dir = work_root / "dist"
    work_dir = work_root / "work"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        str(spec_path),
    ]
    print("运行:", " ".join(cmd))
    subprocess.run(cmd, cwd=str(repo_root), check=True)
    exe = dist_dir / f"{EXE_NAME}.exe"
    if not exe.is_file():
        raise RuntimeError(f"PyInstaller 未生成 exe: {exe}")
    return exe


def build_frontend(repo_root: Path) -> None:
    npm = shutil.which("npm.cmd") or shutil.which("npm")
    if npm is None:
        raise RuntimeError("未找到 npm，无法构建前端（可加 --skip-frontend 跳过）")
    subprocess.run([npm, "--prefix", str(repo_root / "frontend"), "run", "build"], check=True)


def zip_release(release_dir: Path) -> Path:
    # NOTE: release_dir.name carries dots (MediaSpider-0.1.0); never use with_suffix here.
    zip_path = release_dir.parent / f"{release_dir.name}.zip"
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(release_dir.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(release_dir.parent).as_posix())
    return zip_path


def _dir_size(path: Path) -> int:
    return sum(p.stat().st_size for p in path.rglob("*") if p.is_file())


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="构建干净的可分发 MediaSpider 发布包")
    parser.add_argument("--version", default=None, help="版本号（默认取 APP_VERSION）")
    parser.add_argument("--skip-frontend", action="store_true", help="跳过前端构建（复用 frontend/dist）")
    parser.add_argument("--exe", default=None, help="使用已有的 exe 直接打包（跳过 PyInstaller）")
    parser.add_argument("--no-zip", action="store_true", help="不生成 zip")
    parser.add_argument("--output-dir", default=None, help="发布输出目录（默认 release/）")
    args = parser.parse_args(argv)

    repo_root = REPO_ROOT
    version = args.version or _get_app_version()
    out_root = Path(args.output_dir) if args.output_dir else (repo_root / "release")
    release_dir = out_root / f"{EXE_NAME}-{version}"

    if not args.skip_frontend and not args.exe:
        build_frontend(repo_root)

    if args.exe:
        exe_path = Path(args.exe)
    else:
        if not pyinstaller_available():
            print("未安装 PyInstaller，无法构建 exe。")
            print("请确认后执行: .venv\\Scripts\\python.exe -m pip install pyinstaller")
            print("或使用 --exe 指定已构建好的 MediaSpider.exe 仅做干净打包。")
            return 2
        exe_path = build_exe(repo_root)

    stage_release(exe_path, release_dir, repo_root / "chrome", version=version)

    problems = verify_clean_release(release_dir) + verify_required_layout(release_dir)
    if problems:
        shutil.rmtree(release_dir, ignore_errors=True)
        print("发布包校验失败，发现不应打包的内容：")
        for item in problems:
            print("  -", item)
        return 1

    size_mb = round(_dir_size(release_dir) / 1024 / 1024, 1)
    print(f"已生成干净发布目录: {release_dir}（{size_mb} MB）")
    if not args.no_zip:
        zip_path = zip_release(release_dir)
        print(f"已生成分发包: {zip_path}（{round(zip_path.stat().st_size / 1024 / 1024, 1)} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
