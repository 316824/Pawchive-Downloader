"""UI-only source routing. The original Pawchive paths remain callable unchanged."""
from functools import wraps
from pathlib import Path
from types import SimpleNamespace
import re
import uuid

from PySide6.QtCore import QObject, QThread, QTimer, Qt, Signal, Slot
from PySide6.QtGui import QIcon, QPixmap
from PySide6.QtWidgets import QApplication, QButtonGroup, QDialog, QHBoxLayout, QLabel, QPushButton, QWidget

from pixiv_plugin import (PixivDownloader, PixivDownloadWorker, PixivScanWorker,
    PixivQueuePreparationWorker, assign_pixiv_plans, normalize_pixiv_profile, is_pixiv_profile)

LANGS=('简体中文','繁體中文','English','日本語')
WORDS={
 'paw':('Pawchive下载','Pawchive下載','Pawchive','Pawchive'),
 'pixiv':('Pixiv下载','Pixiv下載','Pixiv','Pixiv'),
 'login':('Pixiv 登录','Pixiv 登入','Pixiv sign in','Pixiv ログイン'),
 'signed':('Pixiv 已登录','Pixiv 已登入','Pixiv signed in','Pixiv ログイン済み'),
 'login_needed':('请先点击右侧的 Pixiv 登录。','請先點擊右側的 Pixiv 登入。','Please sign in to Pixiv first.','先に Pixiv にログインしてください。'),
 'hint':('输入 Pixiv 画师 ID 或主页链接','輸入 Pixiv 畫師 ID 或首頁連結','Enter a Pixiv artist ID or profile URL','Pixiv 作者IDまたはプロフィールURLを入力'),
 'valid':('✓ Pixiv 画师链接有效','✓ Pixiv 畫師連結有效','✓ Valid Pixiv artist profile','✓ Pixiv 作者URLが有効です'),
 'checking':('正在验证 Pixiv 登录状态…','正在驗證 Pixiv 登入狀態…','Checking Pixiv session…','Pixiv ログインを確認中…'),
 'popular':('今日画师推荐 · Pawchive','今日畫師推薦 · Pawchive',"Today's picks · Pawchive",'今日のおすすめ · Pawchive'),
 'attachments':('Pixiv 作品使用原图下载；仅附件模式没有可下载内容。','Pixiv 作品使用原圖下載；僅附件模式沒有可下載內容。','Pixiv works contain original images; attachments-only mode has no content.','Pixiv は原寸画像です。添付のみのモードには対象がありません。'),
}

def text(window,key):
    return WORDS[key][LANGS.index(window.lang) if window.lang in LANGS else 0]

class LoginCheck(QThread):
    result=Signal(object)
    failed=Signal(str)
    def __init__(self,manager,parent):super().__init__(parent);self.manager=manager
    def run(self):
        try:
            uid=self.manager.verify_login()
            metadata=self.manager.fetch_artist_metadata(uid,interrupted=self.isInterruptionRequested)
            if metadata.get('avatar_url'):
                metadata['avatar_bytes']=self.manager.fetch_image_bytes(metadata['avatar_url'],interrupted=self.isInterruptionRequested)
            self.result.emit(metadata)
        except Exception as error:self.failed.emit(str(error))

class ManifestWorker(QThread):
    result=Signal(object)
    failed=Signal(str)
    def __init__(self,manager,entries,parent):super().__init__(parent);self.manager=manager;self.entries=entries
    def run(self):
        try:
            entries=[]
            for value in self.entries:
                if self.isInterruptionRequested():raise InterruptedError('已停止')
                entry=dict(value)
                if not isinstance(entry.get('assets'),list):
                    entry['assets']=self.manager.resolve_post_files(entry,interrupted=self.isInterruptionRequested)
                entries.append(entry)
            self.result.emit(entries)
        except Exception as error:self.failed.emit(str(error))

class PixivIntegration(QObject):
    def __init__(self,window):
        super().__init__(window);self.w=window;self._login_dialog=None;self._checks=set()
        base=getattr(getattr(window.services,'store',None),'data_dir',None)
        self.manager=PixivDownloader(base);window._pixiv_manager=self.manager
        window._download_source='pawchive'
        if window.services:
            from source_journal import JournalRouter
            window.services.journal=JournalRouter(window.services.journal,self.manager.journal)
        self.group=QButtonGroup(self);self.source_bar=QWidget(window.main_card)
        row=QHBoxLayout(self.source_bar);row.setContentsMargins(0,0,0,0);row.setSpacing(8)
        self.buttons={}
        for source in ('pawchive','pixiv'):
            button=QPushButton(self.source_bar);button.setCheckable(True);button.setMinimumHeight(34)
            self.group.addButton(button);row.addWidget(button);self.buttons[source]=button
            button.clicked.connect(lambda checked=False,value=source:self.set_source(value))
        window.main_card.layout().insertWidget(1,self.source_bar)
        self.login=QPushButton(window);self.login.setMinimumHeight(30)
        self.login.clicked.connect(self.show_login)
        window.activity_panel.layout().itemAt(0).layout().insertWidget(0,self.login)
        window.pixiv_login_button=self.login;window.download_source_group=self.group
        self.buttons['pawchive'].setChecked(True);self.refresh()
        if self.manager.is_logged_in and QApplication.platformName()!='offscreen':
            QTimer.singleShot(500,self.verify_login)

    def set_source(self,source):
        if source not in self.buttons:return
        if self.w.busy and source!=self.w._download_source:return
        self.w._download_source=source;self.buttons[source].setChecked(True)
        self.refresh();self.w.validate_profile()

    def refresh(self):
        w=self.w
        for source,button in self.buttons.items():
            button.setText(text(w,'paw' if source=='pawchive' else 'pixiv'))
            button.setEnabled(not w.busy)
        tokens=getattr(w,'palette_tokens',{})
        from background_surfaces import surface_palette
        tokens=surface_palette(w,tokens)
        accent=tokens.get('accent','#a9baff');field=tokens.get('field','#151d29');line=tokens.get('line','#344052')
        self.source_bar.setStyleSheet(f'QPushButton{{border:1px solid {line};border-radius:10px;padding:4px 12px;background:{field};}} QPushButton:checked{{border-color:{accent};color:{accent};font-weight:600;}}')
        self.login.setText(text(w,'signed' if self.manager.is_logged_in else 'login'))
        self.login.setToolTip('Pixiv'+(' · '+self.manager.user_id if self.manager.user_id else ''))
        if w._download_source=='pixiv':w.profile.setPlaceholderText(text(w,'hint'))

    def validate(self):
        w=self.w
        try:normalize_pixiv_profile(w.profile.text());valid=True
        except ValueError:valid=False
        ready=valid and bool(w.path.text().strip()) and not w.busy and not w._mandatory_update and not w._update_installing
        w.start.setEnabled(ready)
        w.profile_hint.setText(text(w,'valid') if valid else text(w,'hint'))
        w.profile_hint.setStyleSheet('color:'+getattr(w,'palette_tokens',{}).get('muted','#99a6bb'))
        return valid

    @Slot()
    def show_login(self):
        if self._login_dialog is not None:
            self._login_dialog.raise_();return
        try:
            dialog=self.manager.create_login_dialog(self.w);self._login_dialog=dialog
            if dialog.exec()==QDialog.DialogCode.Accepted and getattr(dialog,'client',None):
                self.manager.accept_login(dialog.client,dialog.user_id)
                self.verify_login();self.w.start_subscription_check()
        except Exception as error:self.w.log.append(str(error));self.w.status.setText(str(error))
        finally:
            dialog=self._login_dialog;self._login_dialog=None
            if dialog is not None:dialog.deleteLater()
            self.refresh()

    @Slot()
    def verify_login(self):
        if self._checks or not self.manager.is_logged_in:return
        worker=LoginCheck(self.manager,self.w);self._checks.add(worker)
        worker.result.connect(self._login_ready);worker.failed.connect(self._login_failed)
        worker.finished.connect(self._login_finished);worker.start()

    @Slot(object)
    def _login_ready(self,data):
        self.refresh();self.login.setText('Pixiv · '+str(data.get('name') or self.manager.user_id))
        if data.get('avatar_bytes'):
            image=QPixmap();image.loadFromData(data['avatar_bytes'])
            if not image.isNull():self.login.setIcon(QIcon(image))

    @Slot(str)
    def _login_failed(self,message):
        self.login.setToolTip(message)

    @Slot()
    def _login_finished(self):
        worker=self.sender();self._checks.discard(worker);worker.deleteLater()

    def download(self,selected_urls=None):
        w=self.w
        if w.busy or w._mandatory_update or w._update_installing or w._has_queue_recycle_work():return False
        if not self.manager.is_logged_in:
            w.status.setText(text(w,'login_needed'));return False
        if w.content_combo.currentData()=='attachments':
            w.status.setText(text(w,'attachments'));return False
        if not w.path.text().strip():w.pick()
        if not w.path.text().strip():return False
        try:profile=normalize_pixiv_profile(w.profile.text())
        except ValueError:w.status.setText(text(w,'hint'));return False
        if not w._dispose_finished_scan():return False
        w.profile.setText(profile);w.reset_dashboard();w.set_busy_state(True);w.set_workflow('scan')
        ScanAnimation=w._source_ui_module.ScanAnimation
        w.splash=ScanAnimation(w);w.splash.set_language(w.lang);w.splash.show()
        w.scanner=PixivScanWorker(self.manager,profile,w.cache_dir,selected_urls=selected_urls,
            after_ts=w._scan_after_timestamp,parent=w);w._scan_after_timestamp=None;w.splash.scanner=w.scanner
        for button in (w.splash.pause_button,w.splash.resume_button,w.splash.finish_button):button.clicked.connect(w.reflect_scan_state)
        w.scanner.counts.connect(w.on_scan_counts);w.scanner.counts.connect(w.splash.update_counts)
        w.scanner.result.connect(w.scan_finished);w.scanner.failed.connect(w.scan_failed);w.scanner.start()
        return True

    def start_queue(self,entries,profile,destination=None):
        w=self.w;profile=normalize_pixiv_profile(profile)
        if w.busy or w._has_queue_recycle_work() or w._mandatory_update or w._update_installing:return False
        if not self.manager.is_logged_in:w.status.setText(text(w,'login_needed'));return False
        entries=[dict(value) for value in entries if isinstance(value,dict) and value.get('url')]
        if not entries:return False
        self.set_source('pixiv');w.profile.setText(profile)
        for entry in entries:entry['id']=entry.get('id') or uuid.uuid4().hex
        if not w._queue_submission_active:w._show_queue_submission(entries)
        resuming=all((entry.get('metadata') or {}).get('job_id') for entry in entries)
        if not resuming and any(not isinstance(entry.get('assets'),list) for entry in entries):
            worker=ManifestWorker(self.manager,entries,w);w._manifest_worker=worker
            w._manifest_destination=destination;w.set_busy_state(True)
            worker.result.connect(lambda items:w._manifest_ready(items,profile));worker.failed.connect(w._manifest_failed)
            worker.start();return True
        if destination is None and not resuming:
            name=next((entry.get('artist_name') for entry in entries if entry.get('artist_name')),'Pixiv '+profile.rsplit('/',1)[-1])
            return w._prepare_download_destination(profile,lambda folder:self.start_queue(entries,profile,folder),artist_name=name)
        w.stop_requested=False;w._active_download_folder=str(destination or w.path.text())
        w._queue_profile=profile;w._selected_content_mode=w.content_combo.currentData() or 'all'
        w._queue_completed_files=0;w._queue_recycle_ids=set();w._queue_job_ids={};w._queue_rewarded_ids=set()
        w._queue_selected_ids=[];w._queue_closing=False
        w.reset_dashboard(len(entries));w.set_busy_state(True);w.set_workflow('download')
        config=dict(folder=str(Path(w._active_download_folder).expanduser().resolve()),profile=profile,source='pixiv',
            order='newest' if w.order_combo.currentIndex()==0 else 'oldest',by_title=w.title_check.isChecked(),
            rename_order=False,start_number=1,lang=w.lang,queue_task=True,queue_rename_order=w.rename_check.isChecked(),
            queue_start_number=1,layout_version=3,record_artist=w._next_record_artist,
            select_posts=w.select_posts_check.isChecked(),content_mode=w._selected_content_mode)
        config.update({key:value for key,value in w._destination_options.items() if key in {'base_folder','artist_folder','artist_name'}})
        try:
            if not resuming:entries=assign_pixiv_plans(entries,config)
            worker=PixivQueuePreparationWorker(self.manager.journal,entries,config,w)
            w._queue_preparation=worker
            worker.result.connect(w._queue_prepared);worker.failed.connect(w._queue_prepare_failed)
            worker.progress.connect(lambda done,total:w.status.setText(f'Pixiv · {done}/{total}'))
            worker.start();w._next_record_artist=True;return True
        except Exception as error:w._queue_prepare_failed(str(error));return False

    def resume(self,jobs):
        w=self.w
        if not jobs or w.busy or w._mandatory_update or w._update_installing:return False
        if not self.manager.is_logged_in:w.status.setText(text(w,'login_needed'));return False
        first=jobs[0]['config'];profile=normalize_pixiv_profile(first['profile'])
        self.set_source('pixiv');w.profile.setText(profile);w.path.setText(first['folder'])
        w._active_download_folder=first['folder'];w.artist_folder_check.setChecked(bool(first.get('artist_folder',False)))
        w.title_check.setChecked(first.get('by_title',True));w.rename_check.setChecked(first.get('static_numbering',first.get('queue_rename_order',False)))
        w.order_combo.setCurrentIndex(0 if first.get('order','newest')=='newest' else 1)
        w.select_posts_check.setChecked(first.get('select_posts',True))
        w.content_combo.setCurrentIndex(max(0,w.content_combo.findData(first.get('content_mode','all'))))
        if not w._dispose_finished_scan():return False
        w._resume_jobs=list(jobs);w._resume_profile=profile
        worker=PixivScanWorker(self.manager,profile,w.cache_dir,selected_urls=[job['config']['selected_post_urls'][0] for job in jobs],parent=w)
        w._resume_scan_worker=worker
        ScanAnimation=w._source_ui_module.ScanAnimation
        w.splash=ScanAnimation(w);w.splash.set_language(w.lang);w.splash.scanner=worker
        w.reset_dashboard(len(jobs));w.set_busy_state(True);w.set_workflow('scan')
        worker.result.connect(w._finish_resume_recoverable_jobs);worker.failed.connect(w._fail_resume_recoverable_jobs)
        worker.counts.connect(w.on_scan_counts);worker.counts.connect(w.splash.update_counts)
        w.splash.show();worker.start();return True

    def acknowledge_local_downloads(self,entries):
        """Acknowledge accepted posts verified complete by Pixiv preparation.

        Fully local entries have no live scheduler task to acknowledge them.
        Group exact URLs per artist, avoiding a write for every skipped album.
        """
        store=getattr(self.w,'subscription_store',None)
        if store is None:return
        from subscriptions import parse_site_datetime
        groups={}
        for entry in entries:
            meta=entry.get('metadata') or {};config=meta.get('_worker_config') or {}
            records=meta.get('_journal_records') or []
            plan=config.get('static_plan') or [];url=entry.get('url')
            if (not meta.get('all_files_existing') or meta.get('pending_files')!=0
                    or not str(meta.get('job_id','')).startswith('pixiv_')
                    or not is_pixiv_profile(config.get('profile'))
                    or not config.get('record_artist',True) or not records or not plan):continue
            # Preparation already verified these snapshots off-thread. Never
            # stat/rehash thousands of existing images on the GUI thread.
            if (len(records)!=len(plan) or any(record.get('status')!='complete'
                    or not record.get('existing_local') or record.get('post_url')!=url
                    or (record.get('local_snapshot') or {}).get('size',0)<=0
                    for record in records)
                    or any(asset.get('post_url')!=url for asset in plan)):continue
            stamp=max((parse_site_datetime(asset.get('date')) or 0 for asset in plan),default=0)
            if not stamp:continue
            profile=config['profile'];group=groups.setdefault(profile,dict(stamp=0,urls=[]))
            group['stamp']=max(group['stamp'],stamp);group['urls'].append(url)
        for profile,group in groups.items():
            try:store.advance_download(profile,group['stamp'],post_urls=group['urls'])
            except (OSError,ValueError,KeyError,RuntimeError):continue
        if groups:self.w.refresh_subscription_badge()


def install_pixiv_integration(app_class):
    """Wrap source entry points only; every Pawchive branch delegates unchanged."""
    if getattr(app_class,'_pixiv_source_installed',False):return
    app_class._pixiv_source_installed=True
    if QApplication.instance() is None:
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)
    from source_journal import install_snapshot_routing
    install_snapshot_routing()
    # Clipboard and drag/drop keep the original parser for Pawchive. Only
    # explicit Pixiv profile URLs enter this additional UI source branch.
    import sys
    from link_utils import LinkInfo
    module=sys.modules[app_class.__module__]
    original_extract=module.extract_link
    def extract(value):
        for candidate in re.findall(r'https://(?:www\.)?pixiv\.net/[^\s<>"\']+',str(value or '')):
            try:return LinkInfo(normalize_pixiv_profile(candidate.rstrip('.,;)）')))
            except ValueError:pass
        return original_extract(value)
    module.extract_link=extract
    import desktop_runtime
    old_profile=desktop_runtime.extract_profile_url
    def clipboard_profile(value):
        info=extract(value)
        return info.profile_url if info is not None else old_profile(value)
    desktop_runtime.extract_profile_url=clipboard_profile
    original_init=app_class.__init__
    @wraps(original_init)
    def init(self,*args,**kwargs):
        self._source_ui_module=module
        original_init(self,*args,**kwargs);self._pixiv_integration=PixivIntegration(self)
        from update_checker import CURRENT_VERSION,parse_version
        self.update_controller.current_version=parse_version(CURRENT_VERSION)
        from branding import apply_branding
        apply_branding(self)
        from directory_easter_egg import attach as attach_directory_companion
        attach_directory_companion(self)
    app_class.__init__=init
    def route(name,condition,action):
        original=getattr(app_class,name)
        @wraps(original)
        def wrapper(self,*args,**kwargs):
            controller=getattr(self,'_pixiv_integration',None)
            if controller is not None and condition(self,*args,**kwargs):return action(controller,*args,**kwargs)
            return original(self,*args,**kwargs)
        setattr(app_class,name,wrapper)
    route('download',lambda w:w._download_source=='pixiv',lambda c:c.download())
    route('validate_profile',lambda w,*a,**k:w._download_source=='pixiv',lambda c,*a,**k:c.validate())
    route('_start_queue',lambda w,entries,profile,**k:is_pixiv_profile(profile),
          lambda c,entries,profile,_destination=None:c.start_queue(entries,profile,_destination))
    route('_queue_worker_factory',lambda w,task:str(task.metadata.get('job_id','')).startswith('pixiv_'),
          lambda c,task:PixivDownloadWorker(c.manager,c.manager.journal,task.metadata['job_id'],c.w))
    route('resume_recoverable_jobs',lambda w,jobs:bool(jobs) and is_pixiv_profile(jobs[0].get('config',{}).get('profile')),
          lambda c,jobs:c.resume(jobs))
    route('launch_worker',lambda w,profile,*a,**k:is_pixiv_profile(profile),
          lambda c,profile,selected,_destination=None:c.resume([c.w.services.journal.load(c.w.services.resume_job_id)])
          if c.w.services and c.w.services.resume_job_id else c.download(selected))
    original_prepared=app_class._queue_prepared
    @wraps(original_prepared)
    def prepared(self,entries):
        previous=getattr(self,'queue_scheduler',None)
        result=original_prepared(self,entries)
        controller=getattr(self,'_pixiv_integration',None)
        # Preparation/restore waiting, cancellation, and failed acceptance
        # return without a new scheduler and must not clear update notices.
        if (controller is not None and self.queue_scheduler is not None
                and self.queue_scheduler is not previous and self._queue_preparation is None
                and not self.stop_requested and not self._close_when_worker_stops
                and not self._mandatory_update and not self._update_installing):
            controller.acknowledge_local_downloads(entries)
        return result
    app_class._queue_prepared=prepared
    old_handle=app_class.handle_link_text
    @wraps(old_handle)
    def handle(self,value,**kwargs):
        if not self.busy:
            try:profile=normalize_pixiv_profile(value)
            except ValueError:profile=''
            # A numeric ID is ambiguous across sources. Pasting one must use
            # the active source; only an explicit Pixiv URL may switch it.
            if (profile and getattr(self,'_pixiv_integration',None) is not None
                    and (is_pixiv_profile(value) or self._download_source=='pixiv')):
                self._pixiv_integration.set_source('pixiv');self.profile.setText(profile)
                return SimpleNamespace(profile_url=profile,post_url=None,is_post=False)
            if str(value).strip().startswith('https://pawchive.pw/') and getattr(self,'_pixiv_integration',None):
                self._pixiv_integration.set_source('pawchive')
        return old_handle(self,value,**kwargs)
    app_class.handle_link_text=handle
    for name in ('set_lang','apply_theme','set_busy_state'):
        original=getattr(app_class,name)
        def refresh(self,*args,_original=original,**kwargs):
            result=_original(self,*args,**kwargs)
            controller=getattr(self,'_pixiv_integration',None)
            if controller is not None:controller.refresh()
            return result
        setattr(app_class,name,wraps(original)(refresh))
    # An explicitly pasted Pixiv URL selects its source; plain IDs follow the
    # active source and never change the original Pawchive ID lookup behavior.
    old_changed=app_class._profile_text_changed
    @wraps(old_changed)
    def changed(self,value):
        if not self.busy and str(value).strip().startswith('https://pawchive.pw/'):
            controller=getattr(self,'_pixiv_integration',None)
            if controller:controller.set_source('pawchive')
        if not self.busy and str(value).strip().startswith(('https://www.pixiv.net/','https://pixiv.net/')):
            try:normalize_pixiv_profile(value)
            except ValueError:pass
            else:
                controller=getattr(self,'_pixiv_integration',None)
                if controller:controller.set_source('pixiv');return
        return old_changed(self,value)
    app_class._profile_text_changed=changed
    old_batch=app_class.start_batch_artists
    @wraps(old_batch)
    def batch(self,values):
        if getattr(self,'_download_source','pawchive')=='pixiv':
            values=[normalize_pixiv_profile(value) if str(value).strip().isascii() and str(value).strip().isdigit() else value for value in values]
        return old_batch(self,values)
    app_class.start_batch_artists=batch
    from feature_dialogs import CheckInDialog
    old_calendar=CheckInDialog.__init__
    @wraps(old_calendar)
    def calendar(self,parent,*args,**kwargs):
        old_calendar(self,parent,*args,**kwargs);self.popular_button.setText(text(parent,'popular'))
    CheckInDialog.__init__=calendar
