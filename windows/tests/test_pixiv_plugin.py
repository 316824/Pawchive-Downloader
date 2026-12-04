"""Offline source isolation, original-file, static-name and resume regressions."""
from contextlib import contextmanager
from datetime import datetime, timezone
from http.cookiejar import Cookie, CookieJar
import os
from pathlib import Path
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import requests
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QCoreApplication
import pixiv_plugin as p
from download_journal import DownloadJournal

PROFILE = 'https://www.pixiv.net/users/123'
OLD = 'https://i.pximg.net/img-original/img/2026/11/20/00/00/00/100_p0.png'
NEW = 'https://i.pximg.net/img-original/img/2026/11/21/00/00/00/101_p0.jpg'


def post(aid=100, date='2026-11-20T00:00:00Z', urls=None, title='Album'):
    urls = urls or [OLD]
    return dict(url=f'https://www.pixiv.net/artworks/{aid}', profile=PROFILE, date=date, title=title,
                formats=['.png'], file_count=len(urls), source='pixiv',
                assets=[dict(url=url, name=Path(url).name, direct=False, index=i) for i, url in enumerate(urls)])


class Response:
    def __init__(self, data=b'bytes', *, status=200, headers=None, error=None, payload=None):
        self.data, self.status_code, self.error = data, status, error
        self.headers = headers or {'Content-Length': str(len(data)), 'Content-Type': 'image/png'}
        self.content = b'{}'
        self.payload = payload
    def __enter__(self): return self
    def __exit__(self, *_): self.close()
    def close(self): pass
    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(str(self.status_code), response=self)
    def json(self): return self.payload
    def iter_content(self, _):
        if self.data: yield self.data
        if self.error: raise self.error


class PixivPluginTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pawchive_pixiv_plugin_')
        self.root = Path(self.temp.name)
        self.plugin = p.PixivDownloader(self.root / 'data')
        self.journal = self.plugin.journal
        self.destination = self.root / 'saved'
        self.destination.mkdir()
    def tearDown(self):
        self.journal.close()
        self.temp.cleanup()
    def prepare(self, entries=None, **options):
        config = dict(profile=PROFILE, folder=str(self.destination), by_title=False,
                      queue_rename_order=True, content_mode='all', **options)
        entries = p.assign_pixiv_plans(entries or [post()], config)
        worker = p.PixivQueuePreparationWorker(self.journal, entries, config)
        result, errors = [], []
        worker.result.connect(result.append); worker.failed.connect(errors.append); worker.run()
        self.assertFalse(errors, errors)
        return result[0]
    def client(self, session):
        @contextmanager
        def factory(): yield SimpleNamespace(session=session, _throttle_request=lambda: None)
        return factory

    def test_profile_and_original_host_validation_does_not_accept_other_sites_or_login_tokens(self):
        for value in ('123', PROFILE, PROFILE + '/artworks?p=2'):
            self.assertEqual(p.normalize_pixiv_profile(value), PROFILE)
        for value in ('https://www.pixiv.net.evil/users/123', 'https://u:p@www.pixiv.net/users/123',
                      'https://www.pixiv.net/artworks/100', 'file:///users/123'):
            with self.assertRaises(ValueError): p.normalize_pixiv_profile(value)
        self.assertTrue(p.pixiv_original_url(OLD))
        self.assertFalse(p.pixiv_original_url(OLD.replace('i.pximg.net', 'evil.test')))
        self.assertFalse(p.pixiv_original_url(OLD.replace('/img-original/', '/img-master/')))

    def test_ajax_accepts_real_list_body_for_multipage_originals_and_rejects_error_payload(self):
        client = p._SharedClient()
        with patch.object(client, '_throttle_request'), patch.object(client.session, 'get', return_value=Response(payload={'body': [1], 'error': False})):
            self.assertEqual(client._ajax('/ajax/illust/100/pages'), [1])
        with patch.object(client, '_throttle_request'), patch.object(client.session, 'get', return_value=Response(payload={'body': {}, 'error': True})):
            with self.assertRaises(p.PixivAccessError): client._ajax('/ajax/user/123')
        client.session.close()

    def test_authoritative_original_list_preserves_mixed_extensions_and_checks_owner(self):
        detail = dict(id='100', userId='123', title='Exact pages', createDate='2026-11-24T05:00:00+08:00', pageCount=2, urls={})
        pages = [dict(urls=dict(original=OLD)), dict(urls=dict(original=OLD.replace('_p0.png', '_p1.jpg')))]
        client = SimpleNamespace(_ajax=lambda url: pages if '/pages?' in url else detail)
        result = self.plugin._entry(client, '100', '123', PROFILE, assets=True)
        self.assertEqual(result['formats'], ['.png', '.jpg'])
        self.assertEqual(result['timestamp'], datetime(2026, 11, 23, 21, tzinfo=timezone.utc).timestamp())
        detail['userId'] = '999'
        with self.assertRaisesRegex(ValueError, '归属'): self.plugin._entry(client, '100', '123', PROFILE, assets=True)
        detail['userId'] = '123'; pages.pop()
        with self.assertRaisesRegex(ValueError, '数量'): self.plugin._entry(client, '100', '123', PROFILE, assets=True)

    def test_subscription_baseline_only_reads_one_newest_detail_then_incremental(self):
        details = {
            '101': dict(id='101', userId='123', title='New', createDate='2026-11-21T00:00:00Z', pageCount=1, urls={}),
            '100': dict(id='100', userId='123', title='Old', createDate='2026-11-20T00:00:00Z', pageCount=1, urls={})}
        calls = []
        def ajax(url):
            calls.append(url)
            if '/profile/all' in url: return {'illusts': {'100': None, '101': None}, 'manga': {}}
            return details[url.split('/illust/')[1].split('?')[0]]
        @contextmanager
        def client(): yield SimpleNamespace(_ajax=ajax)
        with patch.object(self.plugin, 'client', client):
            initial = self.plugin.fetch_subscription_posts(PROFILE, baseline_ts=None)
            self.assertEqual([row['title'] for row in initial], ['New'])
            self.assertEqual(len(calls), 2)
            incremental = self.plugin.fetch_subscription_posts(PROFILE, baseline_ts=p._timestamp('2026-11-20T00:00:00Z'))
            self.assertEqual([row['title'] for row in incremental], ['New'])
            self.assertFalse(any('/pages' in value for value in calls))

    def test_global_static_numbering_uses_date_not_completion_or_extension(self):
        values = p.assign_pixiv_plans([post(101, '2026-11-21T00:00:00Z', [NEW]), post()], dict(by_title=False, queue_rename_order=True))
        self.assertEqual(values[0]['static_plan'][0]['save_name'], '2.jpg')
        self.assertEqual(values[1]['static_plan'][0]['save_name'], '1.png')
        folder_values = p.assign_pixiv_plans([post(101, '2026-11-21T00:00:00Z', [NEW]), post()], dict(by_title=True, queue_rename_order=True))
        self.assertEqual([row['static_plan'][0]['save_name'] for row in folder_values], ['1.jpg', '1.png'])
        self.assertNotEqual(folder_values[0]['static_plan'][0]['relative_dir'], folder_values[1]['static_plan'][0]['relative_dir'])

    def test_independent_journal_keeps_existing_pawchive_validator_strict(self):
        entry = self.prepare()[0]
        identifier = entry['metadata']['job_id']
        self.assertTrue(identifier.startswith('pixiv_'))
        job = self.journal.load(identifier)
        self.assertEqual(job['config']['source'], 'pixiv')
        old = DownloadJournal(self.root / 'old')
        try:
            with self.assertRaises(ValueError): old.prepare_new(dict(profile=PROFILE, folder=str(self.destination)))
        finally: old.close()
        job['files'][0]['target'] = str(self.root / 'outside.png')
        with self.assertRaises(ValueError): self.journal.save(job)

    def test_existing_nonempty_files_skip_network_and_zero_byte_files_download_in_place(self):
        (self.destination / '1.png').write_bytes(b'previous valid original')
        (self.destination / '2.jpg').write_bytes(b'')
        rows = self.prepare([post(), post(101, '2026-11-21T00:00:00Z', [NEW])])
        self.assertTrue(rows[0]['metadata']['all_files_existing'])
        session = SimpleNamespace(get=lambda *args, **kwargs: Response(b'new image'))
        worker = p.PixivDownloadWorker(self.plugin, self.journal, rows[1]['metadata']['job_id'])
        done, errors = [], []
        worker.finished_ok.connect(done.append); worker.failed.connect(errors.append)
        with patch.object(self.plugin, 'client', self.client(session)): worker.run()
        self.assertEqual(done, [1]); self.assertFalse(errors)
        self.assertEqual((self.destination / '1.png').read_bytes(), b'previous valid original')
        self.assertEqual((self.destination / '2.jpg').read_bytes(), b'new image')

    def test_incomplete_stream_retries_exact_static_path_with_range_and_no_new_number(self):
        row = self.prepare()[0]
        calls = []
        def get(url, **options):
            calls.append(options['headers'])
            if len(calls) == 1:
                return Response(b'abc', headers={'Content-Length': '6', 'Content-Type': 'image/png'})
            return Response(b'def', status=206, headers={'Content-Length': '3', 'Content-Type': 'image/png', 'Content-Range': 'bytes 3-5/6'})
        worker = p.PixivDownloadWorker(self.plugin, self.journal, row['metadata']['job_id'])
        errors = []; worker.failed.connect(errors.append)
        with patch.object(self.plugin, 'client', self.client(SimpleNamespace(get=get))), patch.object(worker, '_wait'):
            worker.run()
        self.assertFalse(errors, errors)
        self.assertEqual(calls[1]['Range'], 'bytes=3-')
        self.assertEqual((self.destination / '1.png').read_bytes(), b'abcdef')
        self.assertEqual(list(path.name for path in self.destination.iterdir()), ['1.png'])

    def test_large_preparation_is_atomic_and_preserves_1200_unique_paths(self):
        values = [post(aid=1000 + i, urls=[OLD.replace('/100_p0.', f'/{1000+i}_p0.')]) for i in range(1200)]
        rows = self.prepare(values)
        self.assertEqual(len(rows), 1200)
        targets = [self.journal.load(row['metadata']['job_id'])['files'][0]['target'] for row in rows]
        self.assertEqual(len(set(targets)), 1200)
        self.assertEqual(Path(targets[0]).name, '1.png')
        self.assertEqual(Path(targets[-1]).name, '1200.png')
        self.assertEqual(len(self.journal.list_recoverable()), 1200)

    def test_shared_scheduler_completes_100_independent_pixiv_checkpoints_with_at_most_five_threads(self):
        from download_scheduler import DownloadScheduler
        qt = QCoreApplication.instance() or QCoreApplication([])
        rows = self.prepare([post(aid=1000 + i, urls=[OLD.replace('/100_p0.', f'/{1000+i}_p0.')]) for i in range(100)])
        def factory(task):
            return p.PixivDownloadWorker(self.plugin, self.journal, task.metadata['job_id'])
        scheduler = DownloadScheduler(factory)
        session = SimpleNamespace(get=lambda *args, **kwargs: Response(b'original image bytes'))
        max_threads = 0
        try:
            with patch.object(self.plugin, 'client', self.client(session)):
                scheduler.add_tasks(rows); scheduler.start()
                end = time.monotonic() + 30
                while time.monotonic() < end:
                    qt.processEvents()
                    max_threads = max(max_threads, len(scheduler._workers))
                    if not scheduler._workers and all(task.state == 'completed' for task in scheduler.tasks): break
                    time.sleep(.002)
                self.assertFalse(scheduler._workers)
                self.assertTrue(all(task.state == 'completed' for task in scheduler.tasks))
            self.assertLessEqual(max_threads, 5)
            self.assertEqual(len(list(self.destination.glob('*.png'))), 100)
            self.assertEqual(self.journal.list_recoverable(), [])
        finally:
            scheduler.stop()
            end = time.monotonic() + 5
            while scheduler._workers and time.monotonic() < end:
                qt.processEvents(); time.sleep(.005)
            scheduler.deleteLater(); qt.processEvents()

    @unittest.skipUnless(os.name == 'nt', 'DPAPI is Windows-user scoped')
    def test_verified_login_is_encrypted_and_reloaded_without_storing_password(self):
        jar = CookieJar()
        jar.set_cookie(Cookie(0, 'PHPSESSID', '123_test_only_session_secret', None, False, '.pixiv.net', True,
                              True, '/', True, True, None, True, None, None, {}, False))
        self.plugin.accept_login(SimpleNamespace(session=SimpleNamespace(cookies=jar)), '123')
        self.assertNotIn(b'test_only_session_secret', self.plugin.auth_path.read_bytes())
        restored = p.PixivDownloader(self.root / 'data')
        self.assertTrue(restored.is_logged_in)
        restored.logout()
        self.assertFalse(p.PixivDownloader(self.root / 'data').is_logged_in)


if __name__ == '__main__': unittest.main()
