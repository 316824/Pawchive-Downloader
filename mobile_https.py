"""Verified HTTPS for the Android Python runtime, with a packaged CA bundle.

Android's platform trust store is not an OpenSSL CA directory.  The embedded
Python runtime therefore needs an explicit public-root bundle.  This adapter
only supplies that trust configuration; urllib still owns requests, redirects,
timeouts and responses.  Desktop callers retain the standard library behavior.
"""
from __future__ import annotations

import os
from pathlib import Path
import socket
import ssl
import sys
import threading
from urllib.request import urlopen as _stdlib_urlopen


CA_RESOURCE_ERROR = "HTTPS 证书资源缺失或损坏，请安装包含完整证书的新版本 APK。"
UNSAFE_CONTEXT_ERROR = "HTTPS 连接必须开启证书和主机名校验。"
_context = None
_context_lock = threading.Lock()


def is_android():
    """Cover CPython Android as well as p4a runtimes reporting Linux."""
    return (sys.platform == 'android' or hasattr(sys, 'getandroidapilevel')
            or bool(os.environ.get('ANDROID_ARGUMENT')))


def _certificate_path():
    try:
        import certifi
        path = Path(certifi.where())
        if not path.is_file() or path.stat().st_size == 0:
            raise OSError('The packaged CA bundle is unavailable')
        return os.fspath(path)
    except (ImportError, OSError, RuntimeError, TypeError, ValueError) as error:
        raise ssl.SSLError(CA_RESOURCE_ERROR) from error


def _build_context():
    try:
        context = ssl.create_default_context(cafile=_certificate_path())
        context.check_hostname = True
        context.verify_mode = ssl.CERT_REQUIRED
        return context
    except (OSError, ValueError) as error:
        raise ssl.SSLError(CA_RESOURCE_ERROR) from error


def _android_context():
    """Initialize once in the requesting worker; failed initialization can retry."""
    global _context
    if _context is None:
        with _context_lock:
            if _context is None:
                _context = _build_context()
    return _context


def urlopen(url, data=None, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, *, context=None):
    """Preserve urllib's interface while retaining certificate verification."""
    if is_android():
        if context is None:
            context = _android_context()
        elif not isinstance(context, ssl.SSLContext):
            raise TypeError('context must be an SSLContext')
        if context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname:
            raise ssl.SSLError(UNSAFE_CONTEXT_ERROR)
    return _stdlib_urlopen(url, data=data, timeout=timeout, context=context)
