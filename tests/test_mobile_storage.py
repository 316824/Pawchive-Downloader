"""Offline mobile directory/SAF and main-thread responsiveness regressions."""
import importlib.util
import io
import os
from pathlib import Path
import shutil
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
spec=importlib.util.spec_from_file_location('pawchive_mobile_entry',ROOT/'main.py')
mobile=importlib.util.module_from_spec(spec);spec.loader.exec_module(mobile)
import mobile_storage as storage
from PySide6.QtCore import QCoreApplication,QEvent,QSettings,QThread,QTimer,QUrl
from PySide6.QtWidgets import QApplication,QFileDialog

URI='content://com.android.externalstorage.documents/tree/primary%3ADownload%2FPawchive'


class StorageTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pawchive_mobile_storage_')
        self.root=Path(self.temp.name);self.destination=self.root/'Downloads';self.destination.mkdir()
        self.url=QUrl.fromLocalFile(str(self.destination))
    def tearDown(self):self.temp.cleanup()

    def test_local_probe_writes_once_and_leaves_no_files(self):
        self.assertEqual(Path(storage.validate_destination(self.url)),self.destination)
        self.assertFalse(list(self.destination.iterdir()))

    def test_content_uri_keeps_grant_token_encoding_and_is_not_a_real_path(self):
        self.assertEqual(storage.destination_root(QUrl(URI)),URI)
        with self.assertRaises(storage.DirectoryWriteError):storage.destination_root(QUrl('https://example.org/tree/folder'))
        with self.assertRaises(storage.DirectoryWriteError):storage.destination_root(QUrl('content://provider/document/not-a-tree'))

    def test_removed_local_folder_rejected_without_creating_it(self):
        missing=self.root/'removed';self.assertFalse(missing.exists())
        with self.assertRaises(storage.DirectoryWriteError):storage.validate_destination(QUrl.fromLocalFile(str(missing)))
        self.assertFalse(missing.exists())

    def test_export_preserves_relative_names_and_does_not_overwrite_existing_files(self):
        source=self.root/'stage';(source/'中文图集').mkdir(parents=True)
        (source/'中文图集/1.png').write_bytes(b'numbered original bytes')
        (source/'中文图集/附件.zip').write_bytes(b'attachment bytes')
        (source/'incomplete.part').write_bytes(b'partial')
        (self.destination/'中文图集').mkdir();(self.destination/'中文图集/1.png').write_bytes(b'earlier user file')
        progress=[];storage.export_files(source,self.url,lambda *values:progress.append(values))
        self.assertEqual((self.destination/'中文图集/1.png').read_bytes(),b'earlier user file')
        self.assertEqual((self.destination/'中文图集/1 (2).png').read_bytes(),b'numbered original bytes')
        self.assertEqual((self.destination/'中文图集/附件.zip').read_bytes(),b'attachment bytes')
        self.assertFalse((self.destination/'incomplete.part').exists())
        self.assertEqual(progress[-1],(2,2));self.assertTrue((source/'中文图集/1.png').exists())

    def test_cancel_before_probe_or_export_performs_no_writes(self):
        with self.assertRaises(InterruptedError):storage.validate_destination(self.url,lambda:True)
        with self.assertRaises(InterruptedError):storage.export_files(self.root,self.url,cancel_check=lambda:True)
        self.assertFalse(list(self.destination.iterdir()))

    def test_jni_adapter_persists_and_verifies_read_and_write(self):
        parsed=SimpleNamespace(equals=lambda value:value is parsed)
        grant=SimpleNamespace(getUri=lambda:parsed,isReadPermission=lambda:True,isWritePermission=lambda:True)
        grants=SimpleNamespace(size=lambda:1,get=lambda index:grant)
        calls=[]
        resolver=SimpleNamespace(takePersistableUriPermission=lambda uri,flags:calls.append((uri,flags)),
                                 getPersistedUriPermissions=lambda:grants)
        activity=SimpleNamespace(getContentResolver=lambda:resolver)
        classes={'org.qtproject.qt.android.QtNative':SimpleNamespace(activity=lambda:activity),
            'android.net.Uri':SimpleNamespace(parse=lambda value:parsed),
            'android.provider.DocumentsContract':SimpleNamespace(isTreeUri=lambda uri:True),
            'android.content.Intent':SimpleNamespace(FLAG_GRANT_READ_URI_PERMISSION=1,FLAG_GRANT_WRITE_URI_PERMISSION=2)}
        lookups=[]
        def autoclass(name,**options):lookups.append((name,options));return classes[name]
        with patch.object(storage,'is_android',return_value=True),patch.dict(sys.modules,{'jnius':SimpleNamespace(autoclass=autoclass)}):
            storage.retain_tree_permission(QUrl(URI))
            grant.isWritePermission=lambda:False
            with self.assertRaises(storage.DirectoryWriteError):storage.retain_tree_permission(QUrl(URI))
        self.assertEqual(calls[0],(parsed,3))
        self.assertEqual(lookups[0],('org.qtproject.qt.android.QtNative',{'include_private':True}))

    def test_native_worker_detaches_jni_only_after_all_storage_operations(self):
        events=[];worker=mobile.DestinationWorker(self.url)
        with patch.object(mobile,'validate_destination',side_effect=lambda *args:events.append('probe')), \
                patch.object(mobile,'release_thread_jni',side_effect=lambda:events.append('detach')):
            worker.run()
        self.assertEqual(events,['probe','detach'])

    def test_partial_export_retry_skips_only_verified_previously_saved_files(self):
        source=self.root/'stage';source.mkdir()
        (source/'1.png').write_bytes(b'first immutable image')
        (source/'2.png').write_bytes(b'second immutable image')
        completed={};original=storage.QFile.copy;attempts=[]
        def interrupted(src,target):
            # Filesystem traversal order differs between Windows and Linux.
            # Inject failure after one real successful export in either order.
            attempts.append(Path(src).name)
            return False if len(attempts)==2 else original(src,target)
        with patch.object(storage.QFile,'copy',side_effect=interrupted):
            with self.assertRaises(storage.DirectoryWriteError):
                storage.export_files(source,self.url,completed=completed)
        self.assertEqual(len(attempts),2)
        self.assertEqual(set(path.name for path in self.destination.iterdir()),{attempts[0]})
        self.assertEqual(len(completed),1)
        with patch.object(storage.QFile,'copy',wraps=original) as retry:
            storage.export_files(source,self.url,completed=completed)
        self.assertEqual([Path(call.args[0]).name for call in retry.call_args_list],[attempts[1]])
        self.assertEqual(set(path.name for path in self.destination.iterdir()),{'1.png','2.png'})
        self.assertEqual((self.destination/'1.png').read_bytes(),(source/'1.png').read_bytes())
        self.assertEqual((self.destination/'2.png').read_bytes(),(source/'2.png').read_bytes())
        # A later user edit is never silently trusted or overwritten on retry.
        (self.destination/'1.png').write_bytes(b'user edit')
        storage.export_files(source,self.url,completed=completed)
        self.assertEqual((self.destination/'1.png').read_bytes(),b'user edit')
        self.assertEqual((self.destination/'1 (2).png').read_bytes(),(source/'1.png').read_bytes())

    def test_retry_to_new_destination_exports_the_full_batch_with_same_names(self):
        source=self.root/'stage';source.mkdir();(source/'1.png').write_bytes(b'image bytes')
        completed={};storage.export_files(source,self.url,completed=completed)
        other=self.root/'other';other.mkdir()
        storage.export_files(source,QUrl.fromLocalFile(str(other)),completed=completed)
        self.assertEqual((other/'1.png').read_bytes(),b'image bytes')
        self.assertEqual(set(path.name for path in self.destination.iterdir()),{'1.png'})

    def test_download_worker_preserves_oldest_numbering_and_title_folder_names(self):
        profile='https://pawchive.pw/fanbox/user/123'
        posts=[dict(url=profile+'/post/new',date='2026-11-28',title='New'),
               dict(url=profile+'/post/old',date='2026-11-20',title='Old')]
        def page(url):
            key=url.rsplit('/',1)[-1]
            return ('<h1 class="post__title"><span>'+key+'</span></h1>'
                '<div class="post__files"><a class="fileThumb" href="https://file.pawchive.pw/data/'
                +key+'.png" download="'+key+'.png">image</a></div>')
        def response(url,*args,**kwargs):
            result=io.BytesIO(url.rsplit('/',1)[-1].encode());result.headers={};return result
        for by_title in (False,True):
            stage=self.root/('titles' if by_title else 'flat')
            worker=mobile.DownloadWorker(stage,profile,'newest',by_title,rename_order=True,start_number=1)
            counts=[];failures=[];worker.done.connect(counts.append);worker.failed.connect(failures.append)
            with patch.object(mobile,'iter_profile',return_value=[dict(item) for item in posts]),patch.object(
                    mobile,'fetch_page',side_effect=page),patch.object(mobile,'fetch_bytes',side_effect=response):worker.run()
            self.assertFalse(failures);self.assertEqual(counts,[2])
            if by_title:
                self.assertEqual((stage/'old/old.png').read_bytes(),b'old.png')
                self.assertEqual((stage/'new/new.png').read_bytes(),b'new.png')
            else:
                self.assertEqual((stage/'1.png').read_bytes(),b'old.png')
                self.assertEqual((stage/'2.png').read_bytes(),b'new.png')


class MobileWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.qt=QApplication.instance() or QApplication([])
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='pawchive_mobile_ui_')
        self.root=Path(self.temp.name)
        self.settings=QSettings(str(self.root/'settings.ini'),QSettings.Format.IniFormat)
        self.window=mobile.MainWindow(settings=self.settings);self.window.show()
        self.entered=threading.Event();self.release=threading.Event()
        self.qt.processEvents()
    def tearDown(self):
        self.release.set()
        self.assertTrue(self.pump(lambda:not self.window._threads))
        self.window.close();self.window.deleteLater();self.qt.processEvents()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.temp.cleanup()
    def pump(self,condition,timeout=4):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            self.qt.processEvents()
            if condition():return True
            time.sleep(.002)
        return condition()
    def delayed_probe(self,*args):
        self.called_thread=threading.get_ident();self.entered.set();self.release.wait(4)

    def test_picker_is_async_tree_open_not_a_save_file_dialog_or_nested_exec(self):
        with patch.object(QFileDialog,'open') as opened,patch.object(QFileDialog,'getExistingDirectoryUrl',
                side_effect=AssertionError('Do not enter a nested native exec loop')):
            self.window.choose_folder();self.window.choose_folder()
        opened.assert_called_once()
        picker=self.window._folder_dialog
        self.assertEqual(picker.fileMode(),QFileDialog.FileMode.Directory)
        self.assertEqual(picker.acceptMode(),QFileDialog.AcceptMode.AcceptOpen)
        self.assertIn('content',picker.supportedSchemes())
        picker.reject();self.assertIsNone(self.window._folder_dialog)

    def test_selected_uri_returns_immediately_and_main_event_loop_keeps_ticking(self):
        gui_thread=threading.get_ident();pulses=[]
        with patch.object(mobile,'validate_destination',side_effect=self.delayed_probe):
            started=time.monotonic();self.window._folder_chosen(QUrl(URI))
            self.assertLess(time.monotonic()-started,.2)
            self.assertTrue(self.pump(self.entered.is_set))
            QTimer.singleShot(0,lambda:pulses.append('responsive'))
            self.assertTrue(self.pump(lambda:bool(pulses)))
            self.assertNotEqual(self.called_thread,gui_thread)
            self.assertTrue(self.window._destination_busy)
            self.assertFalse(self.window.start.isEnabled())
            self.release.set();self.assertTrue(self.pump(lambda:not self.window._threads))
        self.assertEqual(self.window.destination.toString(QUrl.ComponentFormattingOption.FullyEncoded),URI)
        self.assertEqual(self.settings.value('destination_uri'),URI)
        self.assertTrue(self.window.start.isEnabled())

    def test_security_exception_fails_visibly_and_returns_to_idle(self):
        with patch.object(mobile,'validate_destination',side_effect=PermissionError('java.lang.SecurityException: denied')):
            self.window._folder_chosen(QUrl(URI))
            self.assertTrue(self.pump(lambda:not self.window._threads))
        self.assertEqual(self.window.status.text(),storage.WRITE_DENIED)
        self.assertIn('SecurityException',self.window.log.toPlainText())
        self.assertTrue(self.window.destination.isEmpty())
        self.assertTrue(self.window.browse.isEnabled())
        self.assertFalse(self.settings.contains('destination_uri'))

    def test_timeout_does_not_accept_late_success_or_spawn_unlimited_workers(self):
        with patch.object(mobile,'validate_destination',side_effect=self.delayed_probe):
            self.window._folder_chosen(QUrl(URI));self.assertTrue(self.pump(self.entered.is_set))
            self.window._destination_slow();self.window._folder_chosen(QUrl(URI))
            self.assertEqual(len(self.window._threads),1)
            self.assertIn('超时',self.window.status.text());self.assertTrue(self.window.destination.isEmpty())
            self.release.set();self.assertTrue(self.pump(lambda:not self.window._threads))
        self.assertTrue(self.window.destination.isEmpty());self.assertFalse(self.settings.contains('destination_uri'))

    def test_close_never_waits_on_a_blocked_provider_or_destroys_live_thread(self):
        with patch.object(mobile,'validate_destination',side_effect=self.delayed_probe):
            self.window._folder_chosen(QUrl(URI));self.assertTrue(self.pump(self.entered.is_set))
            started=time.monotonic();self.window.close()
            self.assertLess(time.monotonic()-started,.2)
            self.assertTrue(self.window.isVisible());self.assertTrue(self.window._threads)
            self.release.set();self.assertTrue(self.pump(lambda:not self.window.isVisible() and not self.window._threads))

    def test_finished_exports_cleanup_on_worker_while_gui_is_responsive(self):
        self.window.stage=self.root/'stage';self.window.stage.mkdir();(self.window.stage/'1.png').write_bytes(b'private stage')
        original=shutil.rmtree
        def remove(path,**kwargs):
            self.entered.set();self.release.wait(4);original(path,**kwargs)
        with patch.object(mobile.shutil,'rmtree',side_effect=remove):
            started=time.monotonic();self.window.export_done()
            self.assertLess(time.monotonic()-started,.2)
            self.assertTrue(self.pump(self.entered.is_set));self.assertTrue(self.window._threads)
            pulses=[];QTimer.singleShot(0,lambda:pulses.append(True))
            self.assertTrue(self.pump(lambda:bool(pulses)))
            self.release.set();self.assertTrue(self.pump(lambda:not self.window._threads))
        self.assertFalse(self.window.stage.exists())

    def test_retry_save_reuses_staging_without_network_and_cannot_be_replaced_by_begin(self):
        stage=self.root/'unsaved';stage.mkdir();(stage/'1.png').write_bytes(b'already downloaded')
        destination=self.root/'new destination';destination.mkdir()
        self.window.stage=stage;self.window._unsaved_stage=stage
        self.window.export_failed(storage.WRITE_DENIED)
        self.assertFalse(self.window.retry_save.isHidden());self.assertFalse(self.window.start.isEnabled())
        with patch.object(mobile,'iter_profile',side_effect=AssertionError('No rescan')),patch.object(
                mobile,'fetch_page',side_effect=AssertionError('No network')),patch.object(
                mobile,'fetch_bytes',side_effect=AssertionError('No redownload')):
            self.window.begin();self.assertEqual(self.window._unsaved_stage,stage)
            self.window._folder_chosen(QUrl.fromLocalFile(str(destination)))
            self.assertTrue(self.pump(lambda:not self.window._threads))
            self.assertTrue(self.window.retry_save.isEnabled())
            self.window.retry_export();self.assertTrue(self.pump(lambda:not self.window._threads))
        self.assertEqual((destination/'1.png').read_bytes(),b'already downloaded')
        self.assertIsNone(self.window._unsaved_stage);self.assertFalse(stage.exists())
        self.assertTrue(self.window.retry_save.isHidden());self.assertTrue(self.window.start.isEnabled())


if __name__=='__main__':unittest.main()
