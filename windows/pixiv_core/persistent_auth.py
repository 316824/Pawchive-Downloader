"""Windows-user encrypted persistence for the Pixiv session cookie jar.

Only cookies are stored; passwords and browser profile data never leave the
official login window.  Windows DPAPI binds the encrypted blob to the current
Windows user and machine, so the file is useless to another account.
"""
from __future__ import annotations

import base64
import ctypes
from ctypes import wintypes
import json
import os
from http.cookiejar import Cookie, CookieJar
from pathlib import Path
import tempfile
import time
from typing import Any

from .config import default_data_dir
from .session import has_login_cookie, is_pixiv_domain


MAX_AUTH_BYTES = 2 * 1024 * 1024
AUTH_FILENAME = "pixiv-session.dpapi"


class PersistentAuthError(RuntimeError):
    """Raised when the encrypted local session cannot be read or written."""


class _DataBlob(ctypes.Structure):
    _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_ubyte))]


def _dpapi_available() -> bool:
    return os.name == "nt" and hasattr(ctypes, "windll")


def _blob(data: bytes):
    raw = bytes(data)
    if not raw:
        raise PersistentAuthError("Pixiv 登录态为空。")
    buffer = ctypes.create_string_buffer(raw)
    return _DataBlob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte))), buffer


def _protect(data: bytes) -> bytes:
    if not _dpapi_available():
        raise PersistentAuthError("当前系统不支持 Windows DPAPI。")
    source, keepalive = _blob(data)
    result = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptProtectData.argtypes = [
        ctypes.POINTER(_DataBlob), wintypes.LPCWSTR, ctypes.POINTER(_DataBlob),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptProtectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    if not crypt32.CryptProtectData(
        ctypes.byref(source), "Pixiv Downloader session", None, None, None,
        0x01, ctypes.byref(result)
    ):
        raise PersistentAuthError(f"Windows 无法保护 Pixiv 登录态（错误 {kernel32.GetLastError()}）。")
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(result.pbData)


def _unprotect(data: bytes) -> bytes:
    if not _dpapi_available():
        raise PersistentAuthError("当前系统不支持 Windows DPAPI。")
    source, keepalive = _blob(data)
    result = _DataBlob()
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    crypt32.CryptUnprotectData.argtypes = [
        ctypes.POINTER(_DataBlob), ctypes.POINTER(wintypes.LPWSTR), ctypes.POINTER(_DataBlob),
        wintypes.LPVOID, wintypes.LPVOID, wintypes.DWORD, ctypes.POINTER(_DataBlob),
    ]
    crypt32.CryptUnprotectData.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [wintypes.HLOCAL]
    kernel32.LocalFree.restype = wintypes.HLOCAL
    if not crypt32.CryptUnprotectData(
        ctypes.byref(source), None, None, None, None, 0x01, ctypes.byref(result)
    ):
        raise PersistentAuthError("本机无法解密已保存的 Pixiv 登录态。")
    try:
        return ctypes.string_at(result.pbData, result.cbData)
    finally:
        kernel32.LocalFree(result.pbData)


def _cookie_document(jar: CookieJar) -> bytes:
    cookies = []
    for cookie in jar:
        domain = str(cookie.domain or "")
        path = str(cookie.path or "/")
        if not is_pixiv_domain(domain) or not cookie.name or not cookie.value:
            continue
        cookies.append({
            "name": str(cookie.name), "value": str(cookie.value),
            "domain": domain, "path": path, "secure": bool(cookie.secure),
            "expires": cookie.expires,
        })
    if not cookies:
        raise PersistentAuthError("没有可保存的 Pixiv Cookie。")
    payload = {"version": 1, "saved_at": int(time.time()), "cookies": cookies}
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    if len(encoded) > MAX_AUTH_BYTES:
        raise PersistentAuthError("Pixiv 登录态数据超过安全大小限制。")
    return encoded


def _cookie_from_mapping(value: Any) -> Cookie:
    if not isinstance(value, dict):
        raise ValueError("Cookie 记录格式错误。")
    name, token = str(value.get("name") or ""), str(value.get("value") or "")
    domain = str(value.get("domain") or "")
    path = str(value.get("path") or "/")
    if not name or not token or not is_pixiv_domain(domain) or not path.startswith("/"):
        raise ValueError("Cookie 记录不属于 Pixiv。")
    expires = value.get("expires")
    if expires is not None:
        try:
            expires = int(expires)
        except (TypeError, ValueError):
            expires = None
    return Cookie(
        version=0, name=name, value=token, port=None, port_specified=False,
        domain=domain, domain_specified=domain.startswith("."),
        domain_initial_dot=domain.startswith("."), path=path, path_specified=True,
        secure=bool(value.get("secure")), expires=expires, discard=expires is None,
        comment=None, comment_url=None, rest={}, rfc2109=False,
    )


def _jar_from_document(data: bytes) -> CookieJar:
    if len(data) > MAX_AUTH_BYTES:
        raise PersistentAuthError("已保存的 Pixiv 登录态超过安全大小限制。")
    try:
        payload = json.loads(data.decode("utf-8"))
        records = payload.get("cookies") if isinstance(payload, dict) and payload.get("version") == 1 else None
        if not isinstance(records, list) or not records:
            raise ValueError
        jar = CookieJar()
        for record in records:
            jar.set_cookie(_cookie_from_mapping(record))
        return jar
    except (UnicodeError, ValueError, TypeError, json.JSONDecodeError) as exc:
        raise PersistentAuthError("已保存的 Pixiv 登录态文件损坏。") from exc


def auth_path(path: str | Path | None = None) -> Path:
    return Path(path).expanduser() if path else default_data_dir() / AUTH_FILENAME


def save_cookie_jar(jar: CookieJar, path: str | Path | None = None) -> Path:
    target = auth_path(path).resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    encrypted = _protect(_cookie_document(jar))
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=target.parent, prefix=f".{target.name}.", delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(base64.b64encode(encrypted))
        os.replace(temporary, target)
        return target
    except OSError as exc:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
        raise PersistentAuthError(f"无法保存 Pixiv 登录态：{exc}") from exc


def load_cookie_jar(path: str | Path | None = None) -> CookieJar | None:
    target = auth_path(path).resolve()
    if not target.is_file():
        return None
    try:
        raw = target.read_bytes()
        if len(raw) > MAX_AUTH_BYTES * 2:
            raise PersistentAuthError("已保存的 Pixiv 登录态超过安全大小限制。")
        jar = _jar_from_document(_unprotect(base64.b64decode(raw, validate=True)))
        return jar if has_login_cookie(jar) else None
    except (OSError, ValueError, base64.binascii.Error) as exc:
        raise PersistentAuthError("无法读取已保存的 Pixiv 登录态。") from exc


def clear_saved_auth(path: str | Path | None = None) -> None:
    try:
        auth_path(path).resolve().unlink(missing_ok=True)
    except OSError as exc:
        raise PersistentAuthError(f"无法清除已保存的 Pixiv 登录态：{exc}") from exc


# Public aliases used by the Qt login dialog.  Keep the storage primitives
# above explicit for tests and callers that need a custom path.
def save_persisted_cookies(jar: CookieJar, path: str | Path | None = None) -> Path:
    return save_cookie_jar(jar, path)


def load_persisted_cookies(path: str | Path | None = None) -> CookieJar | None:
    return load_cookie_jar(path)


def clear_persisted_cookies(path: str | Path | None = None) -> None:
    return clear_saved_auth(path)
