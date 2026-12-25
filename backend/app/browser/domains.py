"""Derive the cookie domains that belong to one platform.

The cookie snapshot of a platform must only contain its own cookies: a Taobao
session injected into a JD browser would look like a ticket that suddenly
appears on a foreign device - a classic risk-engine trigger.
"""

from __future__ import annotations

from collections.abc import Iterable
from urllib.parse import urlparse

# Second level labels that are part of a public suffix (naive eTLD+1 handling).
_MULTI_LABEL_SUFFIXES = {"com", "net", "org", "gov", "edu", "co"}


def host_of(url: str) -> str:
    """Return the lowercase host of a URL (empty for unusable input)."""
    text = str(url or "").strip()
    if not text:
        return ""
    if "//" not in text:
        text = "//" + text
    try:
        return (urlparse(text).hostname or "").lower()
    except ValueError:
        return ""


def base_domain(host: str) -> str:
    """Reduce a host to its registrable domain (approximate eTLD+1).

    www.jd.com / m.jd.com / passport.jd.com -> jd.com
    login.taobao.com -> taobao.com
    shop.example.com.cn -> example.com.cn
    """
    name = str(host or "").strip().lstrip(".").lower()
    if not name:
        return ""
    labels = name.split(".")
    if len(labels) <= 2:
        return name
    if labels[-2] in _MULTI_LABEL_SUFFIXES and len(labels) >= 3:
        return ".".join(labels[-3:])
    return ".".join(labels[-2:])


def platform_domains(urls: Iterable[str]) -> tuple[str, ...]:
    """Collect the base domains of the given URLs (deduplicated, order kept)."""
    result: list[str] = []
    for url in urls:
        domain = base_domain(host_of(url))
        if domain and domain not in result:
            result.append(domain)
    return tuple(result)


# Sibling domains that belong to the same platform account. The Taobao
# collector also accepts detail.tmall.com product URLs, so the Tmall session
# has to stay inside the Taobao cookie scope.
PLATFORM_DOMAIN_ALIASES: dict[str, tuple[str, ...]] = {
    "taobao": ("taobao.com", "tmall.com"),
}


def platform_scope(platform_key: str, urls: Iterable[str]) -> tuple[str, ...]:
    """Full cookie domain scope of one platform (URL domains + known aliases)."""
    result: list[str] = list(platform_domains(urls))
    for domain in PLATFORM_DOMAIN_ALIASES.get(str(platform_key or "").lower(), ()):
        if domain not in result:
            result.append(domain)
    return tuple(result)
