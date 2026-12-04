"""Taskbar grouping survives notification rebranding and native HWND changes."""
import ctypes
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import window_taskbar_identity as identity
from PySide6.QtCore import QEvent
from PySide6.QtGui import QPlatformSurfaceEvent
from PySide6.QtWidgets import QApplication, QWidget


class NativeLayoutTests(unittest.TestCase):
    def test_native_structures_have_sdk_sizes(self):
        self.assertEqual(ctypes.sizeof(identity._GUID), 16)
        self.assertEqual(ctypes.sizeof(identity._PROPERTYKEY), 20)
        self.assertEqual(ctypes.sizeof(identity._PROPVARIANT),
                         24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16)

    @unittest.skipUnless(os.name == 'nt', 'Windows API')
    def test_com_acquisition_failure_balances_only_owned_initialization(self):
        for result, expected in [(0, 1), (1, 1), (-2147417850, 0)]:
            with self.subTest(initialization=result):
                ole = SimpleNamespace(CoInitializeEx=MagicMock(return_value=result),
                    CoUninitialize=MagicMock())
                shell = SimpleNamespace(SHGetPropertyStoreForWindow=MagicMock(return_value=-2147467259))
                with patch.object(identity.ctypes.windll, 'ole32', ole), \
                        patch.object(identity.ctypes.windll, 'shell32', shell), \
                        patch.object(identity, '_method') as method:
                    with self.assertRaises(OSError):
                        with identity._property_store(123):
                            self.fail('Failed acquisition must not yield')
                self.assertEqual(ole.CoUninitialize.call_count, expected)
                method.assert_not_called()

    @unittest.skipUnless(os.name == 'nt', 'Windows API')
    def test_interface_and_com_are_released_if_client_raises(self):
        ole = SimpleNamespace(CoInitializeEx=MagicMock(return_value=0), CoUninitialize=MagicMock())
        def acquire(hwnd, iid, output):
            ctypes.cast(output, ctypes.POINTER(ctypes.c_void_p)).contents.value = 123
            return 0
        shell = SimpleNamespace(SHGetPropertyStoreForWindow=MagicMock(side_effect=acquire))
        release = MagicMock()
        with patch.object(identity.ctypes.windll, 'ole32', ole), \
                patch.object(identity.ctypes.windll, 'shell32', shell), \
                patch.object(identity, '_method', return_value=release) as method:
            with self.assertRaises(ValueError):
                with identity._property_store(456):
                    raise ValueError('client failure')
        self.assertEqual(method.call_args.args[1], 2)
        release.assert_called_once()
        ole.CoUninitialize.assert_called_once()

    def test_setter_uses_borrowed_unicode_and_reports_hresult_failure(self):
        seen = []
        @contextmanager
        def store(hwnd):
            self.assertEqual(hwnd, 123)
            yield object()
        def set_value(instance, key, value):
            native = ctypes.cast(value, ctypes.POINTER(identity._PROPVARIANT)).contents
            seen.append((native.vt, ctypes.wstring_at(native.value.pointer) if native.vt else None))
            return 0
        with patch.object(identity, '_property_store', store), \
                patch.object(identity, '_method', return_value=set_value):
            identity._set_window_identity(123)
            identity._set_window_identity(123, None)
        self.assertEqual(seen, [(31, identity.TASKBAR_APP_ID), (0, None)])
        with patch.object(identity, '_property_store', store), \
                patch.object(identity, '_method', return_value=lambda *_: -2147467259):
            with self.assertRaises(OSError):
                identity._set_window_identity(123)


class WindowLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.application = QApplication.instance() or QApplication([])

    def test_main_window_only_attaches_once_and_tracks_surface_changes(self):
        window, unrelated = QWidget(), QWidget()
        app = SimpleNamespace(platformName=lambda: 'windows', aboutToQuit=MagicMock())
        with patch.object(identity.QApplication, 'instance', return_value=app), \
                patch.object(identity.os, 'name', 'nt'), \
                patch.object(identity, '_set_window_identity') as setter:
            tracker = identity.attach_window_identity(window)
            self.assertIs(identity.attach_window_identity(window), tracker)
            self.assertIs(tracker.parent(), window)
            self.assertFalse(hasattr(unrelated, '_taskbar_identity'))
            self.assertTrue(tracker._hwnd)
            setter.assert_called_with(tracker._hwnd)
            old = tracker._hwnd
            destroyed = SimpleNamespace(type=lambda: QEvent.Type.PlatformSurface,
                surfaceEventType=lambda: QPlatformSurfaceEvent.SurfaceEventType.SurfaceAboutToBeDestroyed)
            tracker.eventFilter(window, destroyed)
            setter.assert_called_with(old, None)
            self.assertEqual(tracker._hwnd, 0)
            setter.reset_mock()
            tracker.eventFilter(window, QEvent(QEvent.Type.WinIdChange))
            setter.assert_not_called()  # Never resurrect a dying native surface.
            created = SimpleNamespace(type=lambda: QEvent.Type.PlatformSurface,
                surfaceEventType=lambda: QPlatformSurfaceEvent.SurfaceEventType.SurfaceCreated)
            tracker.eventFilter(window, created)
            self.assertEqual(tracker._hwnd, int(window.effectiveWinId()))
            self.assertTrue(setter.called)
            tracker.close()
            self.assertEqual(tracker._hwnd, 0)
            setter.assert_called_with(old, None)
            setter.reset_mock()
            tracker.close()
            setter.assert_not_called()
        window.close()
        unrelated.close()

    def test_failed_setter_is_nonfatal_and_can_retry(self):
        window = QWidget()
        app = SimpleNamespace(platformName=lambda: 'windows', aboutToQuit=MagicMock())
        with patch.object(identity.QApplication, 'instance', return_value=app), \
                patch.object(identity.os, 'name', 'nt'), \
                patch.object(identity, '_set_window_identity', side_effect=OSError('denied')):
            tracker = identity.attach_window_identity(window)
            self.assertEqual(tracker._hwnd, 0)
            self.assertIn('denied', tracker.last_error)
        with patch.object(identity, '_set_window_identity') as setter:
            tracker._refresh()
            self.assertTrue(tracker._hwnd)
            self.assertIsNone(tracker.last_error)
            tracker.close()
            self.assertTrue(setter.called)
        window.close()


@unittest.skipUnless(os.name == 'nt', 'Native Windows integration')
class IsolatedNativeTests(unittest.TestCase):
    def test_native_readback_recreation_and_progress_in_isolated_process(self):
        script = r'''
import ctypes
from unittest.mock import patch
from PySide6.QtWidgets import QApplication, QWidget
import window_taskbar_identity as identity
from window_taskbar_identity import attach_window_identity, _get_window_identity, _set_window_identity, TASKBAR_APP_ID
from windows_taskbar import TaskbarProgress
set_process_id = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
set_process_id.argtypes = [ctypes.c_wchar_p]
set_process_id.restype = ctypes.c_long
assert set_process_id('XphOS') >= 0
app = QApplication([])
assert app.platformName() == 'windows'
control = QWidget()
baseline = TaskbarProgress(control)
supported, baseline_error = baseline._object is not None, baseline.last_error
assert supported or baseline_error == -2147467263, baseline_error
baseline.close()
control.destroy()
window = QWidget()
tracker = attach_window_identity(window)
assert tracker._hwnd == int(window.winId()), tracker.last_error
assert _get_window_identity(tracker._hwnd) == TASKBAR_APP_ID
other = QWidget()
assert _get_window_identity(int(other.winId())) is None
progress = TaskbarProgress(window)
assert (progress._object is not None) == supported
for operation in (lambda: progress.set_value(37, 215), progress.set_paused, progress.clear):
    assert operation() == supported, progress.last_error
    if not supported:
        assert progress.last_error == baseline_error
progress.close()
for _ in range(40):
    hwnd = int(window.winId())
    assert _get_window_identity(hwnd) == TASKBAR_APP_ID
    window.destroy()
    assert tracker._hwnd == 0
    new = int(window.winId())
    assert tracker._hwnd == new, tracker.last_error
    assert _get_window_identity(new) == TASKBAR_APP_ID
cleared_while_alive = []
original_setter = identity._set_window_identity
def record_clear(hwnd, value=TASKBAR_APP_ID):
    if value is None:
        cleared_while_alive.append(_get_window_identity(hwnd))
    return original_setter(hwnd, value)
with patch.object(identity, '_set_window_identity', side_effect=record_clear):
    window.destroy()
assert cleared_while_alive == [TASKBAR_APP_ID], cleared_while_alive
window.winId()
tracker.close()
assert _get_window_identity(int(window.winId())) is None
other.destroy()
window.destroy()
app.processEvents()
print('native identity, HWND recreation and taskbar progress passed')
if not supported:
    print('Current shell returns E_NOTIMPL for ITaskbarList3 before and after identity attachment')
    raise SystemExit(77)
'''
        env = dict(os.environ, QT_QPA_PLATFORM='windows')
        result = subprocess.run([sys.executable, '-c', script],
            cwd=str(Path(__file__).resolve().parents[1]), env=env,
            text=True, capture_output=True, timeout=45)
        if result.returncode == 77:
            self.skipTest('Native identity and cleanup passed; taskbar needs an interactive user shell (E_NOTIMPL)')
        self.assertEqual(result.returncode, 0, result.stdout + '\n' + result.stderr)
        self.assertIn('taskbar progress passed', result.stdout)


if __name__ == '__main__':
    unittest.main()
