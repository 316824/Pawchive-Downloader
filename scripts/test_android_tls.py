"""Offline APK fixtures verify packaged trust, not the host's root store."""
import contextlib
import io
import json
from pathlib import Path
import ssl
import struct
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import warnings
import zipfile

import check_android_tls as check


# A public, generated test CA. No private key or real server trust is shipped.
CA = b'''-----BEGIN CERTIFICATE-----
MIIBdTCCARqgAwIBAgIBATAKBggqhkjOPQQDAjAxMS8wLQYDVQQDDCZBUEsgZ3Vh
cmQgdGVzdCBDQSwgbm90IGZvciBuZXR3b3JrIHVzZTAeFw0yMDAxMDEwMDAwMDBa
Fw00MDAxMDEwMDAwMDBaMDExLzAtBgNVBAMMJkFQSyBndWFyZCB0ZXN0IENBLCBu
b3QgZm9yIG5ldHdvcmsgdXNlMFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAErInJ
C+dcvHOVdH+bvro1coxV/iQgc+iqxYnWU18q+wjn8juIB55sYLuuU7RtfBUxvSVx
2aeVkiVZVbiJB5iUxaMjMCEwDwYDVR0TAQH/BAUwAwEB/zAOBgNVHQ8BAf8EBAMC
AYYwCgYIKoZIzj0EAwIDSQAwRgIhAJMrXecREFBonpwnfKEMRiQuyEvHnPEq71ql
4tZhtAmUAiEAh/2e2cke1Xg84JK+9ntbON8ehPIcvuA/XSX36QG3z74=
-----END CERTIFICATE-----
'''
CERTIFI = {
    'site-packages/certifi/__init__.py': b'from .core import where\n',
    'site-packages/certifi/core.py': b'def where(): return "cacert.pem"\n',
    'site-packages/certifi/cacert.pem': CA,
}
PRIVATE = {
    'main.py': b'from mobile_https import urlopen\n',
    'mobile_https.py': b'import ssl\ndef urlopen(request, **kwargs): pass\n',
}
# Emitted by the project's target CPython 3.14 compiler for a harmless module.
# This is data only; guard/tests never unmarshal or execute APK bytecode.
PYC = bytes.fromhex(
    '2b0e0d0a000000000000000005000000630000000000000000000000000100000000000000'
    'f30600000080005200230029014ea9007201000000f300000000da0f636572746966692f636f'
    '72652e7079da083c6d6f64756c653e7204000000010000007308000000f003010101d90004'
    '7202000000')


def tar_bytes(entries, *, gzip=False):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode='w:gz' if gzip else 'w') as tar:
        for entry in entries:
            name, data, *link = entry
            info = tarfile.TarInfo(name)
            if link:
                info.type = tarfile.SYMTYPE
                info.linkname = link[0]
            else:
                info.size = len(data)
            tar.addfile(info, io.BytesIO(data) if not link else None)
    return stream.getvalue()


class AndroidTlsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='pawchive_apk_tls_')
        self.root = Path(self.temp.name)
        self.apk = self.root/'test.apk'

    def tearDown(self):
        self.temp.cleanup()

    def package(self, *, certifi=None, private=None, prefix='_python_bundle/',
                bundle_entries=None, private_entries=None, gzip=False,
                omit=(), duplicate=False, extra=(), raw_bundle=None):
        certifi = CERTIFI if certifi is None else certifi
        private = PRIVATE if private is None else private
        bundled = ([(prefix+name, data) for name, data in certifi.items()]
                   if bundle_entries is None else bundle_entries)
        app = list(private.items()) if private_entries is None else private_entries
        payloads = {'lib/arm64-v8a/libpybundle.so': raw_bundle if raw_bundle is not None else tar_bytes(bundled, gzip=gzip),
                    'assets/private.tar': tar_bytes(app, gzip=gzip)}
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with zipfile.ZipFile(self.apk, 'w', zipfile.ZIP_DEFLATED) as archive:
                for name, data in payloads.items():
                    if name not in omit:
                        archive.writestr(name, data)
                if duplicate:
                    archive.writestr('assets/private.tar', payloads['assets/private.tar'])
                for name, data in extra:
                    # Preserve raw ZIP names even on Windows, where ZipInfo's
                    # constructor normally rewrites backslashes as slashes.
                    info = zipfile.ZipInfo('placeholder')
                    info.filename = info.orig_filename = name
                    archive.writestr(info, data)
        return self.apk

    def test_trusted_ca_and_wrapper_are_read_from_actual_apk_resources(self):
        report = check.inspect_apk(self.package())
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['ca_certificates'], 1)
        self.assertEqual(report['ca_bundle_bytes'], len(CA))
        self.assertTrue(report['helper_source_packaged'])
        self.assertTrue(report['wrapped_main_import'])
        self.assertFalse(report['device_launch_tested'])
        self.assertFalse(report['network_tested'])

    def test_bundle_prefixes_and_compressed_tar_are_supported(self):
        for prefix in ('', '_python_bundle/', '_python_bundle__arm64-v8a/'):
            for compressed in (False, True):
                with self.subTest(prefix=prefix, compressed=compressed):
                    self.assertTrue(check.inspect_apk(self.package(prefix=prefix, gzip=compressed))['ok'])

    def test_p4a_sourceless_bytecode_modules_are_accepted_on_other_host_versions(self):
        certifi = {name+'c': PYC for name in check.CERTIFI_MEMBERS[:2]}
        certifi['site-packages/certifi/cacert.pem'] = CA
        report = check.inspect_apk(self.package(certifi=certifi))
        self.assertTrue(report['ok'], report)
        self.assertEqual(report['certifi_module_files']['site-packages/certifi/core.py'],
                         ['site-packages/certifi/core.pyc'])
        self.assertEqual(check.CPYTHON_314_MAGIC, bytes.fromhex('2b0e0d0a'))

    def test_valid_bytecode_header_modes_and_source_coexistence_are_supported(self):
        for flags in (0, 1, 3):
            bytecode = bytearray(PYC)
            struct.pack_into('<I', bytecode, 4, flags)
            certifi = {**CERTIFI, 'site-packages/certifi/core.pyc': bytes(bytecode)}
            with self.subTest(flags=flags):
                self.assertTrue(check.inspect_apk(self.package(certifi=certifi))['ok'])

    def test_empty_and_missing_bytecode_never_replace_a_required_module(self):
        certifi = {'site-packages/certifi/__init__.pyc': PYC,
                   'site-packages/certifi/cacert.pem': CA}
        self.assertFalse(check.inspect_apk(self.package(certifi=certifi))['ok'])
        certifi['site-packages/certifi/core.pyc'] = b''
        self.assertFalse(check.inspect_apk(self.package(certifi=certifi))['ok'])

    def test_invalid_bytecode_header_code_tag_and_lengths_fail_closed(self):
        invalid = [PYC[:16], b'bad!'+PYC[4:], PYC[:16]+b'x'*50]
        for position, format, value in ((4, '<I', 2), (4, '<I', 4), (4, '<I', 0xffffffff),
                                        (16, '<B', ord('N')), (17, '<i', -1),
                                        (37, '<B', ord('N')), (38, '<i', -1),
                                        (38, '<i', 5), (38, '<i', len(PYC))):
            changed = bytearray(PYC)
            struct.pack_into(format, changed, position, value)
            invalid.append(bytes(changed))
        for bytecode in invalid:
            certifi = {'site-packages/certifi/__init__.pyc': PYC,
                       'site-packages/certifi/core.pyc': bytecode,
                       'site-packages/certifi/cacert.pem': CA}
            with self.subTest(bytecode=bytecode[:42]), self.assertRaises(check.TlsCheckError):
                check.inspect_apk(self.package(certifi=certifi))

    def test_bytecode_cannot_replace_the_actual_ca_pem(self):
        certifi = {name+'c': PYC for name in check.CERTIFI_MEMBERS}
        report = check.inspect_apk(self.package(certifi=certifi))
        self.assertFalse(report['ok'])
        self.assertFalse(report['certifi_modules']['site-packages/certifi/cacert.pem'])

    def test_missing_or_empty_each_certifi_resource_fails(self):
        for name in CERTIFI:
            for empty in (False, True):
                with self.subTest(name=name, empty=empty):
                    contents = dict(CERTIFI)
                    if empty:
                        contents[name] = b''
                    else:
                        contents.pop(name)
                    report = check.inspect_apk(self.package(certifi=contents))
                    self.assertFalse(report['ok'])
                    self.assertTrue(any(error['member'] == name for error in report['errors']))

    def test_missing_application_sources_and_stdlib_import_fail(self):
        for private in ({'main.py': PRIVATE['main.py']},
                        {'mobile_https.py': PRIVATE['mobile_https.py']},
                        {**PRIVATE, 'main.py': b'from urllib.request import urlopen\n'},
                        {**PRIVATE, 'main.py': b'# from mobile_https import urlopen\n'},
                        {**PRIVATE, 'main.py': b'if False:\n from mobile_https import urlopen\n'}):
            with self.subTest(private=private):
                self.assertFalse(check.inspect_apk(self.package(private=private))['ok'])

    def test_main_wrapper_cannot_be_overwritten_by_another_global_binding(self):
        for overwrite in (b'from urllib.request import urlopen\n', b'urlopen = other\n',
                          b'urlopen: object = other\n', b'urlopen += other\n',
                          b'def urlopen(request): pass\n', b'import urllib as urlopen\n',
                          b'from other import open as urlopen\n', b'urlopen, unused = pair\n'):
            with self.subTest(overwrite=overwrite):
                private = {**PRIVATE, 'main.py': PRIVATE['main.py']+overwrite}
                self.assertFalse(check.inspect_apk(self.package(private=private))['ok'])

    def test_unrelated_import_alias_does_not_shadow_wrapper(self):
        private = {**PRIVATE, 'main.py': b'from urllib.request import urlopen as stdlib_open\n'+PRIVATE['main.py']}
        self.assertTrue(check.inspect_apk(self.package(private=private))['ok'])

    def test_invalid_pem_and_non_ascii_ca_fail_without_host_root_fallback(self):
        for data in (b'not a PEM certificate', b'-----BEGIN CERTIFICATE-----\nwrong\n-----END CERTIFICATE-----', b'\xff'):
            with self.subTest(data=data):
                report = check.inspect_apk(self.package(certifi={**CERTIFI, 'site-packages/certifi/cacert.pem': data}))
                self.assertFalse(report['ok'])
                self.assertEqual(report['ca_certificates'], 0)
                self.assertTrue(any(error['code'] == 'invalid_ca_bundle' for error in report['errors']))

    def test_ca_context_must_remain_verified_and_have_actual_ca_roots(self):
        class BadContext:
            verify_mode = ssl.CERT_NONE
            check_hostname = False
            def cert_store_stats(self): return {'x509_ca': 0}
        self.package()
        with patch.object(check.ssl, 'create_default_context', return_value=BadContext()):
            self.assertFalse(check.inspect_apk(self.apk)['ok'])

    def test_empty_bundle_and_missing_container_fail(self):
        for missing in ('lib/arm64-v8a/libpybundle.so', 'assets/private.tar'):
            with self.subTest(missing=missing), self.assertRaises(check.TlsCheckError):
                check.inspect_apk(self.package(omit=(missing,)))
        self.assertFalse(check.inspect_apk(self.package(certifi={}))['ok'])
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.package(raw_bundle=b''))

    def test_unsafe_zip_and_tar_paths_are_rejected_without_extraction(self):
        for path in ('../outside', '/outside', 'C:/outside', 'folder\\outside'):
            with self.subTest(path=path, kind='zip'), self.assertRaises(check.TlsCheckError):
                check.inspect_apk(self.package(extra=((path, b'x'),)))
            with self.subTest(path=path, kind='tar'), self.assertRaises(check.TlsCheckError):
                check.inspect_apk(self.package(bundle_entries=[(path, b'x')]))
        self.assertFalse((self.root/'outside').exists())

    def test_duplicate_zip_and_normalized_tar_names_fail(self):
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.package(duplicate=True))
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.package(private_entries=[('main.py', PRIVATE['main.py']), ('./main.py', PRIVATE['main.py'])]))
        items = [('_python_bundle/'+name, data) for name, data in CERTIFI.items()]
        items.append(('site-packages/certifi/core.py', b'pass\n'))
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.package(bundle_entries=items))

    def test_required_resource_cannot_be_a_link(self):
        entries = [('main.py', PRIVATE['main.py']), ('mobile_https.py', b'', 'main.py')]
        with self.assertRaisesRegex(check.TlsCheckError, 'regular file'):
            check.inspect_apk(self.package(private_entries=entries))
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.package(private_entries=[('unused', b'', '../outside')]))

    def test_invalid_sources_and_corrupt_archives_fail(self):
        for private in ({**PRIVATE, 'main.py': b'if:\n'},
                        {**PRIVATE, 'mobile_https.py': b'def:\n'}):
            with self.subTest(private=private), self.assertRaises(check.TlsCheckError):
                check.inspect_apk(self.package(private=private))
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.package(raw_bundle=b'not a tar archive'))
        self.apk.write_bytes(b'not an apk')
        with self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.apk)

    def test_source_and_archive_size_bounds_fail_closed(self):
        self.package(private={**PRIVATE, 'mobile_https.py': b'x'*4096})
        with patch.object(check, 'MAX_SOURCE_BYTES', 2048), self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.apk)
        self.package()
        with patch.object(check, 'MAX_BUNDLE_BYTES', 128), self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.apk)
        with patch.object(check, 'MAX_TAR_ENTRIES', 1), self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.apk)
        with patch.object(check, 'MAX_ZIP_ENTRIES', 1), self.assertRaises(check.TlsCheckError):
            check.inspect_apk(self.apk)

    def test_cli_writes_failure_and_success_reports(self):
        output = self.root/'report.json'
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.main(['--apk', str(self.package()), '--output', str(output)]), 0)
        self.assertTrue(json.loads(output.read_text(encoding='utf-8'))['ok'])
        self.apk.write_bytes(b'bad')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.main(['--apk', str(self.apk), '--output', str(output)]), 1)
        report = json.loads(output.read_text(encoding='utf-8'))
        self.assertFalse(report['ok'])
        self.assertTrue(report['errors'])
        self.assertFalse(report['device_launch_tested'])


if __name__ == '__main__':
    unittest.main()
