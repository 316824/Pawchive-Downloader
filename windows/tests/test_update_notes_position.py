import os,sys,unittest
from pathlib import Path
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtWidgets import QApplication,QWidget
import update_checker as updates

class NotesPositionTests(unittest.TestCase):
    def test_long_notes_open_at_the_beginning_after_font_and_layout_changes(self):
        app=QApplication.instance() or QApplication([])
        parent=QWidget();parent.lang='简体中文';parent.resize(1180,940)
        release=updates.parse_release(dict(tag_name='v1.5',name='ignored',body='\n\n'.join('Paragraph '+str(i) for i in range(100)),
            html_url=updates.RELEASE_ROOT+'v1.5',draft=False,prerelease=False))
        dialog=updates.UpdateDialog(parent,release);dialog.show();app.processEvents()
        self.assertEqual(dialog.notes.textCursor().position(),0)
        self.assertEqual(dialog.notes.verticalScrollBar().value(),dialog.notes.verticalScrollBar().minimum())
        dialog.close();dialog.deleteLater();parent.deleteLater();app.processEvents()

if __name__=='__main__':unittest.main()
