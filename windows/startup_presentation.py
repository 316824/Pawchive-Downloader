"""First-show placement and native caption dragging, outside download logic."""
from __future__ import annotations

import weakref

from PySide6.QtCore import QObject, QEvent, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QAbstractButton, QWidget


def center_startup_window(window, screen=None):
    """Use Qt's logical work-area coordinates, including other monitors' origins."""
    if window.isMaximized() or window.isFullScreen():
        return False
    application = QApplication.instance()
    if application is None:
        return False
    screen = (screen or application.screenAt(QCursor.pos())
              or window.screen() or application.primaryScreen())
    if screen is None:
        return False
    available = screen.availableGeometry()
    if not available.isValid():
        return False
    frame = window.frameGeometry()
    frame.moveCenter(available.center())
    # A screen smaller than the application's minimum still needs an
    # accessible caption; keep the window horizontally centered.
    if frame.height() > available.height():
        frame.moveTop(available.top())
    window.move(frame.topLeft())
    return True


class StartupPresentation(QObject):
    """Let Windows move the surface without per-move Python/effect repainting."""

    def __init__(self, window):
        super().__init__(window)
        self._window = weakref.ref(window)
        self._application = QApplication.instance()
        self._closed = False
        self._native_move = False
        if self._application is not None:
            # App's input effects are an application filter too. Last installed
            # runs first, so a native caption gesture never creates particles.
            self._application.installEventFilter(self)
            self._application.aboutToQuit.connect(self.close)
        window.destroyed.connect(self._destroyed)

    def _is_caption(self, widget, window):
        bar = getattr(window, '_pawchive_window_chrome', None)
        if (bar is None or not isinstance(widget, QWidget)
                or QWidget.window(widget) is not window):
            return False
        current = widget
        while current is not None and current is not bar:
            if isinstance(current, QAbstractButton):
                return False
            current = current.parentWidget()
        return current is bar

    def eventFilter(self, widget, event):
        if self._closed or event.type() != QEvent.Type.MouseButtonPress:
            return False
        window = self._window()
        if (window is None or event.button() != Qt.MouseButton.LeftButton
                or window.isFullScreen() or not self._is_caption(widget, window)):
            return False
        application = self._application
        if (application is None or application.activeModalWidget() not in (None, window)
                or application.activePopupWidget() not in (None, window)
                or application.platformName() != 'windows'):
            return False
        try:
            handle = window.windowHandle()
            if handle is None:
                return False
            self._native_move = True
            moved = bool(handle.startSystemMove())
            if moved:
                event.accept()
                return True
        except (RuntimeError, AttributeError, OSError):
            pass
        finally:
            self._native_move = False
        # Unsupported shells retain the existing caption's move behavior.
        return False

    def _destroyed(self, *_):
        self._closed = True

    def close(self):
        if not self._closed:
            self._closed = True
            if self._application is not None:
                try:
                    self._application.removeEventFilter(self)
                except RuntimeError:
                    pass


def prepare_startup_window(window):
    """Attach once; waking from tray later must retain the user's placement."""
    existing = getattr(window, '_startup_presentation', None)
    if existing is None:
        center_startup_window(window)
        existing = StartupPresentation(window)
        window._startup_presentation = existing
    return existing
