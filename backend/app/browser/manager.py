"""Single-instance headed Chrome manager backed by bundled Chrome & ChromeDriver.

Launch model (2026-12-10 revision)
-----------------------------------
The browser is started **by us** - plain chrome.exe with a manual-style
command line - and ChromeDriver only *attaches* to it through the DevTools
endpoint. A chromedriver-launched Chrome carries automation switches (the
"controlled by automated test software" infobar, the automation extension and
its own command line); a hand-launched Chrome carries none of them, which is
exactly what risk engines look for. The bundled chrome.exe is the very same
binary the user double-clicks, so the launch looks identical apart from
--user-data-dir and --remote-debugging-port.

Identity modes
--------------
"shared" (default)
    Drive the *everyday* Chrome profile - the one the user logs in with.
    The site sees the very same account and the very same device identity
    (cookie jar, local state, profile history), so a session that works in
    the everyday browser also works here. The everyday Chrome has to be
    closed while the tool drives it.

"isolated"
    Drive a dedicated profile per platform (profiles/chrome_user_data/<platform>)
    with its own cookie snapshot (profiles/cookies/<platform>.json) and
    domain-filtered cookie restore. Each platform then presents an
    independent device identity to the site - but that identity is new, so a
    site may greet it with an "account abnormal" challenge.

The mode is selected with the MEDIA_SPIDER_BROWSER_PROFILE environment
variable ("shared" or "isolated").
"""

from __future__ import annotations

import json
import os
import random
import socket
import subprocess
import threading
import time
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil
from selenium import webdriver
from selenium.webdriver.chrome.options import Options as ChromeOptions
from selenium.webdriver.chrome.service import Service as ChromeService

from backend.app.browser.cookie_store import (
    restore_cookies_to_driver,
    save_cookies_from_driver,
)
from backend.app.browser.everyday import (
    find_chrome_pid_by_debug_port,
    find_everyday_chrome_pid,
    iter_chrome_browser_processes,
    resolve_everyday_user_data_dir,
)
from backend.app.browser.exceptions import (
    BrowserAlreadyRunningError,
    BrowserBinaryNotFoundError,
    BrowserClosedError,
    BrowserError,
    BrowserProfileInUseError,
    HeadlessNotSupportedError,
)
from backend.app.browser.session_cleaner import cleanup_session_restore_files
from backend.app.browser.stealth import (
    STEALTH_SCRIPT_VERSION,
    apply_stealth,
    reset_prepared_targets,
)
from backend.app.core.logging import get_logger
from backend.app.core.paths import AppPaths, resolve_app_paths

logger = get_logger("browser.manager")

# Background keep-alive flags prevent Chrome throttling/disconnect on lock screen or occlusion.
KEEP_ALIVE_ARGS: tuple[str, ...] = (
    "--disable-background-timer-throttling",
    "--disable-backgrounding-occluded-windows",
    "--disable-renderer-backgrounding",
    "--disable-features=CalculateNativeWinOcclusion,IntensiveWakeUpThrottling",
    "--disable-hang-monitor",
    "--disable-ipc-flooding-protection",
    "--disable-dev-shm-usage",
    "--disable-popup-blocking",
)

# Flags that keep the launch indistinguishable from a hand-launched browser.
# Note: no --enable-automation, no automation extension, no --window-size.
LAUNCH_HYGIENE_ARGS: tuple[str, ...] = (
    "--disable-blink-features=AutomationControlled",
    "--no-first-run",
    "--no-default-browser-check",
    "--no-default-apps",
    "--disable-session-crashed-bubble",
)

DEVTOOLS_PORT_FILE = "devtools_port"
DEFAULT_DEVTOOLS_PORT = 9222

# Loopback DevTools probes must never go through a system/env HTTP proxy: a proxy
# configured on the user's machine could otherwise turn "browser alive" into
# "browser closed" (or time out behind the proxy).
_NO_PROXY_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_PROBE_WARN_INTERVAL_SECONDS = 10.0

PROFILE_MODE_SHARED = "shared"
PROFILE_MODE_ISOLATED = "isolated"
VALID_PROFILE_MODES: tuple[str, ...] = (PROFILE_MODE_SHARED, PROFILE_MODE_ISOLATED)

ENV_PROFILE_MODE = "MEDIA_SPIDER_BROWSER_PROFILE"


def default_profile_mode() -> str:
    """Resolve the configured browser identity mode (shared by default)."""
    mode = os.environ.get(ENV_PROFILE_MODE, PROFILE_MODE_SHARED).strip().lower()
    return mode if mode in VALID_PROFILE_MODES else PROFILE_MODE_SHARED


@dataclass(frozen=True)
class BrowserConfig:
    """Configuration for the managed single-instance headed Chrome browser."""

    headless: bool = False
    page_load_timeout: float = 30.0
    script_timeout: float = 15.0
    webdriver_http_timeout: float = 35.0
    cdp_probe_timeout: float = 0.5
    # A single slow/failed CDP probe must not be read as "browser closed": the task
    # loop probes every 0.2s, so one transient stall (busy machine / screen switch)
    # would otherwise abort a long collection. Retry before deciding.
    cdp_probe_retries: int = 2
    cdp_probe_retry_interval: float = 0.1
    profile_name: str = "Default"
    # Platform scope: decides which browser profile and cookie snapshot are used.
    platform_key: str | None = None
    # Browser identity mode:
    #   "shared"   - use the everyday Chrome profile (the one the user logs in
    #               with). The site sees the very same account and device, so
    #               a normal session looks normal. Requires the everyday
    #               Chrome to be closed while the tool drives it.
    #   "isolated" - use a dedicated profile per platform (fresh device
    #               identity, no cookies carried over).
    profile_mode: str = field(default_factory=default_profile_mode)
    # Cookie domains belonging to this platform (empty = no domain filter).
    allowed_domains: tuple[str, ...] = ()
    # DevTools port for the manual launch (None = auto pick + remember).
    debug_port: int | None = None
    extra_args: tuple[str, ...] = field(default_factory=tuple)

    @property
    def is_shared(self) -> bool:
        """True when the everyday (user-owned) Chrome profile is used."""
        return str(self.profile_mode or "").strip().lower() == PROFILE_MODE_SHARED

    def validate(self) -> None:
        if self.headless:
            raise HeadlessNotSupportedError("本工具仅支持有头模式，禁止启用 headless")
        mode = str(self.profile_mode or "").strip().lower()
        if mode not in VALID_PROFILE_MODES:
            raise BrowserError(
                f"未知的浏览器身份模式 {self.profile_mode!r}，"
                f"可选值：{' / '.join(VALID_PROFILE_MODES)}"
            )
        for arg in self.extra_args:
            normalized = arg.strip().lower()
            if normalized.startswith("--headless"):
                raise HeadlessNotSupportedError(
                    f"检测到非法无头参数 {arg!r}：本工具仅支持有头模式"
                )


def _find_free_port(preferred: int | None = None) -> int:
    """Return a free localhost TCP port.

    A random high port is preferred over the well-known 9222: detection
    scripts probe the common debugging ports first, so a random port in the
    ephemeral range is much harder to guess (the page-side blinding in
    stealth.py covers the remaining case).
    """
    candidates: list[int] = []
    if preferred is not None and preferred > 0:
        candidates.append(int(preferred))
    candidates.extend(random.sample(range(49152, 65535), 40))
    for candidate in candidates:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            try:
                sock.bind(("127.0.0.1", candidate))
                return int(sock.getsockname()[1])
            except OSError:
                continue
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _CrossProcessLock:
    """Best-effort OS file lock ensuring only one process launches Chrome on the shared profile."""

    def __init__(self, lock_path: Path) -> None:
        self.lock_path = lock_path
        self._fp: Any = None

    def acquire(self) -> bool:
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = self.lock_path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            fp.seek(0)
            fp.truncate()
            fp.write(f"{os.getpid()}\n".encode("ascii"))
            fp.flush()
            self._fp = fp
            return True
        except OSError:
            fp.close()
            return False

    def release(self) -> None:
        fp = self._fp
        self._fp = None
        if fp is None:
            return
        try:
            if os.name == "nt":
                import msvcrt

                fp.seek(0)
                msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                fp.close()
            except OSError:
                pass


class BrowserManager:
    """Manages a single shared headed Chrome instance with fast crash/close detection."""

    def __init__(
        self,
        paths: AppPaths | None = None,
        config: BrowserConfig | None = None,
    ) -> None:
        self.paths = paths or resolve_app_paths()
        self.config = config or BrowserConfig()
        self.config.validate()

        self._lock = threading.RLock()
        self._proc_lock = _CrossProcessLock(self.paths.browser_lock_path)
        self._driver: webdriver.Chrome | None = None
        self._service: ChromeService | None = None
        self._chromedriver_pid: int | None = None
        self._chrome_pid: int | None = None
        self._chrome_proc: subprocess.Popen[bytes] | None = None
        self._debugger_address: str | None = None
        self._debug_port: int | None = None
        self._owns_chrome_process = False
        self._active_profile_dir: Path | None = self.paths.chrome_user_data_dir
        self._active_cookie_path: Path = self.paths.session_cookies_path
        self._active_domains: tuple[str, ...] = ()
        self._shared_mode = self.config.is_shared
        self._last_probe_warn_at: float = 0.0
        self._dead_reason: str | None = None

    @property
    def driver(self) -> webdriver.Chrome | None:
        with self._lock:
            return self._driver

    @property
    def profile_mode(self) -> str:
        """Identity mode of the current session."""
        return PROFILE_MODE_SHARED if self._shared_mode else PROFILE_MODE_ISOLATED

    # ------------------------------------------------------------------
    # Launch configuration
    # ------------------------------------------------------------------
    def build_launch_args(
        self,
        chrome_binary: Path,
        profile_dir: Path | None,
        port: int,
        config: BrowserConfig,
        include_profile_directory: bool = True,
    ) -> list[str]:
        """Build the manual-style chrome.exe command line.

        Deliberately free of --enable-automation, automation extensions and a
        forced --window-size, so the running browser looks like a hand-launched
        one. Only --user-data-dir (when an isolated profile is used) and
        --remote-debugging-port are added.
        """
        args = [str(chrome_binary)]
        if profile_dir is not None:
            args.append(f"--user-data-dir={profile_dir}")
            if include_profile_directory:
                args.append(f"--profile-directory={config.profile_name}")
        args.append(f"--remote-debugging-port={port}")
        for arg in LAUNCH_HYGIENE_ARGS:
            args.append(arg)
        for arg in KEEP_ALIVE_ARGS:
            args.append(arg)
        for arg in config.extra_args:
            args.append(arg)
        args.append("about:blank")
        return args

    def build_options(
        self,
        config: BrowserConfig,
        debugger_address: str,
    ) -> ChromeOptions:
        """Build attach-only ChromeOptions (Chrome itself is launched by us)."""
        options = ChromeOptions()
        options.debugger_address = debugger_address
        options.page_load_strategy = "normal"
        # NOTE: excludeSwitches / useAutomationExtension are rejected by
        # ChromeDriver when it attaches to an existing browser (they only make
        # sense when ChromeDriver launches Chrome itself). Since Chrome is
        # launched by us, they are not needed at all.
        return options

    def resolve_binaries(self) -> tuple[Path, Path]:
        """Resolve bundled chrome.exe and chromedriver.exe from portable chrome/ directory."""
        chrome_exe = self.paths.find_chrome_binary()
        driver_exe = self.paths.find_chromedriver_binary()

        missing: list[str] = []
        if chrome_exe is None:
            missing.append("chrome.exe")
        if driver_exe is None:
            missing.append("chromedriver.exe")

        if missing:
            raise BrowserBinaryNotFoundError(
                f"未在内置目录 '{self.paths.relative_label(self.paths.chrome_dir)}' 中找到 "
                f"{', '.join(missing)}。请将便携版 Chrome 与匹配版本的 ChromeDriver 放置于程序同级 chrome/ 目录，"
                "或运行 scripts/download_chrome.py 自动准备。"
            )
        assert chrome_exe is not None and driver_exe is not None
        return chrome_exe, driver_exe

    # ------------------------------------------------------------------
    # DevTools helpers
    # ------------------------------------------------------------------
    def _devtools_version(self, address: str) -> str | None:
        try:
            with _NO_PROXY_OPENER.open(
                f"http://{address}/json/version", timeout=1.0
            ) as resp:
                if resp.status != 200:
                    return None
                return resp.read().decode("utf-8", errors="ignore")
        except Exception:
            return None

    def _wait_for_devtools(self, address: str, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self._devtools_version(address) is not None:
                return
            time.sleep(0.2)
        raise BrowserClosedError(
            f"内置 Chrome 未能在 {timeout:.0f} 秒内开放调试端口（{address}）"
        )

    def _port_file_for(self, profile_dir: Path | None, shared_mode: bool) -> Path:
        """Location of the remembered DevTools port.

        In shared mode the profile directory belongs to the user, so the port
        is remembered inside our own profiles directory instead.
        """
        if shared_mode or profile_dir is None:
            return self.paths.profiles_dir / DEVTOOLS_PORT_FILE
        return profile_dir / DEVTOOLS_PORT_FILE

    def _resolve_debug_port(
        self,
        config: BrowserConfig,
        profile_dir: Path | None,
        shared_mode: bool,
        chrome_exe: Path,
    ) -> int:
        """Pick (and remember) the DevTools port of this browser profile.

        A remembered port is only reused when it really belongs to a Chrome
        that runs with this profile - a stale file must never make us attach
        to some unrelated browser or service.
        """
        if config.debug_port:
            return int(config.debug_port)
        port_file = self._port_file_for(profile_dir, shared_mode)
        if port_file.is_file():
            try:
                value = int(port_file.read_text(encoding="utf-8").strip())
            except (OSError, ValueError):
                value = 0
            if 1024 < value < 65536:
                address = f"127.0.0.1:{value}"
                owner = find_chrome_pid_by_debug_port(value, chrome_exe)
                if self._devtools_version(address) is not None and owner is not None:
                    return value
                logger.info(
                    "profile 记录的调试端口 %s 不可用或不属于本 profile，重新分配", value
                )
        port = _find_free_port()
        try:
            port_file.parent.mkdir(parents=True, exist_ok=True)
            port_file.write_text(str(port), encoding="utf-8")
        except OSError:
            pass
        logger.info("已为本 profile 分配随机调试端口 %s（避免使用易被探测的 9222）", port)
        return port

    def _find_chrome_pid_by_profile(self, profile_dir: Path) -> int | None:
        """Locate a running chrome.exe that uses the given user-data-dir."""
        target = str(profile_dir).lower()
        for pid, cmdline in iter_chrome_browser_processes():
            if any(target in str(part).lower() for part in cmdline):
                return pid
        return None

    def manual_launch_hint(self, chrome_exe: Path, profile_dir: Path | None, port: int) -> str:
        """Command line a user can run by hand to start a Chrome we can attach to."""
        if profile_dir is None:
            return f'"{chrome_exe}" --remote-debugging-port={port}'
        return (
            f'"{chrome_exe}" --user-data-dir="{profile_dir}" '
            f"--remote-debugging-port={port}"
        )

    def _ensure_chrome_running(
        self,
        chrome_exe: Path,
        profile_dir: Path | None,
        port: int,
        config: BrowserConfig,
        shared_mode: bool,
    ) -> str:
        """Start chrome.exe ourselves (or reuse a running one) and return its DevTools address."""
        address = f"127.0.0.1:{port}"
        devtools_alive = self._devtools_version(address) is not None
        owner_pid = find_chrome_pid_by_debug_port(port, chrome_exe) if devtools_alive else None

        if devtools_alive and owner_pid is not None:
            logger.info(
                "检测到同一 profile 的 Chrome 已在运行，接管现有实例 | address=%s profile=%s",
                address,
                self.paths.relative_label(profile_dir) if profile_dir else "日常 profile",
            )
            self._chrome_proc = None
            self._chrome_pid = owner_pid
            self._owns_chrome_process = False
            return address

        if shared_mode:
            everyday_dir = resolve_everyday_user_data_dir()
            running_pid = find_everyday_chrome_pid(chrome_exe, everyday_dir)
            if running_pid is not None:
                raise BrowserProfileInUseError(
                    "日常使用的 Chrome 正在运行（PID "
                    f"{running_pid}），无法在其上开启调试端口。"
                    "请完全退出日常 Chrome（含托盘图标）后重试；"
                    f"若希望使用独立 profile，请设置环境变量 {ENV_PROFILE_MODE}=isolated。"
                )
        else:
            running_pid = (
                self._find_chrome_pid_by_profile(profile_dir)
                if profile_dir is not None
                else None
            )
            if running_pid is not None:
                raise BrowserError(
                    "该 profile 已被一个未开启调试端口的 Chrome 占用，无法接管。"
                    "请关闭该窗口后重试，或用下面的命令手动启动（工具会自动接管）："
                    f" {self.manual_launch_hint(chrome_exe, profile_dir, port)}"
                )

        if devtools_alive:
            # The port belongs to something else - never attach to it.
            port = _find_free_port()
            address = f"127.0.0.1:{port}"

        self._launch_chrome(chrome_exe, profile_dir, port, config, shared_mode)
        return address

    def _launch_chrome(
        self,
        chrome_exe: Path,
        profile_dir: Path | None,
        port: int,
        config: BrowserConfig,
        shared_mode: bool,
    ) -> None:
        """Launch chrome.exe in a manual style and wait for its DevTools port.

        In shared mode the launch is a pure double-click emulation: no
        --user-data-dir at all, so Chrome uses its own default (everyday)
        profile. Some Chrome builds only honour the remote debugging switches
        when a user data directory is given explicitly, therefore a second
        attempt with an explicit --user-data-dir pointing at the very same
        everyday profile is made when the first attempt fails.
        """
        everyday_dir = resolve_everyday_user_data_dir() if shared_mode else None
        attempts: list[Path | None] = []
        if shared_mode:
            attempts.append(None)
            if everyday_dir is not None:
                attempts.append(everyday_dir)
        else:
            attempts.append(profile_dir)

        last_error: Exception | None = None
        for index, attempt_dir in enumerate(attempts):
            args = self.build_launch_args(
                chrome_exe,
                attempt_dir,
                port,
                config,
                include_profile_directory=not shared_mode,
            )
            logger.info(
                "正在启动内置有头 Chrome（手动启动模式）| chrome=%s profile=%s port=%s stealth=%s mode=%s",
                chrome_exe.name,
                self.paths.relative_label(attempt_dir) if attempt_dir else "日常 profile",
                port,
                STEALTH_SCRIPT_VERSION,
                PROFILE_MODE_SHARED if shared_mode else PROFILE_MODE_ISOLATED,
            )
            creation_flags = (
                getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            )
            self._chrome_proc = subprocess.Popen(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
            address = f"127.0.0.1:{port}"
            try:
                self._wait_for_devtools(address, timeout=15.0)
            except BrowserClosedError as exc:
                last_error = exc
                self._terminate_launched_chrome()
                if index + 1 < len(attempts):
                    logger.warning(
                        "Chrome 未开放调试端口（%s），改用显式 --user-data-dir 重试一次", exc
                    )
                    continue
                raise BrowserError(
                    "内置 Chrome 未能开放调试端口，无法接管。"
                    "自 Chrome 136 起，默认用户数据目录可能不再接受远程调试参数；"
                    "可尝试显式指定用户数据目录，或改用独立 profile："
                    f"设置环境变量 {ENV_PROFILE_MODE}=isolated。"
                ) from exc
            self._chrome_pid = self._chrome_proc.pid
            self._owns_chrome_process = True
            return

        raise BrowserError(f"内置 Chrome 启动失败: {last_error}")

    def _terminate_launched_chrome(self) -> None:
        """Kill a Chrome we just launched but could not attach to."""
        proc = self._chrome_proc
        pid = self._chrome_proc.pid if proc is not None else None
        self._chrome_proc = None
        self._owns_chrome_process = False
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
            except OSError:
                pass
        if pid is not None:
            self._terminate_process_tree(pid)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------
    def start(self, config: BrowserConfig | None = None) -> webdriver.Chrome:
        """Launch the single managed Chrome instance with clean blank start & CDP stealth."""
        effective_config = config or self.config
        effective_config.validate()
        shared_mode = effective_config.is_shared

        with self._lock:
            if self._driver is not None:
                if self.is_alive():
                    raise BrowserAlreadyRunningError(
                        "同一时刻只允许启动一个浏览器实例，请先关闭当前浏览器后再启动。"
                    )
                logger.info("检测到上一次浏览器已被手动关闭，正在自动回收残留状态...")
                self.force_cleanup_dead()

            self.paths.ensure_runtime_dirs()
            if not self._proc_lock.acquire():
                raise BrowserAlreadyRunningError(
                    "共享浏览器用户数据目录正被另一个进程占用，同一时刻只允许运行一个浏览器实例。"
                )

            platform_key = effective_config.platform_key
            cookie_path = self.paths.platform_session_cookies_path(platform_key)
            if shared_mode:
                # The everyday profile keeps its own cookies; our snapshot is a
                # separate backup so it never leaks into an isolated profile.
                cookie_path = self.paths.platform_shared_session_cookies_path(platform_key)
            cookie_path.parent.mkdir(parents=True, exist_ok=True)

            profile_dir: Path | None
            if shared_mode:
                profile_dir = resolve_everyday_user_data_dir()
                logger.info(
                    "浏览器身份模式=shared（使用日常 Chrome profile）| profile=%s cookie=%s",
                    self.paths.relative_label(profile_dir) if profile_dir else "Chrome 默认目录",
                    self.paths.relative_label(cookie_path),
                )
            else:
                profile_dir = self.paths.platform_chrome_user_data_dir(platform_key)
                profile_existed = profile_dir.exists()
                profile_dir.mkdir(parents=True, exist_ok=True)
                if platform_key and not profile_existed:
                    logger.info(
                        "已为平台 %s 创建独立浏览器 profile | dir=%s"
                        "（首次使用请在该浏览器窗口内完成一次登录，登录态只属于本平台）",
                        platform_key,
                        self.paths.relative_label(profile_dir),
                    )
                logger.info(
                    "浏览器身份模式=isolated（平台独立 profile）| profile=%s cookie=%s",
                    self.paths.relative_label(profile_dir),
                    self.paths.relative_label(cookie_path),
                )

            self._active_profile_dir = profile_dir
            self._active_cookie_path = cookie_path
            self._active_domains = tuple(effective_config.allowed_domains or ())
            self._shared_mode = shared_mode

            try:
                chrome_exe, driver_exe = self.resolve_binaries()

                if shared_mode:
                    # The everyday profile belongs to the user: never touch the
                    # session restore files or its Preferences.
                    pass
                else:
                    cleanup_session_restore_files(
                        profile_dir,
                        profile_name=effective_config.profile_name,
                    )

                port = self._resolve_debug_port(
                    effective_config, profile_dir, shared_mode, chrome_exe
                )
                self._debug_port = port
                address = self._ensure_chrome_running(
                    chrome_exe, profile_dir, port, effective_config, shared_mode
                )
                self._debugger_address = address

                options = self.build_options(effective_config, address)
                service_kwargs: dict[str, Any] = {"executable_path": str(driver_exe)}
                if os.name == "nt":
                    # Prevent chromedriver.exe from flashing or popping up a black console window.
                    service_kwargs["creation_flags"] = getattr(
                        subprocess, "CREATE_NO_WINDOW", 0x08000000
                    )
                service = ChromeService(**service_kwargs)
                http_timeout = max(
                    effective_config.webdriver_http_timeout,
                    effective_config.page_load_timeout + 5.0,
                )

                driver = webdriver.Chrome(service=service, options=options)
                if hasattr(driver.command_executor, "set_timeout"):
                    driver.command_executor.set_timeout(http_timeout)
                driver.set_page_load_timeout(effective_config.page_load_timeout)
                driver.set_script_timeout(effective_config.script_timeout)

                self._driver = driver
                self._service = service
                self._chromedriver_pid = service.process.pid if service.process else None
                if self._chrome_pid is None:
                    if shared_mode:
                        self._chrome_pid = find_everyday_chrome_pid(
                            chrome_exe, resolve_everyday_user_data_dir()
                        )
                    else:
                        self._chrome_pid = self._find_chrome_pid_by_profile(profile_dir)

                # Inject stealth script for every new document before any page script runs
                # and remove the driver markers ChromeDriver injects into each target.
                reset_prepared_targets()
                apply_stealth(driver)

                # Restore session cookies (e.g. Taobao cookie2/_tb_token_) that Chrome purges on exit.
                restore_cookies_to_driver(
                    driver,
                    cookie_path,
                    self._active_domains or None,
                    overwrite_existing_session=not shared_mode,
                )

                # Guarantee clean blank initial page.
                driver.get("about:blank")

                logger.info(
                    "浏览器启动完成 | chromedriver_pid=%s chrome_pid=%s debugger=%s mode=%s",
                    self._chromedriver_pid,
                    self._chrome_pid,
                    self._debugger_address,
                    self.profile_mode,
                )
                return driver
            except Exception:
                self.force_cleanup_dead()
                raise

    @staticmethod
    def _extract_debugger_address(driver: webdriver.Chrome) -> str | None:
        caps = getattr(driver, "capabilities", None) or {}
        chrome_opts = caps.get("goog:chromeOptions") or {}
        addr = chrome_opts.get("debuggerAddress")
        if not addr:
            return None
        normalized = str(addr).strip()
        # Avoid Windows IPv6 (::1) resolution delay when Chrome listens on IPv4 loopback.
        if normalized.lower().startswith("localhost:"):
            normalized = "127.0.0.1:" + normalized.split(":", 1)[1]
        return normalized

    @staticmethod
    def _is_pid_alive(pid: int | None) -> bool:
        if pid is None:
            return False
        try:
            proc = psutil.Process(pid)
            return proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE
        except (psutil.Error, OSError):
            return False

    def _probe_cdp(self) -> tuple[bool | None, str]:
        """Probe the DevTools /json/list endpoint on loopback (never through a proxy).

        Returns (state, reason):
            True  -> endpoint answered and at least one 'page' target is open
            False -> endpoint answered but no page target exists (window closed)
            None  -> probe could not complete (timeout / refused / bad payload)
        """
        if not self._debugger_address:
            return True, "no debugger address"
        url = f"http://{self._debugger_address}/json/list"
        attempts = max(1, int(self.config.cdp_probe_retries))
        last_reason = "not attempted"
        for attempt in range(1, attempts + 1):
            started = time.monotonic()
            try:
                with _NO_PROXY_OPENER.open(url, timeout=self.config.cdp_probe_timeout) as resp:
                    elapsed_ms = int((time.monotonic() - started) * 1000)
                    if resp.status != 200:
                        return None, f"HTTP {resp.status} ({elapsed_ms}ms)"
                    targets = json.loads(resp.read().decode("utf-8", errors="ignore"))
                    if not isinstance(targets, list):
                        return None, f"unexpected /json/list payload ({elapsed_ms}ms)"
                    pages = [
                        item
                        for item in targets
                        if isinstance(item, dict) and item.get("type") == "page"
                    ]
                    if pages:
                        return True, f"ok ({elapsed_ms}ms, pages={len(pages)})"
                    return False, (
                        f"endpoint reachable but no page target ({elapsed_ms}ms, "
                        f"targets={len(targets)})"
                    )
            except Exception as exc:
                last_reason = f"{type(exc).__name__}: {exc}"
            # If the Chrome process is already gone there is no point in retrying.
            if self._chrome_pid is not None and not self._is_pid_alive(self._chrome_pid):
                return None, f"{last_reason} (chrome process gone)"
            if attempt < attempts:
                time.sleep(self.config.cdp_probe_retry_interval)
        return None, f"{last_reason} (retried {attempts}x)"

    def _probe_cdp_pages_open(self) -> bool:
        """Boolean wrapper around _probe_cdp (kept for callers/tests that mock it)."""
        state, _reason = self._probe_cdp()
        return state is True

    def is_alive(self, check_cdp: bool = True) -> bool:
        """Determine if the managed browser is still usable.

        A single slow/failed DevTools probe is NOT treated as "browser closed": the task
        loop probes every 0.2s while scrolling/sleeping, so one transient stall (busy
        machine, screen switch, GPU reset, proxy hiccup) would otherwise abort a long
        collection. Rules:
          * chromedriver process gone           -> closed
          * DevTools answered, no page target    -> closed (window closed)
          * probe could not complete             -> closed only if the Chrome process is
                                                   also gone; otherwise treat as a
                                                   transient stall and keep going
        """
        with self._lock:
            if self._driver is None:
                self._dead_reason = "driver 未初始化"
                return False
            if self._chromedriver_pid is not None and not self._is_pid_alive(
                self._chromedriver_pid
            ):
                self._dead_reason = f"chromedriver 进程已退出(pid={self._chromedriver_pid})"
                return False
            # Fast path: a dead Chrome browser process is definitive - no need to probe.
            if self._chrome_pid is not None and not self._is_pid_alive(self._chrome_pid):
                self._dead_reason = f"Chrome 进程已退出(pid={self._chrome_pid})"
                return False
            if check_cdp and self._debugger_address:
                state, reason = self._probe_cdp()
                if state is True:
                    return True
                if state is False:
                    self._dead_reason = f"CDP 探活: {reason}"
                    return False
                # state is None: the probe did not complete. Only treat it as a transient
                # stall (busy machine / screen switch) when the Chrome process is STILL alive.
                if self._chrome_pid is not None and not self._is_pid_alive(self._chrome_pid):
                    self._dead_reason = (
                        f"CDP 探活失败({reason})，且 Chrome 进程已退出(pid={self._chrome_pid})"
                    )
                    return False
                now = time.monotonic()
                if now - self._last_probe_warn_at > _PROBE_WARN_INTERVAL_SECONDS:
                    self._last_probe_warn_at = now
                    logger.warning(
                        "浏览器 CDP 探活未成功（%s），但 Chrome 进程仍存活(pid=%s)，"
                        "按瞬时卡顿处理并继续采集",
                        reason,
                        self._chrome_pid,
                    )
                return True
            return True

    def ensure_alive(self) -> None:
        """Raise BrowserClosedError immediately if the user closed or killed the browser."""
        if not self.is_alive():
            detail = self._dead_reason or "未知原因"
            logger.warning(
                "浏览器探活判定为已关闭: %s | chromedriver_pid=%s chrome_pid=%s debugger=%s",
                detail,
                self._chromedriver_pid,
                self._chrome_pid,
                self._debugger_address,
            )
            self.force_cleanup_dead()
            raise BrowserClosedError(
                f"检测到浏览器已被关闭或断开连接，已立即中止当前操作。(原因: {detail})"
            )

    def force_cleanup_dead(self) -> None:
        """Terminate lingering chromedriver/chrome processes without blocking on WebDriver quit."""
        with self._lock:
            driver_pid = self._chromedriver_pid
            chrome_pid = self._chrome_pid
            chrome_proc = self._chrome_proc
            driver = self._driver

            self._driver = None
            self._service = None
            self._chromedriver_pid = None
            self._chrome_pid = None
            self._chrome_proc = None
            self._debugger_address = None
            self._debug_port = None
            owns_chrome = self._owns_chrome_process
            self._owns_chrome_process = False

            if owns_chrome and self._shared_mode and driver is not None:
                # A graceful Browser.close lets Chrome flush the everyday
                # profile (no "restore pages?" bubble on the next start).
                try:
                    driver.execute_cdp_cmd("Browser.close", {})
                except Exception:
                    pass
                deadline = time.monotonic() + 6.0
                while time.monotonic() < deadline:
                    if not self._is_pid_alive(chrome_pid):
                        break
                    time.sleep(0.2)

            if owns_chrome:
                self._terminate_process_tree(chrome_pid)
            elif chrome_pid is not None:
                logger.info("接管的是用户手动启动的 Chrome，关闭时仅断开连接并保留该窗口")
            self._terminate_process_tree(driver_pid)
            if chrome_proc is not None:
                try:
                    if chrome_proc.poll() is None:
                        chrome_proc.terminate()
                        try:
                            chrome_proc.wait(timeout=3)
                        except subprocess.TimeoutExpired:
                            chrome_proc.kill()
                except OSError:
                    pass
            self._proc_lock.release()

    @staticmethod
    def _terminate_process_tree(pid: int | None) -> None:
        if pid is None:
            return
        try:
            proc = psutil.Process(pid)
        except (psutil.Error, OSError):
            return

        children = []
        try:
            children = proc.children(recursive=True)
        except (psutil.Error, OSError):
            pass

        targets = [*children, proc]
        for target in targets:
            try:
                target.terminate()
            except (psutil.Error, OSError):
                pass

        _, alive = psutil.wait_procs(targets, timeout=1.5)
        for target in alive:
            try:
                target.kill()
            except (psutil.Error, OSError):
                pass

    def sync_cookies_to_disk(self) -> int:
        """Snapshot live Chrome cookies (including HttpOnly & Session cookies) via CDP."""
        with self._lock:
            driver = self._driver
            if driver is None or not self.is_alive(check_cdp=True):
                return 0
            return save_cookies_from_driver(
                driver,
                self._active_cookie_path,
                self._active_domains or None,
            )

    def close(self) -> None:
        """Gracefully close Chrome if alive, or force-clean rapidly if already dead."""
        with self._lock:
            driver = self._driver
            if driver is None:
                self._proc_lock.release()
                return

            alive = self.is_alive(check_cdp=True)
            if not alive:
                logger.info("浏览器已提前退出，执行快速资源回收")
                self.force_cleanup_dead()
                return

            # Persist session cookies via CDP right before graceful quit.
            try:
                save_cookies_from_driver(
                    driver,
                    self._active_cookie_path,
                    self._active_domains or None,
                )
            except Exception as exc:
                logger.warning("关闭前导出会话 Cookies 失败（将继续关闭）: %s", exc)

            # In shared mode the everyday profile must be flushed by Chrome itself:
            # ask the browser to close first, then wait for the process to go away.
            browser_gone = False
            if self._shared_mode:
                try:
                    driver.execute_cdp_cmd("Browser.close", {})
                except Exception:
                    pass
                deadline = time.monotonic() + 8.0
                while time.monotonic() < deadline:
                    if not self._is_pid_alive(self._chrome_pid):
                        break
                    time.sleep(0.2)
                browser_gone = not self._is_pid_alive(self._chrome_pid)

            # Run driver.quit() with a bounded wait so close() can never hang indefinitely.
            # (skipped when the browser is already gone - ChromeDriver would only
            #  retry against a dead endpoint and slow the shutdown down)
            quit_done = threading.Event()

            def _do_quit() -> None:
                try:
                    driver.quit()
                except Exception:
                    pass
                finally:
                    quit_done.set()

            if browser_gone:
                logger.info("浏览器已自行退出，跳过 WebDriver 关闭流程")
            else:
                thread = threading.Thread(target=_do_quit, daemon=True)
                thread.start()
                quit_done.wait(timeout=5.0)

            self.force_cleanup_dead()
            logger.info("浏览器已正常关闭并释放独占锁")

    @contextmanager
    def session(self, config: BrowserConfig | None = None) -> Iterator[webdriver.Chrome]:
        """Context manager that launches the single browser and guarantees cleanup on exit."""
        driver = self.start(config=config)
        try:
            yield driver
        finally:
            self.close()


_GLOBAL_MANAGER_LOCK = threading.Lock()
_GLOBAL_MANAGER: BrowserManager | None = None


def get_browser_manager(paths: AppPaths | None = None) -> BrowserManager:
    """Return the process-wide singleton BrowserManager."""
    global _GLOBAL_MANAGER
    with _GLOBAL_MANAGER_LOCK:
        if _GLOBAL_MANAGER is None:
            _GLOBAL_MANAGER = BrowserManager(paths=paths)
        return _GLOBAL_MANAGER
