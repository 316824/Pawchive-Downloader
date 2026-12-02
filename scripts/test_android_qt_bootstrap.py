"""Qt callback patch/hook and actual compiled-DEX forwarding regressions."""
import configparser
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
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
            root=Path(folder);java=root/patcher.JAVA_RELATIVE;java.parent.mkdir(parents=True);java.write_text(SOURCE,encoding='utf-8')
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
