"""Frontend tab WebSocket lifecycle tracking for reliable auto-shutdown.

Why WebSocket instead of setInterval HTTP heartbeat:
Modern browsers aggressively throttle or freeze setInterval() timers in background/occluded
tabs (e.g., when the user switches focus to the popped-up Selenium Chrome window).
An open WebSocket connection is NEVER throttled by background tab timers, and immediately
fires WebSocketDisconnect when the tab or browser is closed.
"""

from __future__ import annotations

import json
import threading
import time
import uuid

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from pydantic import BaseModel

from backend.app.core.logging import get_logger

logger = get_logger("lifecycle")

router = APIRouter(prefix="/lifecycle", tags=["lifecycle"])


class LifecycleResponse(BaseModel):
    ok: bool = True
    active_clients: int


class LifecycleTracker:
    """Tracks connected web UI tabs via WebSocket (plus optional HTTP fallback).

    Handles F5 page refresh cleanly via a grace period after the last connection closes.
    """

    def __init__(
        self,
        *,
        enabled: bool = False,
        leave_grace_seconds: float = 5.0,
        heartbeat_timeout_seconds: float = 120.0,
    ) -> None:
        self.enabled = enabled
        self.leave_grace_seconds = leave_grace_seconds
        self.heartbeat_timeout_seconds = heartbeat_timeout_seconds
        self._lock = threading.Lock()
        self._ws_clients: set[str] = set()
        self._http_clients: dict[str, float] = {}
        self._ever_connected = False
        self._empty_since: float | None = None

    def enable(
        self,
        *,
        leave_grace_seconds: float | None = None,
        heartbeat_timeout_seconds: float | None = None,
    ) -> None:
        with self._lock:
            self.enabled = True
            if leave_grace_seconds is not None:
                self.leave_grace_seconds = leave_grace_seconds
            if heartbeat_timeout_seconds is not None:
                self.heartbeat_timeout_seconds = heartbeat_timeout_seconds

    def _active_count_locked(self) -> int:
        return len(self._ws_clients) + len(self._http_clients)

    def ws_connect(self, conn_id: str) -> int:
        with self._lock:
            self._ws_clients.add(conn_id)
            self._ever_connected = True
            self._empty_since = None
            return self._active_count_locked()

    def ws_disconnect(self, conn_id: str, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._ws_clients.discard(conn_id)
            remaining = self._active_count_locked()
            if self._ever_connected and remaining == 0 and self._empty_since is None:
                self._empty_since = ts
            return remaining

    def heartbeat(self, client_id: str, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._http_clients[client_id] = ts
            self._ever_connected = True
            self._empty_since = None
            return self._active_count_locked()

    def leave(self, client_id: str, now: float | None = None) -> int:
        ts = time.monotonic() if now is None else now
        with self._lock:
            self._http_clients.pop(client_id, None)
            remaining = self._active_count_locked()
            if self._ever_connected and remaining == 0 and self._empty_since is None:
                self._empty_since = ts
            return remaining

    def active_count(self) -> int:
        """Number of currently connected web UI clients (WebSocket + HTTP fallback)."""
        with self._lock:
            return self._active_count_locked()

    def should_shutdown(self, now: float | None = None) -> bool:
        ts = time.monotonic() if now is None else now
        with self._lock:
            if not self.enabled or not self._ever_connected:
                return False

            # Expire any stale HTTP-only fallback clients (never expires live WebSockets!).
            stale = [
                cid
                for cid, last_seen in self._http_clients.items()
                if (ts - last_seen) > self.heartbeat_timeout_seconds
            ]
            for cid in stale:
                self._http_clients.pop(cid, None)

            if self._active_count_locked() > 0:
                self._empty_since = None
                return False

            if self._empty_since is None:
                return True

            return (ts - self._empty_since) >= self.leave_grace_seconds


async def _extract_client_id(request: Request) -> str:
    raw = (await request.body()).decode("utf-8", errors="ignore").strip()
    if raw:
        try:
            payload = json.loads(raw)
            if isinstance(payload, dict) and payload.get("client_id"):
                return str(payload["client_id"]).strip()
        except json.JSONDecodeError:
            return raw[:64]
    return request.query_params.get("client_id", "default").strip() or "default"


@router.websocket("/ws")
async def lifecycle_websocket(websocket: WebSocket) -> None:
    """Keep a persistent connection per open UI tab; disconnect signals tab closure."""
    await websocket.accept()
    tracker: LifecycleTracker = websocket.app.state.lifecycle
    conn_id = websocket.query_params.get("client_id") or uuid.uuid4().hex[:12]
    active = tracker.ws_connect(conn_id)
    logger.info("前端页面已建立保活连接 | client=%s active_tabs=%d", conn_id[:12], active)

    try:
        while True:
            # Wait for client pings/messages; blocks cleanly until tab closes or disconnects.
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        remaining = tracker.ws_disconnect(conn_id)
        logger.info("前端页面连接已断开 | client=%s remaining_tabs=%d", conn_id[:12], remaining)


@router.post("/heartbeat", response_model=LifecycleResponse, summary="前端页面存活心跳（兼容接口）")
async def post_heartbeat(request: Request) -> LifecycleResponse:
    client_id = await _extract_client_id(request)
    tracker: LifecycleTracker = request.app.state.lifecycle
    active = tracker.heartbeat(client_id)
    return LifecycleResponse(ok=True, active_clients=active)


@router.post("/leave", response_model=LifecycleResponse, summary="前端页面关闭通知")
async def post_leave(request: Request) -> LifecycleResponse:
    client_id = await _extract_client_id(request)
    tracker: LifecycleTracker = request.app.state.lifecycle
    active = tracker.leave(client_id)
    logger.info("收到前端页面关闭信号 | client=%s remaining_tabs=%d", client_id[:12], active)
    return LifecycleResponse(ok=True, active_clients=active)
