"""Pyjnius for the Qt bootstrap, using its Android 12 non-SDL JNI fallback.

The upstream p4a 1.7 recipe requires an SDL/genericndkbuild bootstrap. Version
1.9 resolves the existing Android VM via public libnativehelper APIs on API31+
and links only liblog; neither an SDL dependency nor its old getter patches is
appropriate here. Java proxy helpers are still copied into the app's dex build.
Sources: https://github.com/kivy/pyjnius/tree/1.9.0
"""
from pathlib import Path
import shutil
import importlib.util

import sh
from pythonforandroid.recipe import PyProjectRecipe
from pythonforandroid.toolchain import current_directory,shprint


class QtPyjniusRecipe(PyProjectRecipe):
    name='pyjnius'
    version='1.9.0'
    url='https://github.com/kivy/pyjnius/archive/refs/tags/{version}.zip'
    sha512sum='9a79f63970aa6532da5e9796356ac8b389ba945a96ec8d54ed141c0f97df774ddedf4001bf4f6ea7bb1fa07b19335272be794802634a647eaa9b40f7f01cbea4'
    depends=['python3','six']
    site_packages_name='jnius'
    hostpython_prerequisites=['Cython>=3.1.2,<3.2']

    def check_prebuilt(self,arch,msg=''):
        # Build the audited release source rather than selecting a wheel whose
        # JVM discovery or bootstrap linkage has not been checked here.
        return False

    def get_recipe_env(self,arch,**kwargs):
        env=super().get_recipe_env(arch,**kwargs)
        env['NDKPLATFORM']='NOTNONE'
        env['LIBLINK']='NOTNONE'
        env['LDSHARED']=env['CC']+' -shared'
        return env

    def build_arch(self,arch):
        env=self.get_recipe_env(arch,with_flags_in_cc=True)
        self.install_hostpython_prerequisites()
        patcher_path=Path(__file__).with_name('qt_classloader.py')
        spec=importlib.util.spec_from_file_location('pawchive_qt_jni_classloader',patcher_path)
        patcher=importlib.util.module_from_spec(spec);spec.loader.exec_module(patcher)
        patcher.patch_sources(Path(self.get_build_dir(arch.arch)))
        with current_directory(self.get_build_dir(arch.arch)):
            # Android's setup.py consumes generated C. Generate it with the
            # pinned Cython before the isolated wheel build is started.
            Path('jnius/config.pxi').write_text("DEF JNIUS_PLATFORM = 'android'\n",encoding='utf-8')
            shprint(sh.Command(self.real_hostpython_location),'-m','cython','-3',
                    'jnius/jnius.pyx','-o','jnius/jnius.c',_env=env)
        super().build_arch(arch)

    def postbuild_arch(self,arch):
        super().postbuild_arch(arch)
        source=Path(self.get_build_dir(arch.arch))/'jnius/src/org'
        if not source.is_dir():raise RuntimeError('Pyjnius Java helper sources are missing')
        shutil.copytree(source,Path(self.ctx.javaclass_dir)/'org',dirs_exist_ok=True)


recipe=QtPyjniusRecipe()
