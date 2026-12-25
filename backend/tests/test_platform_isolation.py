"""Tests for the per-platform browser isolation (profile + cookie domains).

Every platform must present its own device identity to the site: its own
Chrome profile, its own cookie snapshot, and a cookie restore that is limited
to the platform's own domains.
"""

from __future__ import annotations

import json
from pathlib import Path

from backend.app.browser.cookie_store import (
    restore_cookies_to_driver,
    save_cookies_from_driver,
)
from backend.app.browser.domains import base_domain, platform_domains, platform_scope
from backend.app.core.paths import resolve_app_paths, sanitize_platform_key


class _FakeCdpDriver:
    """Minimal CDP driver stub covering getAllCookies / setCookie."""

    def __init__(self, cookies: list[dict]) -> None:
        self.cookies = cookies
        self.set_cookie_calls: list[dict] = []

    def execute_cdp_cmd(self, command: str, params: dict | None = None) -> dict:
        if command == "Network.getAllCookies":
            return {"cookies": self.cookies}
        if command == "Network.setCookie":
            self.set_cookie_calls.append(dict(params or {}))
            return {"success": True}
        return {}


def _cookie(name: str, domain: str, *, session: bool = False) -> dict:
    return {
        "name": name,
        "value": "v",
        "domain": domain,
        "path": "/",
        "secure": True,
        "httpOnly": True,
        "session": session,
    }


def test_platform_key_is_sanitized() -> None:
    assert sanitize_platform_key("JD") == "jd"
    # Path traversal segments are collapsed away, never kept in the name.
    assert sanitize_platform_key("taobao comments/../x") == "taobao_comments_x"
    assert ".." not in sanitize_platform_key("../../etc/passwd")
    assert sanitize_platform_key("") == "default"
    assert sanitize_platform_key(None) == "default"


def test_each_platform_gets_its_own_profile_and_cookie_file() -> None:
    paths = resolve_app_paths(runtime_dir=Path("D:/tmp/media_spider_isolation_test"))

    jd_profile = paths.platform_chrome_user_data_dir("jd")
    tb_profile = paths.platform_chrome_user_data_dir("taobao")
    assert jd_profile != tb_profile
    assert jd_profile.parent == paths.chrome_user_data_dir
    assert tb_profile.parent == paths.chrome_user_data_dir

    jd_cookies = paths.platform_session_cookies_path("jd")
    tb_cookies = paths.platform_session_cookies_path("taobao")
    assert jd_cookies != tb_cookies
    assert jd_cookies.parent == paths.profiles_dir / "cookies"
    assert jd_cookies.name == "jd.json"

    # Without a platform key the legacy shared locations stay in use.
    assert paths.platform_chrome_user_data_dir(None) == paths.chrome_user_data_dir
    assert paths.platform_session_cookies_path(None) == paths.session_cookies_path


def test_base_domain_reduction() -> None:
    assert base_domain("www.jd.com") == "jd.com"
    assert base_domain("m.jd.com") == "jd.com"
    assert base_domain("passport.jd.com") == "jd.com"
    assert base_domain("login.taobao.com") == "taobao.com"
    assert base_domain("jd.com") == "jd.com"
    assert base_domain("") == ""


def test_platform_domains_from_urls() -> None:
    assert platform_domains(["https://www.jd.com/", "https://passport.jd.com/"]) == (
        "jd.com",
    )
    assert platform_domains(["https://www.taobao.com/", "https://login.taobao.com/"]) == (
        "taobao.com",
    )
    assert platform_domains([]) == ()


def test_platform_scope_keeps_sibling_domains_of_the_platform() -> None:
    """The Taobao collector also accepts detail.tmall.com product URLs."""
    assert platform_scope("taobao", ["https://www.taobao.com"]) == (
        "taobao.com",
        "tmall.com",
    )
    assert platform_scope("jd", ["https://www.jd.com"]) == ("jd.com",)
    assert platform_scope("xhs", ["https://www.xiaohongshu.com"]) == (
        "xiaohongshu.com",
    )


def test_cookie_snapshot_is_filtered_by_platform_domain(tmp_path: Path) -> None:
    store = tmp_path / "jd.json"
    driver = _FakeCdpDriver(
        [
            _cookie("thost", ".jd.com"),
            _cookie("passport", ".passport.jd.com", session=True),
            _cookie("cookie2", ".taobao.com", session=True),
            _cookie("unb", ".tmall.com"),
        ]
    )

    saved = save_cookies_from_driver(driver, store, ("jd.com",))
    assert saved == 2

    payload = json.loads(store.read_text(encoding="utf-8"))
    domains = {item["domain"] for item in payload["cookies"]}
    assert domains == {".jd.com", ".passport.jd.com"}
    assert ".taobao.com" not in domains
    assert ".tmall.com" not in domains


def test_cookie_restore_is_filtered_by_platform_domain(tmp_path: Path) -> None:
    store = tmp_path / "mixed.json"
    store.write_text(
        json.dumps(
            {
                "cookies": [
                    _cookie("thost", ".jd.com"),
                    _cookie("passport", ".passport.jd.com", session=True),
                    _cookie("cookie2", ".taobao.com", session=True),
                ]
            }
        ),
        encoding="utf-8",
    )

    driver = _FakeCdpDriver([])
    restored = restore_cookies_to_driver(driver, store, ("jd.com",))
    assert restored == 2
    assert {call["domain"] for call in driver.set_cookie_calls} == {
        ".jd.com",
        ".passport.jd.com",
    }


def test_account_login_uses_platform_scope() -> None:
    from backend.app.api.accounts import AccountSessionService

    class _Account:
        platform_key = "jd"
        site_url = "https://www.jd.com/"
        login_url = "https://passport.jd.com/new/login.aspx"

    service = AccountSessionService(
        db=None,  # type: ignore[arg-type]
        browser_manager=None,  # type: ignore[arg-type]
        paths=resolve_app_paths(runtime_dir=Path("D:/tmp/media_spider_isolation_test")),
    )
    config = service._browser_config(_Account())  # type: ignore[arg-type]
    assert config.platform_key == "jd"
    assert config.allowed_domains == ("jd.com",)
