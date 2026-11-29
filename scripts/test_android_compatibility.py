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
            (stubs/'libc.so').touch()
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


if __name__=='__main__':unittest.main()
