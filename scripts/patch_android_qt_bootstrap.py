"""Repair the final p4a Qt bootstrap before Gradle compiles/packages it.

p4a 58d21141's Qt PythonActivity overrides onActivityResult without invoking
QtActivity.onActivityResult. With no Kivy listeners the callback returns early,
so Qt's native folder picker never receives its result or closes its modality.
Release Android packages only extract lib*.so from their native ABI directory.
p4a's Qt template also preloads QtCore.abi3.so (without that prefix), so preserve
the preload order while giving these native copies installable names. Python's
original module filenames in libpybundle.so are deliberately left untouched.

Patch the final distribution immediately before Gradle compiles Java sources.
"""
from pathlib import Path
import argparse
import configparser
import os
import re
import tempfile
import xml.etree.ElementTree as ET

JAVA_RELATIVE=Path('src/main/java/org/kivy/android/PythonActivity.java')
LIBS_RELATIVE=Path('src/main/res/values/libs.xml')
ABI='arm64-v8a'
BINDING_NAMES=('QtCore.abi3.so','QtGui.abi3.so','QtWidgets.abi3.so')
SIGNATURE=re.compile(r'protected\s+void\s+onActivityResult\s*\(\s*int\s+requestCode\s*,\s*int\s+resultCode\s*,\s*Intent\s+intent\s*\)\s*\{')
SUPER='super.onActivityResult(requestCode, resultCode, intent);'
MARKER='// Pawchive: Qt owns the native directory picker result, even without legacy listeners.'


def _method_end(source,start):
    """Find a Java method's matching brace, ignoring strings and comments."""
    depth=1;position=start;state='code'
    while position<len(source):
        char=source[position];pair=source[position:position+2]
        if state=='line':
            if char=='\n':state='code'
        elif state=='block':
            if pair=='*/':state='code';position+=1
        elif state in ('"',"'"):
            if char=='\\':position+=1
            elif char==state:state='code'
        elif pair=='//':state='line';position+=1
        elif pair=='/*':state='block';position+=1
        elif char in ('"',"'"):state=char
        elif char=='{':depth+=1
        elif char=='}':
            depth-=1
            if depth==0:return position
        position+=1
    raise ValueError('Unterminated Qt PythonActivity.onActivityResult method')


def patch_java(source):
    if not re.search(r'\bpackage\s+org\.kivy\.android\s*;',source):
        raise ValueError('Expected the p4a PythonActivity package')
    if not re.search(r'import\s+org\.qtproject\.qt\.android\.bindings\.QtActivity\s*;',source):
        raise ValueError('Refusing to patch a non-Qt bootstrap activity')
    if not re.search(r'public\s+class\s+PythonActivity\s+extends\s+QtActivity\b',source):
        raise ValueError('Expected PythonActivity to extend QtActivity')
    matches=list(SIGNATURE.finditer(source))
    if len(matches)!=1:raise ValueError('Expected exactly one known Qt activity-result override')
    match=matches[0];stop=_method_end(source,match.end())
    body=source[match.end():stop]
    # If upstream fixes this, accept a first-statement super call unchanged.
    # Never silently accept a call hidden behind the old null-listener return.
    code=re.sub(r'/\*.*?\*/|//[^\n]*','',body,flags=re.S)
    super_pattern=r'super\s*\.\s*onActivityResult\s*\(\s*requestCode\s*,\s*resultCode\s*,\s*intent\s*\)\s*;'
    calls=list(re.finditer(super_pattern,code))
    if calls:
        if len(calls)!=1 or code[:calls[0].start()].strip():
            raise ValueError('Qt result forwarding must occur once before every early return')
        return source,False
    if 'activityResultListeners' not in code:
        raise ValueError('Unexpected Qt result callback body; review the pinned p4a source')
    addition='\n        '+MARKER+'\n        '+SUPER+'\n'
    return source[:match.end()]+addition+source[match.end():],True


def _distribution_file(root,relative):
    """Reject missing files and symlinked parents before planning any writes."""
    path=root/relative
    if (not path.is_file() or path.is_symlink() or path.resolve()!=path
            or not path.resolve().is_relative_to(root)):
        raise ValueError('Final Qt distribution file is missing or outside its distribution: '+str(relative))
    return path


def _binding_plan(root,xml):
    """Validate exact preloads and files; return moves and an updated XML image."""
    if len(xml)>1024*1024 or b'<!DOCTYPE' in xml.upper() or b'<!ENTITY' in xml.upper():
        raise ValueError('Unexpected Qt native-library resource document')
    try:
        resources=ET.fromstring(xml,parser=ET.XMLParser(target=ET.TreeBuilder(insert_comments=True)))
    except ET.ParseError as error:
        raise ValueError('Malformed Qt native-library resources') from error
    arrays=resources.findall("array[@name='load_local_libs']")
    if resources.tag!='resources' or len(arrays)!=1:
        raise ValueError('Expected exactly one Qt load_local_libs resource array')
    references={name:[] for name in BINDING_NAMES}
    changed=False
    for item in arrays[0]:
        if item.tag is ET.Comment:continue
        text=(item.text or '').strip()
        if item.tag!='item' or ';' not in text:
            raise ValueError('Unexpected Qt load_local_libs item')
        abi,names=text.split(';',1)
        if abi!=ABI or not names:
            raise ValueError('Expected the pinned ARM64 Qt library resource layout')
        tokens=names.split(':');updated=[]
        for token in tokens:
            original=token[3:] if token.startswith('lib') else token
            if original in references:
                references[original].append(token)
                updated.append('lib'+original)
                changed=changed or token!=updated[-1]
            elif token.endswith('.so') and not token.startswith('lib'):
                raise ValueError('Unexpected non-installable Qt native preload: '+token)
            else:
                updated.append(token)
        if updated!=tokens:item.text=abi+';'+':'.join(updated)
    moves=[]
    for name,tokens in references.items():
        if len(tokens)!=1:
            raise ValueError('Expected exactly one Qt native binding preload: '+name)
        old=root/'libs'/ABI/name;new=root/'libs'/ABI/('lib'+name)
        if old.exists() and new.exists():
            raise ValueError('Qt binding alias collides with an existing native file: '+name)
        current=_distribution_file(root,Path('libs')/ABI/tokens[0])
        with current.open('rb') as source:
            if source.read(4)!=b'\x7fELF':
                raise ValueError('Qt native binding is not an ELF library: '+name)
        if tokens[0]==name:
            if new.exists() or new.is_symlink() or new.parent.resolve()!=new.parent:
                raise ValueError('Unsafe or conflicting Qt binding alias: '+str(new))
            moves.append((old,new))
        elif old.exists() or old.is_symlink():
            raise ValueError('Unexpected duplicate Qt native binding: '+name)
    updated=ET.tostring(resources,encoding='utf-8',xml_declaration=True)+b'\n' if changed else xml
    return moves,updated


def _stage_bytes(path,data):
    descriptor,name=tempfile.mkstemp(prefix='.pawchive-qt-',suffix='.tmp',dir=path.parent)
    stage=Path(name)
    try:
        with os.fdopen(descriptor,'wb') as stream:stream.write(data)
        stage.chmod(path.stat().st_mode)
    except BaseException:
        stage.unlink(missing_ok=True)
        raise
    return stage


def _commit_patch(moves,writes):
    """Stage all text before moving libraries; roll back an interrupted commit."""
    stages=[];moved=[];written=[]
    try:
        for path,before,after in writes:
            stages.append((path,_stage_bytes(path,after),before))
        for old,new in moves:
            old.replace(new);moved.append((old,new))
        for path,stage,before in stages:
            stage.replace(path);written.append((path,before))
    except BaseException:
        for path,before in reversed(written):
            restore=_stage_bytes(path,before)
            try:restore.replace(path)
            finally:restore.unlink(missing_ok=True)
        for old,new in reversed(moved):new.replace(old)
        raise
    finally:
        for _,stage,_ in stages:stage.unlink(missing_ok=True)


def patch_distribution(dist_dir):
    given=Path(dist_dir)
    if given.is_symlink():raise ValueError('Final Qt distribution must not be a symlink')
    root=given.resolve()
    java=_distribution_file(root,JAVA_RELATIVE);xml_path=_distribution_file(root,LIBS_RELATIVE)
    java_bytes=java.read_bytes();source=java_bytes.decode('utf-8')
    updated,java_changed=patch_java(source)
    xml=xml_path.read_bytes();moves,updated_xml=_binding_plan(root,xml)
    writes=[]
    if java_changed:writes.append((java,java_bytes,updated.encode('utf-8')))
    if updated_xml!=xml:writes.append((xml_path,xml,updated_xml))
    _commit_patch(moves,writes)
    return bool(moves or writes)


def before_apk_assemble(toolchain):
    # p4a runs this AFTER parse_args_and_make_package, immediately BEFORE
    # Gradle clean/assemble. Editing the original template earlier can be lost.
    bootstrap=getattr(getattr(toolchain,'ctx',None),'bootstrap',None)
    if getattr(bootstrap,'name',None)!='qt':
        raise ValueError('The Pawchive result-forwarding hook requires the Qt bootstrap')
    distribution=getattr(getattr(toolchain,'_dist',None),'dist_dir',None)
    if not distribution:raise ValueError('p4a did not supply its final Qt distribution')
    changed=patch_distribution(distribution)
    print('Pawchive Qt bootstrap: '+('patched result forwarding and native binding names' if changed else 'already verified'))


def configure_spec(path):
    path=Path(path).resolve();text=path.read_text(encoding='utf-8')
    config=configparser.ConfigParser(interpolation=None);config.read_string(text)
    if 'app' not in config or config['app'].get('p4a.bootstrap','').strip().lower()!='qt':
        raise ValueError('Expected a generated Qt buildozer.spec')
    hook=str(Path(__file__).resolve())
    existing=config['app'].get('p4a.hook','').strip()
    if existing and Path(existing).resolve()!=Path(hook):
        raise ValueError('An existing p4a hook must be explicitly composed, not silently replaced')
    section=re.search(r'(?m)^\[app\][ \t]*$',text)
    if section is None:raise ValueError('Missing [app] section')
    next_section=re.search(r'(?m)^\[',text[section.end():])
    stop=section.end()+next_section.start() if next_section else len(text)
    app=text[section.end():stop]
    line='p4a.hook = '+hook
    if re.search(r'(?m)^p4a\.hook\s*=',app):
        app=re.sub(r'(?m)^p4a\.hook\s*=.*$',lambda _:line,app)
    else:app=app.rstrip()+'\n'+line+'\n'
    path.write_text(text[:section.end()]+app+text[stop:],encoding='utf-8')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--configure-spec',type=Path)
    parser.add_argument('--dist-dir',type=Path)
    args=parser.parse_args()
    if bool(args.configure_spec)==bool(args.dist_dir):parser.error('Choose --configure-spec or --dist-dir')
    try:
        if args.configure_spec:configure_spec(args.configure_spec)
        else:patch_distribution(args.dist_dir)
    except (OSError,ValueError,configparser.Error) as error:parser.exit(1,str(error)+'\n')


if __name__=='__main__':main()
