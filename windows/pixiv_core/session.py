"""Consent-based, least-privilege Pixiv browser-session reader.

This module never reads a browser profile until its caller has received the
user's consent.  It returns one browser's in-memory ``CookieJar`` and filters
the result to Pixiv domains and unexpired cookies.  No cookie value is logged
or written to disk.
"""
from __future__ import annotations

import copy
import importlib
import json
import re
import time
from http.cookiejar import Cookie, CookieJar
from typing import Any, Mapping

from bs4 import BeautifulSoup


_USER_ID_RE = re.compile(r"^[1-9][0-9]{0,19}$")
_BROWSER_NAMES = ("edge", "chrome", "firefox")
_BROWSER_LABELS = {"edge": "Edge", "chrome": "Chrome", "firefox": "Firefox"}


def is_pixiv_domain(value: str | None) -> bool:
    """Return whether *value* is ``pixiv.net`` or one of its subdomains."""
    domain = str(value or "").strip().lstrip(".").rstrip(".").lower()
    return domain == "pixiv.net" or domain.endswith(".pixiv.net")


def _is_unexpired(cookie: Cookie, now: float | None = None) -> bool:
    expires = getattr(cookie, "expires", None)
    return expires is None or float(expires) > (time.time() if now is None else now)


def _normalized_domain(cookie: Cookie) -> str:
    return str(getattr(cookie, "domain", "")).strip().lstrip(".").rstrip(".").lower()


def _is_allowed_cookie(cookie: Cookie, now: float | None = None) -> bool:
    domain = _normalized_domain(cookie)
    path = str(getattr(cookie, "path", "/") or "/")
    return is_pixiv_domain(domain) and path == "/" and bool(getattr(cookie, "name", "")) and bool(getattr(cookie, "value", "")) and _is_unexpired(cookie, now)


def has_login_cookie(jar: CookieJar, now: float | None = None) -> bool:
    """Return whether *jar* contains a live root/www Pixiv ``PHPSESSID``."""
    for cookie in jar:
        if not _is_allowed_cookie(cookie, now):
            continue
        if _normalized_domain(cookie) not in {"pixiv.net", "www.pixiv.net"}:
            continue
        if str(getattr(cookie, "name", "")).lower() == "phpsessid":
            return True
    return False


def _copy_filtered_cookies(source: Any, now: float | None = None) -> CookieJar:
    result = CookieJar()
    try:
        iterator = iter(source)
    except TypeError:
        return result
    for cookie in iterator:
        if isinstance(cookie, Cookie) and _is_allowed_cookie(cookie, now):
            result.set_cookie(copy.copy(cookie))
    return result


def _classify_browser_error(error: BaseException) -> str:
    """Map provider internals to safe, user-facing categories."""
    text = f"{type(error).__name__} {error}".lower()
    if any(token in text for token in ("permission", "access denied", "locked", "in use", "database")):
        return "浏览器 Cookie 数据库被占用或当前账户无权读取"
    if any(token in text for token in ("decrypt", "dpapi", "aes", "key", "encrypt", "app-bound", "app bound")):
        return "浏览器 Cookie 受到系统加密保护，当前读取方式无法解密"
    if any(token in text for token in ("not found", "no such file", "cannot find", "cookie file")):
        return "未找到该浏览器的 Pixiv Cookie 数据"
    return "读取浏览器 Cookie 失败"


def _provider_module() -> Any:
    try:
        return importlib.import_module("browser_cookie3")
    except ImportError as exc:
        raise RuntimeError("自动读取浏览器 Cookie 需要先安装 browser-cookie3") from exc


def _read_one_browser(module: Any, browser: str) -> CookieJar:
    provider = getattr(module, browser, None)
    if not callable(provider):
        raise RuntimeError("该浏览器读取器不可用")
    source = provider(domain_name="pixiv.net")
    return _copy_filtered_cookies(source)


def read_browser_pixiv_cookies(browser: str = "auto") -> CookieJar:
    """Read one browser's Pixiv cookies after explicit user consent.

    ``auto`` tries Edge, Chrome, then Firefox independently and returns the
    first jar containing a live Pixiv session.  It never merges browsers, so a
    second browser cannot silently replace the user's active account.
    """
    selected = str(browser or "auto").strip().lower()
    if selected != "auto" and selected not in _BROWSER_NAMES:
        raise ValueError("只支持 auto、edge、chrome 或 firefox。")
    module = _provider_module()
    candidates = _BROWSER_NAMES if selected == "auto" else (selected,)
    failures: list[str] = []
    for name in candidates:
        try:
            jar = _read_one_browser(module, name)
        except Exception as exc:
            failures.append(f"{_BROWSER_LABELS[name]}：{_classify_browser_error(exc)}")
            continue
        if has_login_cookie(jar):
            return jar
        failures.append(f"{_BROWSER_LABELS[name]}：未发现有效的 Pixiv 登录会话")
    detail = "；".join(failures)
    if selected == "auto":
        raise RuntimeError(f"未能自动读取 Pixiv 登录态。{detail}")
    raise RuntimeError(f"{_BROWSER_LABELS[selected]}：未能读取 Pixiv 登录态。{detail}")


def session_user_id(html: str) -> str:
    """Extract the logged-in Pixiv user ID from page metadata, if present."""
    soup = BeautifulSoup(str(html or ""), "html.parser")
    candidates: list[Any] = []
    for tag in soup.select("meta#meta-global-data, meta#meta-preload-data, meta[name='global-data']"):
        raw = tag.get("content")
        if raw:
            candidates.append(raw)
    for script in soup.select("script#__NEXT_DATA__, script[type='application/json']"):
        raw = script.string or script.get_text()
        if raw:
            candidates.append(raw)

    def decode(value: Any) -> Any:
        if isinstance(value, (Mapping, list)):
            return value
        try:
            return json.loads(str(value))
        except (TypeError, ValueError, json.JSONDecodeError):
            return None

    def find(value: Any, *, trusted: bool = False) -> str:
        if isinstance(value, Mapping):
            # These keys are user/session containers in Pixiv's current and
            # legacy page payloads; avoid accepting arbitrary artwork IDs.
            for key in ("userData", "user", "self", "currentUser", "userInfo", "gaUserData"):
                child = value.get(key)
                if isinstance(child, Mapping):
                    for id_key in ("id", "userId", "user_id", "user_id_str"):
                        candidate = str(child.get(id_key) or "").strip()
                        if _USER_ID_RE.fullmatch(candidate):
                            return candidate
                    found = find(child, trusted=True)
                    if found:
                        return found
            for key, child in value.items():
                if isinstance(child, str) and key in {
                    "serverSerializedPreloadedState", "serializedPreloadedState", "preloadedState"
                }:
                    found = find(decode(child), trusted=True)
                    if found:
                        return found
                if isinstance(child, Mapping) and (trusted or key in {
                    "props", "pageProps", "data", "api", "preloadedState", "serverSerializedPreloadedState"
                }):
                    found = find(child, trusted=True)
                    if found:
                        return found
        return ""

    for raw in candidates:
        found = find(decode(raw), trusted=False)
        if found:
            return found
    return ""

