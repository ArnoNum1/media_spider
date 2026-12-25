"""One-shot JD comparison: tool-managed browser vs hand-launched Chrome.

WARNING: this script visits a REAL website (https://www.jd.com/). The project
discipline forbids real-site access during development, and the user asked to
be consulted before every browser run. It therefore refuses to run unless the
caller explicitly opts in:

    $env:MEDIA_SPIDER_ALLOW_REAL_SITE = "1"

Keep the run low frequency: one page load per browser, no reloads, no login
attempts, no credentials.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, r"D:\agent\antigravity\media_spider")

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from backend.app.browser.manager import BrowserConfig, BrowserManager
from backend.app.core.config import Settings
from backend.app.core.logging import setup_logging
from backend.app.core.paths import resolve_app_paths

TARGET = "https://www.jd.com/"
OUT = Path(tempfile.mkdtemp(prefix="jd_compare_"))

FINGERPRINT_JS = """
var d = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
return JSON.stringify({
  webdriver: navigator.webdriver === undefined ? 'undefined' : String(navigator.webdriver),
  webdriver_descriptor: d ? ('get' in d ? 'accessor' : 'data') : 'absent',
  languages: Array.from(navigator.languages || []),
  language: navigator.language,
  plugins_length: navigator.plugins ? navigator.plugins.length : 0,
  mime_types_length: navigator.mimeTypes ? navigator.mimeTypes.length : 0,
  has_chrome: Boolean(window.chrome),
  ua: navigator.userAgent,
  platform: navigator.platform,
  screen: [screen.width, screen.height, screen.availWidth, screen.availHeight],
  inner: [window.innerWidth, window.innerHeight],
  dpr: window.devicePixelRatio,
  cores: navigator.hardwareConcurrency,
  memory: navigator.deviceMemory,
  timezone: Intl.DateTimeFormat().resolvedOptions().timeZone,
  tz_offset: new Date().getTimezoneOffset(),
  touch: navigator.maxTouchPoints,
  webgl: (function () {
    try {
      var c = document.createElement('canvas').getContext('webgl');
      var e = c.getExtension('WEBGL_debug_renderer_info');
      return c.getParameter(e.UNMASKED_VENDOR_WEBGL) + ' | ' + c.getParameter(e.UNMASKED_RENDERER_WEBGL);
    } catch (err) { return 'n/a'; }
  })(),
  cookies: document.cookie.length,
  js_heap: performance.memory ? performance.memory.jsHeapSizeLimit : -1
});
"""

RISK_KEYWORDS = [
    "账号异常", "存在风险", "风险", "安全验证", "滑动验证", "验证码", "登录异常",
    "请输入验证码", "您的账号", "操作频繁", "受限", "禁止",
]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def capture(driver, label: str) -> dict:
    driver.get(TARGET)
    time.sleep(8)  # single settle window, no reloads

    fp = json.loads(driver.execute_script(FINGERPRINT_JS))
    body = driver.execute_script("return (document.body ? document.body.innerText : '').slice(0, 1500);")
    shot = OUT / f"{label}.png"
    driver.save_screenshot(str(shot))

    hits = [kw for kw in RISK_KEYWORDS if kw in body]
    logged_in = ("我的京东" in body) or ("你好" in body) or ("退出" in body)
    return {
        "label": label,
        "url": driver.current_url,
        "title": driver.title,
        "logged_in_hint": logged_in,
        "risk_keywords": hits,
        "body_head": body[:600],
        "screenshot": str(shot),
        "fingerprint": fp,
    }


def manual_run(chrome_exe: Path, driver_exe: Path) -> dict:
    """CONTROL: attach ChromeDriver without the stealth script.

    This is the negative control for the cdc_* footprint: the very same
    everyday profile, launched exactly like a double click, but with
    ChromeDriver attached and NO driver-footprint scrubbing. It is expected
    to be blocked - that is the whole point of the comparison.
    """
    port = free_port()
    proc = subprocess.Popen(
        [
            str(chrome_exe),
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
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/json/version", timeout=0.5
                ) as resp:
                    if resp.status == 200:
                        break
            except Exception:
                pass
            time.sleep(0.3)
        else:
            raise TimeoutError(
                "手动 Chrome 未就绪：可能是日常 Chrome 仍在运行（实例被接管），"
                "也可能 Chrome 拒绝在默认用户数据目录上开放调试端口。"
            )

        options = ChromeOptions()
        options.debugger_address = f"127.0.0.1:{port}"
        driver = webdriver.Chrome(
            service=ChromeService(executable_path=str(driver_exe)), options=options
        )
        return capture(driver, "control_attach_without_scrub")
    finally:
        if driver is not None:
            try:
                driver.execute_cdp_cmd("Browser.close", {})
                time.sleep(1.5)
            except Exception:
                pass
            try:
                driver.quit()
            except Exception:
                pass
        try:
            proc.terminate()
            proc.wait(timeout=5)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def tool_run(chrome_exe: Path, driver_exe: Path) -> dict:
    """Launch the tool-managed browser the same way the product does.

    The identity mode follows MEDIA_SPIDER_JD_MODE:
      shared   (default) - the everyday Chrome profile, i.e. the very account
                          and device the user already trusts,
      isolated          - a fresh JD profile with a new device identity.
    """
    mode = os.environ.get("MEDIA_SPIDER_JD_MODE", "shared").strip().lower()
    if mode not in {"shared", "isolated"}:
        mode = "shared"
    paths = resolve_app_paths()
    manager = BrowserManager(paths=paths)
    manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]
    driver = manager.start(
        BrowserConfig(
            platform_key="jd",
            allowed_domains=("jd.com",),
            profile_mode=mode,
        )
    )
    try:
        return capture(driver, f"tool_jd_profile_{mode}")
    finally:
        manager.close()


def main() -> None:
    from backend.app.browser.everyday import (
        find_everyday_chrome_pid,
        resolve_everyday_user_data_dir,
    )

    if os.environ.get("MEDIA_SPIDER_ALLOW_REAL_SITE", "").strip() not in {"1", "true", "yes", "on"}:
        raise SystemExit(
            "拒绝执行：该脚本会访问真实站点 https://www.jd.com/。"
            "请先获得用户同意，再设置 MEDIA_SPIDER_ALLOW_REAL_SITE=1。"
        )
    paths = resolve_app_paths()
    setup_logging(paths, Settings())
    chrome_exe = paths.find_chrome_binary()
    driver_exe = paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe

    everyday_dir = resolve_everyday_user_data_dir()
    if everyday_dir is not None:
        busy_pid = find_everyday_chrome_pid(chrome_exe, everyday_dir)
        if busy_pid is not None:
            raise SystemExit(
                f"日常 Chrome 正在运行（PID {busy_pid}），无法接管其调试端口。"
                "请完全退出日常 Chrome（含托盘）后再执行本脚本。"
            )

    # MEDIA_SPIDER_JD_RUNS: control | tool | both (default both)
    runs = os.environ.get("MEDIA_SPIDER_JD_RUNS", "both").strip().lower()
    if runs not in {"control", "tool", "both"}:
        runs = "both"

    results = []
    if runs in {"control", "both"}:
        results.append(manual_run(chrome_exe, driver_exe))
    if runs in {"tool", "both"}:
        results.append(tool_run(chrome_exe, driver_exe))

    report = OUT / "report.json"
    report.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    for item in results:
        print("=" * 70)
        print(item["label"])
        print("  url          :", item["url"])
        print("  title        :", item["title"])
        print("  logged_in    :", item["logged_in_hint"])
        print("  risk keywords:", item["risk_keywords"])
        print("  screenshot   :", item["screenshot"])
        print("  fingerprint  :", json.dumps(item["fingerprint"], ensure_ascii=False))
        print("  body head    :", item["body_head"][:300].replace("\n", " | "))
    print("=" * 70)
    print("report:", report)
    print("outdir:", OUT)


if __name__ == "__main__":
    main()
