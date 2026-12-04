"""A presentation-only recovery companion for a moved completed-download folder.

It never changes download settings, file names, journals or scheduler ownership.
Only known completed files (or a bounded sample of the completed directory) are
read, on daemon workers. Qt signals deliver results to the owning window.
"""
from __future__ import annotations

from functools import wraps
import hashlib
import html
import math
import os
from pathlib import Path
import random
import sys
import threading
import time
import weakref

from PySide6.QtCore import QObject,QEvent,QPoint,QPointF,QRectF,Qt,QTimer,Signal,Slot
from PySide6.QtGui import QColor,QConicalGradient,QFont,QIcon,QPainter,QPainterPath,QPen,QPixmap,QTextDocument
from PySide6.QtWidgets import QApplication,QFileDialog,QWidget

EARNED='easterEgg/directory/star_earned'
SEEN='easterEgg/directory/star_bubble_seen'
HIDDEN='easterEgg/directory/star_hidden'
MAX_SAMPLES=8
READ_CHUNK=32768
_PROBES=set()

MESSAGES={
 'ask':('(=^･ω･^=)','虽然主人把窝的家搬走了喵，但窝还是认得主人的喵。主人可不可以帮窝找找窝的家去哪了喵？',
        'My home moved, but I still remember you! Could you help me find its new folder?',
        'おうちが引っ越しても、ご主人のことは覚えているにゃ。新しいおうちを探してほしいにゃ。'),
 'found':('₍^˶ ╸𖥦\u00a0 ╸˵^₎⟆','找到啦！谢谢主人喵~下次可别再把窝家搬走了喵~',
          'Found it! Thank you! Please remember where my home is next time~',
          '見つかったにゃ！ありがとう、ご主人~ 次はおうちを忘れないでにゃ~'),
 'wrong':('(=；ω；=)','唔……这里不是窝的家呀，主人是不是认错路了喵……',
          'Hmm… this is not my home. Shall we try another folder?',
          'うう……ここはおうちじゃないにゃ。別のフォルダーを探してほしいにゃ……'),
 'gift':('', '这是小猫送给你的专属彩蛋哦~','A special little gift from your cat~','ねこからご主人だけへの贈り物にゃ~'),
}
TRADITIONAL={
 'ask':'雖然主人把窩的家搬走了喵，但窩還是認得主人的喵。主人可不可以幫窩找找窩的家去哪了喵？',
 'found':'找到啦！謝謝主人喵~下次可別再把窩家搬走了喵~',
 'wrong':'唔……這裡不是窩的家呀，主人是不是認錯路了喵……',
 'gift':'這是小貓送給你的專屬彩蛋哦~',
}


def message(kind,language):
    face,zh,en,ja=MESSAGES[kind]
    body=en if language=='English' else ja if language=='日本語' else TRADITIONAL[kind] if language=='繁體中文' else zh
    return face,body


def _sample(path):
    """Hash at most 96 KiB regardless of image/video/archive size."""
    stat=path.stat()
    if not path.is_file() or stat.st_size<=0:return None
    size=stat.st_size;digest=hashlib.sha256()
    with path.open('rb') as stream:
        for offset in sorted({0,max(0,size//2-READ_CHUNK//2),max(0,size-READ_CHUNK)}):
            stream.seek(offset);payload=stream.read(min(READ_CHUNK,size-offset))
            digest.update(offset.to_bytes(8,'little'));digest.update(payload)
    after=path.stat()
    if (after.st_size,after.st_mtime_ns)!=(stat.st_size,stat.st_mtime_ns):return None
    return size,digest.hexdigest()


def capture_signature(root,candidates=(),cancel=lambda:False):
    """Read a fixed small sample; never traverse an arbitrary whole drive."""
    root=Path(root).resolve(strict=True)
    if not root.is_dir():return ()
    paths=[]
    for candidate in candidates[:96]:
        path=Path(candidate)
        try:
            if path.resolve().is_relative_to(root):paths.append(path)
        except OSError:continue
    # The all-files-already-present path has no live scheduler rows. A small
    # bounded breadth-first sample still gives it a content-based identity.
    if not paths:
        queue=[(root,0)];seen=0
        while queue and seen<384 and len(paths)<24:
            directory,depth=queue.pop(0)
            try:
                with os.scandir(directory) as entries:
                    for entry in entries:
                        seen+=1
                        if cancel():return ()
                        if seen>384:break
                        if entry.is_symlink():continue
                        if entry.is_file(follow_symlinks=False) and not entry.name.endswith('.part'):
                            paths.append(Path(entry.path))
                        elif depth<3 and len(queue)<12 and entry.is_dir(follow_symlinks=False):
                            queue.append((Path(entry.path),depth+1))
                        if len(paths)>=24:break
            except OSError:continue
    unique=sorted(set(paths),key=lambda path:str(path).casefold())
    if len(unique)>MAX_SAMPLES:
        unique=[unique[round(index*(len(unique)-1)/(MAX_SAMPLES-1))] for index in range(MAX_SAMPLES)]
    result=[]
    for path in unique:
        if cancel():return ()
        try:
            real=path.resolve(strict=True)
            if not real.is_relative_to(root):continue
            value=_sample(real)
            if value:result.append((path.relative_to(root).as_posix(),*value))
        except (OSError,ValueError):continue
    return tuple(result)


def verify_signature(root,signature,cancel=lambda:False):
    if not signature:return False
    try:
        root=Path(root).resolve(strict=True)
        if not root.is_dir():return False
        for relative,size,digest in signature:
            if cancel():return False
            part=Path(relative)
            if part.is_absolute() or '..' in part.parts:return False
            path=(root/part).resolve(strict=True)
            if not path.is_relative_to(root) or _sample(path)!=(size,digest):return False
        return True
    except (OSError,ValueError):return False


class _Probe(QObject):
    result=Signal(int,str,object)
    finished=Signal()
    def __init__(self,token,kind,function):
        super().__init__();self.token=token;self.kind=kind;self.function=function;self.cancelled=threading.Event()
        _PROBES.add(self);self.finished.connect(self._release)
        app=QApplication.instance()
        if app is not None:app.aboutToQuit.connect(self.cancelled.set)
    def start(self):
        def work():
            try:value=self.function(self.cancelled.is_set)
            except Exception:value=() if self.kind=='capture' else False
            if not self.cancelled.is_set():
                try:self.result.emit(self.token,self.kind,value)
                except RuntimeError:pass
            try:self.finished.emit()
            except RuntimeError:pass
        threading.Thread(target=work,name='XphOSFolderProbe',daemon=True).start()
    @Slot()
    def _release(self):
        _PROBES.discard(self);self.deleteLater()


class Bubble(QWidget):
    clicked=Signal()
    typed=Signal()
    def __init__(self,parent):
        super().__init__(parent);self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor);self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.document=QTextDocument(self);self.document.setDocumentMargin(0)
        self._timer=QTimer(self);self._timer.timeout.connect(self._tick);self._fade=QTimer(self);self._fade.timeout.connect(self._fade_tick)
        self.face='';self.body='';self.count=0;self.opacity=0.;self._goal=1.;self.hide()
    def present(self,face,body,width=450):
        self.face,self.body=face,body;self.count=0;self.opacity=0.;self._goal=1.
        self.setFixedWidth(max(160,width));self._render();self.show();self.raise_()
        self._fade.start(20);self._timer.start(48)
    def _render(self):
        text=self.face+self.body;visible=text[:self.count]
        face=html.escape(visible[:len(self.face)]);body=html.escape(visible[len(self.face):])
        color='#ecedff' if bool(getattr(self.parentWidget(),'_dark',True)) else '#303858'
        self.document.setHtml('<span style="font-family:Comic Sans MS;font-size:12pt;color:'+color+'">'+face+'</span>'
            '<span style="font-family:YouYuan,幼圆,Microsoft YaHei UI;font-size:11pt;color:'+color+'">'+body+'</span>')
        self.document.setTextWidth(self.width()-44)
        self.setFixedHeight(max(54,int(self.document.size().height())+32));self.update()
    def _tick(self):
        self.count=min(self.count+1,len(self.face+self.body));self._render()
        if self.count>=len(self.face+self.body):self._timer.stop();self.typed.emit()
        else:self._timer.setInterval(120 if (self.face+self.body)[self.count-1] in '，。？！…!?~' else 24 if self.count<len(self.face) else 52)
    def fade_out(self):self._goal=0.;self._timer.stop();self._fade.start(20)
    def _fade_tick(self):
        self.opacity=max(0.,min(1.,self.opacity+(.07 if self._goal else -.055)));self.update()
        if self.opacity in (0.,1.):
            self._fade.stop()
            if not self.opacity:self.hide()
    def paintEvent(self,event):
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing);painter.setOpacity(self.opacity)
        dark=bool(getattr(self.parentWidget(),'_dark',True))
        painter.setPen(QPen(QColor('#a8baff' if dark else '#8a89bf'),1.2))
        painter.setBrush(QColor(31,39,61,244) if dark else QColor(249,247,255,248))
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(1,1,-1,-1),min(self.height()/2,34),min(self.height()/2,34))
        painter.translate(22,16);self.document.drawContents(painter);painter.end()
    def changeEvent(self,event):
        if event.type() in (QEvent.Type.PaletteChange,QEvent.Type.StyleChange) and hasattr(self,'document'):
            self._render()
        super().changeEvent(event)
    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:self.clicked.emit();event.accept()
        else:super().mouseReleaseEvent(event)


class Companion(QWidget):
    clicked=Signal()
    hidden=Signal(bool)
    def __init__(self,parent):
        super().__init__(parent);self.setFixedSize(42,42);self.setMouseTracking(True);self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor);self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.kind='cat';self.opacity=0.;self._goal=1.;self.angle=0.;self._hover=False
        self.star_hidden=False;self.ignore_until=0.;self._pressed=False;self._long=False
        self._press_timer=QTimer(self);self._press_timer.setSingleShot(True);self._press_timer.setInterval(3000);self._press_timer.timeout.connect(self._long_press)
        self._paint_timer=QTimer(self);self._paint_timer.setInterval(33);self._paint_timer.timeout.connect(self._tick)
        icon=Path(getattr(sys,'_MEIPASS',Path(__file__).resolve().parent))/'neko.ico'
        self.pixmap=QIcon(str(icon)).pixmap(40,40);self.hide()
    def present(self,kind,hidden=False):
        self.kind=kind;self.star_hidden=bool(hidden);self.opacity=0.;self._goal=0. if hidden else 1.
        self.ignore_until=time.monotonic()+5 if hidden else 0.;self.show();self.raise_();self._paint_timer.start()
    def fade_out(self):self._goal=0.;self._paint_timer.start()
    def _tick(self):
        speed=.045 if self._goal else -.06
        self.opacity=max(0.,min(1.,self.opacity+speed));self.angle=(self.angle+(22 if self._hover else .8))%360
        self.update()
        if self.kind=='cat' and self.opacity==0. and not self._goal:self.hide()
    def hideEvent(self,event):self._paint_timer.stop();self._press_timer.stop();super().hideEvent(event)
    def showEvent(self,event):self._paint_timer.start();super().showEvent(event)
    def _reveal(self):
        if self.kind=='star' and self.star_hidden and time.monotonic()>=self.ignore_until and not self._pressed:
            self.star_hidden=False;self._goal=1.;self.hidden.emit(False)
    def enterEvent(self,event):self._hover=True;self._reveal();super().enterEvent(event)
    def leaveEvent(self,event):self._hover=False;super().leaveEvent(event)
    def mouseMoveEvent(self,event):self._reveal();super().mouseMoveEvent(event)
    def mousePressEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self._pressed=True;self._long=False
            if self.kind=='star' and not self.star_hidden:self._press_timer.start()
            event.accept()
        else:super().mousePressEvent(event)
    def _long_press(self):
        if self.kind=='star' and self._pressed:
            self._long=True;self.star_hidden=True;self.ignore_until=time.monotonic()+5;self._goal=0.;self.hidden.emit(True)
    def mouseReleaseEvent(self,event):
        if event.button()==Qt.MouseButton.LeftButton:
            self._press_timer.stop();self._pressed=False
            if not self._long and not self.star_hidden:self.clicked.emit()
            event.accept()
        else:super().mouseReleaseEvent(event)
    def paintEvent(self,event):
        painter=QPainter(self);painter.setRenderHint(QPainter.RenderHint.Antialiasing);painter.setOpacity(self.opacity)
        if self.kind=='cat':
            if not self.pixmap.isNull():painter.drawPixmap(1,1,40,40,self.pixmap)
            else:
                painter.setPen(QColor('#b5c8ff'));painter.setFont(QFont('Comic Sans MS',17));painter.drawText(self.rect(),Qt.AlignmentFlag.AlignCenter,'ฅ')
        else:
            painter.translate(21,21);painter.rotate(self.angle if self._hover else 0)
            path=QPainterPath()
            for index in range(10):
                angle=index*math.pi/5-math.pi/2;radius=16 if index%2==0 else 7
                point=QPointF(math.cos(angle)*radius,math.sin(angle)*radius)
                if index:path.lineTo(point)
                else:path.moveTo(point)
            path.closeSubpath();gradient=QConicalGradient(QPointF(0,0),self.angle)
            for index in range(7):gradient.setColorAt(index/6,QColor.fromHsv(int(index/6*359),150,255))
            painter.setPen(QPen(QColor('#e6dfff'),.8));painter.setBrush(gradient);painter.drawPath(path)
        painter.end()


class PixelFall(QWidget):
    finished=Signal()
    def __init__(self,parent):
        super().__init__(parent);self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground);self.timer=QTimer(self);self.timer.setInterval(16)
        self.timer.timeout.connect(self._tick);self.pieces=[];self.button=None;self.hide()
    def begin(self,button):
        self.button=weakref.ref(button);self.bounds=QRectF(button.mapTo(self.parentWidget(),QPoint()),button.size())
        image=button.grab().scaled(button.size());image.setDevicePixelRatio(1)
        self.pieces=[];rng=random.Random(583)
        step=max(8,int(math.sqrt(max(1,button.width()*button.height())/180)))
        for y in range(0,button.height(),step):
            for x in range(0,button.width(),step):
                self.pieces.append((image.copy(x,y,step,step),QPointF(self.bounds.left()+x,self.bounds.top()+y),rng.uniform(0,.35),rng.uniform(-28,28),rng.uniform(-50,50)))
        self.started=time.monotonic();self.setGeometry(self.parentWidget().rect());button.setEnabled(False)
        self.show();self.raise_();self.timer.start()
    def _tick(self):
        elapsed=time.monotonic()-self.started;button=self.button() if self.button else None
        if elapsed>=.6 and button is not None and button.isVisible():button.hide()
        self.update()
        if elapsed>=2.5:
            self.timer.stop();self.hide();self.pieces.clear()
            if button is not None:button.setEnabled(True)
            self.finished.emit()
    def paintEvent(self,event):
        painter=QPainter(self);elapsed=time.monotonic()-self.started
        if elapsed<.6:
            if int(elapsed/.15)%2==0:
                painter.setRenderHint(QPainter.RenderHint.Antialiasing);painter.setPen(QPen(QColor('#e5e3ff'),3))
                painter.setBrush(QColor(168,187,255,130));painter.drawRoundedRect(self.bounds,12,12)
        else:
            for image,origin,delay,drift,rotation in self.pieces:
                part=max(0.,min(1.,(elapsed-.6-delay)/1.45));painter.save()
                painter.setOpacity(max(0.,min(1.,(1-part)/.35)))
                painter.translate(origin.x()+drift*part,origin.y()+(self.height()-origin.y()-10)*part*part)
                painter.rotate(rotation*part);painter.drawPixmap(0,0,image);painter.restore()
        painter.end()


class DirectoryCompanion(QObject):
    """Owned presentation state; worker results cannot outlive a UI receiver."""
    def __init__(self,window):
        super().__init__(window);self._window=weakref.ref(window);self.settings=window.settings
        self.signature=();self.signature_root='';self.lost_root='';self.lost_signature=()
        self.generation=0;self.state='idle';self._closed=False;self._capture=None;self._verification=None
        self._probe_generation=0;self._selected='';self._recovered={}
        self.cat=Companion(window);self.bubble=Bubble(window);self.effect=PixelFall(window)
        self.cat.clicked.connect(self._companion_clicked);self.cat.hidden.connect(self._star_hidden)
        self.bubble.clicked.connect(self._bubble_clicked);self.bubble.typed.connect(self._typed)
        self.effect.finished.connect(self._effect_finished)
        self._capture_timer=QTimer(self);self._capture_timer.setSingleShot(True);self._capture_timer.timeout.connect(self.observe_completion)
        self._dismiss=QTimer(self);self._dismiss.setSingleShot(True);self._dismiss.timeout.connect(self._dismiss_bubble)
        self._celebrate=QTimer(self);self._celebrate.setSingleShot(True);self._celebrate.setInterval(8000);self._celebrate.timeout.connect(self._earn_star)
        self.original_open=window.open_download_folder
        try:window.open_folder_button.clicked.disconnect(self.original_open)
        except (RuntimeError,TypeError):pass
        window.open_folder_button.clicked.connect(self.open_requested);window.open_download_folder=self.open_requested
        window.open_folder_button.installEventFilter(self);window.installEventFilter(self)
        window.clear_cache.clicked.connect(self.on_broom)
        window.destroyed.connect(self.close)
        for name in ('done','_settle_queue_idle'):
            original=getattr(window,name,None)
            if original is None:continue
            @wraps(original)
            def completed(*args,_original=original,**kwargs):
                result=_original(*args,**kwargs);self.observe_completion();return result
            setattr(window,name,completed)
        if self.earned:self.cat.present('star',self.settings.value(HIDDEN,False,type=bool))
        self.reposition()
    @property
    def earned(self):return self.settings.value(EARNED,False,type=bool)
    def eventFilter(self,watched,event):
        window=self._window()
        if self._closed or window is None:return False
        if watched is window and event.type() in (QEvent.Type.Resize,QEvent.Type.LayoutRequest,QEvent.Type.Show):self.reposition()
        if watched is window and event.type() in (QEvent.Type.Hide,QEvent.Type.WindowStateChange):
            if not window.isVisible() or window.isMinimized():self.cat._paint_timer.stop()
            elif self.cat.isVisible():self.cat._paint_timer.start()
        if watched is window.open_folder_button:
            if event.type() in (QEvent.Type.Show,QEvent.Type.ShowToParent):self._capture_timer.start(0)
            elif event.type()==QEvent.Type.Hide and getattr(window,'busy',False):self._cancel_recovery()
        return False
    def reposition(self):
        window=self._window()
        if window is None:return
        heading=getattr(window,'heading',None)
        point=heading.mapTo(window,QPoint(0,heading.height()+1)) if heading is not None else QPoint(76,92)
        self.cat.move(max(12,min(point.x(),window.width()-52)),max(10,min(point.y(),window.height()-52)))
        self.bubble.move(max(12,min(self.cat.x()+48,window.width()-self.bubble.width()-14)),min(self.cat.y()+32,max(0,window.height()-self.bubble.height()-14)))
        self.effect.setGeometry(window.rect());self.cat.raise_();self.bubble.raise_()
        if self.effect.isVisible():self.effect.raise_()
    def _candidates(self,window):
        result=[]
        scheduler=getattr(window,'queue_scheduler',None)
        for task in getattr(scheduler,'tasks',()):
            if getattr(task,'state','')!='completed':continue
            meta=getattr(task,'metadata',{}) or {}
            for record in meta.get('completed_records',()):
                path=record.get('target') if isinstance(record,dict) else record[1] if isinstance(record,(tuple,list)) and len(record)>1 else None
                if path:result.append(str(path))
                if len(result)>=96:return tuple(result)
        worker=getattr(window,'worker',None)
        for record in getattr(worker,'completed_records',()):
            path=record.get('target') if isinstance(record,dict) else record[1] if isinstance(record,(tuple,list)) and len(record)>1 else None
            if path:result.append(str(path))
            if len(result)>=96:break
        return tuple(result)
    @Slot()
    def observe_completion(self):
        window=self._window()
        if self._closed or window is None:return
        folder=str(getattr(window,'completed_path','') or '')
        if not folder:return
        if folder in self._recovered:
            replacement=self._recovered[folder]
            window.completed_path=replacement;folder=replacement
        if self._capture is not None or (self.signature_root==folder and self.signature):return
        self._probe_generation+=1;token=self._probe_generation;candidates=self._candidates(window)
        worker=_Probe(token,'capture',lambda cancel:capture_signature(folder,candidates,cancel))
        self._capture=worker;worker.result.connect(self._probe_result);worker.finished.connect(self._capture_finished);worker.start()
        self._capture_folder=folder
    @Slot()
    def _capture_finished(self):
        self._capture=None
        window=self._window()
        if not self._closed and window is not None:
            current=str(getattr(window,'completed_path','') or '')
            if current and current!=getattr(self,'_capture_folder',''):self._capture_timer.start(0)
    @Slot(int,str,object)
    def _probe_result(self,token,kind,value):
        if self._closed:return
        window=self._window()
        if window is None:return
        if kind=='capture':
            if token==self._probe_generation and value:
                self.signature_root=self._capture_folder;self.signature=tuple(value)
                if self.lost_root==self.signature_root:self.lost_signature=self.signature
        elif token==self.generation and self.state=='checking':
            if str(getattr(window,'completed_path','') or '')!=self.lost_root:return
            if value:
                selected=self._selected;self._recovered[self.lost_root]=selected
                window.completed_path=selected;self.signature_root=selected;self.signature=self.lost_signature
                window.open_folder_button.setEnabled(True);window.open_folder_button.show()
                self.state='celebrating';self._present('found');self._celebrate.start()
            else:self.state='wrong';self._present('wrong')
    @Slot()
    def open_requested(self):
        window=self._window()
        if self._closed or window is None:return
        folder=str(getattr(window,'completed_path','') or '')
        if not folder or not window.open_folder_button.isVisible() or getattr(window,'busy',False):return self.original_open()
        # The original behavior wins for a real completed destination.
        if Path(folder).is_dir():return self.original_open()
        if self.effect.isVisible() or self.state=='checking':return
        self.generation+=1;self.lost_root=folder
        self.lost_signature=self.signature if self.signature_root==folder else ()
        self._dismiss.stop();self._celebrate.stop();self.bubble.hide()
        self.state='breaking';self.effect.begin(window.open_folder_button)
    @Slot()
    def _effect_finished(self):
        if self._closed:return
        if self.earned:self.state='idle';return
        self.state='waiting';self.cat.present('cat');self.reposition()
    def _present(self,kind):
        window=self._window()
        if window is None:return
        self._message_kind=kind;face,body=message(kind,getattr(window,'lang','简体中文'))
        self.bubble.present(face,body,min(470,max(180,window.width()-32)));self.reposition()
    @Slot()
    def _companion_clicked(self):
        if self._closed:return
        if self.cat.kind=='star':
            if not self.settings.value(SEEN,False,type=bool):
                self.settings.setValue(SEEN,True);self._present('gift')
        elif self.state not in ('checking','celebrating'):
            self._dismiss.stop();self.state='waiting';self._present('ask')
    @Slot()
    def _bubble_clicked(self):
        if getattr(self,'_message_kind','') in ('ask','wrong') and self.state in ('waiting','wrong'):self.choose_home()
        elif getattr(self,'_message_kind','')=='gift':self.bubble.fade_out()
    def choose_home(self):
        window=self._window()
        if window is None or self._verification is not None or getattr(window,'busy',False):return
        from download_settings import browse_directory
        from ui_i18n import t
        self.bubble.fade_out()
        selected=QFileDialog.getExistingDirectory(window,t(getattr(window,'lang','简体中文'),'选择文件夹'),
            browse_directory(window.settings,window.path.text()),options=QFileDialog.Option.DontUseNativeDialog)
        if selected:self.verify_home(selected)
    def verify_home(self,selected):
        if self._verification is not None or self._closed:return False
        self.state='checking';self._selected=str(Path(selected).absolute());token=self.generation
        signature=tuple(self.lost_signature);candidate=self._selected
        worker=_Probe(token,'verify',lambda cancel:verify_signature(candidate,signature,cancel))
        self._verification=worker;worker.result.connect(self._probe_result);worker.finished.connect(self._verification_finished);worker.start();return True
    @Slot()
    def _verification_finished(self):self._verification=None
    @Slot()
    def _typed(self):
        if getattr(self,'_message_kind','') in ('wrong','gift'):self._dismiss.start(2600 if self._message_kind=='wrong' else 4500)
    @Slot()
    def _dismiss_bubble(self):
        self.bubble.fade_out()
        if self.state=='wrong':self.state='waiting'
    @Slot()
    def _earn_star(self):
        if self.state!='celebrating' or self._closed:return
        self.settings.setValue(EARNED,True);self.settings.setValue(HIDDEN,False);self.settings.setValue(SEEN,False)
        self.state='idle';self.bubble.fade_out();self.cat.fade_out()
        # This timer is owned, so teardown cannot leave a stale callback.
        self._star_transition=QTimer(self);self._star_transition.setSingleShot(True)
        self._star_transition.timeout.connect(lambda:self.cat.present('star'));self._star_transition.start(650)
    @Slot(bool)
    def _star_hidden(self,value):
        self.settings.setValue(HIDDEN,bool(value))
        if value:self.bubble.fade_out()
    @Slot()
    def on_broom(self):self.settings.setValue(SEEN,False);self.bubble.fade_out()
    def _cancel_recovery(self):
        self.generation+=1;self._probe_generation+=1;self._dismiss.stop();self._celebrate.stop();self.bubble.hide()
        self.effect.timer.stop();self.effect.hide();self.effect.pieces.clear()
        if self._verification is not None:self._verification.cancelled.set()
        if self._capture is not None:self._capture.cancelled.set()
        if not self.earned:self.cat.hide()
        self.state='idle';self.signature=();self.signature_root=''
    @Slot()
    def close(self,*_):
        self._closed=True
        for worker in (self._capture,self._verification):
            if worker is not None:worker.cancelled.set()


def attach(window):
    existing=getattr(window,'_directory_companion',None)
    if existing is None:existing=DirectoryCompanion(window);window._directory_companion=existing
    return existing
