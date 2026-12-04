"""Exercise the real host UI/journal/scheduler with an offline Pixiv provider."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from contextlib import contextmanager
from pathlib import Path
import tempfile,time,unittest,sys
from types import SimpleNamespace
from unittest.mock import patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication,QEvent,QSettings
from PySide6.QtWidgets import QApplication
import download_pawchive_images as desktop
from app_state import AppState,normalize_snapshot
from desktop_runtime import DesktopRuntime
from pixiv_plugin import PixivDownloader
from source_journal import JournalRouter

PROFILE='https://www.pixiv.net/users/123'
PAW='https://pawchive.pw/fanbox/user/123'

class Response:
    status_code=200
    headers={'Content-Length':'8','Content-Type':'image/png'}
    def __enter__(self):return self
    def __exit__(self,*_):pass
    def raise_for_status(self):pass
    def iter_content(self,*_):yield b'abcdefgh'

class IntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.network=patch('requests.sessions.Session.request',side_effect=AssertionError('No real network'))
        self.network.start()
        self.store=AppState(self.root/'data');self.runtime=DesktopRuntime(self.app,store=self.store,tray_enabled=False)
        self.window=desktop.App(QSettings(str(self.root/'prefs.ini'),QSettings.IniFormat),self.runtime)
        self.runtime.attach(self.window);self.window.path.setText(str(self.root))
    def tearDown(self):
        self.runtime.prepare_exit();self.window.close()
        self.pump(lambda:not self.window.busy)
        self.window.close();self.runtime.close();self.window.deleteLater();self.app.processEvents()
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.network.stop();self.temp.cleanup()
    def pump(self,predicate,timeout=15):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            self.app.processEvents()
            if predicate():return True
            time.sleep(.002)
        return predicate()
    def test_default_pawchive_and_explicit_pixiv_have_independent_validation(self):
        w=self.window
        self.assertEqual(w._download_source,'pawchive')
        w.profile.setText('123');self.assertIn('Fanbox',w.profile_hint.text())
        w._pixiv_integration.set_source('pixiv');self.assertTrue(w.start.isEnabled())
        with patch.object(w._pixiv_integration,'download',return_value=True) as pixiv:w.download();pixiv.assert_called_once()
        w._pixiv_integration.set_source('pawchive')
        with patch.object(w,'_lookup_artist_input') as lookup:w.download();lookup.assert_called_once_with('123')
        w.handle_link_text(PROFILE);self.assertEqual(w._download_source,'pixiv')
        w.handle_link_text(PAW);self.assertEqual(w._download_source,'pawchive')
    def test_migration_version_matches_host_footer_and_controller(self):
        from update_checker import CURRENT_VERSION,parse_version
        from PySide6.QtWidgets import QLabel
        w=self.window
        self.assertEqual(CURRENT_VERSION,'v1.5.1')
        self.assertEqual(w.update_controller.current_version,parse_version(CURRENT_VERSION))
        self.assertIn('1.5.1',w.edition.text())
        self.assertTrue(any(label.text()==CURRENT_VERSION for label in w.findChildren(QLabel)))
    def test_log_control_is_quiet_when_collapsed_and_selected_when_open(self):
        w=self.window
        self.assertTrue(w.logs_hidden);self.assertFalse(w.focus_button.property('selected'))
        w.toggle_logs();self.assertFalse(w.logs_hidden);self.assertTrue(w.focus_button.property('selected'))
        w.toggle_logs();self.assertTrue(w.logs_hidden);self.assertFalse(w.focus_button.property('selected'))
    def test_numeric_paste_obeys_active_source_and_explicit_urls_can_switch_it(self):
        w=self.window
        self.assertEqual(w._download_source,'pawchive')
        self.assertIsNone(w.handle_link_text('123'))
        self.assertEqual(w._download_source,'pawchive')
        self.assertFalse(w.profile.text().startswith('https://www.pixiv.net/'))
        w._pixiv_integration.set_source('pixiv')
        self.assertEqual(w.handle_link_text('123').profile_url,PROFILE)
        self.assertEqual(w._download_source,'pixiv')
        self.assertEqual(w.profile.text(),PROFILE)
        w.handle_link_text(PAW)
        self.assertEqual(w._download_source,'pawchive')
        w.handle_link_text(PROFILE)
        self.assertEqual(w._download_source,'pixiv')
        self.assertEqual(w.profile.text(),PROFILE)
    def test_snapshot_dispatch_keeps_original_path_checks_and_fixed_numbering(self):
        for profile in (PROFILE,PAW):
            value=normalize_snapshot(dict(profile=profile,folder=str(self.root),start_number=88))
            self.assertEqual(value['profile'],profile);self.assertEqual(value['start_number'],1)
            with self.assertRaises(ValueError):normalize_snapshot(dict(profile=profile,folder='relative'))
        with self.assertRaises(ValueError):normalize_snapshot(dict(profile='https://evil.invalid/users/123',folder=str(self.root)))
    def test_cards_and_unread_updates_do_not_merge_the_same_numeric_id(self):
        from artist_cards import record_download,list_cards
        from subscriptions import SubscriptionStore,parse_site_datetime
        record_download(self.store,PAW,posts=1);record_download(self.store,PROFILE,posts=1)
        cards=list_cards(self.store)
        self.assertEqual({card['profile'] for card in cards},{PAW,PROFILE})
        feed=SubscriptionStore(self.store)
        feed.add(PAW,baseline_ts=100);feed.add(PROFILE,baseline_ts=100)
        new=dict(url='https://www.pixiv.net/artworks/100',title='Newest',timestamp=200,date='1970-01-01T00:03:20Z')
        feed.set_baseline(PROFILE,200,posts=[new],check_date='2026-12-03')
        self.assertEqual(len(feed.get(PROFILE)['pending_posts']),1)
        self.assertEqual(feed.get(PAW)['pending_posts'],[])
        self.assertEqual(parse_site_datetime('2026-11-23T21:00:00Z'),parse_site_datetime('2026-11-24T06:00:00+09:00'))
        feed.advance_download(PROFILE,200,post_urls=[new['url']])
        self.assertEqual(feed.get(PROFILE)['pending_posts'],[])
    def test_pixiv_queue_uses_real_host_progress_and_preserves_frozen_names(self):
        w=self.window;plugin=w._pixiv_manager
        @contextmanager
        def client():yield SimpleNamespace(_throttle_request=lambda:None,session=SimpleNamespace(get=lambda *a,**k:Response()))
        entries=[dict(url=f'https://www.pixiv.net/artworks/{100+i}',title=f'Album {i}',date=f'2026-11-{20+i:02}T00:00:00Z',
            formats=['.png'],artist_name='Artist',assets=[dict(url=f'https://i.pximg.net/img-original/img/2026/11/20/00/00/00/{100+i}_p0.png',name=f'{100+i}.png',index=0)]) for i in range(2)]
        w.title_check.setChecked(False);w.rename_check.setChecked(True)
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)),patch.object(plugin,'client',client):
            self.assertTrue(w._start_queue(list(reversed(entries)),PROFILE,_destination=str(self.root)))
            self.assertTrue(self.pump(lambda:w.queue_scheduler is not None and not w.busy and not w.queue_scheduler._workers))
        self.assertEqual((self.root/'1.png').read_bytes(),b'abcdefgh')
        self.assertEqual((self.root/'2.png').read_bytes(),b'abcdefgh')
        self.assertTrue(all(task.state=='completed' for task in w.queue_scheduler.tasks))
        self.assertEqual(w.progress.value,100)
        self.assertEqual(w.services.journal.pawchive.list_recoverable(),[])
        self.assertTrue(all(task.metadata['job_id'].startswith('pixiv_') for task in w.queue_scheduler.tasks))
        self.assertEqual(w._queue_completed_files,2)
    def test_resume_restores_pixiv_saved_options_without_reallocating_numbers(self):
        from pixiv_plugin import assign_pixiv_plans,PixivQueuePreparationWorker
        w=self.window;plugin=w._pixiv_manager
        entry=dict(url='https://www.pixiv.net/artworks/100',title='Saved title',date='2026-11-20T00:00:00Z',
            formats=['.png'],file_count=1,assets=[dict(url='https://i.pximg.net/img-original/img/2026/11/20/00/00/00/100_p0.png',name='original.png',index=0)])
        config=dict(folder=str(self.root),profile=PROFILE,by_title=False,queue_rename_order=True,select_posts=False,artist_folder=False,content_mode='images')
        prepared=assign_pixiv_plans([entry],config)
        worker=PixivQueuePreparationWorker(plugin.journal,prepared,config);errors=[]
        worker.failed.connect(errors.append);worker.run();self.assertFalse(errors,errors)
        jobs=plugin.journal.list_recoverable();self.assertEqual(len(jobs),1)
        @contextmanager
        def client():yield SimpleNamespace(_throttle_request=lambda:None,session=SimpleNamespace(get=lambda *a,**k:Response()))
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)),patch.object(plugin,'client',client),patch.object(plugin,'fetch_artist_metadata',return_value=dict(name='Saved artist')),patch.object(plugin,'scan_posts',return_value=[entry]),patch.object(plugin,'fetch_image_bytes',return_value=b''):
            self.assertTrue(w.resume_recoverable_jobs(jobs))
            self.assertTrue(self.pump(lambda:w.queue_scheduler is not None and not w.busy and not w.queue_scheduler._workers))
        self.assertFalse(w.title_check.isChecked());self.assertTrue(w.rename_check.isChecked())
        self.assertEqual((self.root/'1.png').read_bytes(),b'abcdefgh')
        self.assertFalse((self.root/'Saved title').exists())
        self.assertEqual(w._download_source,'pixiv')

    def _local_subscription_entry(self):
        from pixiv_plugin import _timestamp
        entry=dict(url='https://www.pixiv.net/artworks/100',title='Existing',date='2026-11-20T00:00:00Z',
            formats=['.png'],artist_name='Artist',assets=[dict(url='https://i.pximg.net/img-original/img/2026/11/20/00/00/00/100_p0.png',name='100.png',index=0)])
        stamp=_timestamp(entry['date']);feed=self.window.subscription_store
        feed.add(PROFILE,baseline_ts=stamp-100)
        sibling=dict(url='https://www.pixiv.net/artworks/101',title='Unselected',timestamp=stamp+100,date='2026-11-20T00:01:40Z')
        feed.set_baseline(PROFILE,stamp+100,posts=[entry,sibling],check_date='2026-12-03')
        (self.root/'1.png').write_bytes(b'already downloaded')
        self.window.title_check.setChecked(False);self.window.rename_check.setChecked(True)
        return entry

    def test_local_only_download_acknowledges_exact_completed_subscription_url(self):
        entry=self._local_subscription_entry();w=self.window
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)):
            self.assertTrue(w._start_queue([entry],PROFILE,_destination=str(self.root)))
            self.assertTrue(self.pump(lambda:w.queue_scheduler is not None and not w.busy))
        self.assertEqual(w._queue_skipped_albums,1)
        self.assertFalse(w.queue_scheduler.tasks)
        remaining=w.subscription_store.get(PROFILE)
        self.assertEqual([item['url'] for item in remaining['pending_posts']],['https://www.pixiv.net/artworks/101'])
        self.assertTrue(remaining['unread'])
        self.assertEqual((self.root/'1.png').read_bytes(),b'already downloaded')

    def test_local_only_download_clears_badge_when_no_pending_posts_remain(self):
        entry=self._local_subscription_entry();w=self.window
        from pixiv_plugin import _timestamp
        w.subscription_store.advance_download(PROFILE,_timestamp(entry['date'])+100,
            post_urls=['https://www.pixiv.net/artworks/101'])
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)):
            self.assertTrue(w._start_queue([entry],PROFILE,_destination=str(self.root)))
            self.assertTrue(self.pump(lambda:w.queue_scheduler is not None and not w.busy))
        self.assertFalse(w.subscription_store.get(PROFILE)['pending_posts'])
        self.assertFalse(w.subscription_store.get(PROFILE)['unread'])

    def test_local_only_download_preserves_do_not_record_artist_option(self):
        entry=self._local_subscription_entry();w=self.window;w._next_record_artist=False
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)):
            self.assertTrue(w._start_queue([entry],PROFILE,_destination=str(self.root)))
            self.assertTrue(self.pump(lambda:w.queue_scheduler is not None and not w.busy))
        self.assertEqual(len(w.subscription_store.get(PROFILE)['pending_posts']),2)

    def test_cancelled_local_preparation_does_not_acknowledge_subscriptions(self):
        entry=self._local_subscription_entry();w=self.window
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)):
            self.assertTrue(w._start_queue([entry],PROFILE,_destination=str(self.root)))
            w.stop_requested=True
            self.assertTrue(self.pump(lambda:w._queue_preparation is None and not w.busy))
        self.assertIsNone(w.queue_scheduler)
        self.assertEqual(len(w.subscription_store.get(PROFILE)['pending_posts']),2)

    def test_failed_local_queue_acceptance_does_not_acknowledge_subscriptions(self):
        entry=self._local_subscription_entry();w=self.window
        with patch.object(PixivDownloader,'is_logged_in',new_callable=lambda:property(lambda _:True)),patch.object(w,'_retire_finished_queue',return_value=False):
            self.assertTrue(w._start_queue([entry],PROFILE,_destination=str(self.root)))
            self.assertTrue(self.pump(lambda:w._queue_preparation is None and not w.busy))
        self.assertIsNone(w.queue_scheduler)
        self.assertEqual(len(w.subscription_store.get(PROFILE)['pending_posts']),2)

if __name__=='__main__':unittest.main()
