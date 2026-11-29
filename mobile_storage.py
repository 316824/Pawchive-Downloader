"""Android SAF storage operations. Call these functions from a worker, never UI.

Qt's Android content file engine implements QFile/QDir using DocumentsContract.
Keep the picker URI intact: it is an authorization token, not a filesystem path.
The small JNI adapter explicitly retains WRITE as well as READ; Qt 6.12's
Directory/AcceptOpen picker itself only persists the read grant.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
import sys
import uuid

from PySide6.QtCore import QDir,QFile,QFileInfo,QIODevice,QSysInfo,QUrl

WRITE_DENIED = "无法写入该目录，请选择其他文件夹"


class DirectoryWriteError(OSError):
    pass


def is_android():
    return (sys.platform=='android' or hasattr(sys,'getandroidapilevel') or
            QSysInfo.productType()=='android')


def release_thread_jni():
    """Detach a native QThread after its last JNI/Qt storage operation.

    PyJNIus attaches native-created threads and documents that the host must
    detach them. Call only at the end of the worker run, after local Java
    wrappers/Qt file engines have been released, never midway through export.
    """
    bridge=sys.modules.get('jnius')
    if is_android() and bridge is not None:
        try:bridge.detach()
        except Exception:pass


def destination_root(destination):
    url=QUrl(destination)
    if not url.isValid() or url.isEmpty():raise DirectoryWriteError(WRITE_DENIED)
    if url.isLocalFile():
        root=url.toLocalFile()
        if not root or not QDir.isAbsolutePath(root):raise DirectoryWriteError(WRITE_DENIED)
        return root
    if url.scheme()=='content' and url.host() and url.path().startswith('/tree/'):
        return url.toString(QUrl.ComponentFormattingOption.FullyEncoded)
    raise DirectoryWriteError(WRITE_DENIED)


def retain_tree_permission(destination):
    """Persist the system tree grant; every Java/SecurityException propagates.

    This runs on the validation/export QThread. PyJNIus attaches that native
    thread to Android's VM; no Android UI-thread callback performs resolver IO.
    QtNative.activity is package-private in Qt 6.12, so include it explicitly.
    """
    url=QUrl(destination)
    if url.scheme()!='content':return
    if not is_android():raise DirectoryWriteError(WRITE_DENIED)
    from jnius import autoclass
    qt_native=autoclass('org.qtproject.qt.android.QtNative',include_private=True)
    activity=qt_native.activity()
    if activity is None:raise DirectoryWriteError(WRITE_DENIED)
    resolver=activity.getContentResolver()
    uri=autoclass('android.net.Uri').parse(url.toString(QUrl.ComponentFormattingOption.FullyEncoded))
    documents=autoclass('android.provider.DocumentsContract')
    if not documents.isTreeUri(uri):raise DirectoryWriteError(WRITE_DENIED)
    intent=autoclass('android.content.Intent')
    flags=int(intent.FLAG_GRANT_READ_URI_PERMISSION)|int(intent.FLAG_GRANT_WRITE_URI_PERMISSION)
    resolver.takePersistableUriPermission(uri,flags)
    grants=resolver.getPersistedUriPermissions()
    for index in range(grants.size()):
        grant=grants.get(index)
        if grant.getUri().equals(uri) and grant.isReadPermission() and grant.isWritePermission():return
    raise DirectoryWriteError(WRITE_DENIED)


def validate_destination(destination,cancel_check=lambda:False):
    """One bounded write/delete probe; do not enumerate the selected folder."""
    root=destination_root(destination)
    if cancel_check():raise InterruptedError('已停止')
    retain_tree_permission(destination)
    if cancel_check():raise InterruptedError('已停止')
    if QUrl(destination).isLocalFile() and not QDir(root).exists():
        raise DirectoryWriteError(WRITE_DENIED)
    probe=QFile(QDir(root).filePath('pawchive-write-check-'+uuid.uuid4().hex+'.tmp'))
    created=False
    try:
        mode=QIODevice.OpenModeFlag.WriteOnly|QIODevice.OpenModeFlag.NewOnly
        if not probe.open(mode):raise DirectoryWriteError(WRITE_DENIED)
        created=True
        payload=b'Pawchive storage check\n'
        if probe.write(payload)!=len(payload) or not probe.flush():
            raise DirectoryWriteError(WRITE_DENIED)
        probe.close()
        if not probe.remove():raise DirectoryWriteError(WRITE_DENIED)
        created=False
        if cancel_check():raise InterruptedError('已停止')
        return root
    finally:
        if probe.isOpen():probe.close()
        if created:probe.remove()


def _qt_digest(filename,cancel_check):
    file=QFile(filename)
    if not file.open(QIODevice.OpenModeFlag.ReadOnly):raise DirectoryWriteError(WRITE_DENIED)
    digest=hashlib.sha256();size=0
    try:
        while not file.atEnd():
            if cancel_check():raise InterruptedError('已停止')
            payload=bytes(file.read(128*1024))
            if not payload and not file.atEnd():raise DirectoryWriteError(WRITE_DENIED)
            digest.update(payload);size+=len(payload)
        if file.error()!=QFile.FileError.NoError:raise DirectoryWriteError(WRITE_DENIED)
        return size,digest.hexdigest()
    finally:file.close()


def export_files(source,destination,progress=lambda *_:None,cancel_check=lambda:False,completed=None):
    """Export via Qt's URI engine; Path is used only for private staging files."""
    root=validate_destination(destination,cancel_check)
    source=Path(source)
    if not source.is_dir():raise DirectoryWriteError('下载暂存目录不存在，无法重试保存')
    completed=completed if completed is not None else {}
    files=[]
    for path in source.rglob('*'):
        if cancel_check():raise InterruptedError('已停止')
        if path.is_file() and not path.name.endswith('.part'):files.append(path)
    for index,src in enumerate(files,1):
        if cancel_check():raise InterruptedError('已停止')
        relative=src.relative_to(source)
        key=(root,relative.as_posix());record=completed.get(key)
        if record and QFileInfo(record['target']).exists():
            try:
                if _qt_digest(record['target'],cancel_check)==(record['size'],record['sha256']):
                    progress(index,len(files));continue
            except DirectoryWriteError:pass
        directory=root
        for component in relative.parts[:-1]:
            if cancel_check():raise InterruptedError('已停止')
            child=QDir(directory).filePath(component)
            if not QDir(child).exists() and not QDir(directory).mkdir(component):
                raise DirectoryWriteError(WRITE_DENIED)
            directory=child
        target=QDir(directory).filePath(relative.name)
        for number in range(2,10002):
            if cancel_check():raise InterruptedError('已停止')
            if not QFileInfo(target).exists():break
            target=QDir(directory).filePath(f'{relative.stem} ({number}){relative.suffix}')
        else:raise DirectoryWriteError(WRITE_DENIED)
        if not QFile.copy(str(src),target):raise DirectoryWriteError(WRITE_DENIED)
        size,digest=_qt_digest(str(src),cancel_check)
        if _qt_digest(target,cancel_check)!=(size,digest):raise DirectoryWriteError(WRITE_DENIED)
        completed[key]=dict(target=target,size=size,sha256=digest)
        progress(index,len(files))


def error_text(error):
    # Includes PyJNIus JavaException/SecurityException, missing bridge, provider
    # rejection and ordinary permission errors. Keep the UI useful and stable.
    if isinstance(error,InterruptedError):return '已停止'
    detail=str(error).replace('\n',' ')[:240]
    return WRITE_DENIED+('（'+detail+'）' if detail and detail!=WRITE_DENIED else '')
