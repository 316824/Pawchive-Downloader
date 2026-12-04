"""Isolated Pixiv source adapter; Pawchive engines and planners are untouched.

The small Pixiv application's audited HTTP/login helpers are copied verbatim
under pixiv_core. This adapter adds the host's immutable-name and queue signal
contracts without weakening Pawchive's URL or checkpoint validators.
"""
from __future__ import annotations

from contextlib import contextmanager
from copy import copy
from datetime import datetime, timezone
from http.cookiejar import CookieJar
import hashlib
import json
import os
from pathlib import Path
import re
import threading
import time
from urllib.parse import urlparse
import uuid

import requests
from PySide6.QtCore import QThread, Signal

from download_journal import DownloadJournal, inside, local_file_snapshot, matches, valid_manifest_component
from pixiv_core.pixiv_client import PixivClient, PixivAccessError
from pixiv_core.session import has_login_cookie
from pixiv_core.persistent_auth import load_cookie_jar, save_cookie_jar, clear_saved_auth
from pixiv_core.downloader import PixivDownloader as ImageTransfer, MAX_IMAGE_BYTES
from static_download_plan import clean_component

_PROFILE = re.compile(r'/users/([1-9][0-9]{0,19})(?:/artworks|/illustrations|/manga)?/?$')
_ARTWORK = re.compile(r'/artworks/([1-9][0-9]{0,19})/?$')
_JOB = re.compile(r'pixiv_[a-f0-9]{32}$')
_GATE = threading.Lock()
_LAST_REQUEST = 0.0
_IMAGE_SUFFIXES = {'.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif'}


def normalize_pixiv_profile(value):
    text = str(value or '').strip()
    if re.fullmatch(r'[1-9][0-9]{0,19}', text):
        return 'https://www.pixiv.net/users/' + text
    parsed = urlparse(text)
    if (parsed.scheme != 'https' or parsed.hostname not in {'pixiv.net', 'www.pixiv.net'}
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError('请输入 Pixiv 画师 ID 或完整画师主页链接。')
    match = _PROFILE.fullmatch(parsed.path)
    if not match:
        raise ValueError('请输入 Pixiv 画师主页，而不是作品或其它网站链接。')
    return 'https://www.pixiv.net/users/' + match.group(1)


def is_pixiv_profile(value):
    try:
        normalize_pixiv_profile(value)
        return str(value or '').strip().startswith('https://')
    except (ValueError, TypeError):
        return False


def pixiv_artwork_id(value):
    parsed = urlparse(str(value or ''))
    match = _ARTWORK.fullmatch(parsed.path)
    if (not match or parsed.scheme != 'https' or parsed.hostname not in {'pixiv.net', 'www.pixiv.net'}
            or parsed.username or parsed.password or parsed.port not in (None, 443)):
        raise ValueError('Invalid Pixiv artwork URL.')
    return match.group(1)


def pixiv_original_url(value):
    try:
        parsed = urlparse(str(value or ''))
        return bool(parsed.scheme == 'https' and parsed.hostname == 'i.pximg.net'
                    and not parsed.username and not parsed.password and parsed.port in (None, 443)
                    and parsed.path.startswith('/img-original/img/')
                    and Path(parsed.path).suffix.lower() in _IMAGE_SUFFIXES)
    except ValueError:
        return False


def _image_url(value):
    try:
        parsed = urlparse(str(value or ''))
        return str(value) if (parsed.scheme == 'https' and parsed.hostname == 'i.pximg.net'
                             and not parsed.username and not parsed.password and parsed.port in (None, 443)) else ''
    except ValueError:
        return ''


def _timestamp(value):
    try:
        stamp = datetime.fromisoformat(str(value).strip().replace('Z', '+00:00'))
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return stamp.timestamp()
    except (ValueError, TypeError, OverflowError):
        return 0.0


def _cancelled(interrupted):
    if interrupted():
        raise InterruptedError('已停止')


class _SharedClient(PixivClient):
    def _throttle_request(self):
        global _LAST_REQUEST
        # Share a single admission gate across scans, subscription threads,
        # thumbnails and image workers, while keeping all sessions independent.
        with _GATE:
            wait = .4 - (time.monotonic() - _LAST_REQUEST)
            if wait > 0:
                time.sleep(wait)
            _LAST_REQUEST = time.monotonic()

    def _ajax(self, path):
        # Pixiv's /pages endpoint returns a LIST body. The standalone helper
        # intentionally accepted mappings only; keep it unchanged and extend
        # that response contract here, preserving its bounded retry policy.
        if not str(path).startswith('/ajax/') or str(path).startswith('//'):
            raise ValueError('Invalid Pixiv AJAX path.')
        for attempt in range(4):
            response = None
            try:
                self._throttle_request()
                response = self.session.get('https://www.pixiv.net' + path, timeout=self.timeout)
                response.raise_for_status()
                if len(response.content) > 32 * 1024 * 1024:
                    raise PixivAccessError('Pixiv AJAX 响应过大。')
                payload = response.json()
                if (not isinstance(payload, dict) or payload.get('error')
                        or not isinstance(payload.get('body'), (dict, list))):
                    raise PixivAccessError('Pixiv 返回了错误或不完整的数据，请检查登录状态。')
                return payload['body']
            except (requests.RequestException, ValueError) as error:
                if attempt == 3 or not self._retryable_response(response, error):
                    raise PixivAccessError('Pixiv 请求失败，请稍后重试。') from error
                time.sleep(self._retry_delay(response, attempt))
            finally:
                if response is not None:
                    response.close()


class PixivDownloader:
    """One source's credentials, metadata, scanning and original-file access."""
    def __init__(self, data_dir=None):
        base = Path(data_dir or Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local/share') / 'PawchiveDownloader')
        self.data_dir = base.resolve()
        self.root = self.data_dir / 'pixiv'
        self.auth_path = self.root / 'pixiv-session.dpapi'
        self._lock = threading.RLock()
        self._cookies = CookieJar()
        self.user_id = ''
        self.auth_error = ''
        try:
            self._cookies = load_cookie_jar(self.auth_path) or CookieJar()
        except Exception:
            self.auth_error = '无法读取已保存的 Pixiv 登录态，请重新登录。'
        self._journal = None

    @property
    def journal(self):
        with self._lock:
            if self._journal is None:
                self._journal = PixivJournal(self.root)
            return self._journal

    @property
    def is_logged_in(self):
        with self._lock:
            return has_login_cookie(self._cookies)

    def cookie_snapshot(self):
        result = CookieJar()
        with self._lock:
            for cookie in self._cookies:
                result.set_cookie(copy(cookie))
        return result

    def new_client(self):
        if not self.is_logged_in:
            raise PixivAccessError('请先登录 Pixiv。')
        return _SharedClient(cookies=self.cookie_snapshot(), timeout=(8, 20))

    @contextmanager
    def client(self):
        client = self.new_client()
        try:
            yield client
        finally:
            client.session.close()

    def accept_login(self, client, user_id):
        jar = CookieJar()
        for cookie in client.session.cookies:
            jar.set_cookie(copy(cookie))
        if not has_login_cookie(jar) or not str(user_id).isdigit():
            raise ValueError('未能验证 Pixiv 登录状态。')
        # Persist before declaring success; there is no plaintext fallback.
        save_cookie_jar(jar, self.auth_path)
        with self._lock:
            self._cookies, self.user_id, self.auth_error = jar, str(user_id), ''
        return self.user_id

    def logout(self):
        clear_saved_auth(self.auth_path)
        with self._lock:
            self._cookies = CookieJar()
            self.user_id = ''

    def verify_login(self):
        with self.client() as client:
            uid = client.verify_login()
        if not uid:
            raise PixivAccessError('Pixiv 登录态已失效，请重新登录。')
        with self._lock:
            self.user_id = str(uid)
        return str(uid)

    def create_login_dialog(self, parent=None):
        # Lazy import keeps Chromium out of Pawchive startup and ordinary scans.
        from pixiv_core.web_login import PixivWebLoginDialog
        dialog = PixivWebLoginDialog(parent)
        hint = dialog.layout().itemAt(0).widget()
        hint.setText('请在下方 Pixiv 官方页面完成登录。登录成功后，凭据将使用 Windows 当前账户加密保存，'
                     '下次启动可继续使用；密码不会保存到下载器。')
        return dialog

    def fetch_artist_metadata(self, profile, interrupted=lambda: False):
        profile = normalize_pixiv_profile(profile)
        uid = profile.rsplit('/', 1)[-1]
        _cancelled(interrupted)
        with self.client() as client:
            body = client._ajax(f'/ajax/user/{uid}?full=1&lang=zh')
        _cancelled(interrupted)
        if str(body.get('userId') or body.get('id') or uid) != uid:
            raise ValueError('Pixiv 返回了不匹配的画师信息。')
        return dict(id=uid, artist_id=uid, name=str(body.get('name') or 'Unknown Artist'),
                    avatar_url=_image_url(body.get('imageBig') or body.get('image') or body.get('profileImageUrl')),
                    profile=profile, profile_url=profile, source='pixiv', platform='pixiv')

    @staticmethod
    def _ids(client, uid):
        body = client._ajax(f'/ajax/user/{uid}/profile/all?lang=zh')
        ids = set()
        for key in ('illusts', 'manga'):
            values = body.get(key)
            if isinstance(values, dict):
                ids.update(str(value) for value in values if re.fullmatch(r'[1-9][0-9]{0,19}', str(value)))
        if len(ids) > 100000:
            raise ValueError('Pixiv 作品数量超过安全限制。')
        return sorted(ids, key=int, reverse=True)

    @staticmethod
    def _entry(client, aid, uid, profile, *, assets):
        detail = client._ajax(f'/ajax/illust/{aid}?lang=zh')
        if str(detail.get('userId') or '') != uid:
            raise ValueError('Pixiv 作品归属与所选画师不一致。')
        if str(detail.get('id') or aid) != aid:
            raise ValueError('Pixiv 返回了不匹配的作品。')
        date = str(detail.get('createDate') or '')
        stamp = _timestamp(date)
        if not stamp:
            raise ValueError('无法确认 Pixiv 作品投稿日期。')
        urls = detail.get('urls') or {}
        cover = _image_url(urls.get('small') or urls.get('thumb') or urls.get('regular'))
        post = dict(id='pixiv_artwork_' + aid, url='https://www.pixiv.net/artworks/' + aid,
                    title=str(detail.get('title') or '未命名作品'), date=date, timestamp=stamp,
                    image='', image_url=cover, thumbnail=cover, cover_url=cover,
                    source='pixiv', platform='pixiv', profile=profile, profile_url=profile,
                    artist_id=uid, artist_name=str(detail.get('userName') or 'Unknown Artist'),
                    formats=['.jpg'], file_count=max(1, int(detail.get('pageCount') or 1)),
                    direct=False, image_count=max(1, int(detail.get('pageCount') or 1)), attachment_count=0)
        if assets:
            # Unlike inferred thumbnail paths, /pages is authoritative for the
            # extension and URL of EVERY original page, including mixed PNG/JPG.
            if post['file_count'] == 1 and pixiv_original_url(urls.get('original')):
                pages = [dict(urls=dict(original=urls['original']))]
            else:
                pages = client._ajax(f'/ajax/illust/{aid}/pages?lang=zh')
            if not isinstance(pages, list) or not pages or len(pages) > 1000:
                raise ValueError('Pixiv 原图清单为空或超过安全限制。')
            values = []
            for index, page in enumerate(pages):
                url = (page.get('urls') or {}).get('original') if isinstance(page, dict) else ''
                if not pixiv_original_url(url):
                    raise ValueError('Pixiv 原图清单包含无效地址。')
                if not re.search(r'/' + re.escape(aid) + r'_p' + str(index) + r'\.', urlparse(url).path):
                    raise ValueError('Pixiv 原图与作品页序号不一致。')
                values.append(dict(url=url, name=Path(urlparse(url).path).name, direct=False, index=index))
            if len(values) != post['file_count']:
                raise ValueError('Pixiv 原图数量与作品标记不一致，请稍后重试。')
            post.update(assets=values, file_count=len(values), image_count=len(values),
                        formats=list(dict.fromkeys(Path(value['name']).suffix.lower() for value in values)))
        return post

    def scan_posts(self, profile, progress=lambda *_: None, interrupted=lambda: False,
                   finish_requested=lambda: False, selected_urls=None, after_ts=None):
        profile = normalize_pixiv_profile(profile)
        uid = profile.rsplit('/', 1)[-1]
        selected = {str(url).rstrip('/') for url in (selected_urls or ())}
        result = []
        with self.client() as client:
            if not client.verify_login():
                raise PixivAccessError('请先登录 Pixiv。')
            ids = self._ids(client, uid)
            progress(1, 0)
            for aid in ids:
                _cancelled(interrupted)
                if finish_requested():
                    break
                url = 'https://www.pixiv.net/artworks/' + aid
                if selected and url not in selected:
                    continue
                post = self._entry(client, aid, uid, profile, assets=True)
                if after_ts is None or post['timestamp'] > float(after_ts):
                    result.append(post)
                progress(1, len(result))
        return result

    def resolve_post_files(self, post, interrupted=lambda: False):
        aid = pixiv_artwork_id(post['url'])
        profile = normalize_pixiv_profile(post.get('profile') or post.get('profile_url') or post.get('artist_id'))
        uid = profile.rsplit('/', 1)[-1]
        _cancelled(interrupted)
        with self.client() as client:
            result = self._entry(client, aid, uid, profile, assets=True)
        _cancelled(interrupted)
        return result['assets']

    def fetch_subscription_posts(self, profile, baseline_ts=0, interrupted=lambda: False):
        profile = normalize_pixiv_profile(profile)
        uid = profile.rsplit('/', 1)[-1]
        result = []
        with self.client() as client:
            for aid in self._ids(client, uid):
                _cancelled(interrupted)
                post = self._entry(client, aid, uid, profile, assets=False)
                if baseline_ts is None:
                    return [post]
                if post['timestamp'] <= float(baseline_ts):
                    break
                result.append(post)
        return result

    def fetch_image_bytes(self, url, referer='https://www.pixiv.net/', interrupted=lambda: False):
        if not _image_url(url):
            raise ValueError('Invalid Pixiv image URL.')
        _cancelled(interrupted)
        with self.client() as client:
            client._throttle_request()
            with client.session.get(url, headers={'Referer': referer}, timeout=(8, 15), stream=True,
                                    allow_redirects=False) as response:
                response.raise_for_status()
                if 300 <= response.status_code < 400:
                    raise ValueError('Unexpected Pixiv image redirect.')
                if not str(response.headers.get('Content-Type', '')).lower().startswith('image/'):
                    raise ValueError('Pixiv 缩略图响应不是图片。')
                payload = bytearray()
                for chunk in response.iter_content(64 * 1024):
                    _cancelled(interrupted)
                    payload.extend(chunk)
                    if len(payload) > 16 * 1024 * 1024:
                        raise ValueError('Pixiv 缩略图过大。')
                return bytes(payload)


def assign_pixiv_plans(entries, config):
    """Main-thread-only static naming, isolated from Pawchive's planner."""
    result = [dict(entry) for entry in entries]
    by_title = bool(config.get('by_title', True))
    numbered = bool(config.get('queue_rename_order', config.get('rename_order', False)))
    used_titles = set()
    used_targets = set()
    sequence = 0
    for index in sorted(range(len(result)), key=lambda i: (_timestamp(result[i].get('date')), i)):
        entry = result[index]
        pixiv_artwork_id(entry['url'])
        title = clean_component(entry.get('title'), 'Album', 100)
        original = title
        collision = 1
        while by_title and title.casefold() in used_titles:
            collision += 1
            title = original[:88] + f' ({collision})'
        used_titles.add(title.casefold())
        if not isinstance(entry.get('assets'), list):
            raise ValueError('Pixiv original-file manifest is incomplete.')
        plan = []
        seen = set()
        local_sequence = 0
        mode = entry.get('content_mode') or config.get('content_mode', 'all')
        for asset in sorted(entry['assets'], key=lambda a: int(a.get('index', 0))):
            url = str(asset.get('url') or '')
            if not pixiv_original_url(url):
                raise ValueError('Invalid Pixiv original URL.')
            if url in seen:
                continue
            seen.add(url)
            if mode == 'attachments':
                continue
            sequence += 1
            local_sequence += 1
            suffix = Path(urlparse(url).path).suffix.lower()
            number = (local_sequence if by_title else sequence) if numbered else None
            name = f'{number}{suffix}' if numbered else clean_component(asset.get('name') or Path(urlparse(url).path).name, limit=180)
            relative = str(Path(title)) if by_title else '.'
            original_name = name
            collision = 1
            while str(Path(relative) / name).casefold() in used_targets:
                collision += 1
                name = f'{Path(original_name).stem[:150]} ({collision}){suffix}'
            used_targets.add(str(Path(relative) / name).casefold())
            plan.append(dict(url=url, name=str(asset.get('name') or name), save_name=name,
                             relative_dir=relative, direct=False, number=number,
                             index=int(asset.get('index', 0)), date=str(entry.get('date') or ''),
                             post_url=entry['url'], title=str(entry.get('title') or title)))
        entry.update(static_plan=plan, static_numbering=numbered, image_only_layout=True,
                     file_count=len(plan), image_count=len(plan), attachment_count=0, direct=False,
                     source='pixiv', platform='pixiv')
    return result


class PixivJournal(DownloadJournal):
    """Independent Pixiv database using only the host's generic SQL storage."""
    def prepare_new(self, config, *, status='running', initializer=None):
        if status not in {'running', 'paused'}:
            raise ValueError('Invalid initial checkpoint status.')
        config = dict(config)
        config['profile'] = normalize_pixiv_profile(config['profile'])
        config['folder'] = str(Path(config['folder']).resolve())
        config['source'] = 'pixiv'
        job = dict(id='pixiv_' + uuid.uuid4().hex, status=status, config=config, posts=None,
                   files=[], album=None, updated=time.time(), created=time.time(), saved_count=0)
        if initializer is not None:
            initializer(job)
        self._validate(job)
        return job

    def _validate(self, job, records=None, check_posts=True):
        if not isinstance(job, dict) or not _JOB.fullmatch(str(job.get('id', ''))):
            raise ValueError('Invalid Pixiv checkpoint identifier.')
        config = job.get('config')
        if not isinstance(config, dict) or config.get('source') != 'pixiv':
            raise ValueError('Invalid Pixiv checkpoint configuration.')
        profile = normalize_pixiv_profile(config.get('profile'))
        if profile != config['profile'] or not Path(config.get('folder', '')).is_absolute():
            raise ValueError('Invalid Pixiv checkpoint destination.')
        if config.get('content_mode', 'all') not in {'all', 'images', 'attachments'}:
            raise ValueError('Invalid Pixiv content selection.')
        plan = config.get('static_plan')
        if not isinstance(plan, list) or len(plan) > 100000:
            raise ValueError('Missing immutable Pixiv file plan.')
        targets = set()
        allowed_records = {}
        for asset in plan:
            if not pixiv_original_url(asset.get('url')):
                raise ValueError('Invalid Pixiv checkpoint original URL.')
            pixiv_artwork_id(asset.get('post_url'))
            name = asset.get('save_name')
            if not valid_manifest_component(name) or Path(name).name != name:
                raise ValueError('Invalid Pixiv checkpoint filename.')
            relative = asset.get('relative_dir')
            if not isinstance(relative, str) or Path(relative).is_absolute() or Path(relative).drive:
                raise ValueError('Invalid Pixiv checkpoint subfolder.')
            target = str(inside(config['folder'], Path(config['folder']) / relative / name)).casefold()
            if target in targets:
                raise ValueError('Duplicate immutable Pixiv destination.')
            targets.add(target)
            allowed_records[(asset['post_url'], asset['url'])] = target
        if not isinstance(job.get('files'), list):
            raise ValueError('Invalid Pixiv checkpoint records.')
        for record in job['files'] if records is None else records:
            if not pixiv_original_url(record.get('url')):
                raise ValueError('Invalid Pixiv record URL.')
            pixiv_artwork_id(record.get('post_url'))
            expected_target = allowed_records.get((record['post_url'], record['url']))
            if expected_target is None or str(Path(record.get('target', ''))).casefold() != expected_target:
                raise ValueError('Pixiv record differs from its immutable file plan.')
            for key in ('target', 'part', 'move_to'):
                if record.get(key):
                    inside(config['folder'], record[key])
            if record.get('part') and not re.fullmatch(r'\.pixiv-' + re.escape(job['id']) + r'-[a-f0-9]{20}\.part', Path(record['part']).name):
                raise ValueError('Unowned Pixiv partial file.')
        return job

    def load(self, job_id):
        if not _JOB.fullmatch(str(job_id)):
            raise ValueError('Invalid Pixiv checkpoint identifier.')
        with self._lock:
            row = self._db.execute('SELECT document FROM jobs WHERE id=?', (job_id,)).fetchone()
            if row is None:
                raise KeyError('Pixiv checkpoint was not found.')
            job = json.loads(row[0])
            files = self._db.execute('SELECT document FROM file_records WHERE job_id=? ORDER BY ordinal,key', (job_id,)).fetchall()
            posts = self._db.execute('SELECT document FROM post_lists WHERE job_id=?', (job_id,)).fetchone()
            done = self._db.execute('SELECT url FROM done_posts WHERE job_id=?', (job_id,)).fetchall()
        job.update(files=[json.loads(value[0]) for value in files], posts=json.loads(posts[0]) if posts else None,
                   done_posts=[value[0] for value in done])
        self._validate(job)
        self._post_objects[job_id] = job.get('posts')
        return job


class PixivScanWorker(QThread):
    counts = Signal(int, int)
    result = Signal(object)
    failed = Signal(str)

    def __init__(self, plugin, profile, cache_dir, selected_urls=None, after_ts=None, parent=None):
        super().__init__(parent)
        self.plugin, self.profile, self.cache_dir = plugin, normalize_pixiv_profile(profile), Path(cache_dir)
        self.selected_urls, self.after_ts = selected_urls, after_ts
        self.paused = False
        self.finish_requested = False
        self.artist_name = ''
        self.artist_metadata = {}

    def _wait(self):
        while self.paused and not self.finish_requested and not self.isInterruptionRequested():
            time.sleep(.08)
        return self.isInterruptionRequested()

    def run(self):
        try:
            self.artist_metadata = self.plugin.fetch_artist_metadata(self.profile, interrupted=self._wait)
            self.artist_name = self.artist_metadata['name']
            posts = self.plugin.scan_posts(self.profile, progress=self.counts.emit, interrupted=self._wait,
                                          finish_requested=lambda: self.finish_requested,
                                          selected_urls=self.selected_urls, after_ts=self.after_ts)
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            for index, post in enumerate(posts):
                if self.isInterruptionRequested():
                    raise InterruptedError('已停止')
                post.update(artist_name=self.artist_name, artist_avatar=self.artist_metadata.get('avatar_url', ''))
                if self.finish_requested:
                    continue
                try:
                    image = self.plugin.fetch_image_bytes(post['image_url'], post['url'], interrupted=self._wait)
                    path = self.cache_dir / ('pixiv-cover-' + pixiv_artwork_id(post['url']) + '.img')
                    path.write_bytes(image)
                    post['image'] = post['thumbnail'] = str(path)
                except InterruptedError:
                    raise
                except Exception:
                    post['image'] = post['thumbnail'] = ''
            self.result.emit(posts)
        except Exception as error:
            self.failed.emit(str(error))


class PixivQueuePreparationWorker(QThread):
    result = Signal(object)
    failed = Signal(str)
    progress = Signal(int, int)

    def __init__(self, journal, entries, config, parent=None):
        super().__init__(parent)
        self.journal, self.entries, self.config = journal, entries, dict(config)

    def run(self):
        try:
            entries, jobs = [], []
            batch = self.config.get('batch_id') or uuid.uuid4().hex
            for index, source in enumerate(self.entries):
                _cancelled(self.isInterruptionRequested)
                entry = dict(source)
                meta = dict(entry.get('metadata') or {})
                if not meta.get('job_id') and not isinstance(entry.get('static_plan'),list):
                    raise ValueError('Pixiv static original-file plan is missing.')
                config = dict(self.config)
                config.update(source='pixiv', queue_task=True, batch_id=batch,
                              task_title=entry.get('title', ''), task_post_url=entry['url'],
                              task_thumbnail=entry.get('image', ''), task_thumbnail_url=entry.get('image_url', ''),
                              task_formats=list(entry.get('formats') or []), task_file_count=entry.get('file_count', 0),
                              selected_post_urls=[entry['url']], static_plan=entry.get('static_plan',[]),
                              static_numbering=bool(entry.get('static_numbering')), image_only_layout=True,
                              queue_rename_order=False, rename_order=False, layout_version=3)
                job = self.journal.load(meta['job_id']) if meta.get('job_id') else self.journal.prepare_new(config, status='paused')
                config = job['config']
                records = {(record['post_url'], record['url']): record for record in job['files']}
                for asset in config['static_plan']:
                    _cancelled(self.isInterruptionRequested)
                    target = inside(config['folder'], Path(config['folder']) / asset['relative_dir'] / asset['save_name'])
                    key = (asset['post_url'], asset['url'])
                    record = records.get(key)
                    if record is None:
                        token = hashlib.sha256((asset['post_url'] + '\0' + asset['url']).encode()).hexdigest()[:20]
                        record = dict(url=asset['url'], name=asset['name'], target=str(target),
                                      part=str(target.parent / f'.pixiv-{job["id"]}-{token}.part'),
                                      post_url=asset['post_url'], date=asset.get('date', ''), title=asset.get('title', ''),
                                      status='pending', direct=False, sequence=asset['index'], number=asset.get('number'), preassigned=True)
                        job['files'].append(record)
                    snapshot = local_file_snapshot(target)
                    if snapshot is not None:
                        record.update(status='complete', existing_local=True, local_snapshot=snapshot, size=snapshot['size'])
                    else:
                        record['status'] = 'pending'
                        record.pop('existing_local', None)
                completed = sum(record['status'] == 'complete' for record in job['files'])
                job['saved_count'] = completed
                if job['files'] and completed == len(job['files']):
                    job['status'] = 'completed'
                meta.update(source='pixiv', profile_url=config['profile'], job_id=job['id'], ordinal=index,
                            _journal_records=job['files'], completed_records=[dict(r) for r in job['files'] if r['status'] == 'complete'],
                            _worker_config=dict(config), existing_files=completed,
                            pending_files=len(job['files']) - completed, all_files_existing=bool(job['files']) and completed == len(job['files']))
                entry.update(metadata=meta, file_count=len(job['files']), direct=False)
                entries.append(entry)
                jobs.append(job)
                self.progress.emit(index + 1, len(self.entries))
            self.journal.save_many(jobs, cancelled=self.isInterruptionRequested)
            self.result.emit(entries)
        except Exception as error:
            self.failed.emit(str(error))


class PixivDownloadWorker(QThread):
    progress = Signal(str, int, int)
    file_progress = Signal(int, int)
    finished_ok = Signal(int)
    failed = Signal(str)
    log = Signal(str)

    def __init__(self, plugin, journal, job_id, parent=None):
        super().__init__(parent)
        self.plugin, self.journal, self.job_id = plugin, journal, job_id
        self.preserve_on_interrupt = True
        self.completed_records = []

    def _wait(self, seconds):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            _cancelled(self.isInterruptionRequested)
            time.sleep(min(.1, max(0, end - time.monotonic())))

    def _download(self, client, job, record):
        target = inside(job['config']['folder'], record['target'])
        part = inside(job['config']['folder'], record['part'])
        target.parent.mkdir(parents=True, exist_ok=True)
        for attempt in range(4):
            _cancelled(self.isInterruptionRequested)
            try:
                offset = part.stat().st_size if part.exists() else 0
                if offset > MAX_IMAGE_BYTES:
                    raise ValueError('Invalid Pixiv partial file size.')
                headers = {'Referer': record['post_url']}
                if offset:
                    headers['Range'] = f'bytes={offset}-'
                    if record.get('etag') or record.get('last_modified'):
                        headers['If-Range'] = record.get('etag') or record['last_modified']
                client._throttle_request()
                with client.session.get(record['url'], headers=headers,
                                        stream=True, timeout=(10, 25), allow_redirects=False) as response:
                    if response.status_code == 416 and offset:
                        part.unlink(missing_ok=True)
                        continue
                    response.raise_for_status()
                    if 300 <= response.status_code < 400:
                        raise ValueError('Pixiv original redirected unexpectedly.')
                    content = str(response.headers.get('Content-Type') or '').lower()
                    if 'text/html' in content or 'application/json' in content:
                        raise ValueError('Pixiv 原图响应不是图片。')
                    length = int(response.headers.get('Content-Length') or 0)
                    if length < 0 or length > MAX_IMAGE_BYTES:
                        raise ValueError('Pixiv original exceeds the image size limit.')
                    expected = length
                    if response.status_code == 206:
                        match = re.fullmatch(r'bytes (\d+)-(\d+)/(\d+)', str(response.headers.get('Content-Range') or ''))
                        if not match or int(match.group(1)) != offset or int(match.group(3)) > MAX_IMAGE_BYTES:
                            part.unlink(missing_ok=True)
                            raise ValueError('Pixiv 断点响应与原文件不匹配。')
                        total = int(match.group(3))
                        if int(match.group(2)) < offset or int(match.group(2)) != total - 1:
                            raise ValueError('Pixiv 原图范围不完整。')
                    else:
                        offset = 0
                        total = length
                    received = offset
                    digest = hashlib.sha256()
                    if offset:
                        with part.open('rb') as existing:
                            while chunk := existing.read(256 * 1024):
                                _cancelled(self.isInterruptionRequested)
                                digest.update(chunk)
                    record['etag'] = str(response.headers.get('ETag') or '')
                    record['last_modified'] = str(response.headers.get('Last-Modified') or '')
                    with part.open('ab' if offset else 'wb') as stream:
                        for chunk in response.iter_content(256 * 1024):
                            _cancelled(self.isInterruptionRequested)
                            if not chunk:
                                continue
                            received += len(chunk)
                            if received > MAX_IMAGE_BYTES:
                                raise ValueError('Pixiv original exceeds the image size limit.')
                            stream.write(chunk)
                            digest.update(chunk)
                            self.progress.emit(target.name, min(received, 2_147_483_647), min(total, 2_147_483_647))
                    if not received or (expected and not response.headers.get('Content-Encoding') and received - offset != expected):
                        raise requests.exceptions.ChunkedEncodingError('Incomplete Pixiv original')
                # Workers never allocate a suffix or renumber. An unexpected
                # competing file is preserved and surfaced for an explicit retry.
                if target.exists():
                    raise FileExistsError('Preassigned Pixiv target appeared while downloading.')
                from resumable_worker import move_exclusive
                move_exclusive(part, target)
                record.update(status='complete', size=received, sha256=digest.hexdigest())
                record.pop('existing_local', None)
                return
            except (OSError, requests.RequestException, ValueError) as error:
                if attempt == 3 or not ImageTransfer._retryable(error):
                    raise
                self._wait(min(15, 1.5 * 2 ** attempt))
        raise requests.exceptions.ChunkedEncodingError('Pixiv original could not be resumed')

    def run(self):
        job = None
        try:
            job = self.journal.load(self.job_id)
            job['status'] = 'running'
            self.journal.save(job, dirty_records=[])
            total = len(job['files'])
            completed = 0
            with self.plugin.client() as client:
                for record in job['files']:
                    _cancelled(self.isInterruptionRequested)
                    if record.get('status') == 'complete' and matches(record):
                        completed += 1
                        self.file_progress.emit(completed, total)
                        continue
                    snapshot = local_file_snapshot(record['target'])
                    if snapshot:
                        record.update(status='complete', existing_local=True, local_snapshot=snapshot,
                                      size=snapshot['size'])
                        completed += 1
                        self.journal.save(job, dirty_records=[record])
                        self.file_progress.emit(completed, total)
                        continue
                    record['status'] = 'pending'
                    if Path(record['target']).exists():
                        from resumable_worker import remove_empty_destination
                        remove_empty_destination(record['target'])
                    self.progress.emit(Path(record['target']).name, 0, 0)
                    self._download(client, job, record)
                    completed += 1
                    job['saved_count'] = completed
                    self.journal.save(job, dirty_records=[record])
                    self.file_progress.emit(completed, total)
            job.update(status='completed', saved_count=completed, error='')
            self.journal.save(job, dirty_records=[])
            self.completed_records = [dict(record) for record in job['files'] if record['status'] == 'complete']
            self.finished_ok.emit(completed)
        except Exception as error:
            if job is not None:
                job.update(status='paused' if self.isInterruptionRequested() else 'failed', error=str(error))
                self.journal.save(job)
                self.completed_records = [dict(record) for record in job['files'] if record.get('status') == 'complete']
            self.failed.emit('已暂停' if self.isInterruptionRequested() else str(error))
