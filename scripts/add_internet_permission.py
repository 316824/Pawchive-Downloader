"""Finish the generated mobile build spec without changing Qt's pinned recipes."""
from pathlib import Path
import os
import re
import configparser
import shutil

MIN_ANDROID_API = 31  # Android 12; keep the Java target SDK independent.
CERTIFI_REQUIREMENT = 'certifi==2026.11.20'


def configure(text: str, environ=None) -> str:
    environ = os.environ if environ is None else environ
    section = re.search(r'(?m)^\[app\][ \t]*$', text)
    if section is None:
        raise ValueError('[app] section missing from buildozer.spec')
    end = re.search(r'(?m)^\[', text[section.end():])
    stop = section.end()+end.start() if end else len(text)
    app = text[section.end():stop]

    def get(name, default=''):
        found = re.search(rf'(?m)^{re.escape(name)}[ \t]*=[ \t]*(.*)$', app)
        return found.group(1).strip() if found else default

    def set_option(name, value):
        nonlocal app
        pattern = re.compile(rf'(?m)^{re.escape(name)}[ \t]*=.*$')
        line = f'{name} = {value}'
        app = pattern.sub(lambda _: line, app) if pattern.search(app) else app.rstrip()+'\n'+line+'\n'

    permissions = [item.strip() for item in get('android.permissions').split(',') if item.strip()]
    if 'INTERNET' not in permissions:permissions.append('INTERNET')
    set_option('android.permissions', ', '.join(permissions))
    # p4a derives --minsdk from ndk_api. Change BOTH; android.api is only the
    # compilation/target SDK and is deliberately retained from Qt's generator.
    set_option('android.minapi', str(MIN_ANDROID_API))
    set_option('android.ndk_api', str(MIN_ANDROID_API))
    set_option('icon.filename', '%(source.dir)s/assets/app_icon.png')
    set_option('android.release_artifact', 'apk')
    requirements = [item.strip() for item in get('requirements','python3,shiboken6,PySide6').split(',') if item.strip()]
    # Qt's directory picker retains READ only; the mobile storage worker uses
    # ContentResolver through this bridge to persist the granted WRITE access.
    if 'pyjnius' not in requirements:requirements.append('pyjnius')
    # Android's packaged OpenSSL has no portable system CA path. Keep an
    # explicit, reproducible Mozilla root bundle inside the Python payload.
    requirements=[value for value in requirements if not re.fullmatch(r'certifi(?:[<>=!~].*)?',value,re.I)]
    requirements.append(CERTIFI_REQUIREMENT)
    set_option('requirements', ','.join(requirements))
    extensions = [item.strip() for item in get('source.include_exts','py,png,jpg,kv,atlas').split(',') if item.strip()]
    for extension in ('py','java'):
        if extension not in extensions:extensions.append(extension)
    set_option('source.include_exts', ','.join(extensions))
    # Keep mobile sources separate from desktop/test sources and build reports.
    excludes = [item.strip() for item in get('source.exclude_dirs').split(',') if item.strip()]
    for directory in ('windows','scripts','docs','tests','android/tests','android/recipes','release','.android-build'):
        if directory not in excludes:excludes.append(directory)
    set_option('source.exclude_dirs', ','.join(excludes))
    run_number = environ.get('GITHUB_RUN_NUMBER')
    run_attempt = environ.get('GITHUB_RUN_ATTEMPT','1')
    if run_number:
        version_code = int(run_number)*100+int(run_attempt)
        if not 1 <= version_code <= 2_100_000_000:
            raise ValueError(f'Android versionCode is out of range: {version_code}')
        set_option('android.numeric_version',str(version_code))
    return text[:section.end()]+app+text[stop:]


def install_mobile_recipes(text,project_dir):
    """Add the Qt-compatible JNI recipe beside Qt's generated binding recipes."""
    config=configparser.ConfigParser(interpolation=None);config.read_string(text)
    project_dir=Path(project_dir).resolve()
    value=config['app'].get('p4a.local_recipes','').strip()
    if not value:raise ValueError('Qt did not generate p4a.local_recipes')
    value=value.replace('%(source.dir)s',str(project_dir))
    target=(project_dir/value).resolve()
    if not target.is_relative_to(project_dir):raise ValueError('Generated recipe directory must stay inside the project')
    source=Path(__file__).resolve().parents[1]/'android/recipes/pyjnius'
    if not source.is_dir():raise ValueError('Qt-compatible Pyjnius recipe is missing')
    shutil.copytree(source,target/'pyjnius',dirs_exist_ok=True,ignore=shutil.ignore_patterns('__pycache__','*.pyc'))


def main():
    spec = Path('buildozer.spec')
    if not spec.is_file():raise SystemExit('buildozer.spec was not generated')
    try:
        text=configure(spec.read_text(encoding='utf-8'))
        install_mobile_recipes(text,spec.resolve().parent)
    except (ValueError,TypeError) as error:raise SystemExit(str(error)) from error
    spec.write_text(text,encoding='utf-8')


if __name__ == '__main__':main()
