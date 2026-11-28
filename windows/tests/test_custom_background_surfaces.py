"""Real-widget pixel regressions for transparent, independently scoped backgrounds."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))

from PySide6.QtCore import QBuffer,QCoreApplication,QEvent,QIODevice,QPoint,QSettings
from PySide6.QtGui import QColor,QImage,QPainter,QPalette
from PySide6.QtWidgets import (QAbstractSpinBox,QApplication,QComboBox,QDialog,
    QLineEdit,QStyle,QStyleOption,QVBoxLayout)

from app_state import AppState
from background_ui import _capture_window_controls,load_preview
from desktop_runtime import DesktopRuntime
from download_journal import DownloadJournal
from feature_dialogs import ScheduleDialog
from subscription_ui import SubscriptionDialog
import background_ui
from desktop_design import QueueItemWidget
import download_pawchive_images as desktop


class _NoSystemTasks:
    def install(self,*args):raise AssertionError('Background appearance tests must not change OS tasks')
    remove=install


class CustomBackgroundSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pawchive-glass-surface-test-')
        self.root=Path(self.temp.name)
        self.network=patch('requests.sessions.Session.request',side_effect=AssertionError('No HTTP in appearance tests'))
        self.network_mock=self.network.start()
        self.subscription=patch.object(desktop.App,'start_subscription_check',return_value=None)
        self.subscription.start()
        self.state=AppState(self.root/'state')
        self.journal=DownloadJournal(self.state.data_dir)
        self.runtime=DesktopRuntime(self.qt,self.state,self.journal,_NoSystemTasks(),tray_enabled=False)
        self.window=desktop.App(QSettings(str(self.root/'preferences.ini'),QSettings.Format.IniFormat),services=self.runtime)
        self.runtime.attach(self.window);self.runtime.timer.stop()
        self.window.resize(1180,940);self.window.show();self.dialogs=[]
        self.settle()

    def tearDown(self):
        for dialog in reversed(self.dialogs):
            dialog.reject();dialog.deleteLater()
        self.runtime.prepare_exit();self.window.busy=False;self.window.close()
        self.runtime.close();self.window.deleteLater();self.runtime.deleteLater()
        self.settle();QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.network_mock.assert_not_called();self.network.stop();self.subscription.stop()
        self.temp.cleanup()

    def settle(self):
        for _ in range(3):self.qt.processEvents()

    def save_background(self,page,color,overlay=15,aspect=4/3):
        # Match the host so a field low in a tall dialog is not sampled over
        # the intentional letterbox rather than over the test image itself.
        image=QImage(320,max(1,round(320/aspect)),QImage.Format.Format_RGB32);image.fill(QColor(color))
        source=self.root/(page+'-'+color.lstrip('#')+'.png')
        self.assertTrue(image.save(str(source)))
        buffer=QBuffer();self.assertTrue(buffer.open(QIODevice.OpenModeFlag.WriteOnly))
        self.assertTrue(image.save(buffer,'JPG'))
        self.window.background_store.save_page(page,source=source,crop={},preview_bytes=bytes(buffer.data()),
            source_size=(image.width(),image.height()),preview_size=(image.width(),image.height()),aspect=aspect)
        self.window.background_store.set_overlay(page,overlay)
        self.window.background_store.set_mode('custom')

    def show_background(self,host,page,color,overlay=15):
        self.save_background(page,color,overlay,host.width()/max(1,host.height()))
        host.refresh_background();self.settle()

    @staticmethod
    def sample(host,widget):
        # The bottom padding avoids text at the leading edge, the rounded frame and
        # dropdown arrows at the trailing edge. Empty list viewports are sampled
        # directly, so native viewport fills cannot masquerade as transparency.
        y=widget.height()-6 if isinstance(widget,(QLineEdit,QComboBox,QAbstractSpinBox)) else widget.height()//2
        point=widget.mapTo(host,QPoint(widget.width()//2,y))
        frame=host.grab().toImage();scale=frame.devicePixelRatio()
        return frame.pixelColor(round(point.x()*scale),round(point.y()*scale))

    def assert_changes_with_image(self,host,page,widgets):
        self.show_background(host,page,'#ff0000')
        red={name:self.sample(host,widget) for name,widget in widgets.items()}
        self.show_background(host,page,'#0000ff')
        blue={name:self.sample(host,widget) for name,widget in widgets.items()}
        for name in widgets:
            with self.subTest(control=name):
                self.assertGreater(red[name].red()-blue[name].red(),20,'An opaque fill hides the custom image')
                self.assertGreater(blue[name].blue()-red[name].blue(),20,'An opaque viewport hides the custom image')

    def test_workspace_inputs_and_dropdowns_show_custom_image_in_both_themes(self):
        for dark in (True,False):
            with self.subTest(dark=dark):
                self.window.apply_theme(dark)
                self.assert_changes_with_image(self.window,'workspace',dict(
                    profile=self.window.profile,path=self.window.path,
                    content=self.window.content_combo,order=self.window.order_combo))

    def test_overlay_changes_fields_without_redecoding_or_rebuilding_controls(self):
        window=self.window
        self.show_background(window,'workspace','#ff0000')
        fields=(window.profile,window.path,window.content_combo)
        low=[self.sample(window,field).red() for field in fields]
        image_key=window.background_layer.pixmap.cacheKey()
        with patch.object(desktop,'load_preview',side_effect=AssertionError('A mask change must reuse its preview')), \
             patch.object(background_ui,'load_preview',side_effect=AssertionError('A mask change must reuse its preview')):
            window.set_background_opacity(85);self.settle()
            high=[self.sample(window,field).red() for field in fields]
            window.set_background_opacity(15);self.settle()
        self.assertTrue(all(before-after>12 for before,after in zip(low,high)),
                        'The mask must affect the picture beneath input surfaces too')
        self.assertEqual(window.background_layer.pixmap.cacheKey(),image_key)
        self.assertEqual(fields,(window.profile,window.path,window.content_combo))

    def test_disabling_custom_background_restores_normal_field_palette(self):
        for dark in (True,False):
            with self.subTest(dark=dark):
                self.window.apply_theme(dark)
                self.show_background(self.window,'workspace','#ff0000')
                for mode in ('default','reward'):
                    self.window.background_store.set_mode(mode)
                    self.window.refresh_background();self.settle()
                    expected=QColor(self.window.palette_tokens['field'])
                    self.assertEqual(self.sample(self.window,self.window.profile).rgb(),expected.rgb())
                    self.assertEqual(self.sample(self.window,self.window.path).rgb(),expected.rgb())

    def test_populated_fields_get_readable_text_and_reset_when_empty(self):
        for dark,expected in ((True,'#c8e4ff'),(False,'#214c83')):
            with self.subTest(dark=dark):
                self.window.apply_theme(dark)
                self.show_background(self.window,'workspace','#ff0000')
                for field in (self.window.profile,self.window.path):
                    field.setText('123456');self.settle()
                    self.assertEqual(field.palette().color(QPalette.ColorRole.Text),QColor(expected))
                    self.assertGreaterEqual(int(field.font().weight()),600)
                    field.clear();self.settle()
                    self.assertLess(int(field.font().weight()),600)

    def test_schedule_fields_and_list_use_only_their_own_background(self):
        self.show_background(self.window,'workspace','#ff0000')
        dialog=ScheduleDialog(self.window,self.runtime);self.dialogs.append(dialog)
        dialog.resize(900,950)
        dialog.show();self.settle()
        self.assertEqual(self.sample(dialog,dialog.profile).rgb(),QColor(self.window.palette_tokens['field']).rgb(),
                         'A parent custom image must not change an unconfigured dialog surface')
        self.assert_changes_with_image(dialog,'schedules',dict(profile=dialog.profile,folder=dialog.folder,
            order=dialog.order,when=dialog.when,number=dialog.start_number,items=dialog.items.viewport()))
        self.assertFalse(self.window.background_layer.pixmap.isNull())

    def test_subscription_input_and_viewport_show_custom_image_in_both_themes(self):
        for dark in (True,False):
            with self.subTest(dark=dark):
                self.window.apply_theme(dark)
                dialog=SubscriptionDialog(self.window,self.state);self.dialogs.append(dialog)
                dialog.show();self.settle()
                self.assert_changes_with_image(dialog,'subscriptions',dict(
                    profile=dialog.profile,items=dialog.items.viewport()))
                dialog.reject();self.settle()

    def test_crop_control_capture_keeps_field_alpha_and_restores_live_style(self):
        window=self.window
        self.assertFalse(bool(window.property('customBackground')))
        original=self.sample(window,window.profile)
        controls=_capture_window_controls(window)
        point=window.profile.mapTo(window,window.profile.rect().center())
        scale=controls.width()/window.width()
        pixel=controls.pixelColor(round(point.x()*scale),round(point.y()*scale))
        self.assertLess(pixel.alpha(),250,'The crop preview must reveal the image behind input fields')
        self.assertFalse(bool(window.property('customBackground')))
        self.assertEqual(self.sample(window,window.profile).rgb(),original.rgb())

    def test_same_path_preview_refresh_reads_current_pixels_even_with_same_timestamp(self):
        path=self.root/'same-preview.jpg'
        red=QImage(80,60,QImage.Format.Format_RGB32);red.fill(QColor('#ff0000'));self.assertTrue(red.save(str(path),'JPG'))
        stamp=path.stat();first=load_preview(path)
        self.assertIsNotNone(first);self.assertGreater(first.toImage().pixelColor(20,20).red(),200)
        blue=QImage(80,60,QImage.Format.Format_RGB32);blue.fill(QColor('#0000ff'));self.assertTrue(blue.save(str(path),'JPG'))
        os.utime(path,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        second=load_preview(path)
        self.assertIsNotNone(second)
        self.assertGreater(second.toImage().pixelColor(20,20).blue(),200,
                           'The Qt filename pixmap cache must not resurrect the previous crop')

    def test_queue_rows_created_after_activation_scope_glass_to_their_own_window(self):
        self.show_background(self.window,'workspace','#ff0000')
        self.window.profile.setText('6191306');self.settle()
        row=QueueItemWidget(dict(id='late-main-row',title='Late collection'),
                            parent=self.window.download_queue.body)
        self.window.download_queue.body_layout.insertWidget(0,row)
        row.show();self.settle()

        def style_background(widget):
            # Render the actual Qt stylesheet primitive, without text, icons or
            # progress bars obscuring the background pixel being checked.
            widget.ensurePolished()
            image=QImage(widget.size(),QImage.Format.Format_ARGB32_Premultiplied)
            image.fill(QColor(0,0,0,0));painter=QPainter(image)
            try:
                option=QStyleOption();option.initFrom(widget)
                widget.style().drawPrimitive(QStyle.PrimitiveElement.PE_Widget,option,painter,widget)
            finally:painter.end()
            return image.pixelColor(image.width()//2,image.height()//2)

        self.assertEqual(row.property('pawchiveGlassSurface'),'card')
        self.assertLess(style_background(row).alpha(),255,
                        'A late-created main queue row must not add an opaque panel')
        dialog=QDialog(self.window);self.dialogs.append(dialog);dialog.resize(620,260)
        layout=QVBoxLayout(dialog)
        separate=QueueItemWidget(dict(id='plain-dialog-row',title='Other collection'),parent=dialog)
        layout.addWidget(separate);dialog.show();self.settle()
        self.assertFalse(bool(dialog.property('customBackground')))
        self.assertEqual(separate.property('pawchiveGlassSurface'),'')
        plain=style_background(separate)
        self.assertEqual(plain.alpha(),255)
        self.assertEqual(plain.rgb(),QColor(self.window.palette_tokens['field']).rgb(),
                         'Main-window transparency must not leak into an unconfigured window')
        self.assertEqual(self.window.profile.palette().color(QPalette.ColorRole.Text),QColor('#c8e4ff'))
        self.assertGreaterEqual(int(self.window.profile.font().weight()),600)


if __name__=='__main__':unittest.main()
