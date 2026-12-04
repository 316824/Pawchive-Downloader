"""Native caption dispatch and first-show placement without touching downloads."""
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QObject,QPointF,QRect,Qt,QEvent
from PySide6.QtGui import QMouseEvent
from PySide6.QtWidgets import QApplication,QWidget
from window_chrome import install_window_chrome
from startup_presentation import center_startup_window,prepare_startup_window


class StartupPresentationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])
    def setUp(self):
        self.window=QWidget();self.window.resize(640,420)
        self.chrome=install_window_chrome(self.window)
        self.window.show();self.app.processEvents()
    def tearDown(self):
        helper=getattr(self.window,'_startup_presentation',None)
        if helper:helper.close()
        self.window.close();self.window.deleteLater();self.app.processEvents()
    def event(self,target,button=Qt.MouseButton.LeftButton):
        local=QPointF(target.rect().center());global_pos=QPointF(target.mapToGlobal(local.toPoint()))
        return QMouseEvent(QEvent.Type.MouseButtonPress,local,global_pos,button,button,
                           Qt.KeyboardModifier.NoModifier)
    def test_center_uses_work_area_and_negative_monitor_coordinates_in_logical_units(self):
        for work,dpi in ((QRect(0,0,1920,1040),1),(QRect(-2560,80,2560,1360),1.5),
                         (QRect(1920,-1080,1920,1040),2)):
            screen=SimpleNamespace(availableGeometry=lambda:work,devicePixelRatio=lambda:dpi)
            self.assertTrue(center_startup_window(self.window,screen))
            delta=self.window.frameGeometry().center()-work.center()
            # QRect's inclusive integer center rounds negative coordinates
            # differently at an odd half pixel; placement stays within 1 DIP.
            self.assertLessEqual(abs(delta.x()),1);self.assertLessEqual(abs(delta.y()),1)
    def test_small_screen_keeps_caption_accessible_and_expanded_windows_unchanged(self):
        screen=SimpleNamespace(availableGeometry=lambda:QRect(100,-400,500,300))
        center_startup_window(self.window,screen)
        self.assertEqual(self.window.frameGeometry().top(),-400)
        with patch.object(self.window,'isMaximized',return_value=True):
            before=self.window.pos()
            self.assertFalse(center_startup_window(self.window,screen))
            self.assertEqual(self.window.pos(),before)
    def test_prepare_is_once_and_does_not_recenter_tray_wake(self):
        first=prepare_startup_window(self.window)
        self.window.move(210,180)
        self.assertIs(prepare_startup_window(self.window),first)
        self.assertEqual((self.window.x(),self.window.y()),(210,180))
    def test_native_title_and_label_press_bypass_older_effect_filter(self):
        seen=[]
        class OldEffects(QObject):
            def eventFilter(self,widget,event):
                if event.type()==QEvent.Type.MouseButtonPress:seen.append(widget)
                return False
        effects=OldEffects();self.app.installEventFilter(effects)
        helper=prepare_startup_window(self.window)
        native=Mock(return_value=True)
        try:
            with patch.object(self.app,'platformName',return_value='windows'), \
                    patch.object(self.window,'windowHandle',return_value=SimpleNamespace(startSystemMove=native)):
                for target in (self.chrome,self.chrome.title):
                    event=self.event(target);QApplication.sendEvent(target,event)
                    self.assertTrue(event.isAccepted())
            self.assertEqual(native.call_count,2)
            self.assertFalse(seen)
            self.assertFalse(helper._native_move)
        finally:self.app.removeEventFilter(effects)
    def test_controls_modals_other_windows_and_failing_native_move_retain_dispatch(self):
        helper=prepare_startup_window(self.window);native=Mock(return_value=True)
        with patch.object(self.app,'platformName',return_value='windows'), \
                patch.object(self.window,'windowHandle',return_value=SimpleNamespace(startSystemMove=native)):
            self.assertFalse(helper.eventFilter(self.chrome.close,self.event(self.chrome.close)))
            self.assertFalse(helper.eventFilter(self.chrome,self.event(self.chrome,Qt.MouseButton.RightButton)))
            with patch.object(self.app,'activeModalWidget',return_value=QWidget()):
                self.assertFalse(helper.eventFilter(self.chrome,self.event(self.chrome)))
            native.assert_not_called()
            native.return_value=False
            self.assertFalse(helper.eventFilter(self.chrome,self.event(self.chrome)))
            native.side_effect=OSError('Unavailable shell')
            self.assertFalse(helper.eventFilter(self.chrome,self.event(self.chrome)))
            self.assertFalse(helper._native_move)
        helper.close()
        self.assertFalse(helper.eventFilter(self.chrome,self.event(self.chrome)))


if __name__=='__main__':unittest.main()
