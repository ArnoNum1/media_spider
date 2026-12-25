"""Portable entrypoint for silent local launch and future PyInstaller --noconsole .exe builds.

Usage:
    pythonw run.py                     # Start silently (no black console), auto-open browser, auto-exit on close
    python run.py                      # Start from terminal, auto-open browser, auto-exit on close
    python run.py --no-browser --no-auto-shutdown   # Dev mode (e.g. alongside Vite dev server)
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
import threading
import time
import urllib.request
import webbrowser

import uvicorn

from backend.app.browser.manager import get_browser_manager
from backend.app.core.config import Settings, load_settings
from backend.app.core.logging import get_logger
from backend.app.core.paths import AppPaths, resolve_app_paths
from backend.app.main import create_app


def _ensure_safe_stdio() -> None:
    """Prevent crashes under pythonw.exe or PyInstaller --noconsole when stdio is None."""
    if sys.stdout is None:
        sys.stdout = open(os.devnull, "w", encoding="utf-8")
    if sys.stderr is None:
        sys.stderr = open(os.devnull, "w", encoding="utf-8")


def _find_available_port(host: str, preferred_port: int, max_attempts: int = 20) -> int:
    """Return preferred_port if free, otherwise scan upward for an open local port."""
    for offset in range(max_attempts):
        candidate = preferred_port + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((host, candidate))
                return candidate
            except OSError:
                continue
    return preferred_port


def _build_browser_url(host: str, port: int) -> str:
    """Resolve a browser-reachable local URL even when listening on 0.0.0.0."""
    browser_host = "127.0.0.1" if host in {"0.0.0.0", "::", ""} else host
    return f"http://{browser_host}:{port}"


def _open_browser_when_ready(base_url: str, timeout_seconds: float = 15.0) -> None:
    """Wait until /api/health responds 200, then open the default browser once."""
    logger = get_logger("launcher")
    health_url = f"{base_url}/api/health"
    deadline = time.monotonic() + timeout_seconds

    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(health_url, timeout=0.5) as resp:
                if resp.status == 200:
                    opened = webbrowser.open(base_url, new=2)
                    if opened:
                        logger.info("已自动打开默认浏览器: %s", base_url)
                    else:
                        logger.warning("未能自动唤起浏览器，请手动访问: %s", base_url)
                    return
        except Exception:
            time.sleep(0.2)

    logger.warning("等待服务就绪超时，请手动在浏览器访问: %s", base_url)


def _should_shutdown_now(app, tracker) -> bool:
    """Auto-shutdown decision: web UI gone AND no collection task is running.

    The keep-alive WebSocket can disappear while the user is still working (switching
    screens, browser discarding/sleeping a background tab ...). Killing a running task
    because of that is never acceptable, so the shutdown is postponed until the task
    finishes (and cancelled immediately if a web UI tab reconnects in the meantime).
    """
    if not tracker.should_shutdown():
        return False
    runner = getattr(app.state, "task_runner", None)
    if runner is not None and getattr(runner, "is_running", False):
        return False
    return True


def _watch_frontend_lifecycle(
    app,
    server: uvicorn.Server,
    paths: AppPaths,
    poll_interval: float = 0.5,
) -> None:
    """Auto-shutdown backend and managed Chrome once all frontend web UI tabs are closed."""
    logger = get_logger("launcher")
    tracker = app.state.lifecycle
    deferred_logged = False
    while not server.should_exit:
        if tracker.should_shutdown():
            runner = getattr(app.state, "task_runner", None)
            if runner is not None and getattr(runner, "is_running", False):
                if not deferred_logged:
                    deferred_logged = True
                    logger.warning(
                        "采集网页保活连接已断开（active_tabs=%d），但当前仍有采集任务在运行，"
                        "暂不自动退出，等任务结束后再退出",
                        tracker.active_count(),
                    )
                time.sleep(poll_interval)
                continue
            logger.info(
                "检测到采集网页已全部关闭（active_tabs=%d），正在清理浏览器并自动退出后台服务...",
                tracker.active_count(),
            )
            try:
                get_browser_manager(paths).close()
            except Exception as exc:
                logger.warning("退出前清理浏览器时出现异常: %s", exc)
            server.should_exit = True
            # Safety net: guarantee process terminates even if a keep-alive socket lingers.
            time.sleep(3.0)
            os._exit(0)
        time.sleep(poll_interval)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="舆情采集工作台本地服务启动器")
    parser.add_argument("--host", default=None, help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=None, help="监听端口（默认 8000）")
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="禁用启动后自动打开浏览器（默认会自动打开）",
    )
    parser.add_argument(
        "--no-auto-shutdown",
        action="store_true",
        help="禁用关闭网页后自动退出后台（默认开启）",
    )
    parser.add_argument(
        "--strict-port",
        action="store_true",
        help="端口被占用时不自动顺延端口",
    )
    return parser.parse_args(argv)


def _should_open_browser(args: argparse.Namespace) -> bool:
    if args.no_browser:
        return False
    env_disable = os.environ.get("MEDIA_SPIDER_NO_BROWSER", "").strip().lower()
    return env_disable not in {"1", "true", "yes", "on"}


def _should_auto_shutdown(args: argparse.Namespace) -> bool:
    if args.no_auto_shutdown:
        return False
    env_disable = os.environ.get("MEDIA_SPIDER_NO_AUTO_SHUTDOWN", "").strip().lower()
    return env_disable not in {"1", "true", "yes", "on"}


def main() -> None:
    _ensure_safe_stdio()
    args = parse_args()
    base_settings = load_settings()

    host = args.host or base_settings.host
    preferred_port = args.port or base_settings.port
    port = preferred_port if args.strict_port else _find_available_port(host, preferred_port)

    settings = Settings(
        app_name=base_settings.app_name,
        app_slug=base_settings.app_slug,
        version=base_settings.version,
        host=host,
        port=port,
        log_level=base_settings.log_level,
        log_retention_days=base_settings.log_retention_days,
        debug=base_settings.debug,
    )

    paths = resolve_app_paths()
    app = create_app(paths=paths, settings=settings)

    config = uvicorn.Config(
        app,
        host=host,
        port=port,
        log_config=None,
    )
    server = uvicorn.Server(config)

    if _should_auto_shutdown(args):
        app.state.lifecycle.enable()
        threading.Thread(
            target=_watch_frontend_lifecycle,
            args=(app, server, paths),
            daemon=True,
        ).start()

    if _should_open_browser(args):
        browser_url = _build_browser_url(host, port)
        threading.Thread(
            target=_open_browser_when_ready,
            args=(browser_url,),
            daemon=True,
        ).start()

    try:
        server.run()
    finally:
        try:
            get_browser_manager(paths).close()
        except Exception:
            pass


if __name__ == "__main__":
    main()
