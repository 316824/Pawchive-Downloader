"""Pinned project identity and exact old/new GitHub URL boundaries."""
from urllib.parse import quote, unquote, urlsplit, urljoin

OWNER = '316824'
# Verified against GitHub before migration; repository IDs survive renames.
REPOSITORY_ID = 1439447592
REPOSITORIES = frozenset({'pawchive-downloader', 'xphos'})
LATEST_API = f'https://api.github.com/repositories/{REPOSITORY_ID}/releases/latest'
RELEASES_API = f'https://api.github.com/repositories/{REPOSITORY_ID}/releases?per_page=20'
LEGACY_RELEASE_ROOT = 'https://github.com/316824/Pawchive-Downloader/releases/tag/'


def redirect_target(current, location):
    # urljoin strips literal controls; reject malformed headers first.
    if not isinstance(location,str) or not location or any(ord(c)<=32 or ord(c)==127 for c in location):
        return None
    try:return urljoin(current,location)
    except (ValueError,UnicodeError):return None


def _url(value, host, limit=2048):
    if not isinstance(value, str) or len(value)>limit or any(ord(c)<=32 or ord(c)==127 for c in value):
        return None
    try:
        url=urlsplit(value)
        if url.scheme!='https' or url.netloc.lower()!=host or url.fragment:
            return None
        decoded=unquote(url.path)
        if any(ord(c)<=32 or ord(c)==127 for c in decoded) or '\\' in decoded:
            return None
        if any(part in {'.','..'} for part in decoded.split('/')):
            return None
        return url
    except (ValueError,UnicodeError):
        return None


def _project(parts):
    return len(parts)>2 and parts[1].lower()==OWNER and parts[2].lower() in REPOSITORIES


def release_page(value):
    url=_url(value,'github.com',1024)
    if url is None or url.query:return None
    parts=url.path.split('/')
    if len(parts)!=6 or not _project(parts) or parts[3:5]!=['releases','tag']:return None
    tag=unquote(parts[5])
    if not tag or any(c in tag for c in '/\\'):return None
    return 'https://github.com/'+OWNER+'/'+parts[2]+'/releases/tag/'+quote(tag,safe=''),tag


def asset_url(value, tag=None, name=None):
    url=_url(value,'github.com',8192)
    if url is None or url.query:return None
    parts=url.path.split('/')
    if len(parts)!=7 or not _project(parts) or parts[3:5]!=['releases','download']:return None
    actual_tag,actual_name=map(unquote,parts[5:7])
    if (not actual_tag or any(c in actual_tag for c in '/\\') or not actual_name
            or actual_name in {'.','..'} or any(c in actual_name for c in '/\\:*?"<>|')
            or (tag is not None and actual_tag!=tag) or (name is not None and actual_name!=name)):
        return None
    return ('https://github.com/'+OWNER+'/'+parts[2]+'/releases/download/'+
            quote(actual_tag,safe='')+'/'+quote(actual_name,safe=''))


def api_url(value, *, listing=False):
    """A rename hop may change slug, never owner, repository ID or operation."""
    url=_url(value,'api.github.com')
    if url is None or url.query!=('per_page=20' if listing else ''):return None
    parts=url.path.split('/')
    operation=['releases'] if listing else ['releases','latest']
    numeric=parts[:3]==['','repositories',str(REPOSITORY_ID)] and parts[3:]==operation
    named=(len(parts)>4 and parts[1]=='repos' and parts[2].lower()==OWNER
           and parts[3].lower() in REPOSITORIES and parts[4:]==operation)
    return value if numeric or named else None
