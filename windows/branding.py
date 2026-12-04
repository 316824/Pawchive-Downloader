"""Presentation-only rebranding; persistent application identities stay intact."""
from functools import wraps
from PySide6.QtCore import QObject,QEvent
from PySide6.QtWidgets import QApplication,QDialog

class BrandFilter(QObject):
    def eventFilter(self,widget,event):
        if event.type() in (QEvent.Type.Polish,QEvent.Type.Show) and isinstance(widget,QDialog):
            from window_chrome import owns_window
            if owns_window(self.parent(),widget):
                title=widget.windowTitle()
                if title in ('Pawchive','退出 Pawchive','Quit Pawchive','Pawchiveを終了'):
                    widget.setWindowTitle(title.replace('Pawchive','XphOS'))
        return False

def apply_branding(window):
    window._brand_filter=BrandFilter(window)
    QApplication.instance().installEventFilter(window._brand_filter)
    runtime=window.services
    if runtime is None:return
    original=runtime.update_language
    @wraps(original)
    def update(*args,**kwargs):
        result=original(*args,**kwargs)
        tray=runtime.tray
        if tray is not None:
            tray.setToolTip('XphOS')
            if not getattr(tray,'_xphos_brand_applied',False):
                old=tray.showMessage
                tray.showMessage=lambda title,*a,**k:old('XphOS' if title=='Pawchive' else title,*a,**k)
                tray._xphos_brand_applied=True
        return result
    runtime.update_language=update
