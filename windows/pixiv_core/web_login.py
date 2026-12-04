"""Official Pixiv login in an isolated, memory-only Qt browser profile."""
from __future__ import annotations

from copy import copy
from http.cookiejar import Cookie
from PySide6.QtCore import QTimer, QUrl, Signal
from PySide6.QtWidgets import (
    QApplication, QDialog, QHBoxLayout, QLabel, QLineEdit, QPushButton, QVBoxLayout,
)
from PySide6.QtWebEngineCore import QWebEnginePage, QWebEngineProfile
from PySide6.QtWebEngineWidgets import QWebEngineView
from requests.cookies import RequestsCookieJar

from .login_workers import LoginTaskDialogMixin, LoginWorker
from .session import has_login_cookie, is_pixiv_domain


LOGIN_URL = "https://accounts.pixiv.net/login?return_to=https%3A%2F%2Fwww.pixiv.net%2F"


class OfficialLoginPage(QWebEnginePage):
    blocked = Signal()

    def acceptNavigationRequest(self, url, navigation_type, is_main_frame):
        if not is_main_frame:
            return url.scheme() in {"https", "about", "data", "blob"}
        if url.toString() == "about:blank":
            return True
        allowed = url.scheme() == "https" and is_pixiv_domain(url.host())
        if not allowed:
            self.blocked.emit()
        return allowed


def network_cookie(cookie, default_domain=""):
    """Copy scope/expiry/HttpOnly from Qt without flattening to a cookie header."""
    # Chromium can omit the Domain attribute for a host-only cookie. In that
    # case the signal still came from this Pixiv page, so retain the current
    # page host as its scope instead of silently dropping the session cookie.
    domain = cookie.domain() or default_domain
    if not is_pixiv_domain(domain):
        return None
    expires = None if cookie.isSessionCookie() else cookie.expirationDate().toSecsSinceEpoch()
    return Cookie(
        version=0, name=bytes(cookie.name()).decode("ascii"),
        value=bytes(cookie.value()).decode("utf-8"), port=None, port_specified=False,
        domain=domain, domain_specified=domain.startswith("."),
        domain_initial_dot=domain.startswith("."), path=cookie.path() or "/",
        path_specified=True, secure=cookie.isSecure(), expires=expires,
        discard=cookie.isSessionCookie(), comment=None, comment_url=None,
        rest={"HttpOnly": None} if cookie.isHttpOnly() else {},
    )


class PixivWebLoginDialog(LoginTaskDialogMixin, QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.client = None
        self.user_id = ""
        self.cookies = RequestsCookieJar()
        self._closed = False
        self.setWindowTitle("Pixiv 官方网页登录 · 自动同步登录态")
        self.resize(1040, 780)
        layout = QVBoxLayout(self)
        hint = QLabel(
            "请在下方 Pixiv 官方页面完成登录，成功后将自动同步到下载器。"
            "此窗口与外部浏览器独立，首次使用需要在这里再登录一次。\n"
            "登录态仅保留在本次运行的内存中。第三方快捷登录可能受限制，可使用 Pixiv 邮箱/密码登录。"
        )
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.address = QLineEdit()
        self.address.setReadOnly(True)
        layout.addWidget(self.address)
        self.view = QWebEngineView(self)
        layout.addWidget(self.view, 1)
        # No storage name: Qt creates an off-the-record, memory-only profile.
        # The page must be destroyed before its profile.
        self.profile = QWebEngineProfile(QApplication.instance())
        self.profile.setHttpCacheMaximumSize(32 * 1024 * 1024)
        self.profile.downloadRequested.connect(lambda request: request.cancel())
        self.page = OfficialLoginPage(self.profile, self.view)
        self.page.destroyed.connect(self.profile.deleteLater)
        self.page.blocked.connect(self._navigation_blocked)
        self.view.setPage(self.page)
        self.profile.cookieStore().cookieAdded.connect(self._cookie_added)
        self.profile.cookieStore().cookieRemoved.connect(self._cookie_removed)
        self.view.urlChanged.connect(self._url_changed)
        self.view.loadFinished.connect(self._page_loaded)
        self.status = QLabel("正在加载官方登录页…")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        row = QHBoxLayout()
        self.home_button = QPushButton("前往 Pixiv 首页")
        self.home_button.clicked.connect(lambda: self.view.setUrl(QUrl("https://www.pixiv.net/")))
        self.retry_button = QPushButton("我已登录，重新检测")
        self.retry_button.clicked.connect(self.detect_login)
        self.reload_button = QPushButton("重新加载页面")
        self.reload_button.clicked.connect(self.view.reload)
        self.cancel_button = QPushButton("取消")
        self.cancel_button.clicked.connect(self.reject)
        for button in (self.home_button, self.retry_button, self.reload_button, self.cancel_button):
            row.addWidget(button)
        layout.addLayout(row)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.detect_login)
        self.finished.connect(self._cleanup)
        self.view.setUrl(QUrl(LOGIN_URL))

    def _navigation_blocked(self):
        self.status.setText("此登录窗口只打开 Pixiv 官方页面。请使用 Pixiv 邮箱/密码登录。")

    def _cookie_added(self, cookie):
        if self._closed:
            return
        try:
            value = network_cookie(cookie, self.view.url().host())
        except (ValueError, UnicodeError):
            return
        if value is None:
            return
        self.cookies.set_cookie(value)
        # The accounts host creates an anonymous PHPSESSID before the user
        # signs in. Only start automatic verification after the page has
        # reached the actual Pixiv site; otherwise the dialog closes early and
        # the anonymous session is reported as a successful login.
        page_host = self.view.url().host().lower()
        if (value.name == "PHPSESSID" and has_login_cookie(self.cookies)
                and page_host in {"www.pixiv.net", "pixiv.net"}):
            self._timer.start(1200)

    def _cookie_removed(self, cookie):
        try:
            self.cookies.clear(cookie.domain(), cookie.path() or "/", bytes(cookie.name()).decode("ascii"))
        except (KeyError, UnicodeError):
            pass

    def _url_changed(self, url):
        # Omit query/fragment so a login redirect token is never shown in UI.
        self.address.setText(f"{url.scheme()}://{url.host()}{url.path()}")

    def _page_loaded(self, ok):
        if self._closed:
            return
        if not ok:
            self.status.setText("官方页面加载失败，请检查网络/代理后重新加载；也可返回导入 Cookie。")
        elif self.view.url().host() in {"www.pixiv.net", "pixiv.net"}:
            # Explicitly replay cookies already present in the profile. Qt
            # loads them asynchronously and a login redirect can finish before
            # the initial cookieAdded notifications reach this dialog.
            self.profile.cookieStore().loadAllCookies()
            self._timer.start(1000)
        else:
            self.status.setText("请在官方页面完成登录；成功后会自动同步，也可点击“重新检测”。")

    def detect_login(self):
        if self._closed or (self._worker is not None and self._worker.isRunning()):
            return
        self.profile.cookieStore().loadAllCookies()
        QTimer.singleShot(450, self._detect_login_after_refresh)

    def _detect_login_after_refresh(self):
        if self._closed or (self._worker is not None and self._worker.isRunning()):
            return
        if not has_login_cookie(self.cookies):
            self.status.setText(
                f"已读取 {len(list(self.cookies))} 个 Pixiv Cookie，但尚未找到有效登录会话。"
                "请确认页面右上角已显示头像后再检测。"
            )
            return
        self.status.setText("正在读取当前页面状态并向 Pixiv 验证登录状态…")
        self.page.toHtml(self._start_login_worker)

    def _start_login_worker(self, page_html):
        if self._closed or (self._worker is not None and self._worker.isRunning()):
            return
        jar = RequestsCookieJar()
        for cookie in self.cookies:
            jar.set_cookie(copy(cookie))
        worker = LoginWorker(
            self, cookies=jar, user_agent=self.profile.httpUserAgent(), page_html=str(page_html or "")
        )
        worker.ready.connect(self._login_ready)
        worker.failed.connect(self.status.setText)
        self.set_busy(True)
        self.start_task(worker)

    def _login_ready(self, client, user_id):
        if self._pending_result is not None:
            client.session.close()
            return
        self.client, self.user_id = client, user_id
        self.accept()

    def set_busy(self, busy):
        self.retry_button.setEnabled(not busy)

    def _cleanup(self, _result):
        if self._closed:
            return
        self._closed = True
        self._timer.stop()
        self.view.stop()
        # Clear the profile before releasing the page; the profile itself is
        # parented to QApplication and otherwise could retain cookies until
        # process exit even though the dialog is already closed.
        self.profile.cookieStore().deleteAllCookies()
        self.profile.clearHttpCache()
        self.cookies.clear()
        self.page.deleteLater()
