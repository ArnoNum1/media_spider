"""LOCAL ONLY: can ChromeDriver talk to Chrome over a pipe instead of a TCP port?

A site can probe 127.0.0.1:<port> from JavaScript, so an open DevTools port
is one of the few remaining automation giveaways. This script checks whether
ChromeDriver's --remote-debugging-pipe mode removes the listening socket
while keeping the fingerprint identical to a hand-launched Chrome.

Only a local file:// fixture is loaded - no website is contacted.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, r"D:\agent\antigravity\media_spider")

import psutil
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from backend.app.browser.stealth import STEALTH_INIT_SCRIPT
from backend.app.core.paths import resolve_app_paths

FIXTURE = """<!doctype html><html><head><meta charset="UTF-8"><title>local</title></head>
<body><pre id="fp"></pre>
<script>
var d = Object.getOwnPropertyDescriptor(Navigator.prototype, 'webdriver');
document.getElementById('fp').textContent = JSON.stringify({
  webdriver: navigator.webdriver === undefined ? 'undefined' : String(navigator.webdriver),
  webdriver_descriptor: d ? ('get' in d ? 'accessor' : 'data') : 'absent',
  languages: Array.from(navigator.languages || []),
  plugins_length: navigator.plugins ? navigator.plugins.length : 0,
  mime_types_length: navigator.mimeTypes ? navigator.mimeTypes.length : 0,
  has_chrome: Boolean(window.chrome)
});
</script></body></html>"""


def chrome_processes(marker: str) -> list[tuple[int, str]]:
    out = []
    for proc in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            cmdline = " ".join(proc.info.get("cmdline") or [])
            if "chrome" in name and marker.lower() in cmdline.lower():
                out.append((int(proc.info["pid"]), cmdline))
        except (psutil.Error, OSError):
            continue
    return out


def listening_ports(pids: set[int]) -> list[str]:
    found = []
    try:
        conns = psutil.net_connections(kind="inet")
    except (psutil.Error, OSError):
        return found
    for conn in conns:
        if conn.status == psutil.CONN_LISTEN and conn.pid in pids:
            found.append(f"{conn.laddr.ip}:{conn.laddr.port}")
    return found


def main() -> None:
    paths = resolve_app_paths()
    chrome_exe = paths.find_chrome_binary()
    driver_exe = paths.find_chromedriver_binary()
    assert chrome_exe and driver_exe

    tmp_root = Path(tempfile.mkdtemp(prefix="pipe_mode_"))
    profile = tmp_root / "profile"
    profile.mkdir(parents=True, exist_ok=True)
    page = tmp_root / "fp.html"
    page.write_text(FIXTURE, encoding="utf-8")

    options = ChromeOptions()
    options.binary_location = str(chrome_exe)
    options.page_load_strategy = "normal"
    options.add_argument(f"--user-data-dir={profile}")
    options.add_argument("--disable-blink-features=AutomationControlled")
    options.add_argument("--no-first-run")
    options.add_argument("--no-default-browser-check")
    options.add_argument("--no-default-apps")
    options.add_argument("--disable-session-crashed-bubble")
    options.add_experimental_option("excludeSwitches", ["enable-automation", "enable-logging"])
    options.add_experimental_option("useAutomationExtension", False)

    service = ChromeService(
        executable_path=str(driver_exe),
        service_args=["--remote-debugging-pipe"],
    )
    driver = webdriver.Chrome(service=service, options=options)
    try:
        driver.execute_cdp_cmd(
            "Page.addScriptToEvaluateOnNewDocument", {"source": STEALTH_INIT_SCRIPT}
        )
        driver.get(page.as_uri())

        procs = chrome_processes(str(profile))
        pids = {pid for pid, _ in procs}
        ports = listening_ports(pids)
        browser_cmd = next((cmd for _, cmd in procs if "--type=" not in cmd), "")
        print("browser command line:")
        print("  ", browser_cmd[:400])
        print()
        print("has --remote-debugging-port :", "--remote-debugging-port" in browser_cmd)
        print("has --remote-debugging-pipe  :", "--remote-debugging-pipe" in browser_cmd)
        print("listening sockets by chrome  :", ports if ports else "NONE")
        print()
        fp = json.loads(
            driver.execute_script("return document.getElementById('fp').textContent;")
        )
        print("fingerprint:", json.dumps(fp, ensure_ascii=False))
        print()
        print("VERDICT: pipe_mode =", bool(ports) is False,
              "| fingerprint_clean =", fp["webdriver"] == "false"
              and fp["webdriver_descriptor"] == "accessor"
              and fp["plugins_length"] == 5
              and fp["mime_types_length"] == 2)
    finally:
        try:
            driver.quit()
        except Exception:
            pass
        shutil.rmtree(tmp_root, ignore_errors=True)


if __name__ == "__main__":
    main()
