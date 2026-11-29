"""Build-time coverage of the JNI lookup patch, including every call site."""
import importlib.util
from pathlib import Path
import tempfile
import unittest

ROOT=Path(__file__).resolve().parents[1]
spec=importlib.util.spec_from_file_location('qt_loader_patch',ROOT/'android/recipes/pyjnius/qt_classloader.py')
patcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(patcher)


class JniLoaderPatchTests(unittest.TestCase):
    def test_patch_covers_export_conversion_and_utility_contexts_and_is_idempotent(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_jni_patch_') as folder:
            root=Path(folder);directory=root/'jnius';directory.mkdir()
            (directory/'jnius.pyx').write_text('include "jnius_env.pxi"\n',encoding='utf-8')
            (directory/'jnius_export_class.pxi').write_text(
                'a = j_env[0].FindClass(j_env, <char *>name)\n',encoding='utf-8')
            (directory/'jnius_conversion.pxi').write_text(
                'b = env[0].FindClass(env,\n    b"java/lang/Object")\n',encoding='utf-8')
            (directory/'jnius_utils.pxi').write_text(
                'c = another[0].FindClass(another, name)\n',encoding='utf-8')
            self.assertEqual(patcher.patch_sources(root),3)
            for path in directory.iterdir():
                if path.name!='pawchive_qt_classloader.pxi':self.assertNotRegex(path.read_text(encoding='utf-8'),patcher.CALL)
            before={path.name:path.read_bytes() for path in directory.iterdir()}
            self.assertEqual(patcher.patch_sources(root),0)
            self.assertEqual(before,{path.name:path.read_bytes() for path in directory.iterdir()})
            helper=(directory/'pawchive_qt_classloader.pxi').read_text(encoding='utf-8')
            self.assertRegex(helper,patcher.CALL) # original JNI dispatch never recurses
            self.assertNotIn('pawchive_find_class(env,',helper)

    def test_unexpected_pinned_source_layout_fails_instead_of_partial_include(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_jni_layout_') as folder:
            root=Path(folder);directory=root/'jnius';directory.mkdir()
            source=directory/'jnius.pyx';source.write_text('unexpected includes\n',encoding='utf-8')
            with self.assertRaisesRegex(RuntimeError,'Unexpected PyJNIus includes'):patcher.patch_sources(root)
            self.assertEqual(source.read_text(encoding='utf-8'),'unexpected includes\n')
            self.assertFalse((directory/'pawchive_qt_classloader.pxi').exists())


if __name__=='__main__':unittest.main()
