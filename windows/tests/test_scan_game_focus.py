"""The auto-queue mouse toggle keeps Snake playable and keyboard accessible."""
import os
from pathlib import Path
import sys
import tempfile
import unittest

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QWidget
from shiboken6 import delete, isValid

import download_pawchive_images as desktop


class ScanGameFocusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_scan_focus_')
        self.host = QWidget()
        self.host.settings = QSettings(str(Path(self.temp.name) / 'settings.ini'),
                                       QSettings.Format.IniFormat)
        self.host.lang = '简体中文'
        self.dialog = desktop.ScanAnimation(self.host)
        self.dialog.show()
        self.dialog.activateWindow()
        self.qt.processEvents()
        self.game = self.dialog.game
        self.game._timer.stop()
        self.game.setFocus()
        self.qt.processEvents()
        self.assertIs(self.qt.focusWidget(), self.game)

    def tearDown(self):
        if isValid(self.host):
            delete(self.host)
        self.qt.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.temp.cleanup()

    def test_mouse_toggle_keeps_actual_key_target_and_remembers_setting(self):
        control = self.dialog.auto_queue_check
        for checked, key, direction in ((True, Qt.Key.Key_W, (0, -1)),
                                         (False, Qt.Key.Key_Down, (0, 1))):
            with self.subTest(checked=checked):
                QTest.mouseClick(control, Qt.MouseButton.LeftButton,
                                 pos=QPoint(8, control.height() // 2))
                self.qt.processEvents()
                self.assertEqual(control.isChecked(), checked)
                self.assertEqual(self.host.settings.value('download/scan_auto_confirm',
                                                         False, type=bool), checked)
                self.assertIs(self.qt.focusWidget(), self.game)
                # Send to Qt's real focus widget, without re-focusing the game.
                QTest.keyClick(self.qt.focusWidget(), key)
                self.assertEqual(self.game.next_direction, direction)

    def test_tab_navigation_and_space_toggle_remain_available(self):
        QTest.keyClick(self.game, Qt.Key.Key_Tab)
        self.qt.processEvents()
        control = self.dialog.auto_queue_check
        self.assertIs(self.qt.focusWidget(), control)
        QTest.keyClick(control, Qt.Key.Key_Space)
        self.assertTrue(control.isChecked())
        self.assertIs(self.qt.focusWidget(), control)
        QTest.keyClick(control, Qt.Key.Key_Tab,
                       Qt.KeyboardModifier.ShiftModifier)
        self.assertIs(self.qt.focusWidget(), self.game)
        QTest.keyClick(self.qt.focusWidget(), Qt.Key.Key_W)
        self.assertEqual(self.game.next_direction, (0, -1))

    def test_mouse_toggle_during_completion_does_not_resume_game(self):
        calls = []
        self.dialog.show_completion(3, lambda: calls.append(True), automatic=True)
        QTest.mouseClick(self.dialog.auto_queue_check, Qt.MouseButton.LeftButton,
                         pos=QPoint(8, self.dialog.auto_queue_check.height() // 2))
        self.assertTrue(self.game._finishing)
        self.assertFalse(self.game._timer.isActive())
        self.dialog.finish_completion()
        self.assertEqual(calls, [True])
        self.assertFalse(self.dialog.isVisible())


if __name__ == '__main__':
    unittest.main()
