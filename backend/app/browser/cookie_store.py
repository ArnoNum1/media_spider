"""CDP session-cookie persistence across Chrome restarts.

Why this is needed:
Sites like Taobao (cookie2, _tb_token_, unb, csg) and JD issue critical login tokens
as non-persistent *Session Cookies* (no Expires/Max-Age). Even with a persistent
--user-data-dir, Chrome intentionally purges Session Cookies on exit whenever
session restore (Sessions/ & restore_on_startup=1) is disabled to ensure blank tabs.

Using CDP Network.getAllCookies / Network.setCookie preserves HttpOnly & Session
cookies alongside Chrome's persistent profile without restoring old tabs.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from backend.app.core.logging import get_logger

logger = get_logger("browser.cookie_store")

_VALID_SAMESITE = {"Strict", "Lax", "None"}
_VALID_PRIORITY = {"Low", "Medium", "High"}


def _cookie_key(cookie: dict[str, Any]) -> str:
    return f"{cookie.get('domain', '')}|{cookie.get('path', '/')}|{cookie.get('name', '')}"


def _is_expired(cookie: dict[str, Any], now_ts: float) -> bool:
    if cookie.get("session"):
        return False
    expires = cookie.get("expires")
    if isinstance(expires, (int, float)) and expires > 0 and expires < now_ts:
        return True
    return False


def _domain_matches(cookie_domain: str, base_domain: str) -> bool:
    """True when the cookie domain is the base domain itself or a subdomain."""
    cookie = str(cookie_domain or "").strip().lstrip(".").lower()
    base = str(base_domain or "").strip().lstrip(".").lower()
    if not cookie or not base:
        return True
    return cookie == base or cookie.endswith("." + base)


def _filter_by_domains(
    cookies: list[dict[str, Any]],
    allowed_domains: tuple[str, ...] | None,
) -> list[dict[str, Any]]:
    """Keep only the cookies that belong to one of the allowed base domains.

    Without a domain list nothing is filtered (the per-platform snapshot file
    is then the only isolation boundary).
    """
    if not allowed_domains:
        return cookies
    return [
        cookie
        for cookie in cookies
        if any(
            _domain_matches(str(cookie.get("domain", "")), domain)
            for domain in allowed_domains
        )
    ]


def _load_store_map(store_path: Path) -> dict[str, dict[str, Any]]:
    if not store_path.is_file():
        return {}
    try:
        raw = json.loads(store_path.read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return {
                _cookie_key(item): item
                for item in raw
                if isinstance(item, dict) and item.get("name") and item.get("domain")
            }
        if isinstance(raw, dict) and isinstance(raw.get("cookies"), list):
            return {
                _cookie_key(item): item
                for item in raw["cookies"]
                if isinstance(item, dict) and item.get("name") and item.get("domain")
            }
    except Exception as exc:
        logger.warning("读取会话 Cookie 快照失败，将重新生成: %s", exc)
    return {}


def save_cookies_from_driver(
    driver: Any,
    store_path: Path,
    allowed_domains: tuple[str, ...] | None = None,
) -> int:
    """Export cookies (including HttpOnly & Session cookies) via CDP and merge to disk.

    ``allowed_domains`` restricts the snapshot to one platform's domains so a
    Taobao session can never be injected into a JD session.
    """
    try:
        result = driver.execute_cdp_cmd("Network.getAllCookies", {})
    except Exception as exc:
        logger.warning("通过 CDP 导出 Cookies 失败: %s", exc)
        return 0

    raw_cookies = result.get("cookies", []) if isinstance(result, dict) else []
    if not isinstance(raw_cookies, list) or not raw_cookies:
        return 0

    now_ts = time.time()
    merged = _load_store_map(store_path)

    # Drop stale expired entries already in store.
    merged = {k: v for k, v in merged.items() if not _is_expired(v, now_ts)}

    session_count = 0
    for cookie in raw_cookies:
        if not isinstance(cookie, dict):
            continue
        if not cookie.get("name") or not cookie.get("domain"):
            continue
        if _is_expired(cookie, now_ts):
            continue
        if cookie.get("session"):
            session_count += 1
        merged[_cookie_key(cookie)] = cookie

    merged_list = _filter_by_domains(list(merged.values()), allowed_domains)
    merged = {_cookie_key(item): item for item in merged_list}

    store_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = store_path.with_suffix(".tmp")
    payload = {
        "updated_at_ts": int(now_ts),
        "cookies": list(merged.values()),
    }
    tmp_path.write_text(
        json.dumps(payload, ensure_ascii=False, separators=(",", ":")),
        encoding="utf-8",
    )
    tmp_path.replace(store_path)

    logger.info(
        "已通过 CDP 保存 Cookies 快照 | 总计=%d 其中会话级=%d",
        len(merged),
        session_count,
    )
    return len(merged)


def _to_cdp_set_cookie_param(
    cookie: dict[str, Any],
    *,
    minimal: bool = False,
) -> dict[str, Any]:
    param: dict[str, Any] = {
        "name": str(cookie["name"]),
        "value": str(cookie.get("value", "")),
        "domain": str(cookie["domain"]),
        "path": str(cookie.get("path") or "/"),
        "secure": bool(cookie.get("secure", False)),
        "httpOnly": bool(cookie.get("httpOnly", False)),
    }

    same_site = cookie.get("sameSite")
    if same_site in _VALID_SAMESITE:
        param["sameSite"] = same_site

    if not cookie.get("session"):
        expires = cookie.get("expires")
        if isinstance(expires, (int, float)) and expires > 0:
            param["expires"] = expires

    if not minimal:
        priority = cookie.get("priority")
        if priority in _VALID_PRIORITY:
            param["priority"] = priority
        partition_key = cookie.get("partitionKey")
        if partition_key:
            param["partitionKey"] = partition_key

    return param


def restore_cookies_to_driver(
    driver: Any,
    store_path: Path,
    allowed_domains: tuple[str, ...] | None = None,
    overwrite_existing_session: bool = True,
) -> int:
    """Restore saved session cookies (and any missing cookies) into Chrome via CDP.

    ``allowed_domains`` restricts the restore to one platform's domains.
    ``overwrite_existing_session`` decides whether a session cookie that is
    already present in the browser may be replaced by the snapshot value.
    In shared mode (everyday profile) this stays False so a fresh login of
    the user is never overwritten by an older snapshot value.
    """
    stored = _load_store_map(store_path)
    if not stored:
        return 0

    now_ts = time.time()
    existing_keys: set[str] = set()
    try:
        current = driver.execute_cdp_cmd("Network.getAllCookies", {})
        if isinstance(current, dict) and isinstance(current.get("cookies"), list):
            for c in current["cookies"]:
                if isinstance(c, dict) and c.get("name") and c.get("domain"):
                    existing_keys.add(_cookie_key(c))
    except Exception:
        pass

    restored = 0
    for key, cookie in stored.items():
        if _is_expired(cookie, now_ts):
            continue
        if allowed_domains and not any(
            _domain_matches(str(cookie.get("domain", "")), domain)
            for domain in allowed_domains
        ):
            continue
        # Preserve Chrome's own fresher persistent cookies; always restore session or missing ones.
        if key in existing_keys and (
            not cookie.get("session") or not overwrite_existing_session
        ):
            continue

        param = _to_cdp_set_cookie_param(cookie, minimal=False)
        try:
            resp = driver.execute_cdp_cmd("Network.setCookie", param)
            if isinstance(resp, dict) and resp.get("success", True):
                restored += 1
                continue
        except Exception:
            pass

        # Fallback without optional CHIPS/priority attributes if Chrome rejects extended fields.
        try:
            resp = driver.execute_cdp_cmd(
                "Network.setCookie",
                _to_cdp_set_cookie_param(cookie, minimal=True),
            )
            if isinstance(resp, dict) and resp.get("success", True):
                restored += 1
        except Exception:
            continue

    if restored:
        logger.info("已通过 CDP 恢复会话/缺失 Cookies 共 %d 条", restored)
    return restored
