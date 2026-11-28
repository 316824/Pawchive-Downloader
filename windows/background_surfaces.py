"""Readable glass surfaces scoped to the window that actually owns a background.

The image layer owns the adjustable mask. These surfaces deliberately retain
alpha, so that mask remains visible through inputs without restyling thousands
of queue controls for every slider movement.
"""
import weakref

from PySide6.QtCore import QObject, Slot
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (QAbstractItemView, QAbstractSpinBox, QLineEdit,
    QComboBox, QTextEdit, QPlainTextEdit, QTabWidget, QWidget)

_BEGIN='/* Pawchive background surfaces */'
_END='/* End Pawchive background surfaces */'
_CARDS={'mainCard','taskCard','logCard','queueCard','queueItem','postCoverCard'}


def theme_tokens(widget):
    current=widget
    while isinstance(current,QWidget):
        values=getattr(current,'palette_tokens',None)
        if isinstance(values,dict):return values
        current=QWidget.parentWidget(current)
    return dict(card='#171e29',field='#111822',hover='#222f43',text='#e9edf6')


def is_dark(widget):
    return QColor(theme_tokens(widget).get('text','#e9edf6')).lightness()>128


def surface_qcolor(widget,fallback,role='field'):
    color=QColor(fallback)
    host=QWidget.window(widget)
    if bool(host.property('customBackground')):
        dark=is_dark(host)
        color.setAlpha({'card':112 if dark else 144,'panel':112 if dark else 144,
                        'field':64 if dark else 78,'hover':148 if dark else 180}.get(role,64))
    return color


def surface_color(widget,fallback,role='field'):
    color=surface_qcolor(widget,fallback,role)
    if color.alpha()==255:return color.name()
    return f'rgba({color.red()},{color.green()},{color.blue()},{color.alpha()})'


def surface_palette(widget,tokens):
    result=dict(tokens)
    for role in ('card','panel','field','hover'):
        if role in result:result[role]=surface_color(widget,result[role],role)
    return result


class _InputEmphasis(QObject):
    def __init__(self,edit):
        super().__init__(edit)
        self._edit=weakref.ref(edit)

    @Slot(str)
    def refresh(self,*_):
        edit=self._edit()
        if edit is None:return
        filled=bool(edit.text())
        if edit.property('pawchiveInputFilled')==filled:return
        edit.setProperty('pawchiveInputFilled',filled)
        edit.style().unpolish(edit);edit.style().polish(edit);edit.update()


def mark_important_input(edit):
    """Only change visual emphasis on empty/nonempty transitions, never text."""
    edit.setProperty('pawchiveImportantInput',True)
    state=_InputEmphasis(edit)
    edit._pawchive_input_emphasis=state
    state.refresh()
    edit.textChanged.connect(state.refresh)


def _role(widget):
    if widget.objectName() in _CARDS:return 'card'
    if isinstance(widget,(QLineEdit,QComboBox,QAbstractSpinBox,QTextEdit,
                          QPlainTextEdit,QAbstractItemView,QTabWidget)):return 'field'
    return ''


def refresh_surface_widget(widget):
    """Mark a newly created queue row before its first stylesheet polish."""
    active=bool(QWidget.window(widget).property('customBackground'))
    widget.setProperty('pawchiveGlassSurface',_role(widget) if active else '')


def refresh_surfaces(host,active,*,force=False):
    active=bool(active)
    tokens=theme_tokens(host)
    signature=(active,tuple(tokens.get(key) for key in ('card','field','hover','text')))
    if not force and getattr(host,'_pawchive_surface_signature',None)==signature:return
    host._pawchive_surface_signature=signature
    host._pawchive_surface_active=active
    host.setProperty('customBackground',active)
    widgets=[host]+[widget for widget in host.findChildren(QWidget) if QWidget.window(widget) is host]
    for widget in widgets:
        role=_role(widget)
        if role:widget.setProperty('pawchiveGlassSurface',role if active else '')
        if isinstance(widget,QAbstractItemView):
            widget.viewport().setProperty('pawchiveGlassSurface','viewport' if active else '')
    field=surface_color(host,tokens.get('field','#111822'),'field')
    card=surface_color(host,tokens.get('card','#171e29'),'card')
    hover=surface_color(host,tokens.get('hover','#222f43'),'hover')
    emphasis='#c8e4ff' if is_dark(host) else '#214c83'
    rules=f'''QDialog[pawchiveEmbeddedBackground="true"] {{background:transparent;}}
        QLineEdit[pawchiveImportantInput="true"][pawchiveInputFilled="true"]
        {{color:{emphasis};font-weight:600;}}'''
    if active:
        rules+=f'''
        QLineEdit[pawchiveGlassSurface="field"], QComboBox[pawchiveGlassSurface="field"],
        QAbstractSpinBox[pawchiveGlassSurface="field"], QTextEdit[pawchiveGlassSurface="field"],
        QPlainTextEdit[pawchiveGlassSurface="field"], QAbstractItemView[pawchiveGlassSurface="field"]
            {{background:{field};}}
        QWidget[pawchiveGlassSurface="viewport"] {{background:transparent;}}
        QTabWidget[pawchiveGlassSurface="field"]::pane {{background:{field};}}
        QFrame#mainCard[pawchiveGlassSurface="card"], QFrame#taskCard[pawchiveGlassSurface="card"],
        QFrame#logCard[pawchiveGlassSurface="card"], QFrame#queueCard[pawchiveGlassSurface="card"],
        QFrame#queueItem[pawchiveGlassSurface="card"] {{background:{card};}}
        QFrame#queueItem[pawchiveGlassSurface="card"][selected="true"] {{background:{hover};}}
        '''
    original=host.styleSheet()
    if _BEGIN in original:
        before,tail=original.split(_BEGIN,1)
        original=before+tail.split(_END,1)[-1]
    host.setStyleSheet(original+'\n'+_BEGIN+'\n'+rules+'\n'+_END)
    # Local card/tab styles have higher priority than inherited host rules.
    for widget in widgets:
        refresh=getattr(widget,'refresh_background_surface',None)
        if callable(refresh):refresh()

