"""Current Windows notification identity; legacy taskbar grouping is per-window."""
import ctypes
import os
from pathlib import Path


# Shell_NotifyIcon can cache the old process ID as the visible source name.
# Use the current brand even when Windows falls back to the raw ID. The main
# window separately retains its legacy taskbar group; storage IDs stay intact.
APP_USER_MODEL_ID = 'XphOS'
DISPLAY_NAME = 'XphOS'
REGISTRY_KEY = 'Software\\Classes\\AppUserModelId\\' + APP_USER_MODEL_ID


def register_display_name(icon_uri=None):
    """Set only our per-user display asset; leave notification preferences intact."""
    if os.name != 'nt':
        return False
    try:
        import winreg
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, REGISTRY_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
            # This is the display-asset format also used by Windows App SDK.
            # No icon points to PyInstaller's short-lived extraction directory.
            winreg.SetValueEx(key, 'DisplayName', 0, winreg.REG_EXPAND_SZ, DISPLAY_NAME)
            if icon_uri is not None:
                icon = Path(icon_uri)
                if not icon.is_absolute() or not icon.is_file():
                    raise OSError('The notification icon is not a local persistent file')
                winreg.SetValueEx(key, 'IconUri', 0, winreg.REG_EXPAND_SZ, os.fspath(icon))
        return True
    except (ImportError, OSError):
        # A locked-down registry must not prevent launching or downloading.
        return False


def register_notification_icon(data_dir, source):
    """Persist a rounded PNG instead of registering PyInstaller's _MEI path."""
    if os.name != 'nt':
        return False
    try:
        from PySide6.QtCore import QBuffer, QIODevice, QSaveFile
        from PySide6.QtGui import QIcon
        from PySide6.QtWidgets import QApplication
        from desktop_visuals import rounded_icon
        if QApplication.instance() is None:
            return False
        if not Path(source).is_file() or QIcon(os.fspath(source)).isNull():
            return False
        root = Path(data_dir).expanduser().resolve()
        folder = root / 'branding'
        folder.mkdir(parents=True, exist_ok=True)
        if folder.is_symlink() or folder.resolve().parent != root:
            return False
        target = folder / 'XphOS-notification.png'
        if target.is_symlink():
            return False
        image = rounded_icon(source, size=128).pixmap(128, 128).toImage()
        if image.isNull():
            return False
        buffer = QBuffer()
        if not buffer.open(QIODevice.OpenModeFlag.WriteOnly) or not image.save(buffer, 'PNG'):
            return False
        payload = bytes(buffer.data())
        buffer.close()
        # Avoid touching an identical asset on each startup. QSaveFile keeps
        # Windows from seeing a partially written image during an update.
        if not target.is_file() or target.read_bytes() != payload:
            writer = QSaveFile(os.fspath(target))
            if not writer.open(QIODevice.OpenModeFlag.WriteOnly):
                return False
            if writer.write(payload) != len(payload) or not writer.commit():
                writer.cancelWriting()
                return False
        return register_display_name(target)
    except (OSError, ValueError, RuntimeError, TypeError):
        return False


def configure_windows_identity():
    """Use the new notification source before creating Qt's hidden tray window."""
    if os.name != 'nt':
        return
    register_display_name()
    try:
        setter = ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID
        setter.argtypes = [ctypes.c_wchar_p]
        setter.restype = ctypes.c_long
        setter(APP_USER_MODEL_ID)
    except (AttributeError, OSError, TypeError):
        # Older Windows shells simply keep the default process identity.
        pass
