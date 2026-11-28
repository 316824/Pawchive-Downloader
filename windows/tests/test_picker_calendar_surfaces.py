"""Custom-background panel paint must preserve picker and calendar state."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QBuffer,QCoreApplication,QDate,QEvent,QIODevice,QPoint,Qt
from PySide6.QtGui import QColor,QImage,QPalette
from PySide6.QtWidgets import QApplication,QCheckBox,QWidget
from app_state import AppState
from background_store import BackgroundStore
from background_surfaces import refresh_surfaces
from feature_dialogs import CheckInDialog
from post_picker import PostPicker


TOKENS=dict(bg='#10141c',card='#171e29',panel='#141b25',text='#e9edf6',
    muted='#99a6bb',small='#748399',line='#2a3445',accent='#9cb3ff',
    field='#111822',hover='#222f43',button='#a7bcff',button_text='#14203c',glow='#b89af4')


class PickerCalendarSurfaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt=QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory(prefix='pawchive-panel-surfaces-')
        self.store=AppState(Path(self.temporary.name)/'state')
        self.parent=QWidget();self.parent.lang='简体中文';self.parent._dark=True
        self.parent.palette_tokens=dict(TOKENS);self.parent.background_store=None
        self.parent.setStyleSheet('QDialog#postPicker {background:#f04020;}')
        self.dialogs=[]

    def tearDown(self):
        for dialog in self.dialogs:
            dialog.reject();dialog.deleteLater()
        self.parent.deleteLater()
        self.qt.processEvents();QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.store.close();self.temporary.cleanup()

    def picker(self,count=3):
        text=dict(choose_title='选择图集',select_all='全选',select_none='全不选',
            cover_missing='封面暂不可用',no_direct='没有附件',cancel='取消',back_top='回到顶部')
        entries=[dict(title=f'Album {index}',url=f'https://pawchive.pw/fanbox/user/1/post/{index}')
                 for index in range(count)]
        dialog=PostPicker(self.parent,entries,QCheckBox,text)
        self.dialogs.append(dialog);return dialog

    def calendar(self):
        dialog=CheckInDialog(self.parent,self.store)
        self.dialogs.append(dialog);return dialog

    def test_picker_cards_show_background_without_changing_selection_or_entry_state(self):
        dialog=self.picker();dialog.show();self.qt.processEvents()
        card=dialog.cards[0];dialog.cards[1].check.setChecked(False)
        selected=set(dialog.selected);accent=card.color;entry=dict(card.entry)
        point=card.mapTo(dialog,QPoint(6,60))
        before=dialog.grab().toImage().pixelColor(point)
        refresh_surfaces(dialog,True)
        self.qt.processEvents()
        after=dialog.grab().toImage().pixelColor(point)
        self.assertGreater(after.red(),before.red()+50)
        self.assertEqual(dialog.selected,selected);self.assertEqual(card.color,accent)
        self.assertEqual(card.entry,entry)
        self.assertIn('background:rgba(',card.styleSheet())
        self.assertIn('background:rgba(',dialog.top_button.styleSheet())
        refresh_surfaces(dialog,False);self.qt.processEvents()
        restored=dialog.grab().toImage().pixelColor(point)
        self.assertEqual(restored.name(),before.name())
        self.assertIn('background:'+TOKENS['card'],card.styleSheet())
        self.assertEqual(dialog.selected,selected)

    def test_late_picker_cards_use_only_their_own_window_background(self):
        self.parent.setProperty('customBackground',True)
        dialog=self.picker(40)
        self.assertIn('background:'+TOKENS['card'],dialog.cards[0].styleSheet())
        self.assertNotIn('background:rgba(',dialog.cards[0].styleSheet())
        refresh_surfaces(dialog,True);dialog.show()
        deadline=time.monotonic()+3
        while any(card is None for card in dialog.cards) and time.monotonic()<deadline:
            self.qt.processEvents();time.sleep(.001)
        self.assertTrue(all(card is not None for card in dialog.cards))
        self.assertIn('background:rgba(',dialog.cards[-1].styleSheet())
        plain=self.picker()
        self.assertNotIn('background:rgba(',plain.cards[0].styleSheet())

    def test_calendar_translucence_preserves_checked_dates_and_reward_selection(self):
        self.store.check_in()
        dialog=self.calendar();dialog.show();self.qt.processEvents()
        today=QDate.currentDate();date_format=dialog.calendar.dateTextFormat(today)
        selected=dialog.calendar.selectedDate();dialog.achievement_list.setCurrentRow(0)
        row_counts=tuple(widget.count() for widget in (dialog.badge_list,dialog.gallery_list,dialog.achievement_list))
        refresh_surfaces(dialog,True)
        self.assertLess(dialog.calendar.palette().color(QPalette.ColorRole.Base).alpha(),255)
        self.assertLess(dialog.calendar.palette().color(QPalette.ColorRole.AlternateBase).alpha(),255)
        self.assertEqual(dialog.calendar.weekdayTextFormat(Qt.DayOfWeek.Monday).background().color().alpha(),0)
        self.assertIn('background: rgba(',dialog.tabs.styleSheet())
        self.assertEqual(dialog.calendar.dateTextFormat(today).background(),date_format.background())
        self.assertEqual(dialog.calendar.dateTextFormat(today).foreground(),date_format.foreground())
        self.assertEqual(dialog.calendar.selectedDate(),selected)
        self.assertEqual(dialog.achievement_list.currentRow(),0)
        self.assertEqual(tuple(widget.count() for widget in (dialog.badge_list,dialog.gallery_list,dialog.achievement_list)),row_counts)
        self.assertEqual(self.parent.palette_tokens,TOKENS)
        refresh_surfaces(dialog,False)
        self.assertEqual(dialog.calendar.palette().color(QPalette.ColorRole.Base).name(),TOKENS['field'])
        header=dialog.calendar.weekdayTextFormat(Qt.DayOfWeek.Monday).background().color()
        self.assertEqual((header.name(),header.alpha()),(TOKENS['card'],255))
        self.assertNotIn('background: rgba(',dialog.tabs.styleSheet())
        self.assertEqual(dialog.calendar.dateTextFormat(today).background(),date_format.background())

    def test_calendar_without_its_own_background_keeps_opaque_palette(self):
        self.parent.setProperty('customBackground',True)
        dialog=self.calendar()
        self.assertEqual(dialog.calendar.palette().color(QPalette.ColorRole.Base).alpha(),255)
        self.assertEqual(dialog.calendar.weekdayTextFormat(Qt.DayOfWeek.Monday).background().color().alpha(),255)
        self.assertNotIn('background: rgba(',dialog.tabs.styleSheet())

    def test_subscription_embedded_picker_uses_only_outer_background(self):
        from subscription_preview import UpdatePreviewDialog
        from subscriptions import SubscriptionStore
        self.parent.setStyleSheet('QWidget {background:transparent;} QDialog {background:#111822;}'
            'QScrollArea,QScrollArea>QWidget>QWidget {background:transparent;border:0;}')
        background=BackgroundStore(Path(self.temporary.name)/'backgrounds')
        self.parent.background_store=background
        image=QImage(80,60,QImage.Format.Format_RGB32);image.fill(QColor('#f04020'))
        source=Path(self.temporary.name)/'picker.png';self.assertTrue(image.save(str(source)))
        buffer=QBuffer();buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.assertTrue(image.save(buffer,'JPG'))
        background.save_page('picker',source=source,crop={},preview_bytes=bytes(buffer.data()),
            source_size=(80,60),preview_size=(80,60),aspect=4/3)
        background.set_mode('custom')
        subscriptions=SubscriptionStore(self.store)
        profile='https://pawchive.pw/fanbox/user/1234'
        subscriptions.add(profile,baseline_ts=1)
        posts=[dict(url=profile+'/post/'+str(index),title=f'New {index}',timestamp=index+1)
               for index in (1,2)]
        subscriptions.set_baseline(profile,3,posts=posts,unread=True)
        dialog=UpdatePreviewDialog(self.parent,profile,store=subscriptions)
        self.dialogs.append(dialog);dialog.show()
        for _ in range(6):self.qt.processEvents()
        picker=dialog.picker
        self.assertIs(QWidget.window(picker),dialog)
        self.assertFalse(dialog._background_layer.pixmap.isNull())
        self.assertTrue(picker._background_layer.pixmap.isNull())
        point=picker.mapTo(dialog,QPoint(8,80))
        color=dialog.grab().toImage().pixelColor(point)
        self.assertGreater(color.red(),60,'The embedded dialog base still hides the outer image')
        self.assertEqual(len(picker.selected),2)
        picker.cards[0].check.setChecked(False)
        self.assertEqual(len(picker.selected),1)
        self.assertEqual(subscriptions.get(profile)['update_count'],2)
        self.assertFalse(dialog._background_layer.pixmap.isNull())
        self.assertTrue(picker._background_layer.pixmap.isNull())


if __name__=='__main__':unittest.main()
