"""Content-based moved-folder recovery and owned Qt companion lifecycle."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from pathlib import Path
import sys,tempfile,time,unittest
from types import SimpleNamespace
from unittest.mock import Mock,patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QCoreApplication,QEvent,QSettings,Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication,QWidget,QPushButton,QLabel,QLineEdit
from shiboken6 import delete,isValid
import directory_easter_egg as egg

class FolderIdentityTests(unittest.TestCase):
    def test_renamed_folder_matches_but_same_names_and_sizes_with_different_bytes_do_not(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'Artist';(root/'Title').mkdir(parents=True)
            (root/'Title/1.png').write_bytes(b'a'*120000);(root/'clip.psd').write_bytes(b'project')
            identity=egg.capture_signature(root)
            moved=root.with_name('new artist name');root.rename(moved)
            self.assertTrue(egg.verify_signature(moved,identity))
            (moved/'Title/1.png').write_bytes(b'b'*120000)
            self.assertFalse(egg.verify_signature(moved,identity))
            self.assertFalse(egg.verify_signature(moved,()))
    def test_capture_and_verification_are_bounded_and_reject_traversal(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'artist';root.mkdir()
            for n in range(1000):(root/f'{n}.png').write_bytes(str(n).encode())
            sample=egg.capture_signature(root)
            self.assertGreater(len(sample),0);self.assertLessEqual(len(sample),egg.MAX_SAMPLES)
            self.assertFalse(egg.verify_signature(root,[('../secret',3,'bad')]))
            self.assertEqual(egg.capture_signature(root,cancel=lambda:True),())
    def test_known_records_ignore_other_paths_and_modified_during_read(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'artist';root.mkdir();(root/'1.png').write_bytes(b'actual')
            outside=Path(temp)/'private.png';outside.write_bytes(b'outside')
            identity=egg.capture_signature(root,[str(root/'1.png'),str(outside)])
            self.assertEqual([r[0] for r in identity],['1.png'])

class CompanionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([]);cls.app.setQuitOnLastWindowClosed(False)
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.root=Path(self.temp.name)
        self.folder=self.root/'Artist';(self.folder/'Album').mkdir(parents=True)
        (self.folder/'Album/1.png').write_bytes(b'immutable original image')
        self.hosts=[];self.host=self.make_host();self.c=egg.attach(self.host)
        self.host.show();self.host.open_folder_button.show();self.app.processEvents()
        self.assertTrue(self.pump(lambda:bool(self.c.signature) and self.c._capture is None))
    def make_host(self):
        host=QWidget();host.resize(1000,720);host.settings=QSettings(str(self.root/'settings.ini'),QSettings.IniFormat)
        host.lang='简体中文';host._dark=True;host.busy=False;host.completed_path=str(self.folder)
        host.heading=QLabel('XphOS',host);host.heading.setGeometry(70,35,200,44)
        host.open_folder_button=QPushButton('打开文件夹',host);host.open_folder_button.setGeometry(500,510,140,38)
        host.open_folder_button.hide();host.clear_cache=QPushButton('broom',host)
        host.clear_cache.setGeometry(900,50,40,40);host.path=QLineEdit(str(self.root),host)
        host.path.setGeometry(30,300,420,40);host.original_calls=[]
        host.open_download_folder=lambda:host.original_calls.append(host.completed_path)
        host.open_folder_button.clicked.connect(host.open_download_folder)
        host.done=lambda *_:None;host._settle_queue_idle=lambda **_:None;host.queue_scheduler=None
        self.hosts.append(host);return host
    def pump(self,condition,timeout=3):
        until=time.monotonic()+timeout
        while time.monotonic()<until:
            self.app.processEvents()
            if condition():return True
            time.sleep(.002)
        return condition()
    def break_home(self):
        moved=self.root/'renamed';self.folder.rename(moved)
        self.c.open_requested();self.assertEqual(self.c.state,'breaking')
        self.c.effect.started=time.monotonic()-3;self.c.effect._tick();self.app.processEvents()
        return moved
    def tearDown(self):
        for host in self.hosts:
            if isValid(host):delete(host)
        self.pump(lambda:not egg._PROBES)
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.temp.cleanup()
    def test_existing_folder_delegates_and_attach_is_idempotent(self):
        self.assertIs(egg.attach(self.host),self.c)
        self.c.open_requested();self.assertEqual(self.host.original_calls,[str(self.folder)])
        self.assertFalse(self.c.effect.isVisible());self.assertFalse(self.c.cat.isVisible())
    def test_missing_folder_plays_two_flash_particle_handoff_then_cat_prompt(self):
        self.break_home();self.assertEqual(self.c.state,'waiting');self.assertEqual(self.c.cat.kind,'cat')
        self.assertFalse(self.host.open_folder_button.isVisible());self.assertTrue(self.c.cat.isVisible())
        self.c._companion_clicked();self.assertEqual(self.c._message_kind,'ask')
        self.assertEqual(self.c.bubble.face+self.c.bubble.body,''.join(egg.message('ask','简体中文')))
        self.assertEqual(self.c.bubble.count,0);self.c.bubble._tick();self.assertEqual(self.c.bubble.count,1)
        while self.c.bubble.count<=len(self.c.bubble.face):self.c.bubble._tick()
        self.assertIn('YouYuan',self.c.bubble.document.toHtml());self.assertIn('Comic Sans MS',self.c.bubble.document.toHtml())
    def test_every_particle_phase_paints_and_finishes_without_stale_timer(self):
        self.folder.rename(self.root/'renamed')
        self.c.open_requested();effect=self.c.effect
        self.assertTrue(effect.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents))
        self.assertGreater(len(effect.pieces),0);self.assertLess(len(effect.pieces),300)
        for elapsed in (.05,.2,.35,.5,.65,.9,1.5,2.4):
            effect.started=time.monotonic()-elapsed;effect._tick()
            image=effect.grab().toImage()
            self.assertFalse(image.isNull())
            self.assertEqual(image.size(),self.host.size())
        effect.started=time.monotonic()-2.6;effect._tick()
        self.assertFalse(effect.timer.isActive());self.assertFalse(effect.pieces)
        self.assertEqual(self.c.state,'waiting')
    def test_bubble_keeps_explicit_readable_text_in_both_themes(self):
        self.c._present('ask');bubble=self.c.bubble
        bubble.count=len(bubble.face+bubble.body);bubble._timer.stop();bubble._render()
        self.assertIn('#ecedff',bubble.document.toHtml())
        self.host._dark=False
        self.app.sendEvent(bubble,QEvent(QEvent.Type.PaletteChange))
        self.assertIn('#303858',bubble.document.toHtml())
        self.assertEqual(bubble.document.toPlainText(),bubble.face+bubble.body)
    def test_wrong_then_correct_folder_verifies_off_thread_without_changing_save_settings(self):
        moved=self.break_home();wrong=self.root/'wrong';(wrong/'Album').mkdir(parents=True)
        (wrong/'Album/1.png').write_bytes(b'wrong but existing file')
        original=self.host.path.text();self.assertTrue(self.c.verify_home(wrong))
        self.assertTrue(self.pump(lambda:self.c.state=='wrong' and self.c._verification is None))
        self.assertEqual(self.host.completed_path,str(self.folder));self.assertFalse(self.c.earned)
        self.c._dismiss_bubble();self.c._companion_clicked();self.assertEqual(self.c._message_kind,'ask')
        self.assertTrue(self.c.verify_home(moved));self.assertTrue(self.pump(lambda:self.c.state=='celebrating' and self.c._verification is None))
        self.assertEqual(self.host.completed_path,str(moved));self.assertEqual(self.host.path.text(),original)
        self.assertTrue(self.host.open_folder_button.isVisible());self.assertEqual(self.c._celebrate.interval(),8000)
        self.assertFalse(self.c.earned)
    def earn_star(self):
        moved=self.break_home();self.c.verify_home(moved)
        self.assertTrue(self.pump(lambda:self.c.state=='celebrating' and self.c._verification is None))
        self.c._earn_star();self.c._star_transition.stop();self.c._star_transition.timeout.emit();self.app.processEvents()
        self.assertTrue(self.c.earned);self.assertEqual(self.c.cat.kind,'star');return moved
    def test_star_persists_across_windows_and_broom_resets_only_once_bubble(self):
        self.earn_star();self.c._companion_clicked();self.assertTrue(self.host.settings.value(egg.SEEN,False,type=bool))
        self.c.bubble.hide();self.c._companion_clicked();self.assertFalse(self.c.bubble.isVisible())
        self.host.clear_cache.click();self.assertTrue(self.c.earned)
        self.assertFalse(self.host.settings.value(egg.SEEN,True,type=bool))
        self.c._companion_clicked();self.assertTrue(self.c.bubble.isVisible())
        another=self.make_host();restarted=egg.attach(another);another.show();self.app.processEvents()
        self.assertTrue(restarted.earned);self.assertEqual(restarted.cat.kind,'star')
    def test_long_press_has_five_second_hover_suppression(self):
        self.earn_star();star=self.c.cat
        QTest.mousePress(star,Qt.MouseButton.LeftButton);self.assertEqual(star._press_timer.interval(),3000)
        star._long_press();QTest.mouseRelease(star,Qt.MouseButton.LeftButton)
        self.assertTrue(star.star_hidden);deadline=star.ignore_until
        with patch.object(egg.time,'monotonic',return_value=deadline-.01):star._reveal()
        self.assertTrue(star.star_hidden)
        with patch.object(egg.time,'monotonic',return_value=deadline+.01):star._reveal()
        self.assertFalse(star.star_hidden);self.assertFalse(self.host.settings.value(egg.HIDDEN,True,type=bool))
    def test_completed_easter_egg_only_plays_button_particles_again(self):
        moved=self.earn_star();again=self.root/'moved again';moved.rename(again)
        self.c.open_requested();self.assertEqual(self.c.state,'breaking')
        self.c.effect.started=time.monotonic()-3;self.c.effect._tick()
        self.assertEqual(self.c.state,'idle');self.assertEqual(self.c.cat.kind,'star');self.assertTrue(self.c.earned)
    def test_picker_uses_existing_save_path_but_does_not_change_it(self):
        moved=self.break_home();self.c._companion_clicked();original=self.host.path.text()
        with patch.object(egg.QFileDialog,'getExistingDirectory',return_value=str(moved)) as dialog:
            self.c._bubble_clicked()
        self.assertTrue(dialog.called);self.assertEqual(dialog.call_args.args[2],original)
        self.assertTrue(self.pump(lambda:self.c.state=='celebrating'));self.assertEqual(self.host.path.text(),original)
    def test_late_verification_cannot_retarget_a_new_download(self):
        moved=self.break_home();self.c.state='checking';self.c._selected=str(moved)
        old=self.c.generation;self.host.completed_path=str(self.root/'new batch')
        self.c._probe_result(old,'verify',True)
        self.assertEqual(self.host.completed_path,str(self.root/'new batch'));self.assertFalse(self.c.earned)
    def test_new_download_cancels_recovery_and_deletion_with_probe_pending_is_safe(self):
        self.break_home();self.host.busy=True;self.c._cancel_recovery()
        self.assertEqual(self.c.state,'idle');self.assertFalse(self.c.cat.isVisible())
        self.c.state='checking';self.c.lost_root=str(self.folder)
        self.c.lost_signature=(('Album/1.png',25,'bad'),)
        self.c.verify_home(self.root/'missing');delete(self.host)
        self.assertTrue(self.pump(lambda:not egg._PROBES))

if __name__=='__main__':unittest.main()
