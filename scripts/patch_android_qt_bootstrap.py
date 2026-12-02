"""Forward p4a's Qt activity results before its optional legacy listeners.

p4a 58d21141's Qt PythonActivity overrides onActivityResult without invoking
QtActivity.onActivityResult. With no Kivy listeners the callback returns early,
so Qt's native folder picker never receives its result or closes its modality.
Patch the final distribution immediately before Gradle compiles Java sources.
"""
from pathlib import Path
import argparse
import configparser
import re

JAVA_RELATIVE=Path('src/main/java/org/kivy/android/PythonActivity.java')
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


def patch_distribution(dist_dir):
    root=Path(dist_dir).resolve();path=root/JAVA_RELATIVE
    if not path.is_file() or path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError('Final Qt distribution Java activity is missing or outside its distribution')
    source=path.read_text(encoding='utf-8')
    updated,changed=patch_java(source)
    if changed:path.write_text(updated,encoding='utf-8')
    return changed


def before_apk_assemble(toolchain):
    # p4a runs this AFTER parse_args_and_make_package, immediately BEFORE
    # Gradle clean/assemble. Editing the original template earlier can be lost.
    bootstrap=getattr(getattr(toolchain,'ctx',None),'bootstrap',None)
    if getattr(bootstrap,'name',None)!='qt':
        raise ValueError('The Pawchive result-forwarding hook requires the Qt bootstrap')
    distribution=getattr(getattr(toolchain,'_dist',None),'dist_dir',None)
    if not distribution:raise ValueError('p4a did not supply its final Qt distribution')
    changed=patch_distribution(distribution)
    print('Pawchive Qt activity-result forwarding: '+('patched final Java source' if changed else 'already verified'))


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
