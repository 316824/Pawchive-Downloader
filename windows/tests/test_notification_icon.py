"""Notification registration references a durable rounded asset, never _MEI."""
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock,patch
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from PySide6.QtGui import QImage
from PySide6.QtWidgets import QApplication
import windows_identity as identity


class NotificationIconTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_rounded_icon_survives_discarded_bundle_and_unchanged_asset_is_not_rewritten(self):
        with tempfile.TemporaryDirectory(prefix='xphos_notification_asset_') as folder:
            root=Path(folder);bundle=root/'_MEI12345';bundle.mkdir()
            source=bundle/'1.ico'
            source.write_bytes((Path(__file__).resolve().parents[1]/'1.ico').read_bytes())
            data=root/'data'
            with patch.object(identity,'register_display_name',return_value=True) as register:
                self.assertTrue(identity.register_notification_icon(data,source))
                target=Path(register.call_args.args[0])
                self.assertTrue(target.is_relative_to(data))
                self.assertNotIn('_MEI',str(target));self.assertEqual(target.suffix,'.png')
                os.utime(target,(10000000,10000000));modified=target.stat().st_mtime_ns
                self.assertTrue(identity.register_notification_icon(data,source))
                self.assertEqual(target.stat().st_mtime_ns,modified)
            source.unlink();bundle.rmdir()
            image=QImage(str(target));self.assertFalse(image.isNull())
            self.assertEqual(image.pixelColor(0,0).alpha(),0)
            self.assertGreater(image.pixelColor(64,64).alpha(),0)
    def test_registry_sets_current_brand_and_local_icon_without_replacing_preferences(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'icon.png';path.write_bytes(b'present')
            registry=MagicMock();key=registry.CreateKeyEx.return_value.__enter__.return_value
            with patch.dict(sys.modules,winreg=registry):
                self.assertTrue(identity.register_display_name(path))
            self.assertEqual([call.args[1] for call in registry.SetValueEx.call_args_list],['DisplayName','IconUri'])
            registry.SetValueEx.assert_any_call(key,'IconUri',0,registry.REG_EXPAND_SZ,str(path))
            registry.DeleteValue.assert_not_called();registry.DeleteKey.assert_not_called()
    def test_unwritable_storage_or_missing_icon_is_nonfatal_and_does_not_register_bad_path(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);(root/'branding').write_text('not a directory')
            with patch.object(identity,'register_display_name') as register:
                self.assertFalse(identity.register_notification_icon(root,Path(__file__).resolve().parents[1]/'1.ico'))
                self.assertFalse(identity.register_notification_icon(root,root/'missing.ico'))
                register.assert_not_called()


if __name__=='__main__':unittest.main()
