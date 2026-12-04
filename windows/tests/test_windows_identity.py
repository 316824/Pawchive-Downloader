"""Presentation registration must preserve Windows and application identities."""
from pathlib import Path
import sys
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import windows_identity as identity


class WindowsIdentityTests(unittest.TestCase):
    def test_registers_only_display_name_under_current_notification_identity(self):
        registry = MagicMock()
        key = registry.CreateKeyEx.return_value.__enter__.return_value
        with patch.object(identity.os, 'name', 'nt'), patch.dict(sys.modules, winreg=registry):
            self.assertTrue(identity.register_display_name())
        registry.CreateKeyEx.assert_called_once_with(
            registry.HKEY_CURRENT_USER,
            r'Software\Classes\AppUserModelId\XphOS',
            0, registry.KEY_SET_VALUE)
        registry.SetValueEx.assert_called_once_with(
            key, 'DisplayName', 0, registry.REG_EXPAND_SZ, 'XphOS')
        registry.DeleteKey.assert_not_called()
        registry.DeleteValue.assert_not_called()

    def test_permission_denial_does_not_block_startup(self):
        registry = MagicMock()
        registry.CreateKeyEx.side_effect = PermissionError('restricted user')
        shell = MagicMock()
        with patch.object(identity.os, 'name', 'nt'), patch.dict(sys.modules, winreg=registry), \
                patch.object(identity.ctypes, 'windll', shell, create=True):
            identity.configure_windows_identity()
        shell.shell32.SetCurrentProcessExplicitAppUserModelID.assert_called_once_with(
            'XphOS')

    def test_display_registration_precedes_process_identity_and_keeps_id(self):
        events = []
        shell = MagicMock()
        shell.shell32.SetCurrentProcessExplicitAppUserModelID.side_effect = lambda value: events.append(value)
        with patch.object(identity.os, 'name', 'nt'), \
                patch.object(identity, 'register_display_name', side_effect=lambda: events.append('display')), \
                patch.object(identity.ctypes, 'windll', shell, create=True):
            identity.configure_windows_identity()
        self.assertEqual(events, ['display', 'XphOS'])

    def test_unavailable_windows_shell_is_nonfatal(self):
        shell = MagicMock()
        shell.shell32.SetCurrentProcessExplicitAppUserModelID.side_effect = OSError('shell unavailable')
        with patch.object(identity.os, 'name', 'nt'), \
                patch.object(identity, 'register_display_name', return_value=True), \
                patch.object(identity.ctypes, 'windll', shell, create=True):
            identity.configure_windows_identity()

    def test_non_windows_is_a_noop(self):
        with patch.object(identity.os, 'name', 'posix'), \
                patch.object(identity, 'register_display_name') as register:
            identity.configure_windows_identity()
        register.assert_not_called()


if __name__ == '__main__':
    unittest.main()
