"""The Android installation floor and native compiler floor must agree."""
import configparser
from contextlib import contextmanager
import importlib.util
from pathlib import Path
import sys
import tempfile
from types import ModuleType,SimpleNamespace
import unittest
from unittest.mock import patch

from add_internet_permission import configure,install_mobile_recipes


class AndroidBuildConfigTests(unittest.TestCase):
    def parse(self,value):
        result=configparser.ConfigParser(interpolation=None);result.read_string(value);return result

    def test_android_12_floor_preserves_target_sdk_toolchain_and_signing_options(self):
        original='''[app]
android.api = 35
android.minapi = 35
android.ndk_api = 35
android.permissions = ACCESS_NETWORK_STATE
p4a.commit = pinned-qt-bootstrap
android.ndk_path = /sdk/r28c
source.include_exts = py,png
android.add_jars = /qt/jar/Qt6AndroidBindings.jar
[buildozer]
log_level = 2
'''
        text=configure(original,{'GITHUB_RUN_NUMBER':'12','GITHUB_RUN_ATTEMPT':'3'})
        app=self.parse(text)['app']
        self.assertEqual(app['android.minapi'],'31');self.assertEqual(app['android.ndk_api'],'31')
        self.assertEqual(app['android.api'],'35');self.assertEqual(app['p4a.commit'],'pinned-qt-bootstrap')
        self.assertEqual(app['android.ndk_path'],'/sdk/r28c')
        self.assertEqual(app['android.numeric_version'],'1203')
        self.assertIn('INTERNET',app['android.permissions'])
        self.assertIn('ACCESS_NETWORK_STATE',app['android.permissions'])
        self.assertIn('py',app['source.include_exts'].split(','))
        self.assertEqual(app['requirements'],'python3,shiboken6,PySide6,pyjnius,certifi==2026.11.20')
        self.assertIn('windows',app['source.exclude_dirs'].split(','))
        self.assertEqual(app['android.add_jars'],'/qt/jar/Qt6AndroidBindings.jar')
        self.assertEqual(self.parse(text)['buildozer']['log_level'],'2')
        self.assertEqual(configure(text,{'GITHUB_RUN_NUMBER':'12','GITHUB_RUN_ATTEMPT':'3'}),text)

    def test_adding_options_never_changes_an_unrelated_section(self):
        original='[app]\ntitle = Mobile\n[other]\nandroid.minapi = 99\n'
        result=self.parse(configure(original,{}))
        self.assertEqual(result['app']['android.minapi'],'31')
        self.assertEqual(result['other']['android.minapi'],'99')
        self.assertNotIn('android.numeric_version',result['app'])

    def test_missing_app_or_invalid_version_code_fails_before_writing(self):
        for text,env in (('[other]\nx=1',{}),('[app]\n',{'GITHUB_RUN_NUMBER':'not-a-number'}),
                         ('[app]\n',{'GITHUB_RUN_NUMBER':'30000000'})):
            with self.subTest(text=text,env=env),self.assertRaises(ValueError):configure(text,env)

    def test_qt_binding_recipes_are_preserved_and_jni_recipe_stays_in_project(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_mobile_recipe_') as directory:
            root=Path(directory);qt=root/'deployment/recipes/PySide6';qt.mkdir(parents=True)
            original=qt/'__init__.py';original.write_text('Qt generated recipe',encoding='utf-8')
            text=configure('[app]\np4a.local_recipes = deployment/recipes\n',{})
            install_mobile_recipes(text,root)
            self.assertEqual(original.read_text(encoding='utf-8'),'Qt generated recipe')
            self.assertIn("version='1.9.0'",(qt.parent/'pyjnius/__init__.py').read_text(encoding='utf-8'))
            with self.assertRaisesRegex(ValueError,'inside the project'):
                install_mobile_recipes('[app]\np4a.local_recipes = ../other-project/recipes\n',root)

    def test_qt_jni_recipe_uses_android_vm_without_sdl_dependencies_or_patches(self):
        with tempfile.TemporaryDirectory(prefix='pawchive_jni_recipe_') as directory:
            root=Path(directory);(root/'jnius/src/org/jnius').mkdir(parents=True)
            (root/'jnius/src/org/jnius/NativeInvocationHandler.java').write_text('java helper',encoding='utf-8')
            calls=[]
            class BaseRecipe:
                real_hostpython_location='/host/python'
                ctx=SimpleNamespace(javaclass_dir=str(root/'java'))
                def get_recipe_env(self,arch,**kwargs):return {'CC':'target-clang','LDFLAGS':'-lpython3.14'}
                def get_build_dir(self,arch):return str(root)
                def install_hostpython_prerequisites(self):calls.append('host-prerequisites')
                def build_arch(self,arch):calls.append('wheel-build')
                def postbuild_arch(self,arch):calls.append('postbuild')
            @contextmanager
            def current_directory(path):
                import os
                previous=Path.cwd();os.chdir(path)
                try:yield
                finally:os.chdir(previous)
            recipe_module=ModuleType('pythonforandroid.recipe');recipe_module.PyProjectRecipe=BaseRecipe
            toolchain=ModuleType('pythonforandroid.toolchain');toolchain.current_directory=current_directory
            toolchain.shprint=lambda *args,**kwargs:calls.append((args,kwargs))
            shell=ModuleType('sh');shell.Command=lambda path:path
            with patch.dict(sys.modules,{'pythonforandroid':ModuleType('pythonforandroid'),
                    'pythonforandroid.recipe':recipe_module,'pythonforandroid.toolchain':toolchain,'sh':shell}):
                path=Path(__file__).resolve().parents[1]/'android/recipes/pyjnius/__init__.py'
                spec=importlib.util.spec_from_file_location('test_qt_jni_recipe',path)
                module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
                recipe=module.recipe;arch=SimpleNamespace(arch='arm64-v8a')
                self.assertEqual(recipe.depends,['python3','six'])
                self.assertFalse(recipe.check_prebuilt(arch))
                patcher=SimpleNamespace(patch_sources=lambda path:calls.append(('patched',path)))
                fake_spec=SimpleNamespace(loader=SimpleNamespace(exec_module=lambda module:None))
                with patch('importlib.util.spec_from_file_location',return_value=fake_spec),patch(
                        'importlib.util.module_from_spec',return_value=patcher):
                    recipe.build_arch(arch)
                recipe.postbuild_arch(arch)
            self.assertEqual((root/'jnius/config.pxi').read_text(encoding='utf-8'),"DEF JNIUS_PLATFORM = 'android'\n")
            self.assertEqual(calls[1],('patched',root))
            command,kwargs=calls[2]
            self.assertEqual(command,('/host/python','-m','cython','-3','jnius/jnius.pyx','-o','jnius/jnius.c'))
            self.assertEqual(kwargs['_env']['NDKPLATFORM'],'NOTNONE')
            self.assertEqual(kwargs['_env']['LIBLINK'],'NOTNONE')
            self.assertEqual(kwargs['_env']['LDFLAGS'],'-lpython3.14')
            self.assertTrue((root/'java/org/jnius/NativeInvocationHandler.java').is_file())


if __name__=='__main__':unittest.main()
