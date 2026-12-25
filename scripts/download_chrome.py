"""Download portable Chrome for Testing + matching ChromeDriver into ./chrome/.

Places binaries next to run.py (and future packaged .exe):
    chrome/chrome-win64/chrome.exe
    chrome/chromedriver-win64/chromedriver.exe

Uses Google's official Chrome for Testing release manifest.
"""

from __future__ import annotations

import json
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

MANIFEST_URL = (
    "https://googlechromelabs.github.io/chrome-for-testing/"
    "last-known-good-versions-with-downloads.json"
)


def _download_file(url: str, dest: Path) -> None:
    print(f"Downloading {url} -> {dest.name} ...")
    dest.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(url, timeout=120) as resp, dest.open("wb") as out:
        shutil.copyfileobj(resp, out, length=1024 * 256)


def _extract_zip(zip_path: Path, target_dir: Path) -> None:
    print(f"Extracting {zip_path.name} -> {target_dir} ...")
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(target_dir)


def main() -> int:
    project_root = Path(__file__).resolve().parents[1]
    chrome_dir = project_root / "chrome"
    chrome_dir.mkdir(parents=True, exist_ok=True)

    chrome_exe = chrome_dir / "chrome-win64" / "chrome.exe"
    driver_exe = chrome_dir / "chromedriver-win64" / "chromedriver.exe"
    if chrome_exe.is_file() and driver_exe.is_file():
        print(f"Portable Chrome already exists:\n  {chrome_exe}\n  {driver_exe}")
        return 0

    print("Fetching Chrome for Testing Stable manifest...")
    with urllib.request.urlopen(MANIFEST_URL, timeout=30) as resp:
        manifest = json.loads(resp.read().decode("utf-8"))

    stable = manifest["channels"]["Stable"]
    version = stable["version"]
    print(f"Latest Stable Chrome for Testing: {version}")

    downloads = stable["downloads"]
    chrome_url = next(item["url"] for item in downloads["chrome"] if item["platform"] == "win64")
    driver_url = next(
        item["url"] for item in downloads["chromedriver"] if item["platform"] == "win64"
    )

    tmp_dir = chrome_dir / "_tmp_downloads"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    try:
        chrome_zip = tmp_dir / f"chrome-win64-{version}.zip"
        driver_zip = tmp_dir / f"chromedriver-win64-{version}.zip"

        _download_file(chrome_url, chrome_zip)
        _download_file(driver_url, driver_zip)

        _extract_zip(chrome_zip, chrome_dir)
        _extract_zip(driver_zip, chrome_dir)
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)

    if not chrome_exe.is_file() or not driver_exe.is_file():
        print("ERROR: Expected chrome.exe or chromedriver.exe not found after extraction.", file=sys.stderr)
        return 1

    (chrome_dir / "VERSION.txt").write_text(f"{version}\n", encoding="utf-8")
    print(f"Installed Chrome {version} successfully:\n  {chrome_exe}\n  {driver_exe}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
