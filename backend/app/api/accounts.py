"""Platform login management API backed by shared persistent Chrome profile & SQLite."""

from __future__ import annotations

import threading
from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel
from selenium.common.exceptions import TimeoutException
from sqlalchemy import select

from backend.app.browser.domains import platform_scope
from backend.app.browser.everyday import resolve_everyday_user_data_dir
from backend.app.browser.exceptions import (
    BrowserAlreadyRunningError,
    BrowserBinaryNotFoundError,
    BrowserError,
    BrowserProfileInUseError,
)
from backend.app.browser.manager import BrowserConfig, BrowserManager, get_browser_manager
from backend.app.core.logging import get_logger
from backend.app.core.timezone import format_cst_display, format_cst_iso, now_cst
from backend.app.core.paths import AppPaths
from backend.app.db.database import DatabaseManager, PlatformAccount

logger = get_logger("accounts")

router = APIRouter(prefix="/accounts", tags=["accounts"])


@dataclass
class _ActiveAccountSession:
    platform_key: str
    mode: str  # "login" | "view"
    started_at: str


class PlatformAccountResponse(BaseModel):
    platform_key: str
    name: str
    site_url: str
    login_url: str
    status: str  # "not_logged_in" | "logged_in"
    last_login_at: str | None
    last_login_display: str | None
    active_mode: str | None  # "login" | "view" | None
    browser_open: bool
    profile_dir: str


class AccountListResponse(BaseModel):
    accounts: list[PlatformAccountResponse]
    browser_busy: bool
    active_platform_key: str | None
    active_mode: str | None


class AccountActionResponse(BaseModel):
    ok: bool = True
    message: str
    account: PlatformAccountResponse


class AccountSessionService:
    """Coordinates single-instance Chrome launch for platform login & view flows."""

    def __init__(
        self,
        db: DatabaseManager,
        browser_manager: BrowserManager,
        paths: AppPaths,
    ) -> None:
        self.db = db
        self.browser_manager = browser_manager
        self.paths = paths
        self._lock = threading.RLock()
        self._active: _ActiveAccountSession | None = None

    def _sync_active_session(self) -> tuple[_ActiveAccountSession | None, bool]:
        """Synchronize tracked session with real Chrome process liveness."""
        with self._lock:
            alive = self.browser_manager.is_alive()
            if self._active is None:
                return None, alive

            if not alive:
                # Reclaim any dead Chrome/ChromeDriver handles immediately.
                self.browser_manager.force_cleanup_dead()
                if self._active.mode == "view":
                    logger.info(
                        "检测到查看窗口已被手动关闭，自动结束查看状态 | platform=%s",
                        self._active.platform_key,
                    )
                    self._active = None
            return self._active, alive

    def _get_account_or_404(self, platform_key: str) -> PlatformAccount:
        with self.db.session_factory() as session:
            account = session.scalar(
                select(PlatformAccount).where(PlatformAccount.platform_key == platform_key)
            )
        if account is None:
            raise HTTPException(status_code=404, detail=f"未找到平台配置: {platform_key}")
        return account

    def _to_response(
        self,
        account: PlatformAccount,
        active: _ActiveAccountSession | None,
        browser_alive: bool,
    ) -> PlatformAccountResponse:
        is_this_active = active is not None and active.platform_key == account.platform_key
        return PlatformAccountResponse(
            platform_key=account.platform_key,
            name=account.name,
            site_url=account.site_url,
            login_url=account.login_url,
            status=account.status,
            last_login_at=account.last_login_at,
            last_login_display=account.last_login_display,
            active_mode=active.mode if is_this_active else None,
            browser_open=bool(is_this_active and browser_alive),
            profile_dir=self._profile_label(account),
        )

    def list_accounts(self) -> AccountListResponse:
        active, alive = self._sync_active_session()
        with self.db.session_factory() as session:
            entities = session.scalars(
                select(PlatformAccount).order_by(PlatformAccount.platform_key)
            ).all()

        items = [self._to_response(entity, active, alive) for entity in entities]
        return AccountListResponse(
            accounts=items,
            browser_busy=bool(alive or active is not None),
            active_platform_key=active.platform_key if active else None,
            active_mode=active.mode if active else None,
        )

    def _profile_label(self, account: PlatformAccount) -> str:
        """Directory the browser really uses for this account.

        In shared mode that is the everyday (user owned) Chrome profile, in
        isolated mode the per-platform profile of the tool.
        """
        if getattr(self.browser_manager, "profile_mode", "") == "shared":
            everyday = resolve_everyday_user_data_dir()
            if everyday is not None:
                return str(everyday)
            return "日常 Chrome profile"
        return self.paths.relative_label(
            self.paths.platform_chrome_user_data_dir(account.platform_key)
        )

    def _browser_config(self, account: PlatformAccount) -> BrowserConfig:
        """Per-platform browser profile + cookie domain scope for one account."""
        return BrowserConfig(
            platform_key=account.platform_key,
            allowed_domains=platform_scope(
                account.platform_key, [account.site_url, account.login_url]
            ),
        )

    def _launch_site(self, account: PlatformAccount, mode: str) -> PlatformAccountResponse:
        with self._lock:
            active, alive = self._sync_active_session()

            # Allow re-opening if a previous login window was closed manually without confirm.
            if active is not None and not alive and active.platform_key == account.platform_key:
                self._active = None
                active = None

            if active is not None or alive:
                raise HTTPException(
                    status_code=409,
                    detail="当前已有浏览器实例正在运行，同一时刻仅允许打开一个浏览器，请先关闭或确认当前会话。",
                )

            target_url = account.login_url if mode == "login" else account.site_url
            try:
                driver = self.browser_manager.start(self._browser_config(account))
            except BrowserAlreadyRunningError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except BrowserProfileInUseError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            except BrowserBinaryNotFoundError as exc:
                raise HTTPException(status_code=503, detail=str(exc)) from exc
            except BrowserError as exc:
                raise HTTPException(status_code=500, detail=f"启动浏览器失败: {exc}") from exc

            # Navigate to target site with 30s timeout protection (stop without raising on timeout).
            try:
                driver.get(target_url)
            except TimeoutException:
                logger.warning("打开 %s 页面加载超时（30s），已停止继续加载", target_url)
                try:
                    driver.execute_script("window.stop();")
                except Exception:
                    pass
            except Exception as exc:
                self.browser_manager.close()
                raise HTTPException(status_code=500, detail=f"访问 {target_url} 失败: {exc}") from exc

            self._active = _ActiveAccountSession(
                platform_key=account.platform_key,
                mode=mode,
                started_at=format_cst_iso(),
            )
            logger.info(
                "已唤起浏览器 | mode=%s platform=%s url=%s",
                mode,
                account.platform_key,
                target_url,
            )
            return self._to_response(account, self._active, True)

    def start_login(self, platform_key: str) -> AccountActionResponse:
        account = self._get_account_or_404(platform_key)
        item = self._launch_site(account, mode="login")
        return AccountActionResponse(
            message=f"已唤起 {account.name}（{account.site_url}），请在浏览器中完成登录后点击「确认登录」保存状态。",
            account=item,
        )

    def confirm_login(self, platform_key: str) -> AccountActionResponse:
        account = self._get_account_or_404(platform_key)
        with self._lock:
            active, alive = self._sync_active_session()
            if active is None or active.platform_key != platform_key or active.mode != "login":
                raise HTTPException(
                    status_code=400,
                    detail="当前没有待确认的登录流程，请先点击「登录」唤起网站页面。",
                )

            # Export session cookies via CDP & gracefully close Chrome to flush persistent profile.
            if alive:
                if hasattr(self.browser_manager, "sync_cookies_to_disk"):
                    self.browser_manager.sync_cookies_to_disk()
                self.browser_manager.close()
            else:
                self.browser_manager.force_cleanup_dead()

            self._active = None

            current = now_cst()
            now_iso = format_cst_iso(current)
            now_display = format_cst_display(current)

            with self.db.session_factory() as session:
                entity = session.scalar(
                    select(PlatformAccount).where(PlatformAccount.platform_key == platform_key)
                )
                if entity is None:
                    raise HTTPException(status_code=404, detail=f"未找到平台配置: {platform_key}")
                entity.status = "logged_in"
                entity.last_login_at = now_iso
                entity.last_login_display = now_display
                entity.updated_at = now_iso
                session.commit()
                session.refresh(entity)
                updated = entity

            logger.info(
                "已确认并保存平台登录状态 | platform=%s last_login=%s",
                platform_key,
                now_display,
            )
            return AccountActionResponse(
                message=f"已保存 {updated.name} 登录状态，后续采集将自动复用无需重复登录。",
                account=self._to_response(updated, None, False),
            )

    def start_view(self, platform_key: str) -> AccountActionResponse:
        account = self._get_account_or_404(platform_key)
        item = self._launch_site(account, mode="view")
        return AccountActionResponse(
            message=f"已在浏览器中打开 {account.name}（{account.site_url}），可直接查看当前是否处于登录状态。",
            account=item,
        )

    def close_session(self, platform_key: str) -> AccountActionResponse:
        account = self._get_account_or_404(platform_key)
        with self._lock:
            active, _ = self._sync_active_session()
            if active is not None and active.platform_key == platform_key:
                self.browser_manager.close()
                self._active = None
                logger.info("已关闭登录管理浏览器会话 | platform=%s", platform_key)
            else:
                # Even if already closed externally, ensure state is clean.
                if not self.browser_manager.is_alive():
                    self.browser_manager.force_cleanup_dead()

        return AccountActionResponse(
            message=f"已关闭 {account.name} 浏览器窗口。",
            account=self._to_response(account, None, False),
        )


def _get_service(request: Request) -> AccountSessionService:
    service = getattr(request.app.state, "account_service", None)
    if service is None:
        paths = request.app.state.paths
        manager = getattr(request.app.state, "browser_manager", None) or get_browser_manager(paths)
        service = AccountSessionService(
            db=request.app.state.db,
            browser_manager=manager,
            paths=paths,
        )
        request.app.state.account_service = service
    return service


@router.get("", response_model=AccountListResponse, summary="获取平台登录管理列表")
def list_accounts(request: Request) -> AccountListResponse:
    return _get_service(request).list_accounts()


@router.post(
    "/{platform_key}/login/start",
    response_model=AccountActionResponse,
    summary="唤起浏览器前往平台登录页",
)
def start_login(platform_key: str, request: Request) -> AccountActionResponse:
    return _get_service(request).start_login(platform_key)


@router.post(
    "/{platform_key}/login/confirm",
    response_model=AccountActionResponse,
    summary="确认登录并保存登录状态与时间",
)
def confirm_login(platform_key: str, request: Request) -> AccountActionResponse:
    return _get_service(request).confirm_login(platform_key)


@router.post(
    "/{platform_key}/view",
    response_model=AccountActionResponse,
    summary="打开平台网站查看当前登录状态",
)
def start_view(platform_key: str, request: Request) -> AccountActionResponse:
    return _get_service(request).start_view(platform_key)


@router.post(
    "/{platform_key}/session/close",
    response_model=AccountActionResponse,
    summary="关闭当前登录或查看浏览器窗口",
)
def close_session(platform_key: str, request: Request) -> AccountActionResponse:
    return _get_service(request).close_session(platform_key)
