"""Local baseline check for the stealth fingerprint policy (ZERO real websites).

Two local comparisons, both on file:// pages with the bundled Chrome:

1. MANUAL BASELINE - start chrome.exe by hand (no chromedriver automation flags)
   and read the fingerprint from a local page. This is the reference the
   managed browser must match.

2. FALLBACK BRANCH - start the bundled Chrome through chromedriver WITHOUT
   --disable-blink-features=AutomationControlled, so navigator.webdriver is
   natively true, and verify the injected script still yields a plain data
   property with value false.

No external website is contacted; everything is file:// + 127.0.0.1.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from backend.app.browser.manager import BrowserConfig, BrowserManager
from backend.app.core.config import Settings
from backend.app.core.logging import setup_logging
from backend.app.core.paths import resolve_app_paths

FINGERPRINT_HTML = """<!doctype html>
<html><head><meta charset="UTF-8"><title>指纹基线</title></head>
<body><pre id="fp"></pre>
<script>
  const langs = Array.from(navigator.languages || []);
  const fp = {
    webdriver: navigator.webdriver === undefined ? 'undefined' : String(navigator.webdriver),
    webdriver_descriptor: (function () {
      var d = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
      if (!d) return { kind: 'absent', enumerable: false, configurable: false };
      return {
        kind: ('get' in d) ? 'accessor' : 'data',
        enumerable: !!d.enumerable,
        configurable: !!d.configurable
      };
    })(),
    languages: langs,
    language: navigator.language,
    plugins_length: navigator.plugins ? navigator.plugins.length : 0,
    mime_types_length: navigator.mimeTypes ? navigator.mimeTypes.length : 0,
    has_chrome: Boolean(window.chrome)
  };
  document.getElementById('fp').textContent = JSON.stringify(fp);
</script>
</body></html>"""


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _read_fingerprint(driver) -> dict:
    raw = driver.execute_script("return document.getElementById('fp').textContent;")
    return json.loads(raw)


def _manual_baseline(chrome_exe: Path, driver_exe: Path, page: Path) -> dict:
    """Launch chrome.exe by hand and read the fingerprint through an attach."""
    port = _free_port()
    profile = Path(tempfile.mkdtemp(prefix="stealth_manual_profile_"))
    proc = subprocess.Popen(
        [
            str(chrome_exe),
            f"--user-data-dir={profile}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "about:blank",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    driver = None
    try:
        deadline = time.monotonic() + 20
        while True:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/json/version", timeout=0.5
                ) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                pass
            if time.monotonic() > deadline:
                raise TimeoutError("手动 Chrome 未就绪")
            time.sleep(0.2)

        options = ChromeOptions()
        options.debugger_address = f"127.0.0.1:{port}"
        driver = webdriver.Chrome(
            service=ChromeService(executable_path=str(driver_exe)), options=options
        )
        driver.get(page.as_uri())
        return _read_fingerprint(driver)
    finally:
        if driver is not None:
            try:
                driver.quit()
            except Exception:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            proc.kill()
        shutil.rmtree(profile, ignore_errors=True)


def _managed_fingerprint(
    chrome_exe: Path, driver_exe: Path, page: Path, *, extra_args: tuple[str, ...] = ()
) -> dict:
    """Launch through the project BrowserManager and read the fingerprint."""
    tmp_root = Path(tempfile.mkdtemp(prefix="stealth_managed_"))
    manager = None
    try:
        iso_paths = resolve_app_paths(runtime_dir=tmp_root / "runtime")
        iso_paths.ensure_runtime_dirs()
        manager = BrowserManager(paths=iso_paths)
        manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]
        driver = manager.start(BrowserConfig(extra_args=extra_args, profile_mode="isolated"))
        driver.get(page.as_uri())
        return _read_fingerprint(driver)
    finally:
        if manager is not None:
            try:
                manager.force_cleanup_dead()
            except Exception:
                pass
        shutil.rmtree(tmp_root, ignore_errors=True)


def main() -> None:
    paths = resolve_app_paths()
    setup_logging(paths, Settings())
    chrome_exe = paths.find_chrome_binary()
    driver_exe = paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe, "缺少内置 chrome/chromedriver"

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_stealth_baseline_"))
    try:
        page = tmp_root / "fingerprint.html"
        page.write_text(FINGERPRINT_HTML, encoding="utf-8")

        manual = _manual_baseline(chrome_exe, driver_exe, page)
        managed = _managed_fingerprint(chrome_exe, driver_exe, page)
        # --enable-automation forces navigator.webdriver = true, which is the
        # only way to exercise the injected fallback branch.
        fallback = _managed_fingerprint(
            chrome_exe, driver_exe, page, extra_args=("--enable-automation",)
        )

        print("manual baseline :", json.dumps(manual, ensure_ascii=False))
        print("managed browser :", json.dumps(managed, ensure_ascii=False))
        print("fallback branch :", json.dumps(fallback, ensure_ascii=False))

        # 1) The managed browser must expose exactly the manual fingerprint.
        for key in ("webdriver", "webdriver_descriptor", "languages", "language",
                    "plugins_length", "mime_types_length", "has_chrome"):
            assert managed.get(key) == manual.get(key), (
                f"受管浏览器与手动启动的 {key} 不一致: "
                f"managed={managed.get(key)!r} manual={manual.get(key)!r}"
            )

        # 2) The fallback branch must hide a natively-true webdriver with the
        #    very same descriptor shape a real Chrome exposes.
        assert fallback["webdriver"] == "false", (
            f"兜底分支未生效: webdriver={fallback['webdriver']!r}"
        )
        assert fallback["webdriver_descriptor"] == manual["webdriver_descriptor"], (
            "兜底分支的 webdriver 描述符与手动启动不一致: "
            f"fallback={fallback['webdriver_descriptor']!r} manual={manual['webdriver_descriptor']!r}"
        )

        print("OK: 受管浏览器指纹与手动启动基线一致，且兜底分支有效（零外网）")
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
