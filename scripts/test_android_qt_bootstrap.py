"""Qt callback patch/hook and actual compiled-DEX forwarding regressions."""
import configparser
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import xml.etree.ElementTree as ET
import zipfile

import patch_android_qt_bootstrap as patcher
import check_android_qt_callbacks as checker

SOURCE='''package org.kivy.android;
import android.content.Intent;
import org.qtproject.qt.android.bindings.QtActivity;
import java.util.ArrayList;
import java.util.List;
public class PythonActivity extends QtActivity {
    public interface ActivityResultListener {
        void onActivityResult(int requestCode, int resultCode, Intent data);
    }
    private List<ActivityResultListener> activityResultListeners = null;
    public void addLegacy() {
        activityResultListeners = new ArrayList<ActivityResultListener>();
        activityResultListeners.add((requestCode, resultCode, intent) -> events.append("L"));
    }
    public void dispatch(int resultCode, Intent intent) { onActivityResult(1305, resultCode, intent); }
    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent intent) {
        if (this.activityResultListeners == null) return;
        this.onResume();
        synchronized (this.activityResultListeners) {
            for (ActivityResultListener listener : this.activityResultListeners)
                listener.onActivityResult(requestCode, resultCode, intent);
        }
    }
}
'''

LIBRARIES='''<?xml version="1.0" encoding="utf-8"?>
<resources>
    <!-- Keep the native Qt preloads in their existing order. -->
    <array name="qt_libs"><item>arm64-v8a;c++_shared</item><item>arm64-v8a;Qt6Core_arm64-v8a</item></array>
    <array name="load_local_libs">
        <item>arm64-v8a;libplugins_platforms_qtforandroid_arm64-v8a.so</item>
        <item>arm64-v8a;libshiboken6.abi3.so</item>
        <item>arm64-v8a;libpyside6.abi3.so</item>
        <item>arm64-v8a;QtCore.abi3.so</item>
        <item>arm64-v8a;QtGui.abi3.so</item>
        <item>arm64-v8a;QtWidgets.abi3.so</item>
    </array>
    <array name="bundled_libs" />
    <string name="bundle_local_qt_libs">1</string>
    <string name="use_local_qt_libs">1</string>
</resources>
'''


def distribution(root):
    java=root/patcher.JAVA_RELATIVE;java.parent.mkdir(parents=True);java.write_text(SOURCE,encoding='utf-8')
    xml=root/patcher.LIBS_RELATIVE;xml.parent.mkdir(parents=True);xml.write_text(LIBRARIES,encoding='utf-8')
    native=root/'libs'/patcher.ABI;native.mkdir(parents=True)
    for index,name in enumerate(patcher.BINDING_NAMES):
        (native/name).write_bytes(b'\x7fELF'+bytes([index])*60)
    (native/'libpybundle.so').write_bytes(b'Python archive with unchanged PySide6 module names')
    return java,xml,native


def snapshot(root):
    return {str(path.relative_to(root)):path.read_bytes() for path in root.rglob('*') if path.is_file()}


def uleb(value):
    result=bytearray()
    while value>=128:result.append((value&127)|128);value>>=7
    result.append(value);return bytes(result)


def dex_fixture(instructions,super_owner=None):
    """Small structural DEX fixture with class/method/code tables, no JVM claims."""
    types=[checker.ACTIVITY,'Lorg/qtproject/qt/android/bindings/QtActivity;',
           'V','I','Landroid/content/Intent;']
    if super_owner is not None:types.append(super_owner)
    strings=types+['onActivityResult','VII']
    header=bytearray(112);header[:8]=b'dex\n039\0'
    strings_off=len(header);data=header+bytearray(4*len(strings))
    types_off=len(data);data+=b''.join(struct.pack('<I',index) for index in range(len(types)))
    proto_off=len(data);data+=bytearray(12)
    method_off=len(data)
    data+=struct.pack('<HHI',0,0,len(types))
    data+=struct.pack('<HHI',len(types)-1 if super_owner is not None else 1,0,len(types))
    classes_off=len(data);data+=bytearray(32)
    parameters=len(data);data+=struct.pack('<IHHH',3,3,3,4)
    struct.pack_into('<III',data,proto_off,len(strings)-1,2,parameters)
    for index,value in enumerate(strings):
        struct.pack_into('<I',data,strings_off+index*4,len(data))
        data+=uleb(len(value))+value.encode()+b'\0'
    while len(data)%4:data.append(0)
    code_offset=len(data)
    data+=struct.pack('<HHHHII',4,4,4,0,0,len(instructions))
    data+=struct.pack('<'+'H'*len(instructions),*instructions)
    class_data=len(data);data+=b'\0\0\0\1'+uleb(0)+uleb(4)+uleb(code_offset)
    struct.pack_into('<IIIIIIII',data,classes_off,0,1,1,0,0xffffffff,0,class_data,0)
    for offset,count,position in ((56,len(strings),strings_off),(64,len(types),types_off),
                                  (72,1,proto_off),(88,2,method_off),(96,1,classes_off)):
        struct.pack_into('<II',data,offset,count,position)
    struct.pack_into('<I',data,32,len(data))
    return bytes(data)


class QtActivityPatchTests(unittest.TestCase):
    def test_patch_routes_super_before_the_null_listener_return_and_is_idempotent(self):
        result,changed=patcher.patch_java(SOURCE)
        self.assertTrue(changed)
        body=result[patcher.SIGNATURE.search(result).end():]
        self.assertLess(body.index(patcher.SUPER),body.index('if (this.activityResultListeners == null) return;'))
        self.assertIn('listener.onActivityResult(requestCode, resultCode, intent);',result)
        self.assertEqual(patcher.patch_java(result),(result,False))

    def test_non_qt_or_changed_callback_fails_closed(self):
        for source in (SOURCE.replace('extends QtActivity','extends SDLActivity'),
                       SOURCE.replace('protected void onActivityResult','public void onActivityResult'),
                       SOURCE.replace('activityResultListeners','unrecognizedListeners')):
            with self.subTest(source=source[:45]),self.assertRaises(ValueError):patcher.patch_java(source)
        late=SOURCE.replace('this.onResume();',patcher.SUPER+'\n        this.onResume();')
        with self.assertRaisesRegex(ValueError,'before every early return'):patcher.patch_java(late)

    def test_final_distribution_hook_targets_only_qt_and_requires_the_final_java_file(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_hook_') as folder:
            root=Path(folder);java,_,_=distribution(root)
            toolchain=SimpleNamespace(ctx=SimpleNamespace(bootstrap=SimpleNamespace(name='sdl2')),
                                      _dist=SimpleNamespace(dist_dir=str(root)))
            with self.assertRaisesRegex(ValueError,'requires the Qt bootstrap'):patcher.before_apk_assemble(toolchain)
            self.assertEqual(java.read_text(encoding='utf-8'),SOURCE)
            toolchain.ctx.bootstrap.name='qt';patcher.before_apk_assemble(toolchain)
            once=java.read_bytes();patcher.before_apk_assemble(toolchain);self.assertEqual(java.read_bytes(),once)
            java.unlink()
            with self.assertRaisesRegex(ValueError,'missing'):patcher.before_apk_assemble(toolchain)

    def test_hook_spec_preserves_other_settings_and_rejects_an_uncomposed_hook(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_hook_spec_') as folder:
            spec=Path(folder)/'buildozer.spec'
            spec.write_text('[app]\np4a.bootstrap = qt\nandroid.minapi = 31\n[buildozer]\nlog_level=2\n',encoding='utf-8')
            patcher.configure_spec(spec);first=spec.read_bytes();patcher.configure_spec(spec)
            self.assertEqual(spec.read_bytes(),first)
            config=configparser.ConfigParser(interpolation=None);config.read(spec,encoding='utf-8')
            self.assertEqual(Path(config['app']['p4a.hook']),Path(patcher.__file__).resolve())
            self.assertEqual(config['app']['android.minapi'],'31');self.assertEqual(config['buildozer']['log_level'],'2')
            spec.write_text('[app]\np4a.bootstrap=qt\np4a.hook=/other/project/custom.py\n',encoding='utf-8')
            with self.assertRaisesRegex(ValueError,'explicitly composed'):patcher.configure_spec(spec)

    @unittest.skipUnless(shutil.which('javac') and shutil.which('java'),'Java semantic harness requires a JDK (present in CI)')
    def test_real_java_callback_dispatch_with_and_without_legacy_listeners(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_java_') as folder:
            root=Path(folder)
            files={'android/content/Intent.java':'package android.content; public class Intent {}',
                'org/qtproject/qt/android/bindings/QtActivity.java':'''package org.qtproject.qt.android.bindings;
import android.content.Intent;
public class QtActivity {
 public static StringBuilder events = new StringBuilder();
 protected void onActivityResult(int requestCode, int resultCode, Intent intent) { events.append("Q"); }
 protected void onResume() {}
}''',
                'org/kivy/android/PythonActivity.java':SOURCE,
                'Harness.java':'''import org.kivy.android.PythonActivity;
import org.qtproject.qt.android.bindings.QtActivity;
import android.content.Intent;
public class Harness {
 public static void main(String[] ignored) {
  PythonActivity activity = new PythonActivity();
  activity.dispatch(-1, new Intent()); activity.dispatch(0, null);
  activity.addLegacy(); activity.dispatch(-1, new Intent());
  if (!QtActivity.events.toString().equals("QQQL")) throw new AssertionError(QtActivity.events.toString());
 }
}'''}
            for name,text in files.items():
                path=root/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_text(text,encoding='utf-8')
            sources=[str(root/name) for name in files]
            compile_args=[shutil.which('javac'),'-d',str(root/'classes'),*sources]
            subprocess.run(compile_args,check=True,capture_output=True,timeout=30)
            self.assertNotEqual(subprocess.run([shutil.which('java'),'-cp',str(root/'classes'),'Harness'],capture_output=True,timeout=20).returncode,0)
            (root/'org/kivy/android/PythonActivity.java').write_text(patcher.patch_java(SOURCE)[0],encoding='utf-8')
            subprocess.run(compile_args,check=True,capture_output=True,timeout=30)
            result=subprocess.run([shutil.which('java'),'-cp',str(root/'classes'),'Harness'],capture_output=True,timeout=20)
            self.assertEqual(result.returncode,0,result.stderr.decode('utf-8','replace'))


class QtNativeBindingPatchTests(unittest.TestCase):
    def test_native_aliases_remain_extractable_preserve_preload_order_and_leave_bundle_untouched(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_') as folder:
            root=Path(folder);java,xml,native=distribution(root)
            before=snapshot(root)
            expected=ET.fromstring(LIBRARIES)
            for item in expected.find("array[@name='load_local_libs']"):
                abi,name=item.text.split(';')
                if name in patcher.BINDING_NAMES:item.text=abi+';lib'+name
            self.assertTrue(patcher.patch_distribution(root))
            actual=ET.fromstring(xml.read_bytes())
            self.assertEqual(ET.tostring(actual),ET.tostring(expected))
            for name in patcher.BINDING_NAMES:
                self.assertFalse((native/name).exists())
                self.assertEqual((native/('lib'+name)).read_bytes(),before[str((native/name).relative_to(root))])
            self.assertEqual((native/'libpybundle.so').read_bytes(),before[str((native/'libpybundle.so').relative_to(root))])
            self.assertIn(patcher.SUPER,java.read_text(encoding='utf-8'))
            once=snapshot(root)
            self.assertFalse(patcher.patch_distribution(root))
            self.assertEqual(snapshot(root),once)

    def test_missing_last_binding_is_rejected_before_any_java_or_library_change(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_missing_') as folder:
            root=Path(folder);_,_,native=distribution(root)
            (native/'QtWidgets.abi3.so').unlink();before=snapshot(root)
            with self.assertRaisesRegex(ValueError,'missing'):patcher.patch_distribution(root)
            self.assertEqual(snapshot(root),before)

    def test_conflicting_alias_is_rejected_even_when_it_has_the_same_bytes(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_collision_') as folder:
            root=Path(folder);_,_,native=distribution(root)
            shutil.copyfile(native/'QtGui.abi3.so',native/'libQtGui.abi3.so');before=snapshot(root)
            with self.assertRaisesRegex(ValueError,'collides'):patcher.patch_distribution(root)
            self.assertEqual(snapshot(root),before)

    def test_unknown_resource_layouts_fail_closed_without_partial_patching(self):
        examples=(LIBRARIES.replace('load_local_libs','unknown_libs'),
            LIBRARIES.replace('<array name="bundled_libs" />','<array name="load_local_libs" />'),
            LIBRARIES.replace('<item>arm64-v8a;QtGui.abi3.so</item>',''),
            LIBRARIES.replace('QtGui.abi3.so','QtCore.abi3.so'),
            LIBRARIES.replace('QtGui.abi3.so','QtNetwork.abi3.so'),
            LIBRARIES.replace('arm64-v8a;QtGui.abi3.so','armeabi-v7a;QtGui.abi3.so'),
            LIBRARIES.replace('<item>arm64-v8a;QtGui.abi3.so</item>','<item />'),
            LIBRARIES.replace('<resources>','<!DOCTYPE resources><resources>'),
            LIBRARIES.replace('</resources>',''))
        for text in examples:
            with self.subTest(text=text[:100]),tempfile.TemporaryDirectory(prefix='pawchive_qt_native_layout_') as folder:
                root=Path(folder);_,xml,_=distribution(root);xml.write_text(text,encoding='utf-8');before=snapshot(root)
                with self.assertRaises(ValueError):patcher.patch_distribution(root)
                self.assertEqual(snapshot(root),before)

    def test_non_elf_input_is_rejected_before_any_change(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_elf_') as folder:
            root=Path(folder);_,_,native=distribution(root)
            (native/'QtWidgets.abi3.so').write_bytes(b'wrong wheel input');before=snapshot(root)
            with self.assertRaisesRegex(ValueError,'ELF'):patcher.patch_distribution(root)
            self.assertEqual(snapshot(root),before)

    def test_commit_io_error_restores_java_xml_and_all_original_filenames(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_rollback_') as folder:
            root=Path(folder);_,xml,_=distribution(root);before=snapshot(root)
            original=Path.replace;failed=[]
            def replace(source,target):
                if target==xml and not failed:
                    failed.append(True);raise OSError('simulated resource commit failure')
                return original(source,target)
            with patch.object(Path,'replace',replace):
                with self.assertRaisesRegex(OSError,'simulated'):patcher.patch_distribution(root)
            self.assertEqual(snapshot(root),before)

    def test_colon_group_keeps_relative_order_and_transforms_each_exact_module(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_group_') as folder:
            root=Path(folder);_,xml,_=distribution(root)
            text=LIBRARIES.replace('<item>arm64-v8a;QtCore.abi3.so</item>\n        <item>arm64-v8a;QtGui.abi3.so</item>',
                '<item>arm64-v8a;QtCore.abi3.so:QtGui.abi3.so</item>')
            xml.write_text(text,encoding='utf-8')
            patcher.patch_distribution(root)
            items=[item.text for item in ET.fromstring(xml.read_bytes()).find("array[@name='load_local_libs']")]
            self.assertIn('arm64-v8a;libQtCore.abi3.so:libQtGui.abi3.so',items)

    def test_symlinked_native_directory_outside_distribution_is_rejected(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_native_symlink_') as folder:
            top=Path(folder);root=top/'dist';root.mkdir();_,_,native=distribution(root)
            external=top/'outside';native.rename(external)
            try:native.symlink_to(external,target_is_directory=True)
            except OSError as error:self.skipTest('Symlink creation unavailable: '+str(error))
            before=(root/patcher.JAVA_RELATIVE).read_bytes();outside=snapshot(external)
            with self.assertRaisesRegex(ValueError,'outside'):patcher.patch_distribution(root)
            self.assertEqual((root/patcher.JAVA_RELATIVE).read_bytes(),before)
            self.assertEqual(snapshot(external),outside)


class CompiledDexCallbackTests(unittest.TestCase):
    def analyze(self,code,owner=None):return checker.Dex(dex_fixture(code,owner)).callback()
    def test_compiled_super_must_precede_branches_and_returns(self):
        # invoke-super {p0,p1,p2,p3}, method@1; if-eqz ...; return-void
        good=[0x406f,1,0x3210,0x0038,2,0x000e]
        self.assertTrue(self.analyze(good)['forwarded_before_early_return'])
        self.assertFalse(self.analyze([0x0038,2,0x000e])['forwarded_before_early_return'])
        self.assertFalse(self.analyze([0x0038,2,0x406f,1,0x3210,0x000e])['forwarded_before_early_return'])
        self.assertFalse(self.analyze([0x406e,1,0x3210,0x000e])['forwarded_before_early_return'])
        self.assertFalse(self.analyze(good,'Landroid/app/Activity;')['forwarded_before_early_return'])

    def test_post_package_check_finds_the_actual_multidex_activity(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_qt_dex_') as folder:
            apk=Path(folder)/'test.apk'
            with zipfile.ZipFile(apk,'w') as archive:archive.writestr('classes2.dex',dex_fixture([0x406f,1,0x3210,0x000e]))
            self.assertTrue(checker.inspect_apk(apk)['ok'])
            with zipfile.ZipFile(apk,'w') as archive:archive.writestr('classes.dex',dex_fixture([0x000e]))
            self.assertFalse(checker.inspect_apk(apk)['ok'])
            with zipfile.ZipFile(apk,'w') as archive:archive.writestr('classes.dex',b'truncated')
            with self.assertRaises(checker.CallbackError):checker.inspect_apk(apk)


if __name__=='__main__':unittest.main()
