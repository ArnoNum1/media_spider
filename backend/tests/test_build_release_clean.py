"""Tests for the clean release packaging script (no PyInstaller run needed)."""

from __future__ import annotations

import importlib.util
import sys
import zipfile
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

_SPEC = importlib.util.spec_from_file_location(
    "build_release", REPO_ROOT / "scripts" / "build_release.py"
)
build_release = importlib.util.module_from_spec(_SPEC)
assert _SPEC.loader is not None
_SPEC.loader.exec_module(build_release)


def _fake_chrome_src(tmp_path: Path) -> Path:
    src = tmp_path / "chrome_src"
    (src / "chrome-win64").mkdir(parents=True)
    (src / "chromedriver-win64").mkdir(parents=True)
    (src / "chrome-win64" / "chrome.exe").write_bytes(b"MZ")
    (src / "chrome-win64" / "chrome.dll").write_bytes(b"MZ")
    (src / "chrome-win64" / "debug.log").write_text("chrome log", encoding="utf-8")
    (src / "chrome-win64" / "First Run").write_text("", encoding="utf-8")
    (src / "chromedriver-win64" / "chromedriver.exe").write_bytes(b"MZ")
    (src / "VERSION.txt").write_text("158.0.0", encoding="utf-8")
    return src


def test_stage_release_ships_only_exe_and_clean_chrome(tmp_path: Path) -> None:
    exe = tmp_path / "build" / "MediaSpider.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"MZ-exe")
    chrome_src = _fake_chrome_src(tmp_path)
    release_dir = tmp_path / "release" / "MediaSpider-0.1.0"

    build_release.stage_release(exe, release_dir, chrome_src, version="0.1.0")

    files = sorted(p.relative_to(release_dir).as_posix() for p in release_dir.rglob("*") if p.is_file())
    assert files == [
        "MediaSpider.exe",
        "chrome/VERSION.txt",
        "chrome/chrome-win64/chrome.dll",
        "chrome/chrome-win64/chrome.exe",
        "chrome/chromedriver-win64/chromedriver.exe",
        "版本.txt",
    ]
    # runtime leftovers are dropped
    assert "debug.log" not in " ".join(files)
    assert "First Run" not in " ".join(files)
    assert build_release.verify_clean_release(release_dir) == []
    assert build_release.verify_required_layout(release_dir) == []


def test_verify_clean_release_flags_user_data_and_cookies(tmp_path: Path) -> None:
    release_dir = tmp_path / "release" / "MediaSpider-0.1.0"
    (release_dir / "chrome" / "chrome-win64").mkdir(parents=True)
    (release_dir / "chrome" / "chromedriver-win64").mkdir(parents=True)
    (release_dir / "MediaSpider.exe").write_bytes(b"MZ")
    (release_dir / "chrome" / "chrome-win64" / "chrome.exe").write_bytes(b"MZ")
    (release_dir / "chrome" / "chromedriver-win64" / "chromedriver.exe").write_bytes(b"MZ")

    # leftovers that must never reach a user package
    (release_dir / "profiles" / "cookies").mkdir(parents=True)
    (release_dir / "profiles" / "cookies" / "taobao.json").write_text("[]", encoding="utf-8")
    (release_dir / "profiles" / "session_cookies.json").write_text("{}", encoding="utf-8")
    (release_dir / "profiles" / "devtools_port").write_text("51234", encoding="utf-8")
    (release_dir / "profiles" / "chrome_user_data").mkdir()
    (release_dir / "data").mkdir()
    (release_dir / "data" / "media_spider.db").write_bytes(b"sqlite")
    (release_dir / "logs").mkdir()
    (release_dir / "logs" / "app.log").write_text("log", encoding="utf-8")
    (release_dir / "exports").mkdir()
    (release_dir / "exports" / "comments.xlsx").write_bytes(b"xlsx")
    (release_dir / "jd.shared.json").write_text("{}", encoding="utf-8")
    (release_dir / ".browser.lock").write_text("1", encoding="utf-8")

    problems = build_release.verify_clean_release(release_dir)
    text = "\n".join(problems)
    for expected in (
        "禁止的目录: profiles",
        "禁止的目录: data",
        "禁止的目录: logs",
        "禁止的目录: exports",
        "session_cookies.json",
        "devtools_port",
        "media_spider.db",
        "app.log",
        "comments.xlsx",
        ".browser.lock",
        "Cookie",
    ):
        assert expected in text, f"未检出 {expected!r}: {text}"


def test_verify_clean_release_catches_chrome_user_data_inside_chrome(tmp_path: Path) -> None:
    release_dir = tmp_path / "release" / "MediaSpider-0.1.0"
    profile = release_dir / "chrome" / "User Data" / "Default" / "Network"
    profile.mkdir(parents=True)
    (profile / "Cookies").write_bytes(b"sqlite")
    problems = build_release.verify_clean_release(release_dir)
    text = "\n".join(problems)
    assert "Chrome 用户数据目录" in text or "Cookie" in text


def test_zip_release_contains_release_folder(tmp_path: Path) -> None:
    exe = tmp_path / "MediaSpider.exe"
    exe.write_bytes(b"MZ-exe")
    chrome_src = _fake_chrome_src(tmp_path)
    release_dir = tmp_path / "release" / "MediaSpider-0.1.0"
    build_release.stage_release(exe, release_dir, chrome_src, version="0.1.0")

    zip_path = build_release.zip_release(release_dir)
    assert zip_path.is_file()
    with zipfile.ZipFile(zip_path) as zf:
        names = set(zf.namelist())
    assert "MediaSpider-0.1.0/MediaSpider.exe" in names
    assert "MediaSpider-0.1.0/chrome/chrome-win64/chrome.exe" in names
    assert not any("debug.log" in n or "profiles" in n for n in names)


def test_main_reports_install_hint_when_pyinstaller_missing(tmp_path: Path, capsys, monkeypatch) -> None:
    monkeypatch.setattr(build_release, "pyinstaller_available", lambda: False)
    code = build_release.main(
        ["--skip-frontend", "--output-dir", str(tmp_path / "release"), "--no-zip"]
    )
    out = capsys.readouterr().out
    assert code == 2
    assert "PyInstaller" in out
    assert "pip install pyinstaller" in out
    assert not (tmp_path / "release").exists()
