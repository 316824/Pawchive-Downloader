"""Keep the main window's existing taskbar group when the tray brand changes.

The process identity may identify XphOS notifications.  Only the main native
window receives the legacy taskbar identity; no settings or download data move.
"""
from __future__ import annotations

from contextlib import contextmanager
import ctypes
import os
import uuid
import weakref

from PySide6.QtCore import QEvent, QObject
from PySide6.QtGui import QPlatformSurfaceEvent
from PySide6.QtWidgets import QApplication


TASKBAR_APP_ID = 'Pawchive.Downloader.Windows'


class _GUID(ctypes.Structure):
    _fields_ = [('data1', ctypes.c_uint32), ('data2', ctypes.c_uint16),
                ('data3', ctypes.c_uint16), ('data4', ctypes.c_ubyte * 8)]


class _PROPERTYKEY(ctypes.Structure):
    _fields_ = [('fmtid', _GUID), ('pid', ctypes.c_uint32)]


class _VariantValue(ctypes.Union):
    # PROPVARIANT includes counted pointer structures as well as scalar values.
    # Its value union is 16 bytes on Win64, 8 on Win32 (not just one pointer).
    _fields_ = [('pointer', ctypes.c_void_p),
                ('storage', ctypes.c_ubyte * (16 if ctypes.sizeof(ctypes.c_void_p) == 8 else 8))]


class _PROPVARIANT(ctypes.Structure):
    _fields_ = [('vt', ctypes.c_uint16), ('reserved1', ctypes.c_uint16),
                ('reserved2', ctypes.c_uint16), ('reserved3', ctypes.c_uint16),
                ('value', _VariantValue)]


_IID_PROPERTY_STORE = _GUID.from_buffer_copy(uuid.UUID('886d8eeb-8cf2-4446-8d02-cdba1dbdcf99').bytes_le)
_APP_ID_KEY = _PROPERTYKEY(
    _GUID.from_buffer_copy(uuid.UUID('9f4c2855-9f79-4b39-a8d0-e1d42de1d5f3').bytes_le), 5)


def _method(instance, index, *arguments):
    table = ctypes.cast(instance, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *arguments)(table[index])


@contextmanager
def _property_store(hwnd):
    """Own the interface and any COM initialization for one synchronous call."""
    if os.name != 'nt' or not hwnd:
        raise OSError('A native Windows window is required')
    ole = ctypes.windll.ole32
    ole.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    ole.CoInitializeEx.restype = ctypes.c_long
    ole.CoUninitialize.argtypes = []
    ole.CoUninitialize.restype = None
    initialized = int(ole.CoInitializeEx(None, 2))
    if initialized < 0 and initialized != -2147417850:  # RPC_E_CHANGED_MODE
        raise OSError(initialized, 'Could not initialize COM')
    instance = ctypes.c_void_p()
    try:
        acquire = ctypes.windll.shell32.SHGetPropertyStoreForWindow
        acquire.argtypes = [ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)]
        acquire.restype = ctypes.c_long
        result = int(acquire(hwnd, ctypes.byref(_IID_PROPERTY_STORE), ctypes.byref(instance)))
        if result < 0 or not instance.value:
            raise OSError(result, 'Could not open the window property store')
        yield instance
    finally:
        try:
            if instance.value:
                _method(instance, 2)(instance)  # IUnknown::Release
        finally:
            if initialized in (0, 1):
                ole.CoUninitialize()


def _set_window_identity(hwnd, identity=TASKBAR_APP_ID):
    value = _PROPVARIANT()  # VT_EMPTY removes the property before HWND destruction.
    text = None
    if identity is not None:
        text = ctypes.create_unicode_buffer(identity)
        value.vt = 31  # VT_LPWSTR; SetValue copies this borrowed buffer.
        value.value.pointer = ctypes.cast(text, ctypes.c_void_p).value
    with _property_store(hwnd) as store:
        result = int(_method(store, 6, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(
            store, ctypes.byref(_APP_ID_KEY), ctypes.byref(value)))
        if result < 0:
            raise OSError(result, 'Could not set the window taskbar identity')
    # Do not PropVariantClear the borrowed Python-owned string.


def _get_window_identity(hwnd):
    """Read back the native value for isolated integration tests."""
    value = _PROPVARIANT()
    with _property_store(hwnd) as store:
        result = int(_method(store, 5, ctypes.POINTER(_PROPERTYKEY), ctypes.POINTER(_PROPVARIANT))(
            store, ctypes.byref(_APP_ID_KEY), ctypes.byref(value)))
        try:
            if result < 0:
                raise OSError(result, 'Could not read the window taskbar identity')
            if value.vt == 0:
                return None
            if value.vt != 31:
                raise ValueError('Unexpected window identity value type')
            return ctypes.wstring_at(value.value.pointer) if value.value.pointer else ''
        finally:
            clear = ctypes.windll.ole32.PropVariantClear
            clear.argtypes = [ctypes.POINTER(_PROPVARIANT)]
            clear.restype = ctypes.c_long
            clear(ctypes.byref(value))  # This output string is COM-owned.


class WindowTaskbarIdentity(QObject):
    """Follow only the main window, without touching Qt's private tray HWND."""

    def __init__(self, window):
        super().__init__(window)
        self._window = weakref.ref(window)
        self._hwnd = 0
        self._busy = False
        self._closed = False
        self._surface_dying = False
        self.last_error = None
        application = QApplication.instance()
        self._native = (os.name == 'nt' and application is not None
                        and application.platformName() == 'windows')
        if self._native:
            window.installEventFilter(self)
            application.aboutToQuit.connect(self.close)
            window.destroyed.connect(self._destroyed)
            self._refresh(create=True)

    def _replace(self, hwnd):
        if self._busy or self._closed or hwnd == self._hwnd:
            return
        self._busy = True
        try:
            previous, self._hwnd = self._hwnd, 0
            if previous:
                try:
                    _set_window_identity(previous, None)
                except (OSError, ValueError, TypeError, AttributeError):
                    pass  # The previous native window may already be gone.
            if hwnd:
                _set_window_identity(hwnd)
                self._hwnd = hwnd
            self.last_error = None
        except (OSError, ValueError, TypeError, AttributeError) as error:
            self.last_error = str(error)
        finally:
            self._busy = False

    def _refresh(self, create=False):
        if self._closed or self._busy or self._surface_dying or not self._native:
            return
        window = self._window()
        if window is not None:
            try:
                # effectiveWinId never creates a replacement during destruction.
                self._replace(int((window.winId() if create else window.effectiveWinId()) or 0))
            except (RuntimeError, OSError, ValueError, TypeError, AttributeError) as error:
                self.last_error = str(error)

    def eventFilter(self, watched, event):
        if not self._closed and watched is self._window():
            if event.type() == QEvent.Type.PlatformSurface:
                if event.surfaceEventType() == QPlatformSurfaceEvent.SurfaceEventType.SurfaceAboutToBeDestroyed:
                    self._surface_dying = True
                    self._replace(0)
                else:
                    self._surface_dying = False
                    self._refresh()
            elif event.type() == QEvent.Type.WinIdChange:
                self._refresh()
        return False

    def _destroyed(self, *_):
        self._hwnd = 0
        self._closed = True

    def close(self):
        if self._closed:
            return
        self._replace(0)
        self._closed = True
        window = self._window()
        if window is not None and self._native:
            try:
                window.removeEventFilter(self)
            except RuntimeError:
                pass


def attach_window_identity(window):
    """Attach once before show(); the window keeps the helper alive."""
    existing = getattr(window, '_taskbar_identity', None)
    if existing is None:
        existing = WindowTaskbarIdentity(window)
        window._taskbar_identity = existing
    return existing
