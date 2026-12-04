"""Display/source helpers for artist records; no downloader or path policy."""
from __future__ import annotations

import re
from urllib.parse import urlparse

PIXIV_PROFILE_RE = re.compile(r'^https://(?:www\.)?pixiv\.net/(?:[a-z]{2}/)?users/([0-9]{1,20})/?$', re.I)
PIXIV_POST_RE = re.compile(r'^https://(?:www\.)?pixiv\.net/(?:[a-z]{2}/)?artworks/([0-9]{1,20})/?$', re.I)


def pixiv_profile(value):
    match = PIXIV_PROFILE_RE.fullmatch(str(value or '').strip())
    return f'https://www.pixiv.net/users/{match[1]}' if match else ''


def pixiv_post(value):
    match = PIXIV_POST_RE.fullmatch(str(value or '').strip())
    return f'https://www.pixiv.net/artworks/{match[1]}' if match else ''


def source_for_profile(value):
    return 'pixiv' if pixiv_profile(value) else 'pawchive'


def source_label(value):
    if pixiv_profile(value):
        return 'Pixiv'
    match = re.fullmatch(r'https://pawchive\.pw/([a-z]+)/user/[^/?#]+/?', str(value or ''), re.I)
    return 'Pawchive · ' + match[1].title() if match else 'Pawchive'


def pixiv_image_url(value):
    """Only Pixiv's image CDN is allowed in stored portable previews."""
    try:
        url = urlparse(str(value or ''))
        return bool(url.scheme == 'https' and url.hostname == 'i.pximg.net'
                    and not url.username and not url.password and url.port in (None, 443))
    except ValueError:
        return False


def pixiv_provider(owner=None, *, data_dir=None):
    """Resolve a GUI-owned manager once before handing it to byte-only workers."""
    current = owner
    seen = set()
    for _ in range(16):
        if current is None or id(current) in seen:
            break
        seen.add(id(current))
        manager = getattr(current, '_pixiv_manager', None)
        if manager is not None:
            return manager
        services = getattr(current, 'services', None)
        store = getattr(services, 'store', None) or getattr(current, 'state_store', None)
        data_dir = data_dir or getattr(store, 'data_dir', None)
        parent = getattr(current, 'parent_window', None)
        if parent is None:
            accessor = getattr(current, 'parent', None)
            parent = accessor() if callable(accessor) else None
        current = parent
    from pixiv_plugin import PixivDownloader
    return PixivDownloader(data_dir=data_dir)
