"""Frozen Chromium/login smoke test using about:blank, never a real account."""
import json,tempfile
from pathlib import Path
from PySide6.QtCore import QTimer,QUrl
from PySide6.QtWidgets import QApplication

def run(output):
    from PySide6.QtWebEngineWidgets import QWebEngineView
    from pixiv_plugin import PixivDownloader
    app=QApplication.instance() or QApplication([])
    original=QWebEngineView.setUrl
    QWebEngineView.setUrl=lambda view,url:original(view,QUrl('about:blank'))
    temporary=tempfile.TemporaryDirectory(prefix='pawchive_webengine_check_')
    dialog=PixivDownloader(Path(temporary.name)).create_login_dialog()
    QWebEngineView.setUrl=original
    report=dict(ok=False,offline=True)
    def finish(value=None):
        report.update(ok=value==2,profile_off_the_record=dialog.profile.isOffTheRecord(),javascript_result=value)
        Path(output).write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
        dialog.close();dialog.deleteLater();QTimer.singleShot(250,app.quit)
    def loaded(ok):
        if ok:dialog.page.runJavaScript('1+1',finish)
    dialog.view.loadFinished.connect(loaded)
    timeout=QTimer();timeout.setSingleShot(True);timeout.timeout.connect(finish);timeout.start(20000)
    dialog.show();app.exec();temporary.cleanup()
    return 0 if report['ok'] else 1
