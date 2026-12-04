"""Small native dialogs for the Windows lifecycle and local plans."""
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QDate, QDateTime, QLocale, Qt, QPropertyAnimation, QEasingCurve, QTimer, QRect, QSignalBlocker
from PySide6.QtGui import QColor, QPalette, QTextCharFormat, QPixmap, QIcon
from PySide6.QtWidgets import (QApplication, QCalendarWidget, QCheckBox, QComboBox,
    QDateTimeEdit, QDialog, QFileDialog, QHBoxLayout, QInputDialog, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSpinBox, QTextEdit,
    QTabWidget, QToolButton, QVBoxLayout)

from background_ui import install_background_host
from background_surfaces import surface_palette, surface_qcolor
from feature_text import LANGUAGES, tr


def locale_for(language):
    return QLocale({'简体中文':'zh_CN','繁體中文':'zh_TW','English':'en_US','日本語':'ja_JP'}.get(language,'zh_CN'))


def label(text,muted=False):
    value=QLabel(text)
    value.setTextFormat(Qt.TextFormat.PlainText)
    value.setWordWrap(True)
    if muted: value.setObjectName('muted')
    return value


class CopyFeedbackButton(QPushButton):
    """A tiny press/rebound animation that keeps the activation flow clear."""
    def __init__(self, text='', parent=None):
        super().__init__(text, parent)
        self._press_rect = None
        self._animation = None

    def _move_to(self, target):
        if self._animation is not None:
            self._animation.stop()
        animation = QPropertyAnimation(self, b'geometry', self)
        animation.setDuration(95)
        animation.setEasingCurve(QEasingCurve.Type.OutCubic)
        animation.setStartValue(self.geometry())
        animation.setEndValue(target)
        animation.start()
        self._animation = animation

    def mousePressEvent(self, event):
        self._press_rect = self.geometry()
        rect = QRect(self._press_rect)
        dx = max(1, int(rect.width() * .035)); dy = max(1, int(rect.height() * .06))
        rect.adjust(dx, dy, -dx, -dy)
        self._move_to(rect)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        super().mouseReleaseEvent(event)
        if self._press_rect is not None:
            target = QRect(self._press_rect)
            QTimer.singleShot(20, lambda: self._move_to(target))


class CloseChoice(QDialog):
    def __init__(self,parent,tray_available):
        super().__init__(parent)
        self.choice='cancel'
        install_background_host(self,getattr(parent,'background_store',None),'close_choice')
        lang=parent.lang
        self.setWindowTitle(tr(lang,'close_title'))
        self.setMinimumWidth(440)
        layout=QVBoxLayout(self); layout.setContentsMargins(28,26,28,24); layout.setSpacing(18)
        title=label(tr(lang,'close_title')); title.setStyleSheet('font-size:21px;font-weight:600')
        layout.addWidget(title)
        layout.addWidget(label(tr(lang,'close_detail'),True))
        if not tray_available: layout.addWidget(label(tr(lang,'no_tray'),True))
        row=QHBoxLayout()
        self.background_button=QPushButton(tr(lang,'background'))
        self.background_button.setEnabled(tray_available)
        self.exit_button=QPushButton(tr(lang,'quit' if parent.busy else 'quit_idle'))
        self.cancel_button=QPushButton(tr(lang,'cancel'))
        self.cancel_button.clicked.connect(self.reject)
        self.background_button.clicked.connect(lambda:self.finish('background'))
        self.exit_button.clicked.connect(lambda:self.finish('exit'))
        for button in (self.cancel_button,self.exit_button,self.background_button):
            button.setAutoDefault(False); row.addWidget(button)
        layout.addLayout(row)

    def finish(self,choice):
        self.choice=choice; self.accept()

    def showEvent(self,event):
        super().showEvent(event)
        def center():
            parent=self.parentWidget()
            if parent is not None:
                self.move(parent.frameGeometry().center()-self.rect().center())
        QTimer.singleShot(0,center)


class ResumeChoice(QDialog):
    def __init__(self,parent,job):
        super().__init__(parent)
        self.choice='later'; lang=parent.lang
        self.jobs=list(job) if isinstance(job,(list,tuple)) else [job]
        install_background_host(self,getattr(parent,'background_store',None),'resume_choice')
        self.setWindowTitle(tr(lang,'resume_title'))
        self.setMinimumWidth(480)
        layout=QVBoxLayout(self); layout.setContentsMargins(28,26,28,24); layout.setSpacing(16)
        title=label(tr(lang,'resume_title')); title.setStyleSheet('font-size:21px;font-weight:600')
        layout.addWidget(title); layout.addWidget(label(tr(lang,'resume_detail'),True))
        config=self.jobs[0].get('config',{}) if self.jobs else {}
        if len(self.jobs)>1:
            layout.addWidget(label(tr(lang,'resume_job_count',count=len(self.jobs))))
            layout.addWidget(label(tr(lang,'resume_jobs')))
            listing=QListWidget()
            listing.setSelectionMode(QListWidget.SelectionMode.NoSelection)
            listing.setMaximumHeight(190)
            for item in self.jobs:
                item_config=item.get('config',{})
                title=item_config.get('task_title') or item_config.get('task_post_url') or item_config.get('profile','')
                status=item.get('status','paused')
                listing.addItem(f'{title} · {status}')
            layout.addWidget(listing)
        layout.addWidget(label(str(config.get('profile',''))))
        layout.addWidget(label(str(config.get('folder','')),True))
        layout.addWidget(label(tr(lang,'discard_detail'),True))
        row=QHBoxLayout()
        for key in ('discard','later','resume'):
            button=QPushButton(tr(lang,key)); button.setAutoDefault(False)
            button.clicked.connect(lambda checked=False,k=key:self.finish(k)); row.addWidget(button)
        layout.addLayout(row)

    def finish(self,choice):
        self.choice=choice; self.accept()


class ActivationDialog(QDialog):
    def __init__(self,store,language='简体中文',parent=None):
        super().__init__(parent)
        import activation
        self.api=activation; self.store=store; self.lang=language
        try:
            from background_store import BackgroundStore
            self.background_store=BackgroundStore(store.data_dir)
        except (AttributeError, OSError, ValueError):
            self.background_store=None
        install_background_host(self,self.background_store,'activation')
        self._localized=[]
        self.setWindowTitle(tr(language,'activation'))
        self.setMinimumWidth(550)
        self.setStyleSheet('QDialog{background:#10141c;color:#e9edf6} QLabel{color:#e9edf6;background:transparent;font-size:14px} '
            'QLineEdit,QTextEdit{background:#192130;color:#e9edf6;border:1px solid #354158;border-radius:10px;padding:10px;font-size:13px}'
            'QPushButton{background:#242b3c;color:#e9edf6;border:1px solid #47516c;border-radius:10px;padding:11px 15px}'
            'QPushButton:hover{border-color:#b89af4} QPushButton:disabled{color:#737d91}'
            'QComboBox{background:#192130;color:#e9edf6;border:1px solid #354158;border-radius:8px;padding:7px}'
            'QComboBox QAbstractItemView{background:#192130;color:#e9edf6;selection-background-color:#354158}')
        layout=QVBoxLayout(self); layout.setContentsMargins(30,28,30,26); layout.setSpacing(16)
        header=QHBoxLayout()
        title=self.translated_label('activation'); title.setStyleSheet('font-size:23px;font-weight:600')
        header.addWidget(title,1)
        self.languages=QComboBox(); self.languages.addItems(LANGUAGES)
        self.languages.setCurrentText(language); header.addWidget(self.languages)
        layout.addLayout(header); layout.addWidget(self.translated_label('activation_info'))
        layout.addWidget(self.translated_label('device'))
        row=QHBoxLayout(); self.device=QLineEdit(activation.device_code()); self.device.setReadOnly(True)
        copy=CopyFeedbackButton(tr(language,'copy_device')); self.copy_button=copy
        copy.clicked.connect(self.copy_device_code)
        self._localized.append((copy,'copy_device'))
        row.addWidget(self.device,1); row.addWidget(copy); layout.addLayout(row)
        layout.addWidget(self.translated_label('invitation'))
        self.token=QTextEdit(); self.token.setAcceptRichText(False); self.token.setMaximumHeight(110)
        layout.addWidget(self.token)
        self.counter=label(''); layout.addWidget(self.counter)
        self.error=label(''); self.error.setStyleSheet('color:#ef9eaf'); layout.addWidget(self.error)
        layout.addWidget(self.translated_label('activation_notice'))
        buttons=QHBoxLayout(); self.cancel_button=QPushButton(tr(language,'cancel'))
        self.unlock_button=QPushButton(tr(language,'unlock')); self.submit=QPushButton(tr(language,'activate'))
        self.cancel_button.clicked.connect(self.reject); self.submit.clicked.connect(self.activate)
        self.unlock_button.clicked.connect(self.unlock)
        for button,key in ((self.cancel_button,'cancel'),(self.unlock_button,'unlock'),(self.submit,'activate')):
            self._localized.append((button,key))
            button.setAutoDefault(False); buttons.addWidget(button)
        layout.addLayout(buttons)
        self.languages.currentTextChanged.connect(self.change_language)
        self.token.textChanged.connect(self.update_limit)
        self.update_limit()

    def translated_label(self,key):
        value=label(tr(self.lang,key)); self._localized.append((value,key)); return value

    def change_language(self,language):
        from ui_i18n import install_qt_language
        install_qt_language(language)
        self.lang=language; self.store.set_setting('language',language)
        self.setWindowTitle(tr(language,'activation'))
        for widget,key in self._localized:widget.setText(tr(language,key))
        self.error.clear(); self.update_limit()

    def copy_device_code(self):
        QApplication.clipboard().setText(self.device.text())
        self.copy_button.setText({'简体中文':'已复制','繁體中文':'已複製','English':'Copied','日本語':'コピー済み'}.get(self.lang, 'Copied'))
        QTimer.singleShot(1800, self.restore_copy_device_label)

    def restore_copy_device_label(self):
        if self.copy_button is not None:
            self.copy_button.setText(tr(self.lang, 'copy_device'))

    def update_limit(self):
        remaining=self.api.remaining_attempts(self.store)
        self.counter.setText(tr(self.lang,'remaining',count=remaining))
        self.submit.setEnabled(remaining>0 and bool(self.token.toPlainText().strip())); self.token.setReadOnly(remaining<=0)
        if remaining<=0: self.error.setText(tr(self.lang,'activation_locked'))

    def activate(self):
        try:
            self.api.activate(self.store,self.token.toPlainText().strip())
        except self.api.ActivationError as error:
            self.error.setText(tr(self.lang,'activation_unavailable' if error.code in {'public_key_unavailable','device_unavailable'} else 'activation_invalid'))
            self.update_limit(); return
        self.accept()

    def unlock(self):
        token,accepted=QInputDialog.getMultiLineText(self,tr(self.lang,'unlock_title'),tr(self.lang,'unlock_title'))
        if not accepted or not token.strip(): return
        try: self.api.accept_unlock(self.store,token.strip())
        except self.api.ActivationError:
            self.error.setText(tr(self.lang,'unlock_invalid')); return
        self.error.clear(); self.token.setReadOnly(False); self.update_limit()


class ScheduleDialog(QDialog):
    def __init__(self,parent,runtime):
        super().__init__(parent)
        self.runtime=runtime; self.lang=parent.lang
        install_background_host(self,getattr(parent,'background_store',None),'schedules')
        self.setWindowTitle(tr(self.lang,'schedules')); self.resize(760,700)
        self.setMinimumSize(620,550)
        layout=QVBoxLayout(self); layout.setContentsMargins(26,24,26,24); layout.setSpacing(14)
        heading=label(tr(self.lang,'schedules')); heading.setStyleSheet('font-size:22px;font-weight:600')
        layout.addWidget(heading); layout.addWidget(label(tr(self.lang,'schedule_intro'),True))
        layout.addWidget(label(tr(self.lang,'schedule_rules'),True))
        layout.addWidget(label(tr(self.lang,'creator')))
        self.profile=QLineEdit(parent.profile.text()); layout.addWidget(self.profile)
        layout.addWidget(label(tr(self.lang,'folder')))
        pathrow=QHBoxLayout(); self.folder=QLineEdit(parent.path.text()); self.folder.setReadOnly(True)
        browse=QPushButton(tr(self.lang,'browse')); browse.clicked.connect(self.browse)
        pathrow.addWidget(self.folder,1); pathrow.addWidget(browse); layout.addLayout(pathrow)
        controls=QHBoxLayout(); controls.addWidget(label(tr(self.lang,'when')))
        self.when=QDateTimeEdit(QDateTime.currentDateTime().addSecs(3600)); self.when.setCalendarPopup(True)
        self.when.setLocale(locale_for(self.lang))
        self.when.setDisplayFormat('yyyy-MM-dd HH:mm'); controls.addWidget(self.when,1)
        self.order=QComboBox(); self.order.addItems([parent.order_combo.itemText(0),parent.order_combo.itemText(1)])
        self.order.setCurrentIndex(parent.order_combo.currentIndex()); controls.addWidget(self.order)
        layout.addLayout(controls)
        self.artist_folder=type(parent.title_check)(parent.artist_folder_check.text())
        self.artist_folder.setProperty('lightTheme',not parent._dark)
        self.artist_folder.setChecked(parent.artist_folder_check.isChecked())
        layout.addWidget(self.artist_folder)
        self.by_title=type(parent.title_check)(parent.title_check.text()); self.by_title.setProperty('lightTheme',not parent._dark); self.by_title.setChecked(parent.title_check.isChecked())
        layout.addWidget(self.by_title)
        numbering=QHBoxLayout(); self.rename=type(parent.rename_check)(parent.rename_check.text()); self.rename.setProperty('lightTheme',not parent._dark); self.rename.setChecked(parent.rename_check.isChecked())
        self.start_number=QSpinBox(); self.start_number.setRange(1,1); self.start_number.setValue(1); self.start_number.setEnabled(False)
        numbering.addWidget(self.rename,1); numbering.addWidget(self.start_number); layout.addLayout(numbering)
        add=QPushButton(tr(self.lang,'add')); add.clicked.connect(self.add_schedule); layout.addWidget(add)
        self.notice=label('',True); layout.addWidget(self.notice)
        self.items=QListWidget(); self.items.setMinimumHeight(120); layout.addWidget(self.items,1)
        buttons=QHBoxLayout(); remove=QPushButton(tr(self.lang,'remove')); remove.clicked.connect(self.remove_selected)
        close=QPushButton(tr(self.lang,'ok')); close.clicked.connect(self.accept)
        buttons.addWidget(remove); buttons.addStretch(1); buttons.addWidget(close); layout.addLayout(buttons)
        self.refresh()

    def browse(self):
        parent=self.parent()
        initial=parent.browse_start_directory(self.folder.text()) if hasattr(parent,'browse_start_directory') else self.folder.text()
        folder=QFileDialog.getExistingDirectory(self,tr(self.lang,'folder'),initial,
                                               options=QFileDialog.Option.DontUseNativeDialog)
        if folder:self.folder.setText(folder)

    def add_schedule(self):
        from app_state import normalize_snapshot
        due=self.when.dateTime().toSecsSinceEpoch()
        if not self.folder.text().strip() or due<=QDateTime.currentSecsSinceEpoch():
            self.notice.setText(tr(self.lang,'schedule_invalid')); return
        snapshot=dict(profile=self.profile.text().strip(),folder=str(Path(self.folder.text()).resolve()),
            order='newest' if self.order.currentIndex()==0 else 'oldest',by_title=self.by_title.isChecked(),
            rename_order=self.rename.isChecked(),start_number=1,artist_folder=self.artist_folder.isChecked())
        try:self.runtime.add_schedule(normalize_snapshot(snapshot),due)
        except Exception as error:
            self.notice.setText(tr(self.lang,'schedule_error',error=str(error))); return
        self.notice.setText(tr(self.lang,'schedule_done')); self.refresh()

    def refresh(self):
        self.items.clear()
        plans=self.runtime.store.list_schedules()
        for plan in reversed(plans[-100:]):
            when=datetime.fromtimestamp(plan.due_at).strftime('%Y-%m-%d %H:%M')
            text=f'{when}  ·  {tr(self.lang,plan.status)}\n{plan.snapshot["profile"]}\n{plan.snapshot["folder"]}'
            item=QListWidgetItem(text); item.setData(Qt.ItemDataRole.UserRole,plan.id)
            item.setToolTip(plan.error or text); self.items.addItem(item)
        if not plans:self.notice.setText(tr(self.lang,'schedule_empty'))

    def remove_selected(self):
        item=self.items.currentItem()
        if not item:return
        try:self.runtime.cancel_schedule(item.data(Qt.ItemDataRole.UserRole))
        except Exception as error:self.notice.setText(tr(self.lang,'schedule_error',error=str(error))); return
        self.refresh()


class CheckInCalendar(QCalendarWidget):
    """Bound page navigation too: Qt's date range only limits selection."""
    FIRST_DATE=QDate(2026,1,1)
    LAST_DATE=QDate(2099,12,31)

    def __init__(self,parent=None):
        super().__init__(parent)
        self.setDateRange(self.FIRST_DATE,self.LAST_DATE)
        # C++ keyboard/navigation slots can bypass Python method overrides.
        self.currentPageChanged.connect(self._limit_current_page)

    @classmethod
    def _bounded_page(cls,year,month):
        date=QDate(year,month,1)
        if not date.isValid():return None
        if date<cls.FIRST_DATE:return cls.FIRST_DATE
        if date>cls.LAST_DATE:return cls.LAST_DATE
        return date

    def setCurrentPage(self,year,month):
        date=self._bounded_page(year,month)
        if date is not None:super().setCurrentPage(date.year(),date.month())

    def _limit_current_page(self,year,month):
        date=self._bounded_page(year,month)
        if date is not None and (date.year(),date.month())!=(year,month):
            with QSignalBlocker(self):
                super().setCurrentPage(date.year(),date.month())

    def _move_page(self,months):
        date=QDate(self.yearShown(),self.monthShown(),1).addMonths(months)
        self.setCurrentPage(date.year(),date.month())

    def showPreviousMonth(self):self._move_page(-1)
    def showNextMonth(self):self._move_page(1)
    def showPreviousYear(self):self._move_page(-12)
    def showNextYear(self):self._move_page(12)


class CheckInDialog(QDialog):
    def __init__(self,parent,store):
        super().__init__(parent)
        self.parent_window=parent; self.store=store; self.lang=parent.lang
        install_background_host(self,getattr(parent,'background_store',None),'calendar')
        self.setWindowTitle(tr(self.lang,'calendar')); self.resize(700,760)
        layout=QVBoxLayout(self); layout.setContentsMargins(26,24,26,24); layout.setSpacing(12)
        title=label(tr(self.lang,'calendar')); title.setStyleSheet('font-size:22px;font-weight:600')
        layout.addWidget(title); layout.addWidget(label(tr(self.lang,'calendar_intro'),True))
        self.stats=label(''); self.stats.setStyleSheet('font-size:17px;font-weight:600'); layout.addWidget(self.stats)
        self.level=label(''); self.level.setStyleSheet('font-size:14px;font-weight:600'); layout.addWidget(self.level)
        self.calendar=CheckInCalendar(); self.calendar.setGridVisible(False); self.calendar.setVerticalHeaderFormat(QCalendarWidget.VerticalHeaderFormat.NoVerticalHeader)
        self.calendar.setLocale(locale_for(self.lang))
        tokens=parent.palette_tokens
        self._apply_calendar_surfaces(tokens)
        from desktop_visuals import icon
        for name,kind in (('qt_calendar_prevmonth','left'),('qt_calendar_nextmonth','right')):
            arrow=self.calendar.findChild(QToolButton,name)
            if arrow:arrow.setIcon(icon(kind,tokens['muted']))
        self.calendar.currentPageChanged.connect(self.paint_month); layout.addWidget(self.calendar,1)
        self.message=label(''); layout.addWidget(self.message)
        self.button=QPushButton(tr(self.lang,'checkin')); self.button.clicked.connect(self.check_in); layout.addWidget(self.button)
        self.popular_button=QPushButton('今日画师推荐' if self.lang=='简体中文' else "Today's creator picks")
        self.popular_button.clicked.connect(self.show_popular_recommendations); layout.addWidget(self.popular_button)
        theme_row=QHBoxLayout()
        self.theme_label=label(''); theme_row.addWidget(self.theme_label)
        self.skin_combo=QComboBox(); self.skin_combo.currentIndexChanged.connect(self.change_skin); theme_row.addWidget(self.skin_combo,1)
        layout.addLayout(theme_row)
        self.skin_notice=label('',True); layout.addWidget(self.skin_notice)
        self.tabs=QTabWidget()
        # Keep the reward cabinet visually in the same language as the rest of
        # the application.  The stock tab style varies across Windows themes
        # (and made the achievements page look like a separate, unthemed
        # panel), so the tab strip and its three list panes use the current
        # palette tokens explicitly.
        self.tabs.setObjectName('rewardTabs')
        self.badge_list=QListWidget(); self.gallery_list=QListWidget(); self.achievement_list=QListWidget()
        self.badge_list.setObjectName('rewardBadges')
        self.gallery_list.setObjectName('rewardGallery')
        self.achievement_list.setObjectName('rewardAchievements')
        self.tabs.addTab(self.badge_list,''); self.tabs.addTab(self.gallery_list,''); self.tabs.addTab(self.achievement_list,'')
        self._apply_reward_styles(tokens)
        layout.addWidget(self.tabs,1)
        layout.addWidget(label(tr(self.lang,'calendar_locked'),True))
        close=QPushButton(tr(self.lang,'ok')); close.clicked.connect(self.accept); layout.addWidget(close)
        self.refresh()

    def _apply_calendar_surfaces(self, tokens):
        palette=self.calendar.palette()
        palette.setColor(QPalette.ColorRole.Base,surface_qcolor(self,tokens['field'],'field'))
        palette.setColor(QPalette.ColorRole.AlternateBase,surface_qcolor(self,tokens['card'],'card'))
        for role,value in ((QPalette.ColorRole.Text,tokens['text']),(QPalette.ColorRole.WindowText,tokens['text']),
                           (QPalette.ColorRole.Highlight,tokens['glow']),(QPalette.ColorRole.HighlightedText,'#ffffff')):
            palette.setColor(role,QColor(value))
        self.calendar.setPalette(palette)
        header=surface_qcolor(self,tokens['card'],'card')
        if header.alpha()<255:
            header.setAlpha(0)
        for day in (Qt.DayOfWeek.Monday,Qt.DayOfWeek.Tuesday,Qt.DayOfWeek.Wednesday,Qt.DayOfWeek.Thursday,Qt.DayOfWeek.Friday,Qt.DayOfWeek.Saturday,Qt.DayOfWeek.Sunday):
            weekday=QTextCharFormat(self.calendar.weekdayTextFormat(day))
            weekday.setBackground(header);weekday.setForeground(QColor(tokens['muted']))
            self.calendar.setWeekdayTextFormat(day,weekday)

    def refresh_background_surface(self):
        # Only surface paints change. Per-date check-in formats, selections,
        # reward rows and download state must survive this style refresh.
        tokens=getattr(self.parent_window,'palette_tokens',{})
        if not tokens:
            return
        if hasattr(self,'calendar'):
            self._apply_calendar_surfaces(tokens)
        if hasattr(self,'tabs'):
            self._apply_reward_styles(tokens)

    def _apply_reward_styles(self, tokens):
        """Style the reward tabs/lists with stable hover and selected states.

        In particular, ``:selected:hover`` repeats the selected treatment so
        moving over the active tab or achievement row never produces a second
        (brighter or differently coloured) outline.  This also avoids the
        platform-dependent native tab background that previously made the
        achievements pane look unlike the badges and gallery panes.
        """
        tokens=surface_palette(self,tokens)
        glow=tokens['glow']; line=tokens['line']; field=tokens['field']
        card=tokens['card']; hover=tokens['hover']; text=tokens['text']; muted=tokens['muted']
        tab_bar=self.tabs.tabBar()
        tab_bar.setObjectName('rewardTabBar')
        self.tabs.setStyleSheet(f'''
            QTabWidget#rewardTabs {{
                background: transparent;
            }}
            QTabWidget#rewardTabs::pane {{
                background: {field};
                border: 1px solid {line};
                border-radius: 12px;
                top: -1px;
            }}
            QTabBar#rewardTabBar {{
                background: transparent;
            }}
            QTabBar#rewardTabBar::tab {{
                background: {card};
                color: {muted};
                border: 1px solid {line};
                border-radius: 8px;
                padding: 8px 14px;
                margin-right: 6px;
            }}
            QTabBar#rewardTabBar::tab:hover,
            QTabBar#rewardTabBar::tab:selected,
            QTabBar#rewardTabBar::tab:selected:hover {{
                background: {hover};
                color: {text};
                border-color: {glow};
            }}
            QListWidget#rewardBadges,
            QListWidget#rewardGallery,
            QListWidget#rewardAchievements {{
                background: {field};
                color: {text};
                border: 0;
                border-radius: 10px;
                padding: 7px;
                outline: 0;
            }}
            QListWidget#rewardBadges::item,
            QListWidget#rewardGallery::item,
            QListWidget#rewardAchievements::item {{
                background: {card};
                color: {text};
                border: 1px solid transparent;
                border-radius: 7px;
                padding: 9px;
                margin: 1px 0;
            }}
            QListWidget#rewardBadges::item:hover,
            QListWidget#rewardGallery::item:hover,
            QListWidget#rewardAchievements::item:selected,
            QListWidget#rewardAchievements::item:selected:hover,
            QListWidget#rewardBadges::item:selected,
            QListWidget#rewardBadges::item:selected:hover,
            QListWidget#rewardGallery::item:selected,
            QListWidget#rewardGallery::item:selected:hover {{
                background: {hover};
                color: {text};
                border-color: {glow};
            }}
        ''')
        # Re-polish after assigning the object name: Qt may have already
        # cached the selector during QTabWidget construction.
        tab_bar.style().unpolish(tab_bar)
        tab_bar.style().polish(tab_bar)

    def refresh(self):
        stats=self.store.checkin_stats()
        total=stats['total']; streak=stats['streak']
        self.stats.setText(tr(self.lang,'total_days',total=total)+'  ·  '+tr(self.lang,'streak_days',streak=streak))
        today=QDate.currentDate().toString('yyyy-MM-dd')
        dates=self.store.checkin_dates(QDate.currentDate().year(),QDate.currentDate().month())
        checked=today in dates
        self.button.setEnabled(not checked); self.button.setText(tr(self.lang,'checked' if checked else 'checkin'))
        milestone=total in (7,14,30,60,100,180,365) or (total>365 and total%100==0)
        self.message.setText(tr(self.lang,'milestone',total=total) if milestone else tr(self.lang,'affirmation'+str(total%3+1)))
        if hasattr(self,'popular_button'):
            self.popular_button.setText('今日画师推荐' if self.lang=='简体中文' else '今日畫師推薦' if self.lang=='繁體中文' else "Today's creator picks" if self.lang=='English' else '今日のおすすめ')
        self.refresh_rewards()
        self.paint_month(self.calendar.yearShown(),self.calendar.monthShown())

    def _fill_reward_list(self, widget, definitions, profile, prefix):
        from feature_text import reward_tr
        widget.clear()
        unlocked=set(profile[prefix])
        key_prefix={'badges':'badge_','gallery':'gallery_','achievements':'achievement_'}[prefix]
        for identifier, metric, threshold in definitions:
            is_unlocked=identifier in unlocked
            name=reward_tr(self.lang,key_prefix+identifier)
            status=reward_tr(self.lang,'unlocked' if is_unlocked else 'locked')
            current=int(profile.get(metric,0))
            detail='' if is_unlocked else f' · {current}/{threshold}'
            item=QListWidgetItem(('✓ ' if is_unlocked else '🔒 ')+name+' · '+status+detail)
            item.setToolTip(name)
            widget.addItem(item)

    def refresh_rewards(self):
        from app_state import REWARD_BADGES, REWARD_GALLERY, REWARD_ACHIEVEMENTS, REWARD_SKINS
        from feature_text import reward_tr
        profile=self.store.reward_profile()
        level_name=reward_tr(self.lang,'level_'+profile['level'])
        next_text='' if profile['next_level'] is None else reward_tr(self.lang,'progress',count=max(0,profile['next_level']-profile['total']))
        self.level.setText(f"{reward_tr(self.lang,'level')} · {level_name}  |  {reward_tr(self.lang,'downloads',files=profile['downloaded_files'],sessions=profile['download_sessions'])}  {next_text}")
        self.theme_label.setText(reward_tr(self.lang,'themes'))
        self.tabs.setTabText(0,reward_tr(self.lang,'badges'))
        self.tabs.setTabText(1,reward_tr(self.lang,'gallery'))
        self.tabs.setTabText(2,reward_tr(self.lang,'achievements'))
        self._fill_reward_list(self.badge_list,REWARD_BADGES,profile,'badges')
        self._fill_reward_list(self.gallery_list,REWARD_GALLERY,profile,'gallery')
        self._fill_reward_list(self.achievement_list,REWARD_ACHIEVEMENTS,profile,'achievements')
        selected=profile['selected_skin']; unlocked=set(profile['skins'])
        self.skin_combo.blockSignals(True); self.skin_combo.clear()
        for identifier,_threshold in REWARD_SKINS:
            if identifier in unlocked:
                self.skin_combo.addItem(reward_tr(self.lang,'skin_'+identifier),identifier)
        index=self.skin_combo.findData(selected)
        if index>=0:self.skin_combo.setCurrentIndex(index)
        self.skin_combo.blockSignals(False)
        if len(unlocked)==1:
            self.skin_notice.setText(reward_tr(self.lang,'theme_locked'))
        else:
            self.skin_notice.setText(reward_tr(self.lang,'theme_saved')+' · '+reward_tr(self.lang,'skin_'+selected))

    def change_skin(self,index):
        if index<0:return
        skin=self.skin_combo.itemData(index)
        if not skin:return
        apply_skin=getattr(self.parent_window,'apply_reward_skin',None)
        if callable(apply_skin) and not apply_skin(skin):
            self.refresh_rewards(); return
        try:self.store.set_reward_skin(skin)
        except (ValueError,TypeError):return
        self.refresh_rewards()

    def paint_month(self,year,month):
        # A native navigation signal may have just been clamped by the first
        # page-change listener; paint the actual displayed page, not stale args.
        year,month=self.calendar.yearShown(),self.calendar.monthShown()
        self.calendar.setDateTextFormat(QDate(),QTextCharFormat())
        mark=QTextCharFormat(); mark.setBackground(QColor('#8963cf')); mark.setForeground(QColor('#ffffff'))
        for day in self.store.checkin_dates(year,month):
            date=QDate.fromString(str(day),'yyyy-MM-dd')
            if date.isValid():self.calendar.setDateTextFormat(date,mark)

    def check_in(self):
        self.store.check_in(); self.refresh()
        refresh=getattr(self.parent_window,'refresh_reward_badge',None)
        if callable(refresh):refresh()
        refresh_background=getattr(self.parent_window,'refresh_background_controls',None)
        if callable(refresh_background):refresh_background()

    def show_popular_recommendations(self):
        from popular_features import PopularRecommendationsDialog
        parent=self.parent_window
        dialog=PopularRecommendationsDialog(
            self, language=self.lang,
            on_post=lambda data:self._dispatch_recommendation(data,'post'),
            on_profile=lambda data:self._dispatch_recommendation(data,'profile'))
        dialog.exec(); dialog.deleteLater()

    def _dispatch_recommendation(self,data,kind):
        confirm=getattr(self.parent_window,'confirm_recommended_download',None)
        if callable(confirm):
            self.accept()
            QTimer.singleShot(0,lambda:confirm(data,kind))
            return
        if kind=='post':
            url=str(data.get('url') or '')
        else:
            artist_id=str(data.get('artist_id') or '')
            url=f'https://pawchive.pw/fanbox/user/{artist_id}' if artist_id else ''
        handler=getattr(self.parent_window,'handle_link_text',None)
        if callable(handler) and url:
            self.accept(); handler(url)


class ArtistCardsDialog(QDialog):
    """Paged, deduplicated artist profile cabinet.

    Cards remain settings-backed and therefore survive restarts.  Clicking a
    card sends its profile back to the main workspace so the normal scan and
    selection flow is reused.
    """
    def __init__(self, parent, store):
        super().__init__(parent)
        from artist_cards import paged_cards, artist_profile_url, remove_card
        from feature_text import reward_tr
        self.parent_window = parent; self.store = store; self.lang = parent.lang
        install_background_host(self, getattr(parent, 'background_store', None), 'artist_cards')
        self.setWindowTitle(reward_tr(self.lang, 'artist_cards')); self.resize(720, 560)
        layout = QVBoxLayout(self); layout.setContentsMargins(26, 24, 26, 24); layout.setSpacing(14)
        heading = label(reward_tr(self.lang, 'artist_cards')); heading.setStyleSheet('font-size:22px;font-weight:600')
        heading_row=QHBoxLayout();heading_row.addWidget(heading,1)
        self.total_label=label('');self.total_label.setWordWrap(False)
        heading_row.addWidget(self.total_label);layout.addLayout(heading_row)
        self.cards = QListWidget(); self.cards.setIconSize(QPixmap(64, 64).size())
        # Custom rows own their spacing; inherited delegate padding would
        # subtract another 18 pixels from their usable height on Windows.
        self.cards.setObjectName('artistCardsList')
        self.cards.setStyleSheet('QListWidget#artistCardsList::item {padding:0px;}')
        self.cards.setSpacing(8); self.cards.itemClicked.connect(self.open_card); layout.addWidget(self.cards, 1)
        self.empty_hint=label(self.text('下载画师图集后会生成档案卡，也可以手动添加画师。'), True); layout.addWidget(self.empty_hint)
        self._batch_mode=False;self._batch_selected=set();self._row_checkboxes={}
        self._lookup_operations=[];self._add_inputs=[];self._adding=False;self._closed=False
        actions=QHBoxLayout(); self.add_button=QPushButton(self.text('添加画师')); self.remove_button=QPushButton(self.text('删除选中')); self.prev_button=QPushButton(self.text('上一页')); self.next_button=QPushButton(self.text('下一页')); self.page_label=label('');self.page_label.setWordWrap(False)
        self.add_button.clicked.connect(self.add_artist); self.remove_button.clicked.connect(self.remove_artist); self.prev_button.clicked.connect(self.previous_page); self.next_button.clicked.connect(self.next_page)
        self.cards.currentItemChanged.connect(lambda *_: self.remove_button.setEnabled(bool(self.cards.currentItem())))
        self.batch_add_button=QPushButton(self.text('批量添加'));self.batch_add_button.clicked.connect(self.batch_add_artists)
        self.batch_delete_button=QPushButton(self.text('批量删除'));self.batch_delete_button.clicked.connect(self.toggle_batch_delete)
        actions.addWidget(self.add_button);actions.addWidget(self.batch_add_button);actions.addStretch(1);actions.addWidget(self.batch_delete_button)
        layout.addLayout(actions)
        pages=QHBoxLayout();pages.addWidget(self.remove_button)
        self.select_page_button=QPushButton(self.text('全选本页'));self.select_page_button.clicked.connect(self.select_current_page)
        self.cancel_batch_button=QPushButton(self.text('取消批删'));self.cancel_batch_button.clicked.connect(self.cancel_batch_delete)
        pages.addWidget(self.select_page_button);pages.addWidget(self.cancel_batch_button)
        pages.addStretch(1);pages.addWidget(self.prev_button);pages.addWidget(self.page_label);pages.addWidget(self.next_button)
        layout.addLayout(pages)
        close = QPushButton(tr(self.lang, 'ok')); close.clicked.connect(self.accept); layout.addWidget(close)
        self.migration_button=QPushButton(self.text('数据迁移'))
        self.migration_button.clicked.connect(self.open_migration)
        actions.insertWidget(2,self.migration_button)
        self.finished.connect(self._close_optional_work)
        self._status_labels={}; self._spinner_phase=0
        from artist_cards import ArtistAvatarLoader
        self._avatar_loader=ArtistAvatarLoader(self.store,self.parent_window)
        self._avatar_loader.changed.connect(self._avatar_changed)
        self.finished.connect(self._avatar_loader.close)
        self._visible_timer=QTimer(self); self._visible_timer.setSingleShot(True)
        self._visible_timer.timeout.connect(self._load_visible_avatars)
        self.cards.verticalScrollBar().valueChanged.connect(self._schedule_visible)
        self.finished.connect(self._visible_timer.stop)
        self._page=0; self._page_size=20; self.refresh()
        self._status_timer=QTimer(self); self._status_timer.setInterval(250)
        self._status_timer.timeout.connect(self._poll_status); self._status_timer.start()
        self.finished.connect(self._status_timer.stop)

    def text(self, source, **values):
        from artist_ui_text import artist_text
        additions={
            '批量添加':('批次新增','Batch add','一括追加'),
            '批量删除':('批次刪除','Batch delete','一括削除'),
            '确认删除':('確認刪除','Delete selected','選択を削除'),
            '取消批删':('取消批次刪除','Cancel batch delete','一括削除を中止'),
            '全选本页':('全選此頁','Select this page','このページを選択'),
            '共 {count} 位画师':('共 {count} 位畫師','{count} artists','作家 {count} 名'),
            '删除画师':('刪除畫師','Delete artist','作家を削除'),
            '删除该画师档案及更新订阅？':('刪除此畫師檔案及更新訂閱？','Delete this artist card and its subscription?','作家のカードと更新購読を削除しますか？'),
        }
        if source in additions:
            index=('简体中文','繁體中文','English','日本語').index(self.lang) if self.lang in ('简体中文','繁體中文','English','日本語') else 0
            return (source if index==0 else additions[source][index-1]).format(**values)
        return artist_text(self.lang,source,**values)

    def refresh(self, cards=None):
        from feature_text import reward_tr
        selected=self.cards.currentItem()
        selected_profile=selected.data(Qt.ItemDataRole.UserRole) if selected else None
        scroll=self.cards.verticalScrollBar().value()
        self.cards.clear(); self._status_labels={};self._row_checkboxes={}
        from artist_cards import paged_cards
        page, total = paged_cards(self.store, self._page, self._page_size)
        self.total_label.setText(self.text('共 {count} 位画师',count=total))
        self.total_label.setMinimumWidth(self.total_label.sizeHint().width())
        self.empty_hint.setVisible(not bool(total))
        max_page=max(0,(total-1)//self._page_size)
        if self._page>max_page:
            self._page=max_page; page,total=paged_cards(self.store,self._page,self._page_size)
        self._page=min(self._page,max_page); self.page_label.setText(f'{self._page+1}/{max_page+1}' if total else '0/0')
        self.prev_button.setEnabled(self._page>0); self.next_button.setEnabled(self._page<max_page); self.remove_button.setEnabled(bool(self.cards.currentItem()))
        self.remove_button.setVisible(not self._batch_mode)
        self.select_page_button.setVisible(self._batch_mode);self.cancel_batch_button.setVisible(self._batch_mode)
        self.batch_delete_button.setText(self.text('确认删除' if self._batch_mode else '批量删除'))
        self.batch_delete_button.setEnabled(bool(self._batch_selected) if self._batch_mode else bool(total))
        from artist_cards import visible_avatar_paths
        avatar_paths=visible_avatar_paths(self.store,[item['profile'] for item in page])
        for card in page:
            title = str(card.get('name') or 'Unknown Artist')
            artist_id = str(card.get('artist_id') or str(card.get('profile','')).rsplit('/user/',1)[-1])
            status = reward_tr(self.lang, 'artist_card_master') if card.get('achievement') == 'master' else self.text('已记录')
            detail = reward_tr(self.lang, 'artist_card_progress', posts=card.get('posts', 0), files=card.get('files', 0))
            avatar_path = avatar_paths.get(card['profile'],'')
            from artist_sources import source_label
            description_text=f'✦ {title}  ·  {source_label(card["profile"])} · ID {artist_id}\n{status}\n{detail}'
            # The item supplies selection/focus only. Its delegate must not
            # paint the same avatar/text behind our transparent row widget.
            item = QListWidgetItem()
            item.setData(Qt.ItemDataRole.AccessibleTextRole, f'{title} · ID {artist_id}')
            item.setData(Qt.ItemDataRole.AccessibleDescriptionRole, f'{status} · {detail}')
            item.setData(Qt.ItemDataRole.UserRole, card.get('profile',''))
            item.setToolTip(str(card.get('profile', '')))
            avatar_icon=QIcon()
            if avatar_path:
                pixmap = QPixmap(avatar_path)
                if not pixmap.isNull():
                    avatar_icon=QIcon(pixmap.scaled(64, 64, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
            elif card.get('avatar_status') == 'pending':
                item.setToolTip(reward_tr(self.lang, 'artist_card_avatar_pending'))
            else:
                item.setToolTip(reward_tr(self.lang, 'artist_card_avatar_missing'))
                fallback=self.parent_window.windowIcon() if self.parent_window is not None else QIcon()
                if not fallback.isNull():
                    avatar_icon=fallback
            if avatar_icon.isNull():
                fallback=self.parent_window.windowIcon() if self.parent_window is not None else QIcon()
                if not fallback.isNull(): avatar_icon=fallback
            self.cards.addItem(item)
            from PySide6.QtWidgets import QWidget
            from PySide6.QtCore import QSize
            row=QWidget(); row_layout=QHBoxLayout(row); row_layout.setContentsMargins(10,8,10,8); row_layout.setSpacing(12)
            avatar=QLabel(); avatar.setFixedSize(64,64)
            avatar.setObjectName('artistCardAvatar')
            if not avatar_icon.isNull(): avatar.setPixmap(avatar_icon.pixmap(64,64))
            description=label(description_text); description.setMinimumWidth(0)
            description.setObjectName('artistCardDescription')
            marker=QLabel(''); marker.setObjectName('artistCardUpdateBadge');marker.setFixedSize(20,20)
            marker.setAlignment(Qt.AlignmentFlag.AlignCenter)
            if self._batch_mode:
                factory=getattr(self.parent_window,'checkbox_factory',QCheckBox)
                check=factory();check.setFixedWidth(26);check.setChecked(card['profile'] in self._batch_selected)
                check.setProperty('lightTheme',not getattr(self.parent_window,'_dark',True))
                check.setAccessibleName(f"{title} · ID {artist_id}")
                check.toggled.connect(lambda checked,profile=card['profile']:self._set_batch_selected(profile,checked))
                self._row_checkboxes[card['profile']]=check;row_layout.addWidget(check)
            row_layout.addWidget(avatar); row_layout.addWidget(description,1)
            row_layout.addWidget(marker,0,Qt.AlignmentFlag.AlignTop|Qt.AlignmentFlag.AlignRight)
            row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents,not self._batch_mode)
            item.setSizeHint(QSize(0,90)); self.cards.setItemWidget(item,row)
            self._status_labels[str(card.get('profile',''))]=marker
            if card.get('profile')==selected_profile: self.cards.setCurrentItem(item)
        self.cards.verticalScrollBar().setValue(scroll)
        self._data_signature=self._signature()
        self._update_markers()
        self._schedule_visible()

    def showEvent(self,event):
        super().showEvent(event)
        self._schedule_visible()

    def resizeEvent(self,event):
        super().resizeEvent(event)
        if hasattr(self,'_visible_timer'): self._schedule_visible()

    def _schedule_visible(self,*_):
        if self.isVisible(): self._visible_timer.start(20)

    def _load_visible_avatars(self):
        if not self.isVisible(): return
        self._resize_card_rows()
        viewport=self.cards.viewport().rect()
        self._avatar_loader.request([self.cards.item(index).data(Qt.ItemDataRole.UserRole)
            for index in range(self.cards.count())
            if self.cards.visualItemRect(self.cards.item(index)).intersects(viewport)])

    def _resize_card_rows(self):
        """Use the real font/viewport width for long names and translated copy."""
        from PySide6.QtCore import QSize
        changed=False
        for index in range(self.cards.count()):
            item=self.cards.item(index)
            row=self.cards.itemWidget(item)
            if row is None: continue
            description=row.findChild(QLabel,'artistCardDescription')
            if description is None: continue
            # Match row margins, avatar, marker and the two layout gaps.
            width=max(60,min(row.width(),self.cards.viewport().width())-20-64-20-24-(38 if self._batch_mode else 0))
            height=max(90,description.heightForWidth(width)+16)
            if item.sizeHint().height()!=height:
                item.setSizeHint(QSize(0,height)); changed=True
        if changed: self._schedule_visible()

    def _avatar_changed(self,*_):
        if self.isVisible(): self.refresh()

    def _signature(self):
        from artist_cards import list_cards
        return tuple(sorted((item['profile'],item.get('name'),item.get('avatar_path'),
                             item.get('posts'),item.get('files')) for item in list_cards(self.store)))

    def _subscriptions(self):
        current=getattr(self.parent_window,'subscription_store',None)
        if current is None:
            from subscriptions import SubscriptionStore
            current=SubscriptionStore(self.store)
        return current

    def _update_markers(self):
        records={item['profile']:item for item in self._subscriptions().list()}
        loading=getattr(self.parent_window,'_subscription_loading_profiles',set())
        frames=('◐','◓','◑','◒')
        for profile,marker in self._status_labels.items():
            if profile in loading:
                marker.setText(frames[self._spinner_phase%4]); marker.setStyleSheet('color:#8da9f5;background:transparent;')
                marker.setToolTip(self.text('正在检查画师更新…'))
            elif records.get(profile,{}).get('unread'):
                marker.setText('●'); marker.setStyleSheet('color:#f06b85;background:transparent;')
                marker.setToolTip(self.text('有新图集，点击查看更新'))
            else:
                marker.clear(); marker.setToolTip('')

    def _poll_status(self):
        if not self.isVisible(): return
        self._spinner_phase+=1
        if self._signature()!=getattr(self,'_data_signature',None): self.refresh()
        else: self._update_markers()

    def open_migration(self):
        from artist_migration import ArtistMigrationDialog
        dialog=ArtistMigrationDialog(self,self.store,self._subscriptions())
        def restored():
            self._page=0; self.refresh()
            for name in ('refresh_reward_badge','refresh_subscription_badge','start_subscription_check'):
                callback=getattr(self.parent_window,name,None)
                if callable(callback): callback()
        dialog.changed.connect(restored)
        try: dialog.exec()
        finally: dialog.deleteLater()

    def open_card(self,item):
        profile=str(item.data(Qt.ItemDataRole.UserRole) or '')
        if self._batch_mode:
            self._set_batch_selected(profile,profile not in self._batch_selected);return
        record=self._subscriptions().get(profile) or {}
        opener=getattr(self.parent_window,'open_artist_profile',None)
        if callable(opener) and profile:
            self.accept();opener(profile);return
        callback=getattr(self.parent_window,'confirm_artist_download',None)
        if callable(callback) and profile:
            self.accept()
            callback(profile,updates_after=record.get('baseline_ts') if record.get('unread') else None)
            return
        handler=getattr(self.parent_window,'handle_link_text',None)
        if callable(handler) and profile:
            from PySide6.QtWidgets import QMessageBox
            handler(profile,prompt_post=False)
            answer=QMessageBox.question(self,self.text('下载画师图集'),self.text('是否扫描该画师的全部图集并选择下载？'),QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No)
            if answer==QMessageBox.StandardButton.Yes:
                self.accept(); start=getattr(self.parent_window,'download',None)
                if callable(start): start()

    def add_artist(self):
        value,ok=QInputDialog.getText(self,self.text('添加画师'),self.text('输入 Pawchive / Pixiv 画师主页或数字 ID'))
        if not ok:return
        self._resolve_add(value)

    def batch_add_artists(self):
        from batch_artists import BatchArtistDialog
        dialog=BatchArtistDialog(self)
        try:
            if dialog.exec()!=QDialog.DialogCode.Accepted:return
            self._add_inputs.extend(dialog.inputs)
        finally:dialog.deleteLater()
        self._add_next()

    def _resolve_add(self,value,after=None):
        if self._closed:return
        from artist_lookup import resolve_artist_input
        from shiboken6 import isValid
        self._adding=True;self.add_button.setEnabled(False);self.batch_add_button.setEnabled(False)
        holder=[]
        def selected(profile):
            if self._closed or not isValid(self):return
            operation=holder[0] if holder else None
            self._commit_artist(profile,getattr(operation,'selected_record',None) or {})
        def finished(profile):
            operation=holder[0] if holder else None
            if operation in self._lookup_operations:self._lookup_operations.remove(operation)
            if self._closed or not isValid(self):return
            self._adding=False;self.add_button.setEnabled(True);self.batch_add_button.setEnabled(True)
            if callable(after):QTimer.singleShot(0,after)
        operation=resolve_artist_input(self,value,selected,finished);holder.append(operation)
        self._lookup_operations.append(operation)

    def _add_next(self):
        if self._closed or self._adding:return
        if self._add_inputs:self._resolve_add(self._add_inputs.pop(0),self._add_next)

    def _commit_artist(self,profile,record):
        from artist_cards import record_download, update_artist_metadata
        try:
            with self.store._lock:
                record_download(self.store,profile,posts=0,files=0)
                update_artist_metadata(self.store,profile,name=record.get('name'))
                self._subscriptions().add(profile,name=record.get('name') or 'Unknown Artist')
        except (OSError,ValueError,RuntimeError):return
        self._page=0; self.refresh()
        badge=getattr(self.parent_window,'refresh_reward_badge',None)
        if callable(badge):badge()
        check=getattr(self.parent_window,'start_subscription_check',None)
        if callable(check): check()

    def _close_optional_work(self,*_):
        self._closed=True;self._add_inputs.clear()
        for operation in list(self._lookup_operations):operation.cancel()
        self._lookup_operations.clear()

    def remove_artist(self):
        item=self.cards.currentItem()
        if not item:return
        profile=str(item.data(Qt.ItemDataRole.UserRole) or '')
        from PySide6.QtWidgets import QMessageBox
        result=QMessageBox.question(self,self.text('删除画师'),self.text('删除该画师档案及更新订阅？'),
            QMessageBox.StandardButton.Yes|QMessageBox.StandardButton.No,QMessageBox.StandardButton.No)
        if result!=QMessageBox.StandardButton.Yes:return
        self._remove_profiles([profile])

    def _remove_profiles(self,profiles):
        from artist_cards import remove_card
        with self.store._lock:
            for profile in profiles:
                remove_card(self.store,profile);self._subscriptions().remove(profile)
        self._batch_selected.difference_update(profiles)
        self.refresh()
        for name in ('refresh_subscription_badge','refresh_reward_badge'):
            callback=getattr(self.parent_window,name,None)
            if callable(callback):callback()

    def _set_batch_selected(self,profile,checked):
        if checked:self._batch_selected.add(profile)
        else:self._batch_selected.discard(profile)
        check=self._row_checkboxes.get(profile)
        if check is not None and check.isChecked()!=bool(checked):check.setChecked(bool(checked))
        self.batch_delete_button.setEnabled(bool(self._batch_selected))

    def toggle_batch_delete(self):
        if not self._batch_mode:
            self._batch_mode=True;self._batch_selected.clear();self.refresh();return
        if not self._batch_selected:return
        profiles=set(self._batch_selected);self._batch_mode=False;self._remove_profiles(profiles)

    def cancel_batch_delete(self):
        self._batch_mode=False;self._batch_selected.clear();self.refresh()

    def select_current_page(self):
        for index in range(self.cards.count()):
            self._set_batch_selected(str(self.cards.item(index).data(Qt.ItemDataRole.UserRole) or ''),True)

    def previous_page(self):
        self._page=max(0,self._page-1); self.refresh()

    def next_page(self):
        self._page+=1; self.refresh()
