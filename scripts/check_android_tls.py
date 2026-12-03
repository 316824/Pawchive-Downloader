"""Inspect the actual APK's Python HTTPS trust resources, without extracting it.

Architecture and native-library checks do not establish that Python has a CA
store. Verify the certifi data actually shipped in libpybundle.so and the app's
source-level HTTPS wrapper entry point. This is not a device/network test.
"""
from __future__ import annotations

import argparse
import ast
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import ssl
import struct
import tarfile
import zipfile


MAX_ZIP_ENTRIES = 20000
MAX_TAR_ENTRIES = 20000
MAX_BUNDLE_BYTES = 512 * 1024 * 1024
MAX_PRIVATE_BYTES = 64 * 1024 * 1024
MAX_SOURCE_BYTES = 2 * 1024 * 1024
CERTIFI_MEMBERS = ('site-packages/certifi/__init__.py',
                   'site-packages/certifi/core.py',
                   'site-packages/certifi/cacert.pem')
# The pinned p4a distribution embeds CPython 3.14. The Linux CI host runs
# Python 3.12, so host importlib.util.MAGIC_NUMBER is not a valid comparison.
CPYTHON_314_MAGIC = b'\x2b\x0e\x0d\x0a'
CERTIFI_BYTECODE = tuple(name+'c' for name in CERTIFI_MEMBERS[:2])


class TlsCheckError(ValueError):
    pass


def _normal_name(name):
    path = PurePosixPath(name)
    if (not name or '\\' in name or '\x00' in name or path.is_absolute()
            or re.match(r'^[A-Za-z]:', name)
            or '..' in path.parts):
        raise TlsCheckError('Unsafe archive member path')
    return path.as_posix()


def _read_tar(archive, member, targets, *, abi, limit, bundle=False):
    info = archive.getinfo(member)
    if not 0 < info.file_size <= limit:
        raise TlsCheckError(member+': empty or excessive Python resource archive')
    found, seen = {}, set()
    total = 0
    try:
        with archive.open(info) as stream, tarfile.open(fileobj=stream, mode='r|*') as source:
            for index, entry in enumerate(source):
                if index >= MAX_TAR_ENTRIES:
                    raise TlsCheckError(member+': too many resource entries')
                name = _normal_name(entry.name)
                if bundle:
                    parts = PurePosixPath(name).parts
                    if parts and parts[0] in ('_python_bundle', '_python_bundle__'+abi):
                        name = PurePosixPath(*parts[1:]).as_posix()
                if name in seen:
                    raise TlsCheckError(member+': duplicate normalized resource entry '+name)
                seen.add(name)
                if entry.size < 0:
                    raise TlsCheckError(member+': negative resource size')
                total += entry.size
                if total > limit:
                    raise TlsCheckError(member+': expanded resource size exceeds limit')
                if entry.issym() or entry.islnk():
                    _normal_name(entry.linkname)
                if name not in targets:
                    continue
                if not entry.isfile():
                    raise TlsCheckError(member+': required resource is not a regular file '+name)
                if entry.size > MAX_SOURCE_BYTES:
                    raise TlsCheckError(member+': required resource is too large '+name)
                handle = source.extractfile(entry)
                if handle is None:
                    raise TlsCheckError(member+': required resource is unreadable '+name)
                data = handle.read(MAX_SOURCE_BYTES+1)
                if len(data) != entry.size:
                    raise TlsCheckError(member+': truncated required resource '+name)
                found[name] = data
    except (tarfile.TarError, OSError, EOFError) as error:
        raise TlsCheckError(member+': invalid Python resource archive') from error
    return found


def _source_tree(data, filename):
    if not data:
        raise TlsCheckError(filename+': empty Python source')
    try:
        return ast.parse(data, filename=filename)
    except (SyntaxError, UnicodeError, ValueError) as error:
        raise TlsCheckError(filename+': invalid Python source') from error


def _check_bytecode(data, filename):
    """Check the target pyc's envelope without unmarshalling or executing it.

    p4a compiles third-party packages into legacy, sourceless .pyc files. A
    structural check is sufficient here: the compiler and runtime tests check
    module behavior; this guard establishes the expected importable packaging
    form without loading untrusted APK code into the checker process.
    """
    if len(data) < 48 or data[:4] != CPYTHON_314_MAGIC:
        raise TlsCheckError(filename+': missing or incompatible CPython 3.14 bytecode header')
    flags = struct.unpack_from('<I', data, 4)[0]
    if flags not in (0, 1, 3):
        raise TlsCheckError(filename+': invalid PEP 552 bytecode flags')
    # A marshalled 3.14 code record starts with its code tag, five integer
    # fields, then its bytecode bytes. Inspect only these bounded fields; never
    # use marshal.loads, import the module, or execute its code object.
    if data[16] & 0x7f != ord('c'):
        raise TlsCheckError(filename+': bytecode does not contain a code record')
    if any(value < 0 for value in struct.unpack_from('<5i', data, 17)):
        raise TlsCheckError(filename+': invalid code-record counts')
    size = struct.unpack_from('<i', data, 38)[0]
    if data[37] & 0x7f != ord('s') or size < 0 or size % 2 or 42+size > len(data)-3:
        raise TlsCheckError(filename+': invalid or truncated bytecode data')


def _main_uses_wrapper(data):
    tree = _source_tree(data, 'main.py')
    imports = []
    for node in tree.body:
        if isinstance(node, ast.ImportFrom):
            for alias in node.names:
                if (alias.asname or alias.name) == 'urlopen':
                    imports.append(node.level == 0 and node.module == 'mobile_https'
                                   and alias.name == 'urlopen')
        elif isinstance(node, ast.Import):
            if any((alias.asname or alias.name.split('.')[0]) == 'urlopen' for alias in node.names):
                return False
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name == 'urlopen':
            return False
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(item, ast.Name) and item.id == 'urlopen'
                   for target in targets for item in ast.walk(target)):
                return False
    return imports == [True]


def inspect_apk(path, abi='arm64-v8a'):
    """Check the packaged sources and CA bytes, never the host's certifi copy."""
    if not re.fullmatch(r'[A-Za-z0-9_-]+', abi):
        raise TlsCheckError('Invalid Android ABI name')
    errors = []
    report = dict(ok=False, abi=abi, errors=errors, device_launch_tested=False,
                  network_tested=False, ca_certificates=0)
    try:
        with zipfile.ZipFile(path) as archive:
            members = archive.namelist()
            if len(members) > MAX_ZIP_ENTRIES:
                raise TlsCheckError('Too many APK archive entries')
            # ZipInfo.filename normalizes backslashes on Windows. Validate the
            # original central-directory names before considering lookups.
            normal = [_normal_name(info.orig_filename) for info in archive.infolist()]
            if len(normal) != len(set(normal)):
                raise TlsCheckError('Duplicate normalized APK archive entry')
            bundle_member = 'lib/'+abi+'/libpybundle.so'
            if bundle_member not in members:
                raise TlsCheckError('APK is missing the Python resource bundle')
            if 'assets/private.tar' not in members:
                raise TlsCheckError('APK is missing the application resource archive')
            bundled = _read_tar(archive, bundle_member, set(CERTIFI_MEMBERS+CERTIFI_BYTECODE), abi=abi,
                                limit=MAX_BUNDLE_BYTES, bundle=True)
            private = _read_tar(archive, 'assets/private.tar', {'main.py', 'mobile_https.py'},
                                abi=abi, limit=MAX_PRIVATE_BYTES)
        report['certifi_modules'] = {}
        report['certifi_module_files'] = {}
        for name in CERTIFI_MEMBERS[:2]:
            # Both ordinary .py and p4a's sourceless .pyc are valid package
            # forms. If supplied, each nonempty form is checked separately.
            choices = [variant for variant in (name, name+'c') if bundled.get(variant)]
            report['certifi_modules'][name] = bool(choices)
            report['certifi_module_files'][name] = choices
            if not choices:
                errors.append(dict(code='missing_certifi_resource', member=name,
                                   message='Required certifi module source or bytecode is missing or empty'))
            for variant in choices:
                if variant.endswith('.pyc'):
                    _check_bytecode(bundled[variant], variant)
                else:
                    _source_tree(bundled[variant], variant)
        ca = bundled.get(CERTIFI_MEMBERS[2])
        report['certifi_modules'][CERTIFI_MEMBERS[2]] = bool(ca)
        if not ca:
            errors.append(dict(code='missing_certifi_resource', member=CERTIFI_MEMBERS[2],
                               message='Required certifi CA bundle is missing or empty'))
        if ca:
            try:
                pem = ca.decode('ascii')
                # No host default roots are loaded when cadata is supplied.
                context = ssl.create_default_context(cadata=pem)
                stats = context.cert_store_stats()
                if (context.verify_mode != ssl.CERT_REQUIRED or not context.check_hostname
                        or stats.get('x509_ca', 0) < 1):
                    raise ValueError('No usable CA roots in packaged trust store')
                report.update(ca_certificates=stats['x509_ca'], ca_bundle_bytes=len(ca),
                              ca_bundle_sha256=hashlib.sha256(ca).hexdigest())
            except (ssl.SSLError, UnicodeError, ValueError) as error:
                errors.append(dict(code='invalid_ca_bundle', member=CERTIFI_MEMBERS[2],
                                   message='Packaged CA bundle cannot establish verified TLS: '+str(error)))
        report['helper_source_packaged'] = bool(private.get('mobile_https.py'))
        if not private.get('mobile_https.py'):
            errors.append(dict(code='missing_https_wrapper', member='mobile_https.py',
                               message='Application HTTPS wrapper is missing or empty'))
        else:
            _source_tree(private['mobile_https.py'], 'mobile_https.py')
        report['wrapped_main_import'] = bool(private.get('main.py') and _main_uses_wrapper(private['main.py']))
        if not report['wrapped_main_import']:
            errors.append(dict(code='unverified_main_entry', member='main.py',
                               message='Application must import urlopen from mobile_https without overwriting it'))
        report['ok'] = not errors
        return report
    except (zipfile.BadZipFile, KeyError, RuntimeError) as error:
        raise TlsCheckError('Cannot inspect APK TLS resources: '+str(error)) from error


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk', type=Path, required=True)
    parser.add_argument('--abi', default='arm64-v8a')
    parser.add_argument('--output', type=Path)
    args = parser.parse_args(argv)
    try:
        report = inspect_apk(args.apk, args.abi)
    except (TlsCheckError, OSError, ValueError) as error:
        report = dict(ok=False, errors=[dict(code='invalid_apk_resources', message=str(error))],
                      device_launch_tested=False, network_tested=False)
    if args.output:
        args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+'\n', encoding='utf-8')
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
