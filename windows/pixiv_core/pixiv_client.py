"""Pixiv public-profile scanner and original-image URL resolver.

The scanner accepts the public ``/users/<id>/artworks`` page and extracts the
same artwork links and thumbnail URLs rendered by the Pixiv page.  Pixiv uses
React and may move data into JSON script tags, so parsing deliberately supports
both ordinary anchors and embedded JSON without depending on generated class
names.
"""
from __future__ import annotations

import json
import re
import threading
import time
from http.cookiejar import CookieJar
from dataclasses import replace
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional
from urllib.parse import parse_qs, urlencode, urljoin, urlparse, urlunparse

import requests
from bs4 import BeautifulSoup

from .models import Artwork, DownloadFile, DownloadPlan, ScanResult
from .session import has_login_cookie, session_user_id

PIXIV_WEB = "https://www.pixiv.net"
PIXIV_IMAGE_HOST = "i.pximg.net"
USER_ID_RE = re.compile(r"^[0-9]{1,20}$")
ARTWORK_PATH_RE = re.compile(r"^/artworks/([0-9]+)(?:/)?$")
IMAGE_EXT_RE = re.compile(r"\.(?:jpg|jpeg|png|gif|webp)$", re.I)
ORIGINAL_PATH_RE = re.compile(r"/img-original/img/[^?#]+", re.I)


class PixivError(RuntimeError):
    """A user-facing Pixiv request or parsing failure."""


class PixivAccessError(PixivError):
    pass


def validate_user_id(value: str | int) -> str:
    text = str(value).strip()
    if not USER_ID_RE.fullmatch(text):
        raise ValueError("Pixiv 画师 ID 必须是 1 到 20 位数字。")
    return text


def profile_url(user_id: str | int) -> str:
    return f"{PIXIV_WEB}/users/{validate_user_id(user_id)}/artworks"


def artwork_url(artwork_id: str | int) -> str:
    value = str(artwork_id).strip()
    if not value.isdigit():
        raise ValueError("Pixiv 作品 ID 必须是数字。")
    return f"{PIXIV_WEB}/artworks/{value}"


def _clean_text(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    return number if number >= 0 else default


def _image_url(value: Any) -> str:
    if not isinstance(value, str):
        return ""
    value = value.strip().replace("\\/", "/")
    if value.startswith("//"):
        value = "https:" + value
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or parsed.hostname != PIXIV_IMAGE_HOST:
        return ""
    return value


def _title_from_alt(value: str) -> str:
    text = _clean_text(value)
    # Pixiv's rendered thumbnails commonly end in “的插画”; remove only that
    # presentation suffix and keep the creator/title text intact.
    text = re.sub(r"\s*(?:的插画|のイラスト|のイラスト作品|illustration)\s*$", "", text, flags=re.I)
    return text or "未命名作品"


def _original_from_image(value: str) -> str:
    """Convert Pixiv thumbnail/master URLs to the original path when possible."""
    value = _image_url(value)
    if not value:
        return ""
    parsed = urlparse(value)
    path = parsed.path
    marker = "/img-original/"
    if marker in path:
        return urlunparse(("https", PIXIV_IMAGE_HOST, path, "", "", ""))
    marker_match = re.search(r"/(?:img-master|custom-thumb)/img/(.+)$", path, re.I)
    if not marker_match:
        return ""
    relative = marker_match.group(1)
    relative = re.sub(r"_(?:master|custom|square)\d+(?=\.[a-z0-9]+$)", "", relative, flags=re.I)
    return f"https://{PIXIV_IMAGE_HOST}/img-original/img/{relative}"


def _expand_original_pages(seed: str, page_count: int) -> tuple[str, ...]:
    """Expand one Pixiv preview/original URL into the artwork's page URLs.

    Pixiv keeps the dated path and ``_pN`` suffix stable between its master
    preview and original image.  This lets downloads work when the original
    anchor is injected only after a user clicks the image in the browser.
    """
    original = _original_from_image(seed) or _image_url(seed)
    if not original:
        return ()
    parsed = urlparse(original)
    if "/img-original/" not in parsed.path:
        return ()
    count = max(1, min(_safe_int(page_count, 1) or 1, 1000))
    match = re.search(r"_p\d+(?=\.[a-z0-9]+$)", parsed.path, flags=re.I)
    if not match:
        return (original,)
    urls = []
    for index in range(count):
        path = f"{parsed.path[:match.start()]}_p{index}{parsed.path[match.end():]}"
        urls.append(urlunparse(("https", PIXIV_IMAGE_HOST, path, "", "", "")))
    return tuple(urls)


def _iter_json_values(value: Any) -> Iterable[tuple[str, Any]]:
    if isinstance(value, Mapping):
        for key, child in value.items():
            yield str(key), child
            yield from _iter_json_values(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_json_values(child)


def _embedded_json(soup: BeautifulSoup) -> Iterable[Any]:
    for script in soup.find_all("script"):
        text = script.string or script.get_text()
        if not text or len(text) > 16 * 1024 * 1024:
            continue
        script_type = (script.get("type") or "").lower()
        script_id = (script.get("id") or "").lower()
        if script_type not in {"application/json", "application/ld+json"} and script_id not in {"__next_data__", "pixiv-data"}:
            continue
        try:
            yield json.loads(text)
        except (TypeError, ValueError, json.JSONDecodeError):
            continue


def _json_artworks(value: Any) -> Iterable[Artwork]:
    """Find artwork-shaped objects in Next.js/embedded Pixiv JSON."""
    candidates: list[Mapping[str, Any]] = []
    if isinstance(value, Mapping):
        candidates.append(value)
    candidates.extend(child for _key, child in _iter_json_values(value) if isinstance(child, Mapping))
    seen: set[tuple[str, str]] = set()
    for child in candidates:
        if not isinstance(child, Mapping):
            continue
        candidate_id = child.get("id") or child.get("illustId") or child.get("illust_id")
        if candidate_id is None or not str(candidate_id).isdigit():
            continue
        aid = str(candidate_id)
        candidate_url = child.get("url") or child.get("illustUrl") or child.get("href")
        if isinstance(candidate_url, str) and "/artworks/" in candidate_url:
            href = candidate_url
        else:
            href = f"/artworks/{aid}"
        parsed = urlparse(urljoin(PIXIV_WEB, href))
        if parsed.hostname not in {None, "www.pixiv.net", "pixiv.net"}:
            continue
        title = _clean_text(child.get("title") or child.get("illustTitle") or child.get("alt") or "未命名作品")
        urls_value = child.get("urls") if isinstance(child.get("urls"), Mapping) else {}
        cover = _image_url(child.get("url") or child.get("imageUrl") or child.get("urlSmall") or child.get("thumbnail")
                           or urls_value.get("small") or urls_value.get("thumb"))
        page_count = _safe_int(child.get("pageCount") or child.get("page_count") or child.get("illustPageCount"), 1) or 1
        originals: list[str] = []
        for name in ("original", "originalUrl", "urlOriginal", "urls"):
            raw = child.get(name)
            if isinstance(raw, str):
                # Normalize even a mislabeled ``original`` field that still
                # points at Pixiv's img-master preview.
                original = _original_from_image(raw) or _image_url(raw)
                if original:
                    originals.append(original)
            elif isinstance(raw, Mapping):
                for key, item in raw.items():
                    # ``small``/``thumb``/``regular`` are preview URLs.  A
                    # download target is accepted from the explicit original
                    # field only; detail-page parsing handles conversion from
                    # master previews when Pixiv omits that field.
                    if str(key).lower() not in {"original", "originalurl", "urloriginal"}:
                        continue
                    original = _original_from_image(item) or _image_url(item)
                    if original:
                        originals.append(original)
        marker = (aid, title)
        if marker in seen:
            continue
        seen.add(marker)
        yield Artwork(aid, _title_from_alt(title), f"{PIXIV_WEB}/artworks/{aid}", cover, page_count,
                      bool(child.get("isR18") or child.get("xRestrict")), tuple(dict.fromkeys(originals)))


def parse_artwork_list(html: str, *, base_url: str = PIXIV_WEB) -> tuple[Artwork, ...]:
    """Parse one rendered artwork-list page, including embedded JSON fallback."""
    if not isinstance(html, str) or len(html) > 64 * 1024 * 1024:
        raise ValueError("Pixiv 页面内容为空或超过安全大小限制。")
    soup = BeautifulSoup(html, "html.parser")
    found: dict[str, Artwork] = {}
    for anchor in soup.find_all("a", href=True):
        href = str(anchor.get("href", "")).split("?", 1)[0].split("#", 1)[0]
        match = ARTWORK_PATH_RE.fullmatch(href if href.startswith("/") else urlparse(href).path)
        if not match:
            continue
        aid = match.group(1)
        image = anchor.find("img")
        cover = _image_url(image.get("src") if image else "")
        alt = image.get("alt") if image else ""
        title = _title_from_alt(alt or anchor.get("aria-label") or f"Pixiv artwork {aid}")
        text = _clean_text(anchor.get_text(" ", strip=True))
        if title.startswith("Pixiv artwork") and text:
            title = text
        page_count = 1
        # The rendered multi-page card contains a numeric span beside a copy
        # icon.  Restrict extraction to small numeric text inside the anchor.
        for number in re.findall(r"(?<!\d)(\d{1,3})(?!\d)", anchor.get_text(" ", strip=True)):
            value = _safe_int(number)
            if value > 1:
                page_count = value
        found.setdefault(aid, Artwork(aid, title, f"{PIXIV_WEB}/artworks/{aid}", cover, page_count,
                                       "R-18" in anchor.get_text(" ", strip=True), ()))
    for data in _embedded_json(soup):
        for item in _json_artworks(data):
            previous = found.get(item.artwork_id)
            if previous is None:
                found[item.artwork_id] = item
            else:
                found[item.artwork_id] = replace(
                    previous,
                    title=item.title if item.title != "未命名作品" else previous.title,
                    cover_url=previous.cover_url or item.cover_url,
                    page_count=max(previous.page_count, item.page_count),
                    is_r18=previous.is_r18 or item.is_r18,
                    original_urls=tuple(dict.fromkeys(previous.original_urls + item.original_urls)),
                )
    return tuple(found.values())


def parse_artwork_detail(html: str, artwork: Artwork | None = None) -> Artwork:
    """Resolve all original image URLs from a Pixiv artwork detail page."""
    soup = BeautifulSoup(html, "html.parser")
    aid = artwork.artwork_id if artwork else ""
    if not aid:
        for value in (soup.find("meta", property="al:ios:url"), soup.find("meta", property="og:url")):
            content = value.get("content", "") if value else ""
            match = re.search(r"/artworks/(\d+)", content)
            if match:
                aid = match.group(1); break
    if not aid:
        match = re.search(r"/artworks/(\d+)", html)
        aid = match.group(1) if match else "unknown"
    urls: list[str] = []
    # Pixiv initially renders an img-master element, while the clickable
    # full-size wrapper already carries the img-original href.  Prefer that
    # link so downloads do not depend on simulating a browser zoom click.
    for anchor in soup.find_all("a", href=True):
        candidate = _image_url(anchor.get("href"))
        if candidate and "/img-original/" in urlparse(candidate).path:
            urls.append(candidate)
    for image in soup.find_all("img", src=True):
        candidate = _image_url(image.get("src"))
        original = _original_from_image(candidate)
        if original:
            urls.append(original)
    for data in _embedded_json(soup):
        for key, value in _iter_json_values(data):
            if key.lower() not in {"original", "originalurl", "urloriginal", "urls"}:
                continue
            values = value.values() if isinstance(value, Mapping) else (value,)
            for item in values:
                if isinstance(item, str):
                    original = _original_from_image(item) or _image_url(item)
                    if original:
                        urls.append(original)
    # Some React payloads are embedded in escaped script text instead of a
    # parseable application/json tag.  Extract only Pixiv img-original URLs.
    escaped = html.replace("\\/", "/").replace("\\u002F", "/")
    urls.extend(re.findall(
        r"https://i\.pximg\.net/img-original/img/[A-Za-z0-9_./%-]+",
        escaped,
        flags=re.I,
    ))
    urls = list(dict.fromkeys(urls))
    title = artwork.title if artwork else "未命名作品"
    cover = artwork.cover_url if artwork else ""
    count = max(1, len(urls), artwork.page_count if artwork else 1)
    return Artwork(aid, title, artwork.artwork_url if artwork else artwork_url(aid), cover, count,
                   artwork.is_r18 if artwork else False, tuple(urls))


class PixivClient:
    """Bounded requests client for public Pixiv pages.

    Pixiv may require a logged-in browser session for age-restricted or private
    work.  The caller can pass a cookie mapping or a Netscape cookie file; no
    credentials are hard-coded or persisted by this class.
    """
    def __init__(self, *, cookies: Optional[Mapping[str, str] | CookieJar] = None,
                 cookie_file: str | Path | None = None, timeout: tuple[float, float] = (10, 30)):
        self.timeout = timeout
        self.request_interval = 0.35
        self._request_lock = threading.Lock()
        self._last_request_at = 0.0
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/128 Safari/537.36",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.7",
            "Referer": PIXIV_WEB + "/",
        })
        if cookies:
            if isinstance(cookies, CookieJar):
                for cookie in cookies:
                    self.session.cookies.set(
                        str(cookie.name), str(cookie.value),
                        domain=str(cookie.domain or ""), path=str(cookie.path or "/"),
                    )
            else:
                # JSON exports contain only name/value pairs.  Scope these
                # values to Pixiv instead of creating domainless cookies that
                # would be sent to every HTTPS host and could not be checked
                # by ``has_login_cookie``.
                for name, value in cookies.items():
                    self.session.cookies.set(
                        str(name), str(value), domain=".pixiv.net", path="/"
                    )
        if cookie_file:
            self._load_netscape_cookies(cookie_file)

    def _load_netscape_cookies(self, cookie_file: str | Path) -> None:
        path = Path(cookie_file).expanduser().resolve(strict=True)
        if not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
            raise ValueError("Cookie 文件不存在或超过安全大小限制。")
        for line in path.read_text(encoding="utf-8", errors="strict").splitlines():
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            domain = parts[0].lstrip(".").lower()
            if len(parts) >= 7 and (domain == "pixiv.net" or domain.endswith(".pixiv.net")):
                self.session.cookies.set(parts[5], parts[6], domain=parts[0])

    def _throttle_request(self):
        with self._request_lock:
            now = time.monotonic()
            wait = self.request_interval - (now - self._last_request_at)
            if wait > 0:
                time.sleep(wait)
            self._last_request_at = time.monotonic()

    @staticmethod
    def _retry_delay(response, attempt: int) -> float:
        value = ""
        if response is not None:
            value = str(response.headers.get("Retry-After") or "").strip()
        try:
            delay = float(value)
        except (TypeError, ValueError):
            delay = 1.25 * (2 ** attempt)
        return min(30.0, max(0.5, delay))

    @staticmethod
    def _retryable_response(response, error=None) -> bool:
        status = getattr(response, "status_code", 0) or 0
        if status == 429 or status >= 500:
            return True
        return isinstance(error, (requests.Timeout, requests.ConnectionError,
                                  requests.exceptions.ChunkedEncodingError,
                                  requests.exceptions.SSLError))

    def get(self, url: str) -> str:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {"www.pixiv.net", "pixiv.net"}:
            raise ValueError("只允许访问 Pixiv 网页地址。")
        for attempt in range(4):
            response = None
            try:
                self._throttle_request()
                response = self.session.get(url, timeout=self.timeout)
                response.raise_for_status()
                if len(response.content) > 64 * 1024 * 1024:
                    raise PixivAccessError("Pixiv 页面超过安全大小限制。")
                return response.text
            except PixivAccessError:
                raise
            except requests.RequestException as exc:
                if attempt < 3 and self._retryable_response(response, exc):
                    time.sleep(self._retry_delay(response, attempt))
                    continue
                raise PixivAccessError(f"Pixiv 页面请求失败：{exc}") from exc
            finally:
                if response is not None:
                    response.close()
        raise PixivAccessError("Pixiv 页面请求失败。")

    def verify_login(self) -> str:
        """Verify a supplied Pixiv session before an authenticated scan.

        A PHPSESSID can remain in a browser or imported cookie file after the
        account session has expired.  Treating that cookie as authenticated
        makes Pixiv return only the public subset of a profile, which looks
        like a successful but incomplete scan.  A fresh homepage check keeps
        the UI from reporting a stale login as valid.
        """
        if not has_login_cookie(self.session.cookies):
            return ""
        try:
            html = self.get(f"{PIXIV_WEB}/")
        except PixivError as exc:
            raise PixivAccessError("无法验证 Pixiv 登录态，请检查网络后重试。") from exc
        user_id = session_user_id(html)
        if not user_id:
            raise PixivAccessError("Pixiv 登录态已失效，请重新登录后再扫描。")
        return user_id

    def _ajax(self, path: str) -> Mapping[str, Any]:
        """Read a Pixiv AJAX response used by the rendered “view all” grid."""
        url = urljoin(PIXIV_WEB, path)
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in {"www.pixiv.net", "pixiv.net"}:
            raise ValueError("只允许访问 Pixiv AJAX 地址。")
        for attempt in range(4):
            response = None
            try:
                self._throttle_request()
                response = self.session.get(url, timeout=self.timeout)
                response.raise_for_status()
                if len(response.content) > 32 * 1024 * 1024:
                    raise PixivAccessError("Pixiv AJAX 响应超过安全大小限制。")
                payload = response.json()
                break
            except PixivAccessError:
                raise
            except (requests.RequestException, ValueError) as exc:
                if attempt < 3 and self._retryable_response(response, exc):
                    time.sleep(self._retry_delay(response, attempt))
                    continue
                raise PixivAccessError(f"Pixiv AJAX 请求失败：{exc}") from exc
            finally:
                if response is not None:
                    response.close()
        else:
            raise PixivAccessError("Pixiv AJAX 请求失败。")
        if not isinstance(payload, Mapping) or not isinstance(payload.get("body"), Mapping):
            raise PixivAccessError("Pixiv AJAX 响应格式不完整。")
        return payload["body"]

    def _scan_view_all(self, user_id: str, *, max_items: int) -> tuple[Artwork, ...]:
        """Use Pixiv's own profile-all endpoint behind the “查看全部” grid.

        The public HTML is React-rendered and can contain only the first row.
        This endpoint is the same data source used when the page expands the
        grid, so it keeps scanning deterministic without browser automation.
        """
        body = self._ajax(f"/ajax/user/{user_id}/profile/all?lang=zh")
        # Pixiv separates the profile's "插画" and "漫画" tabs in this
        # response.  The UI's combined 插画·漫画 count is the union of both.
        values: dict[str, Any] = {}
        for key in ("illusts", "manga"):
            group = body.get(key)
            if isinstance(group, Mapping):
                for artwork_id, item in group.items():
                    values.setdefault(str(artwork_id), item)
        if not values:
            return ()
        result: list[Artwork] = []
        for artwork_id in values:
            if len(result) >= max_items or not str(artwork_id).isdigit():
                break
            try:
                detail = self._ajax(f"/ajax/illust/{artwork_id}?lang=zh")
            except PixivError:
                result.append(Artwork(str(artwork_id), "未命名作品", artwork_url(artwork_id), "", 1, False, ()))
                continue
            urls = detail.get("urls") if isinstance(detail.get("urls"), Mapping) else {}
            title = _title_from_alt(detail.get("title") or "未命名作品")
            cover = _image_url(urls.get("squareMedium") or urls.get("small") or urls.get("thumb"))
            page_count = _safe_int(detail.get("pageCount"), 1) or 1
            originals: list[str] = []
            single = detail.get("metaSinglePage")
            if isinstance(single, Mapping):
                value = _original_from_image(single.get("originalImageUrl")) or _image_url(single.get("originalImageUrl"))
                if value:
                    originals.append(value)
            pages = detail.get("metaPages")
            if isinstance(pages, list):
                for page in pages:
                    if not isinstance(page, Mapping):
                        continue
                    page_urls = page.get("imageUrls") if isinstance(page.get("imageUrls"), Mapping) else {}
                    value = _original_from_image(page_urls.get("original")) or _image_url(page_urls.get("original"))
                    if value:
                        originals.append(value)
            result.append(Artwork(str(artwork_id), title, artwork_url(artwork_id), cover,
                                  page_count, bool(detail.get("xRestrict")), tuple(dict.fromkeys(originals))))
        return tuple(result)

    def scan_user(self, user_id: str | int, *, max_pages: int = 100) -> ScanResult:
        user_id = validate_user_id(user_id)
        if not isinstance(max_pages, int) or not 1 <= max_pages <= 500:
            raise ValueError("扫描页数必须在 1 到 500 之间。")
        # Verify a cookie-backed session before reading the profile.  Without
        # this check an expired session can silently degrade to public results.
        self.verify_login()
        entries: dict[str, Artwork] = {}
        pages = 0
        for page in range(1, max_pages + 1):
            url = profile_url(user_id)
            if page > 1:
                url += "?" + urlencode({"p": page})
            html = self.get(url)
            current = parse_artwork_list(html, base_url=url)
            pages = page
            before = len(entries)
            for item in current:
                entries.setdefault(item.artwork_id, item)
            # A page with no new artwork is the stable end marker for both the
            # regular paginator and Pixiv's “查看全部” client-rendered view.
            if not current or len(entries) == before:
                break
            if len(current) < 1:
                break
        # The HTML page may stop at the first visible row until the user clicks
        # “查看全部”. Merge the same expanded-grid data source when available;
        # the HTML result remains a graceful fallback for older Pixiv pages.
        try:
            expanded = self._scan_view_all(user_id, max_items=max_pages * 48)
        except PixivError:
            expanded = ()
        for item in expanded:
            previous = entries.get(item.artwork_id)
            if previous is None:
                entries[item.artwork_id] = item
            else:
                entries[item.artwork_id] = replace(
                    previous,
                    title=item.title if item.title != "未命名作品" else previous.title,
                    cover_url=previous.cover_url or item.cover_url,
                    page_count=max(previous.page_count, item.page_count),
                    is_r18=previous.is_r18 or item.is_r18,
                    original_urls=tuple(dict.fromkeys(previous.original_urls + item.original_urls)),
                )
        # ``ScanSummary``/``ScanResult`` in models.py exposes the public
        # ``illustrations`` collection used by both the CLI and the Qt UI.
        return ScanResult(user_id, profile_url(user_id), tuple(entries.values()), pages,
                          pages >= max_pages)

    def resolve_artwork(self, item: Artwork) -> Artwork:
        if item.original_urls and len(item.original_urls) >= max(1, item.page_count):
            return item
        # The profile scan already has a Pixiv master/custom thumbnail.  Use
        # its stable dated path first; this avoids one detail-page request for
        # every artwork and greatly reduces 429 responses during large jobs.
        cover_urls = _expand_original_pages(item.cover_url, item.page_count)
        if len(cover_urls) >= max(1, item.page_count):
            return replace(item, original_urls=cover_urls,
                           page_count=max(item.page_count, len(cover_urls)))
        resolved = parse_artwork_detail(self.get(item.artwork_url), item)
        seeds = list(resolved.original_urls) or [resolved.cover_url, item.cover_url]
        fallback: list[str] = []
        for seed in seeds:
            fallback.extend(_expand_original_pages(seed, resolved.page_count or item.page_count))
            if fallback:
                break
        urls = tuple(dict.fromkeys(resolved.original_urls + tuple(fallback)))
        return replace(resolved, original_urls=urls,
                       page_count=max(resolved.page_count, len(urls), item.page_count))

    def build_plan(self, user_id: str | int, artworks: Iterable[Artwork], *, folder: str | Path) -> DownloadPlan:
        """Resolve selected works and create deterministic file names."""
        user_id = validate_user_id(user_id)
        root = Path(folder).expanduser().resolve()
        root.mkdir(parents=True, exist_ok=True)
        items: list[DownloadFile] = []
        for artwork in artworks:
            resolved = self.resolve_artwork(artwork)
            for index, url in enumerate(resolved.original_urls, 1):
                parsed = urlparse(url)
                suffix = Path(parsed.path).suffix.lower()
                if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp"}:
                    suffix = ".jpg"
                items.append(DownloadFile(resolved.artwork_id, index, url,
                                          f"{resolved.artwork_id}_{index:02d}{suffix}",
                                          resolved.safe_title, resolved.artwork_url))
        return DownloadPlan(user_id, tuple(items))
