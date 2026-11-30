"""Check native imports against real Android NDK API stubs, without running an APK.

This complements minSdk/ELF-architecture checks. Lowering the manifest alone
does not make a binary compatible if it imports newer Android system symbols.
It is still not a substitute for an Android device/emulator smoke test.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import subprocess
import tarfile
import tempfile
import zipfile

from check_android_package import ANDROID_ABI, PackageError, check_apk


def dynamic_symbols(output):
    """Return required nonweak imports and available exported symbol versions."""
    imports=set();exports=set()
    for line in output.splitlines():
        fields=line.split()
        if len(fields)<8 or not re.fullmatch(r'\d+:',fields[0]):continue
        _,_,_,_,binding,visibility,index,name=fields[:8]
        if binding not in ('GLOBAL','WEAK') or visibility not in ('DEFAULT','PROTECTED'):continue
        base,_,version=name.partition('@');version=version.lstrip('@')
        if not base:continue
        if index=='UND':
            if binding!='WEAK':imports.add((base,version))
        else:
            exports.add((base,version))
            # Unversioned references bind to a provider's default version.
            if not version or '@@' in name:exports.add((base,''))
    return imports,exports


def _read_symbols(readelf,path):
    process=subprocess.run([str(readelf),'--dyn-syms','--wide',str(path)],capture_output=True,
                           text=True,timeout=30,check=True)
    return dynamic_symbols(process.stdout)


def _system_stub_symbols(readelf,path):
    """Read an ELF stub, or resolve the NDK's known shared-C++ linker alias.

    libc++.so in the API directory is an ld INPUT script, not an Android
    system library. Its symbols must come from the actual packaged runtime,
    never from a newer NDK libc++_shared binary outside the API directory.
    Unknown non-ELF .so files still fail closed.
    """
    with path.open('rb') as stream:header=stream.read(4097)
    if header.startswith(b'\x7fELF'):
        _,exports=_read_symbols(readelf,path)
        return exports,None
    if path.name=='libc++.so' and len(header)<=4096:
        try:text=header.decode('ascii')
        except UnicodeError:text=''
        text=re.sub(r'/\*.*?\*/','',text,flags=re.S)
        if re.fullmatch(r'\s*INPUT\s*\(\s*-lc\+\+_shared\s*\)\s*;?\s*',text):
            return set(),'libc++_shared.so'
    raise PackageError(f'{path.name}: unrecognized non-ELF Android API system stub')


def _apk_native_files(apk,temporary):
    """Yield only generated temporary paths; never extract untrusted member names."""
    index=0
    with zipfile.ZipFile(apk) as archive:
        for entry in archive.infolist():
            if not entry.filename.startswith(f'lib/{ANDROID_ABI}/') or not entry.filename.endswith('.so'):continue
            if entry.filename==f'lib/{ANDROID_ABI}/libpybundle.so':
                with archive.open(entry) as stream,tarfile.open(fileobj=stream,mode='r|*') as bundle:
                    for member in bundle:
                        if not member.isfile() or not re.search(r'\.so(?:\.\d+)*$',member.name):continue
                        if member.size>256*1024*1024:raise PackageError('Python extension exceeds compatibility-check limit')
                        path=temporary/f'{index}.so';index+=1
                        source=bundle.extractfile(member)
                        if source is None:raise PackageError('Unreadable native Python extension')
                        with path.open('wb') as target:
                            while chunk:=source.read(1024*1024):target.write(chunk)
                        yield entry.filename+'!'+member.name,path
            else:
                if entry.file_size>256*1024*1024:raise PackageError('Native library exceeds compatibility-check limit')
                path=temporary/f'{index}.so';index+=1
                with archive.open(entry) as source,path.open('wb') as target:
                    while chunk:=source.read(1024*1024):target.write(chunk)
                yield entry.filename,path


def check_native_api(apk: Path,ndk: Path,api=31):
    check_apk(apk,expected_min_sdk=api)
    candidates=list((ndk/'toolchains/llvm/prebuilt').glob('*/bin/llvm-readelf'))
    candidates+=list((ndk/'toolchains/llvm/prebuilt').glob('*/bin/llvm-readelf.exe'))
    if len(candidates)!=1:raise PackageError('Expected one NDK llvm-readelf tool')
    readelf=candidates[0]
    sysroot=readelf.parent.parent/'sysroot/usr/lib/aarch64-linux-android'/str(api)
    if not sysroot.is_dir():raise PackageError(f'Android NDK has no API {api} system stubs')
    system_exports=set();stub_count=0;linker_scripts={}
    for path in sorted(sysroot.glob('*.so')):
        exports,runtime=_system_stub_symbols(readelf,path)
        if runtime is not None:
            linker_scripts[path.name]=runtime
            continue
        system_exports.update(exports);stub_count+=1
    if not stub_count or not system_exports:raise PackageError('No API-specific system exports were read')
    libraries=[];packaged_exports=set();packaged_names=set()
    with tempfile.TemporaryDirectory(prefix='pawchive_android_api_check_') as folder:
        for name,path in _apk_native_files(apk,Path(folder)):
            imports,exports=_read_symbols(readelf,path)
            libraries.append((name,imports));packaged_exports.update(exports)
            if name.startswith(f'lib/{ANDROID_ABI}/') and '!' not in name:
                packaged_names.add(Path(name).name)
    missing_runtimes=set(linker_scripts.values())-packaged_names
    if missing_runtimes:
        raise PackageError('NDK shared-C++ linker script requires packaged runtime: '+', '.join(sorted(missing_runtimes)))
    available=system_exports|packaged_exports
    missing={name:sorted(symbol for symbol in imports if symbol not in available)
             for name,imports in libraries}
    missing={name:symbols for name,symbols in missing.items() if symbols}
    if missing:
        details='; '.join(name+': '+', '.join(base+('@'+version if version else '') for base,version in symbols[:8])
                          for name,symbols in list(missing.items())[:8])
        raise PackageError(f'Native imports unavailable on Android API {api}: '+details)
    return dict(min_sdk=api,architecture=ANDROID_ABI,native_libraries=len(libraries),
                system_stub_libraries=stub_count,unresolved_required_symbols=0,
                ndk_shared_runtime_aliases=linker_scripts,
                device_launch_tested=False)


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--apk',type=Path,required=True)
    parser.add_argument('--ndk',type=Path,required=True)
    parser.add_argument('--api',type=int,default=31)
    parser.add_argument('--output',type=Path)
    args=parser.parse_args(argv)
    try:report=check_native_api(args.apk,args.ndk,args.api)
    except (PackageError,OSError,ValueError,subprocess.SubprocessError,tarfile.TarError) as error:
        parser.exit(1,'Android compatibility check failed: '+str(error)+'\n')
    if args.output:args.output.write_text(json.dumps(report,indent=2)+'\n',encoding='utf-8')
    print(json.dumps(report))


if __name__=='__main__':main()
