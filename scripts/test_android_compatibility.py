"""API checks must reject newer required native symbols and retain weak imports."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from check_android_compatibility import check_native_api,dynamic_symbols
from check_android_package import PackageError


class NativeApiTests(unittest.TestCase):
    def test_native_symbol_versions_default_exports_and_weak_imports(self):
        imports,exports=dynamic_symbols('''
Symbol table '.dynsym' contains 8 entries:
Num: Value Size Type Bind Vis Ndx Name
1: 0000 0 FUNC GLOBAL DEFAULT UND newer_call@LIBC_U (2)
2: 0000 0 FUNC WEAK DEFAULT UND optional_newer_call@LIBC_U (2)
3: 0001 8 FUNC GLOBAL DEFAULT 12 stable_call@@LIBC
4: 0001 8 FUNC GLOBAL HIDDEN 12 hidden_call
5: 0001 8 FUNC LOCAL DEFAULT 12 local_call
6: 0001 8 FUNC GLOBAL DEFAULT 12 legacy_call@LIBC_OLD
''')
        self.assertEqual(imports,{('newer_call','LIBC_U')})
        self.assertEqual(exports,{('stable_call','LIBC'),('stable_call',''),('legacy_call','LIBC_OLD')})

    def test_api_31_stubs_decide_compatibility_not_build_time_api_label(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);ndk=root/'ndk'
            bin_dir=ndk/'toolchains/llvm/prebuilt/linux-x86_64/bin';bin_dir.mkdir(parents=True)
            (bin_dir/'llvm-readelf').touch()
            stubs=bin_dir.parent/'sysroot/usr/lib/aarch64-linux-android/31';stubs.mkdir(parents=True)
            (stubs/'libc.so').write_bytes(b'\x7fELF')
            def inspect(tool,path):
                if path.name=='libc.so':return set(),{('old_call','LIBC'),('old_call','')}
                return {('old_call','LIBC')},{('app_call','')}
            with patch('check_android_compatibility.check_apk') as manifest,patch(
                    'check_android_compatibility._read_symbols',side_effect=inspect),patch(
                    'check_android_compatibility._apk_native_files',return_value=[('lib/app.so',root/'app.so')]):
                report=check_native_api(root/'app.apk',ndk)
                manifest.assert_called_once_with(root/'app.apk',expected_min_sdk=31)
                self.assertEqual(report['unresolved_required_symbols'],0)
                self.assertFalse(report['device_launch_tested'])
            def too_new(tool,path):
                if path.name=='libc.so':return set(),{('old_call','LIBC')}
                return {('newer_call','LIBC_U')},set()
            with patch('check_android_compatibility.check_apk'),patch(
                    'check_android_compatibility._read_symbols',side_effect=too_new),patch(
                    'check_android_compatibility._apk_native_files',return_value=[('lib/app.so',root/'app.so')]):
                with self.assertRaisesRegex(PackageError,'unavailable on Android API 31.*newer_call'):
                    check_native_api(root/'app.apk',ndk)

            # An old default-version export does not satisfy a newer required
            # GNU symbol version merely because its base name is the same.
            def incompatible_version(tool,path):
                if path.name=='libc.so':return set(),{('same_name','LIBC'),('same_name','')}
                return {('same_name','LIBC_U')},set()
            with patch('check_android_compatibility.check_apk'),patch(
                    'check_android_compatibility._read_symbols',side_effect=incompatible_version),patch(
                    'check_android_compatibility._apk_native_files',return_value=[('lib/app.so',root/'app.so')]):
                with self.assertRaisesRegex(PackageError,'same_name@LIBC_U'):
                    check_native_api(root/'app.apk',ndk)

    def test_ndk_cxx_linker_script_uses_actual_packaged_runtime_and_keeps_api_floor(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);ndk=root/'ndk'
            bin_dir=ndk/'toolchains/llvm/prebuilt/linux-x86_64/bin';bin_dir.mkdir(parents=True)
            (bin_dir/'llvm-readelf').touch()
            stubs=bin_dir.parent/'sysroot/usr/lib/aarch64-linux-android/31';stubs.mkdir(parents=True)
            (stubs/'libc.so').write_bytes(b'\x7fELF')
            script=stubs/'libc++.so'
            script.write_text('/* Android NDK shared libc++ linker script */\nINPUT(-lc++_shared)\n',encoding='ascii')
            # The static archive alias is not a loadable system .so and must
            # not add an unrelated/newer C++ implementation to system exports.
            (stubs/'libc++_static.a').write_text('INPUT(-lc++_static -lc++abi -lunwind)',encoding='ascii')
            native=[('lib/arm64-v8a/libapp.so',root/'app.so'),
                    ('lib/arm64-v8a/libc++_shared.so',root/'packaged-cxx.so')]
            calls=[]
            def inspect(tool,path):
                calls.append(path)
                if path.name=='libc.so':return set(),{('old_call','LIBC')}
                if path.name=='packaged-cxx.so':return {('old_call','LIBC')},{('cxx_call','')}
                return {('cxx_call','')},set()
            with patch('check_android_compatibility.check_apk'),patch(
                    'check_android_compatibility._read_symbols',side_effect=inspect),patch(
                    'check_android_compatibility._apk_native_files',return_value=native):
                report=check_native_api(root/'app.apk',ndk)
            self.assertEqual(report['system_stub_libraries'],1)
            self.assertEqual(report['ndk_shared_runtime_aliases'],{'libc++.so':'libc++_shared.so'})
            self.assertNotIn(script,calls)
            self.assertNotIn(stubs/'libc++_static.a',calls)
            self.assertIn(root/'packaged-cxx.so',calls)
            # Missing the actual runtime must fail even if another library
            # happens to export the same C++ symbol.
            with patch('check_android_compatibility.check_apk'),patch(
                    'check_android_compatibility._read_symbols',side_effect=inspect),patch(
                    'check_android_compatibility._apk_native_files',return_value=native[:1]):
                with self.assertRaisesRegex(PackageError,r'requires packaged runtime: libc\+\+_shared.so'):
                    check_native_api(root/'app.apk',ndk)
            def too_new(tool,path):
                imports,exports=inspect(tool,path)
                if path.name=='packaged-cxx.so':imports={('newer_call','LIBC_U')}
                return imports,exports
            with patch('check_android_compatibility.check_apk'),patch(
                    'check_android_compatibility._read_symbols',side_effect=too_new),patch(
                    'check_android_compatibility._apk_native_files',return_value=native):
                with self.assertRaisesRegex(PackageError,'unavailable on Android API 31.*newer_call'):
                    check_native_api(root/'app.apk',ndk)
            # No blanket exception for script-looking or corrupt .so files.
            for name,text in (('libunknown.so','INPUT(-lc++_shared)'),('libc++.so','INPUT(-lnewer_runtime)'),
                              ('libc++.so','not an ELF library or linker script')):
                with self.subTest(name=name,text=text):
                    bad=stubs/name;bad.write_text(text,encoding='ascii')
                    with patch('check_android_compatibility.check_apk'),patch(
                            'check_android_compatibility._read_symbols',side_effect=inspect),patch(
                            'check_android_compatibility._apk_native_files',return_value=native):
                        with self.assertRaisesRegex(PackageError,'unrecognized non-ELF'):
                            check_native_api(root/'app.apk',ndk)
                    if bad!=script:bad.unlink()

if __name__=='__main__':unittest.main()
