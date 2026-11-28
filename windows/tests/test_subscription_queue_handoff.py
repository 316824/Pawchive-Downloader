"""Real asynchronous preview-to-queue handoff, with deterministic offline HTTP."""
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtWidgets import QApplication,QDialog
from test_artist_workflow_soak import WorkflowHarness,OfflineSite,PNG_HASH
import download_pawchive_images as desktop
import popular_features
import subscription_preview as preview
import hashlib


class SubscriptionQueueHandoffTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.qt=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pawchive_preview_handoff_')
        self.root=Path(self.temp.name);self.site=OfflineSite()
        self.profile=self.site.add(1234,2,1)
        self.http=patch('requests.Session',side_effect=self.site.session);self.http.start()
        self.network=patch('requests.sessions.Session.request',side_effect=AssertionError('Offline only'))
        self.forbidden=self.network.start()
        original_wait=desktop.Worker.wait_interruptibly
        self.backoff=patch.object(desktop.Worker,'wait_interruptibly',lambda worker,seconds:original_wait(worker,.001))
        self.backoff.start()
        self.h=WorkflowHarness(self.root,self.qt,self.site);self.w=self.h.window
        self.store=self.w.subscription_store;self.store.add(self.profile,baseline_ts=100)
        self.store.set_baseline(self.profile,300,posts=[dict(url=self.profile+'/post/1',
            title='Album 1',timestamp=300,date='2026-11-28 12:00:00')])
        self.gate=threading.Event();self.entered=threading.Event()

    def tearDown(self):
        self.gate.set();self.h.close()
        self.forbidden.assert_not_called();self.network.stop();self.http.stop();self.backoff.stop();self.temp.cleanup()

    def pump(self,condition,timeout=10):
        until=time.monotonic()+timeout
        while time.monotonic()<until:
            self.qt.processEvents()
            if condition():return True
            time.sleep(.002)
        return condition()

    def submit(self):
        def accept(dialog):dialog.accept();return QDialog.DialogCode.Accepted
        plan=dict(folder=str(self.root/'downloads'),by_title=False,rename_order=True,
                  content_mode='all',artist_folder=False)
        with patch.object(preview.UpdatePreviewDialog,'exec',new=accept),patch(
                'download_plan.ask_download_plan',return_value=plan):
            self.assertTrue(preview.open_update_preview(self.w,self.profile))

    def test_slow_manifest_shows_readonly_album_before_io_and_hands_off_same_id(self):
        original=popular_features._read_bytes
        def delayed(*args,**kwargs):
            self.entered.set();self.gate.wait(10)
            return original(*args,**kwargs)
        with patch('popular_features._read_bytes',side_effect=delayed):
            self.w.show();self.qt.processEvents()
            self.submit()
            self.assertTrue(self.pump(self.entered.is_set))
            self.assertTrue(self.pump(lambda:len(self.w.download_queue._rows)==1))
            identifier,row=next(iter(self.w.download_queue._rows.items()))
            self.assertEqual(row.status.text(),'正在准备')
            viewport=self.w.activity_scroll.viewport()
            self.assertTrue(self.pump(lambda:viewport.rect().contains(
                row.mapTo(viewport,row.rect().center()))))
            self.assertTrue(all(button.isHidden() for button in (row.retry_button,row.cancel_button,row.pause_button)))
            self.assertIsNone(self.w.queue_scheduler)
            self.assertFalse(list((self.root/'downloads').rglob('*.png')))
            self.assertEqual(self.store.get(self.profile)['update_count'],1)
            self.w._flush_queue_view()
            self.assertIn(identifier,self.w.download_queue._rows)
            self.gate.set();self.assertTrue(self.pump(self.h.settled))
        self.assertTrue(self.pump(lambda:identifier in self.w.download_queue._rows and
            self.w.download_queue._rows[identifier].status.text()=='已完成'))
        tasks=self.w.queue_scheduler.tasks
        self.assertEqual([task.id for task in tasks],[identifier])
        target=self.root/'downloads/1.png'
        self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(),PNG_HASH)
        self.assertEqual(self.store.get(self.profile)['update_count'],0)
        self.assertFalse(self.w._queue_submission_rows)

    def test_manifest_failure_is_visible_keeps_unread_and_broom_preserves_settings(self):
        with patch('popular_features._read_bytes',side_effect=TimeoutError('offline manifest timeout')):
            self.submit();self.assertTrue(self.pump(lambda:not self.w.busy))
        self.assertTrue(self.pump(lambda:len(self.w.download_queue._rows)==1))
        row=next(iter(self.w.download_queue._rows.values()))
        self.assertEqual(row.status.text(),'准备失败')
        self.assertIn('offline manifest timeout',row.detail.text())
        self.assertTrue(row.retry_button.isHidden());self.assertTrue(row.cancel_button.isHidden())
        self.assertEqual(row.property('queueState'),'failed')
        self.assertEqual(self.store.get(self.profile)['update_count'],1)
        path=self.w.path.text();rename=self.w.rename_check.isChecked()
        self.assertTrue(self.w._reset_finished_workspace())
        self.assertFalse(self.w.download_queue._rows);self.assertFalse(self.w._queue_submission_rows)
        self.assertEqual(self.w.path.text(),path);self.assertEqual(self.w.rename_check.isChecked(),rename)

    def test_cancel_during_preparation_does_not_leave_perpetual_preparing_rows(self):
        original=popular_features._read_bytes
        def delayed(*args,**kwargs):
            self.entered.set();self.gate.wait(10)
            return original(*args,**kwargs)
        with patch('popular_features._read_bytes',side_effect=delayed):
            self.submit();self.assertTrue(self.pump(self.entered.is_set))
            self.w.stop_requested=True;self.w._manifest_worker.requestInterruption()
            self.gate.set();self.assertTrue(self.pump(lambda:not self.w.busy))
        self.assertTrue(self.pump(lambda:len(self.w.download_queue._rows)==1))
        self.assertEqual(next(iter(self.w.download_queue._rows.values())).status.text(),'已取消')
        self.assertFalse(self.w._queue_submission_active)
        self.assertEqual(self.store.get(self.profile)['update_count'],1)

    def test_failed_new_submission_retains_previous_paused_queue_and_controls(self):
        from download_scheduler import DownloadScheduler
        scheduler=DownloadScheduler(self.w._queue_worker_factory,self.w)
        self.w.queue_scheduler=scheduler
        task=scheduler.add_task(dict(url=self.profile+'/post/0',title='Previous album'))
        scheduler.pause(task.id)
        with patch('popular_features._read_bytes',side_effect=TimeoutError('new manifest failed')):
            self.submit();self.assertTrue(self.pump(lambda:not self.w.busy))
        self.assertTrue(self.pump(lambda:len(self.w.download_queue._rows)==2))
        self.assertIs(self.w.queue_scheduler,scheduler)
        old_row=self.w.download_queue._rows[task.id]
        self.assertEqual(old_row.status.text(),'已暂停')
        self.assertFalse(old_row.pause_button.isHidden())
        with patch.object(scheduler,'resume',return_value=True) as resume:
            self.w.handle_queue_action(task.id,'resume')
        resume.assert_called_once_with(task.id)
        self.w.set_busy_state(False)


if __name__=='__main__':unittest.main()
