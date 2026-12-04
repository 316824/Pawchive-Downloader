"""Bulk select-all spans deferred cards without changing queue ownership."""
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path[:0] = [str(Path(__file__).resolve().parents[1]), str(Path(__file__).resolve().parent)]

from PySide6.QtCore import QCoreApplication, QEvent, QSettings
from PySide6.QtWidgets import QApplication
import download_pawchive_images as desktop
import test_recycle_queue_integration as recycle_helpers


class QueueSelectAllTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='xphos_queue_all_')
        self.network = patch('requests.sessions.Session.request', side_effect=AssertionError('Offline queue test'))
        self.network.start()
        self.window = desktop.App(QSettings(str(Path(self.temp.name)/'prefs.ini'), QSettings.Format.IniFormat))
        self.window.resize(1180, 940)
        self.window.show()
        self.qt.processEvents()
        self.queue = self.window.download_queue

    def tearDown(self):
        self.window.close()
        self.window.deleteLater()
        self.qt.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.network.stop()
        self.temp.cleanup()

    def fill_deferred(self, count):
        self.queue.set_items([dict(id=str(index), title=f'Album {index}', state='queued')
                              for index in range(count)])
        self.queue._row_timer.stop()

    def test_default_hidden_and_empty_mode_is_disabled(self):
        button = self.window.queue_select_all_button
        self.assertTrue(button.isHidden())
        self.window.queue_cancel_selected_button.click()
        self.assertFalse(button.isHidden())
        self.assertFalse(button.isEnabled())
        self.window.queue_cancel_selected_button.click()
        self.assertTrue(button.isHidden())
        self.assertFalse(self.queue.select_all())

    def test_1500_accepted_cards_select_without_eager_widget_construction(self):
        self.fill_deferred(1500)
        mounted = len(self.queue._rows)
        self.assertEqual(mounted, 8)
        self.assertEqual(len(self.queue._pending_items), 1492)
        self.window.queue_cancel_selected_button.click()
        selections = []
        self.queue.selectionChanged.connect(selections.append)
        started = time.monotonic()
        self.window.queue_select_all_button.click()
        elapsed = time.monotonic()-started
        self.assertLess(elapsed, 2, 'Select-all unexpectedly blocks rather than selecting the lightweight model')
        self.assertEqual(len(self.queue._rows), mounted)
        self.assertEqual(self.window._queue_selected_ids, [str(index) for index in range(1500)])
        self.assertEqual(len(selections), 1)
        self.assertTrue(all(row.selection_check.isChecked() for row in self.queue._rows.values()))
        self.queue._populate_rows()
        self.queue._populate_rows()
        self.assertEqual(len(self.queue._rows), 24)
        self.assertTrue(all(row.selection_check.isChecked() for row in self.queue._rows.values()))
        self.window.queue_select_all_button.click()
        self.assertEqual(len(selections), 1, 'An already complete selection should not emit another large update')
        self.queue._rows['10'].selection_check.click()
        self.assertEqual(len(self.window._queue_selected_ids), 1499)
        self.window.queue_select_all_button.click()
        self.assertEqual(len(self.window._queue_selected_ids), 1500)
        self.window.queue_cancel_selected_button.click()
        self.assertFalse(self.window._queue_selected_ids)
        self.assertTrue(self.window.queue_select_all_button.isHidden())

    def test_removing_deferred_selection_and_refresh_do_not_leave_stale_ids(self):
        self.fill_deferred(1000)
        self.window.queue_cancel_selected_button.click()
        self.window.queue_select_all_button.click()
        self.assertNotIn('999', self.queue._rows)
        self.assertTrue(self.queue.remove_item('999'))
        self.assertNotIn('999', self.queue._selected)
        self.assertNotIn('999', self.window._queue_selected_ids)
        self.queue.set_items([dict(id='5',title='kept'), dict(id='new',title='new task')])
        self.queue._row_timer.stop()
        self.assertEqual(self.window._queue_selected_ids, ['5'])
        self.window.queue_select_all_button.click()
        self.assertEqual(self.window._queue_selected_ids, ['5','new'])
        self.queue.clear_items()
        self.assertFalse(self.window._queue_selected_ids)
        self.assertFalse(self.queue._pending_items)
        self.assertTrue(self.window.queue_select_all_button.isHidden())
        self.assertTrue(self.window.queue_delete_button.isHidden())

    def test_delete_receives_the_full_selection_then_resets_buttons(self):
        self.fill_deferred(1000)
        self.window.queue_cancel_selected_button.click()
        self.window.queue_select_all_button.click()
        calls = []
        with patch.object(self.window, 'handle_queue_selection_action',
                          side_effect=lambda action: calls.append((action, list(self.window._queue_selected_ids)))):
            self.window.queue_delete_button.click()
        self.assertEqual(calls, [('cancel', [str(index) for index in range(1000)])])
        self.assertFalse(self.queue.bulk_mode)
        self.assertFalse(self.window._queue_selected_ids)
        self.assertTrue(self.window.queue_select_all_button.isHidden())
        self.assertTrue(self.window.queue_delete_button.isHidden())

    def test_all_four_languages_keep_bulk_buttons_distinct_and_inside_toolbar(self):
        self.fill_deferred(3)
        self.window.queue_cancel_selected_button.click()
        captions = dict(zip(('简体中文','繁體中文','English','日本語'),
                            ('全部选中','全部選取','Select all','すべて選択')))
        for language,caption in captions.items():
            with self.subTest(language=language):
                self.window.set_lang(language)
                self.qt.processEvents()
                button = self.window.queue_select_all_button
                self.assertEqual(button.text(), caption)
                self.assertEqual(button.objectName(), self.window.queue_delete_button.objectName())
                buttons = [self.window.recycle_button, self.window.queue_top_button, button,
                           self.window.queue_delete_button, self.window.queue_cancel_selected_button]
                for index,control in enumerate(buttons):
                    rect = control.geometry()
                    self.assertGreaterEqual(rect.width(), control.minimumSizeHint().width())
                    self.assertGreaterEqual(rect.x(), 0)
                    self.assertLessEqual(rect.right(), control.parentWidget().width())
                    self.assertTrue(all(not rect.intersects(other.geometry()) for other in buttons[index+1:]))


class QueueSelectAllRecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([])
        cls.qt.setQuitOnLastWindowClosed(False)

    def test_real_scheduler_recycles_selected_deferred_tasks_and_releases_metadata(self):
        fixture = recycle_helpers.RecycleQueueIntegrationTests(
            'test_real_bulk_delete_controls_recycle_only_selected_tasks_and_reset_ui_mode')
        fixture.app = self.qt
        fixture.setUp()
        try:
            _,tasks = fixture.bind(fixture.entries(24, 1))
            fixture.w._queue_view()
            fixture.w._flush_queue_view()
            queue = fixture.w.download_queue
            queue._row_timer.stop()
            self.assertTrue(queue._pending_items)
            fixture.w.queue_cancel_selected_button.click()
            fixture.w.queue_select_all_button.click()
            self.assertEqual(set(fixture.w._queue_selected_ids), {task.id for task in tasks})
            fixture.w.queue_delete_button.click()
            fixture.until(lambda:not fixture.w.queue_scheduler.tasks, 'select-all durable recycle')
            fixture.until(lambda:not fixture.w._has_queue_recycle_work(), 'select-all worker cleanup')
            fixture.w._flush_queue_view()
            self.assertEqual(len(fixture.w.recycle_bin.list_entries()), 24)
            self.assertTrue(all(not task.metadata for task in tasks))
            self.assertFalse(queue._rows)
            self.assertFalse(queue._pending_items)
            self.assertTrue(fixture.w.queue_select_all_button.isHidden())
            self.assertTrue(fixture.w.queue_delete_button.isHidden())
        finally:
            fixture.tearDown()


if __name__ == '__main__':
    unittest.main()
