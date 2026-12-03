"""Compiled-resource fixtures for Android release Qt library installation."""
import contextlib
import io
import json
from pathlib import Path
import struct
import tempfile
import unittest
import warnings
import zipfile

import check_android_qt_libraries as check


ABI = 'arm64-v8a'
ARRAYS = dict(qt_libs=[ABI+';Qt6Core_arm64-v8a'],
    load_local_libs=[ABI+';libpyside6.abi3.so', ABI+';libQtCore.abi3.so',
                     ABI+';libQtGui.abi3.so', ABI+';libQtWidgets.abi3.so'], bundled_libs=[])


def string_pool(values, utf8=True):
    def length(value):
        if utf8:
            return bytes([value]) if value < 128 else bytes([0x80 | value >> 8, value & 255])
        return struct.pack('<H', value) if value < 32768 else struct.pack('<HH', 0x8000 | value >> 16, value & 65535)
    body, offsets = bytearray(), []
    for value in values:
        offsets.append(len(body))
        units = len(value.encode('utf-16le')) // 2
        if utf8:
            encoded = value.encode('utf-8')
            body.extend(length(units)+length(len(encoded))+encoded+b'\0')
        else:
            body.extend(length(units)+value.encode('utf-16le')+b'\0\0')
    body.extend(bytes(-len(body) % 4))
    start = 28+len(offsets)*4
    return (struct.pack('<HHI5I', 1, 28, start+len(body), len(values), 0, 0x100 if utf8 else 0, start, 0)
            + b''.join(struct.pack('<I', offset) for offset in offsets)+body)


def resource_value(kind, value):
    return struct.pack('<HBBI', 8, 0, kind, value)


def type_chunk(identifier, entries, flags=0):
    header, width = 84, 2 if flags & 2 else 4
    start = (header+len(entries)*width+3)//4*4
    body, offsets = bytearray(), []
    for entry in entries:
        offsets.append(len(body))
        body.extend(entry)
    if flags & 1:
        table = b''.join(struct.pack('<HH', i*2, offset//4) for i, offset in enumerate(offsets))
    elif flags & 2:
        table = b''.join(struct.pack('<H', offset//4) for offset in offsets)
    else:
        table = b''.join(struct.pack('<I', offset) for offset in offsets)
    config = struct.pack('<I', 64)+bytes(60)
    return (struct.pack('<HHIBBHII', 0x201, header, start+len(body), identifier, flags, 0,
                        len(entries), start)+config+table+bytes(start-header-len(table))+body)


def resources(arrays=None, *, utf8=True, flags=0, unused=(), reference=False):
    arrays = ARRAYS if arrays is None else arrays
    all_values = list(dict.fromkeys([value for values in arrays.values() for value in values]+list(unused)))
    if reference and not all_values:
        raise ValueError('Need one library string for reference fixture')
    global_pool = string_pool(all_values, utf8)
    types = string_pool(['array', 'string'], utf8)
    keys = string_pool([*arrays, 'one_library'], utf8)
    complex_entries = []
    for index, (name, values) in enumerate(arrays.items()):
        entry = struct.pack('<HHIII', 16, 1, index, 0, len(values))
        for value in values:
            kind, raw = (1, 0x7f020000) if reference and value == all_values[0] else (3, all_values.index(value))
            entry += struct.pack('<I', 0x01000000)+resource_value(kind, raw)
        complex_entries.append(entry)
    array_chunk = type_chunk(1, complex_entries, flags)
    string_chunk = b''
    if reference:
        string_chunk = type_chunk(2, [struct.pack('<HHI', 8, 0, len(arrays))+resource_value(3, 0)])
    package_body = types+keys+array_chunk+string_chunk
    package = bytearray(288)
    struct.pack_into('<HHII', package, 0, 0x200, 288, 288+len(package_body), 0x7f)
    struct.pack_into('<I', package, 268, 288)
    struct.pack_into('<I', package, 276, 288+len(types))
    body = global_pool+bytes(package)+package_body
    return struct.pack('<HHII', 2, 12, 12+len(body), 1)+body


def libraries(arrays):
    result = set()
    for name, values in arrays.items():
        for value in values:
            if ';' not in value:
                continue  # Keep malformed resource entries for checker tests.
            abi, value = value.split(';', 1)
            for library in value.split(':') if name == 'load_local_libs' else [value]:
                filename = library if library.endswith('.so') else 'lib'+library+'.so'
                result.add(f'lib/{abi}/{filename}')
    return result


class ResourceTests(unittest.TestCase):
    def test_real_named_arrays_read_in_utf8_and_utf16(self):
        for utf8 in (True, False):
            with self.subTest(utf8=utf8):
                result = check.compiled_library_arrays(resources(utf8=utf8, unused=['未引用的文字 🐾']))
                self.assertEqual({row['name']:row['values'] for row in result}, ARRAYS)

    def test_sparse_and_offset16_resource_tables(self):
        for flags in (1, 2):
            with self.subTest(flags=flags):
                result = check.compiled_library_arrays(resources(flags=flags))
                self.assertEqual({row['name']:row['values'] for row in result}, ARRAYS)

    def test_library_array_string_reference_is_resolved(self):
        result = check.compiled_library_arrays(resources(reference=True))
        self.assertEqual(result[0]['values'], ARRAYS['qt_libs'])

    def test_extended_utf8_string_length_and_utf16_surrogates(self):
        values = ['x'*200, '绘画 🐾']
        for utf8 in (True, False):
            self.assertEqual(check._string_pool(string_pool(values, utf8)), values)

    def test_missing_arrays_and_plain_xml_are_rejected(self):
        with self.assertRaisesRegex(check.LibraryCheckError, 'Missing compiled Qt'):
            check.compiled_library_arrays(resources({'qt_libs': ARRAYS['qt_libs']}))
        with self.assertRaises(check.LibraryCheckError):
            check.compiled_library_arrays(b'<resources><array name="qt_libs"/></resources>')

    def test_truncated_resource_tables_are_rejected(self):
        data = resources()
        for cut in (0, 8, 24, len(data)-1):
            with self.subTest(cut=cut), self.assertRaises(check.LibraryCheckError):
                check.compiled_library_arrays(data[:cut])

    def test_pool_count_offset_and_terminator_bounds(self):
        good = string_pool(['QtCore'])
        for offset, value in ((8, 100001), (28, len(good)), (20, len(good)+1)):
            bad = bytearray(good);struct.pack_into('<I', bad, offset, value)
            with self.subTest(offset=offset), self.assertRaises(check.LibraryCheckError):
                check._string_pool(bytes(bad))
        bad = bytearray(good);bad[good.index(b'QtCore')+6] = 65
        with self.assertRaisesRegex(check.LibraryCheckError, 'unterminated'):
            check._string_pool(bytes(bad))


class PackageTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.apk = Path(self.temporary.name)/'app.apk'

    def package(self, arrays=None, *, missing=(), unused=(), raw_resources=None, duplicate=False):
        arrays = ARRAYS if arrays is None else arrays
        with warnings.catch_warnings(), zipfile.ZipFile(self.apk, 'w') as archive:
            warnings.simplefilter('ignore', UserWarning)
            archive.writestr('resources.arsc', raw_resources if raw_resources is not None else resources(arrays, unused=unused))
            for member in libraries(arrays)-set(missing):
                archive.writestr(member, b'ELF validation is handled by the existing package checker')
            if duplicate:
                archive.writestr('resources.arsc', resources(arrays))

    def test_valid_release_preload_files_close_over_real_array_values(self):
        self.package()
        report = check.inspect_apk(self.apk)
        self.assertTrue(report['ok'])
        self.assertEqual(report['checked_targets'], 5)
        self.assertTrue(all(target['release_installable'] for target in report['targets']))
        self.assertFalse(report['device_launch_tested'])

    def test_original_release_failure_reports_exactly_three_invalid_basenames(self):
        arrays = {**ARRAYS, 'load_local_libs':[ABI+';libpyside6.abi3.so',
            *[ABI+';'+name+'.abi3.so' for name in ('QtCore','QtGui','QtWidgets')]]}
        self.package(arrays)
        report = check.inspect_apk(self.apk)
        self.assertFalse(report['ok'])
        self.assertEqual(len(report['issues']), 3)
        self.assertEqual({issue['code'] for issue in report['issues']}, {'not_release_installable'})
        self.assertEqual({Path(issue['member']).name for issue in report['issues']},
                         {'QtCore.abi3.so','QtGui.abi3.so','QtWidgets.abi3.so'})

    def test_unreferenced_bad_name_in_string_pool_does_not_fail(self):
        self.package(unused=[ABI+';QtCore.abi3.so', ABI+';missing_bad.so'])
        self.assertTrue(check.inspect_apk(self.apk)['ok'])

    def test_missing_compiled_target_fails_even_with_unrelated_native_file(self):
        member = 'lib/'+ABI+'/libQtCore.abi3.so'
        self.package(missing=[member])
        report = check.inspect_apk(self.apk)
        self.assertEqual([(issue['code'], issue['member']) for issue in report['issues']],
                         [('missing_preload_library', member)])

    def test_other_abis_are_ignored_as_qt_loader_would(self):
        arrays = {**ARRAYS, 'qt_libs':[*ARRAYS['qt_libs'], 'armeabi-v7a;Qt6Core_armeabi-v7a']}
        self.package(arrays, missing=['lib/armeabi-v7a/libQt6Core_armeabi-v7a.so'])
        self.assertTrue(check.inspect_apk(self.apk)['ok'])

    def test_colon_separated_local_libraries_and_so_runtime_names(self):
        arrays = {**ARRAYS, 'qt_libs':[ABI+';libQt6Core_arm64-v8a.so'],
                  'load_local_libs':[ABI+';libpyside6.abi3.so:libQtCore.abi3.so']}
        self.package(arrays)
        report = check.inspect_apk(self.apk)
        self.assertTrue(report['ok']);self.assertEqual(report['checked_targets'], 3)

    def test_path_escape_is_not_a_valid_native_basename(self):
        arrays = {**ARRAYS, 'load_local_libs':[ABI+';lib../outside.so']}
        self.package(arrays)
        report = check.inspect_apk(self.apk)
        self.assertEqual(report['issues'][0]['code'], 'not_release_installable')

    def test_duplicate_and_corrupt_archives_are_rejected(self):
        self.package(duplicate=True)
        with self.assertRaisesRegex(check.LibraryCheckError, 'duplicated'):
            check.inspect_apk(self.apk)
        self.apk.write_bytes(b'not a ZIP')
        with self.assertRaises(check.LibraryCheckError):
            check.inspect_apk(self.apk)

    def test_malformed_prefixed_entry_and_missing_abi_runtime_fail(self):
        for arrays in ({**ARRAYS, 'qt_libs':['no ABI prefix']},
                       {**ARRAYS, 'qt_libs':['x86_64;Qt6Core_x86_64']}):
            with self.subTest(arrays=arrays):
                self.package(arrays)
                with self.assertRaises(check.LibraryCheckError):
                    check.inspect_apk(self.apk)

    def test_cli_writes_failure_report_and_returns_nonzero(self):
        arrays = {**ARRAYS, 'load_local_libs':[ABI+';QtCore.abi3.so']}
        self.package(arrays)
        output = self.apk.with_suffix('.json')
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(check.main(['--apk', str(self.apk), '--output', str(output)]), 1)
        self.assertFalse(json.loads(output.read_text())['ok'])


if __name__ == '__main__':
    unittest.main()
