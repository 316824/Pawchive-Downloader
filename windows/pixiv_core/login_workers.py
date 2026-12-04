"""Login operations kept off the GUI thread; errors never include credentials."""
from __future__ import annotations

from PySide6.QtCore import QThread, Signal

from .pixiv_client import PixivClient
from .session import has_login_cookie, read_browser_pixiv_cookies, session_user_id


class LoginWorker(QThread):
    ready = Signal(object, str)
    failed = Signal(str)

    def __init__(self, parent=None, *, browser=None, cookies=None, user_agent=None, page_html=""):
        super().__init__(parent)
        self.browser = browser
        self.cookies = cookies
        self.user_agent = user_agent
        self.page_html = page_html

    def run(self):
        client = None
        try:
            cookies = read_browser_pixiv_cookies(self.browser) if self.browser else self.cookies
            if not has_login_cookie(cookies):
                raise ValueError("未发现有效的 Pixiv 会话凭证。请先在登录窗口完成登录。")
            client = PixivClient(cookies=cookies, timeout=(8, 15))
            if self.user_agent:
                client.session.headers["User-Agent"] = self.user_agent
            try:
                html = client.get("https://www.pixiv.net/")
            except Exception:
                raise ValueError("无法连接 Pixiv 验证登录。请检查网络或代理后重试。") from None
            user_id = session_user_id(html) or session_user_id(self.page_html)
            if not user_id:
                # An anonymous Pixiv homepage also carries PHPSESSID. Never
                # treat that cookie alone as a successful login: doing so
                # closes the embedded dialog while the scanner remains public.
                lowered = html.lower()
                login_page_markers = ("login-form", "name=\"password\"", "name='password'")
                if any(marker in lowered for marker in login_page_markers):
                    raise ValueError(
                        "Pixiv 返回了登录或验证页面，当前会话可能已过期。请在官方页面重新登录。"
                    )
                raise ValueError(
                    "未能确认 Pixiv 当前账号已登录。请在官方页面登录后进入 Pixiv 首页，再点击“重新检测”。"
                )
            self.ready.emit(client, user_id)
            client = None  # ownership moves to the GUI's successful session
        except (RuntimeError, ValueError) as exc:
            self.failed.emit(str(exc))
        except Exception:
            self.failed.emit("登录态处理失败。请使用软件内官方网页登录重试。")
        finally:
            if client is not None:
                client.session.close()
            self.cookies = None


class LoginTaskDialogMixin:
    """Keep a dialog alive until its bounded network worker finishes."""
    _worker = None
    _pending_result = None

    def start_task(self, worker):
        if self._worker is not None and self._worker.isRunning():
            return False
        self._worker = worker
        worker.finished.connect(self._task_finished)
        worker.start()
        return True

    def _task_finished(self):
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.deleteLater()
        self.set_busy(False)
        if self._pending_result is not None:
            result, self._pending_result = self._pending_result, None
            self.done(result)

    def done(self, result):
        if self._worker is not None and self._worker.isRunning():
            self._pending_result = result
            self.status.setText("正在结束登录检测，请稍候…")
            return
        super().done(result)

