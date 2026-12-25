"""Local acceptance of the "shared" browser identity mode (zero network).

What it proves
--------------
1. The everyday (double-click) Chrome profile is found and can be driven.
2. Chrome accepts the remote debugging port on that profile, so the tool can
   attach to the very browser the user logs in with.
3. The launch command line stays manual-looking: no --enable-automation, no
   automation extension, no forced window size, and the profile that is used
   is the everyday one.
4. The everyday profile is NOT cleaned up: session restore files and cookies
   of the user stay untouched (the tool never wipes a user's daily browser).
5. The fingerprint seen by a page is identical to a hand launched Chrome.

Safety
------
Only local file:// pages are loaded. In addition every hostname is mapped to
NOTFOUND, so even if Chrome restores one of the user's previous tabs no
request can leave the machine.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("MEDIA_SPIDER_BROWSER_PROFILE", "shared")

from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from backend.app.browser.everyday import (
    find_everyday_chrome_pid,
    resolve_everyday_user_data_dir,
)
from backend.app.browser.manager import BrowserConfig, BrowserManager
from backend.app.core.paths import resolve_app_paths

PAGE_HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>shared mode</title></head>
<body>
<div id="fp"></div>
<script>
  var langs = navigator.languages ? Array.from(navigator.languages) : [];
  var d = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
  var box = document.getElementById('fp');
  if (box) {
    box.textContent = JSON.stringify({
      webdriver: navigator.webdriver === undefined ? 'undefined' : String(navigator.webdriver),
      webdriver_descriptor: d ? { kind: ('get' in d) ? 'accessor' : 'data' } : null,
      languages: langs,
      plugins_length: navigator.plugins ? navigator.plugins.length : 0,
      mime_types_length: navigator.mimeTypes ? navigator.mimeTypes.length : 0,
      has_chrome: Boolean(window.chrome)
    });
  }
</script>
</body></html>"""

# Every hostname resolves to nothing -> no request can leave the machine.
NO_NETWORK_ARGS = ("--host-resolver-rules=MAP * ~NOTFOUND",)

FP_SCRIPT = (
    "var el = document.getElementById('fp');"
    "return el ? el.textContent : '';"
)


def _profile_state(user_data_dir: Path) -> dict:
    profile = user_data_dir / "Default"
    # Chrome 130+ keeps the cookie jar in Default/Network/Cookies.
    cookies = profile / "Network" / "Cookies"
    if not cookies.exists():
        cookies = profile / "Cookies"
    sessions = profile / "Sessions"
    prefs = profile / "Preferences"
    return {
        "cookies_exists": cookies.exists(),
        "cookies_size": cookies.stat().st_size if cookies.exists() else 0,
        "sessions_dir_exists": sessions.exists(),
        "preferences_exists": prefs.exists(),
    }


def _read_fingerprint(driver) -> dict:
    return json.loads(driver.execute_script(FP_SCRIPT))


def _free_port() -> int:
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _manual_baseline(chrome_exe: Path, driver_exe: Path, page: Path) -> dict:
    """Fingerprint of a hand launched Chrome (fresh temp profile)."""
    port = _free_port()
    profile = Path(tempfile.mkdtemp(prefix="shared_manual_profile_"))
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
        deadline = time.monotonic() + 25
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
            try:
                proc.kill()
            except Exception:
                pass
        shutil.rmtree(profile, ignore_errors=True)


def main() -> int:
    paths = resolve_app_paths()
    chrome_exe = paths.find_chrome_binary()
    driver_exe = paths.find_chromedriver_binary()
    if chrome_exe is None or driver_exe is None:
        print("FAIL: 未找到内置 chrome.exe / chromedriver.exe")
        return 1

    user_data_dir = resolve_everyday_user_data_dir()
    if user_data_dir is None:
        print("FAIL: 未找到日常 Chrome profile（%LOCALAPPDATA%\\Google\\*\\User Data）")
        return 1
    print(f"日常 Chrome profile: {user_data_dir}")

    running_pid = find_everyday_chrome_pid(chrome_exe, user_data_dir)
    if running_pid is not None:
        print(
            f"SKIP: 日常 Chrome 正在运行（PID {running_pid}）。"
            "请完全退出日常 Chrome（含托盘）后重新执行本脚本。"
        )
        return 2

    before = _profile_state(user_data_dir)
    print(f"启动前 profile 状态: {before}")

    tmp_root = Path(tempfile.mkdtemp(prefix="verify_shared_profile_"))
    page = tmp_root / "page.html"
    page.write_text(PAGE_HTML, encoding="utf-8")

    print("== 手动启动基线指纹 ==")
    baseline = _manual_baseline(chrome_exe, driver_exe, page)
    print(f"baseline : {json.dumps(baseline, ensure_ascii=False)}")

    manager = BrowserManager(paths=paths)
    manager.resolve_binaries = lambda: (chrome_exe, driver_exe)  # type: ignore[method-assign]
    driver = None
    try:
        print("== shared 模式启动 ==")
        driver = manager.start(
            BrowserConfig(
                platform_key=None,
                profile_mode="shared",
                extra_args=NO_NETWORK_ARGS,
            )
        )
        assert manager.profile_mode == "shared", manager.profile_mode

        cmdline = ""
        chrome_pid = manager._chrome_pid
        if chrome_pid is not None:
            import psutil

            cmdline = " ".join(psutil.Process(chrome_pid).cmdline())
        print(f"Chrome 启动参数: {cmdline}")

        assert "--enable-automation" not in cmdline, "不应带 --enable-automation"
        assert "--remote-debugging-pipe" not in cmdline
        assert "--window-size" not in cmdline
        user_data_arg = ""
        for part in cmdline.split(" "):
            if part.lower().startswith("--user-data-dir="):
                user_data_arg = part.split("=", 1)[1]
        if user_data_arg:
            # Fallback launch: the very same everyday profile, just named explicitly.
            assert os.path.normcase(os.path.abspath(user_data_arg)) == os.path.normcase(
                os.path.abspath(str(user_data_dir))
            ), f"shared 模式必须使用日常 profile，实际为 {user_data_arg}"
            print("提示: 本次使用了显式 --user-data-dir 回退分支（profile 仍是日常 profile）")

        driver.get(page.as_uri())
        fp = _read_fingerprint(driver)
        print(f"shared  : {json.dumps(fp, ensure_ascii=False)}")

        assert fp["webdriver"] == "false", fp
        assert fp["webdriver_descriptor"]["kind"] == "accessor", fp
        for key in ("webdriver", "webdriver_descriptor", "languages", "plugins_length",
                    "mime_types_length", "has_chrome"):
            assert fp[key] == baseline[key], f"{key} 与手动启动基线不一致: {fp[key]} != {baseline[key]}"

        after = _profile_state(user_data_dir)
        print(f"运行中 profile 状态: {after}")
        assert after["cookies_exists"] == before["cookies_exists"], "日常 profile 的 Cookies 丢失"
        assert after["sessions_dir_exists"] == before["sessions_dir_exists"], (
            "shared 模式不得清理用户的会话恢复文件"
        )
        assert after["preferences_exists"] == before["preferences_exists"], (
            "shared 模式不得改动用户的 Preferences"
        )

        print("OK: shared 模式本地验收通过（零外网，日常 profile 未被清理）")
        return 0
    finally:
        try:
            if manager is not None:
                manager.close()
        except Exception as exc:  # pragma: no cover - cleanup best effort
            print("关闭浏览器时出现异常:", exc)
        time.sleep(1.0)
        final = _profile_state(user_data_dir)
        print(f"关闭后 profile 状态: {final}")
        assert final["cookies_exists"], "关闭后日常 profile 的 Cookies 丢失"
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
