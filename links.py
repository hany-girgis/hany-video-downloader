"""Reduce incoming links to one public video and validate every share hop."""

import os
import re
from contextlib import contextmanager
from html.parser import HTMLParser
from time import monotonic
from urllib.parse import parse_qs, urljoin, urlsplit

import requests
from urllib3.exceptions import HTTPError

YT = "https://www.youtube.com/watch?v="
FB = "https://www.facebook.com/watch/?v="
SHARE = "https://www.facebook.com/share/"
SHORT = "https://fb.watch/"
TIKTOK = "https://www.tiktok.com"
GOOGLE_SHARE = "https://share.google/"
BAD_LINK = "Paste a direct link to a supported public video."
BAD_SHARE = (
    "Could not open this share link. Copy the public video URL from your browser."
)

_HOSTS = {
    "YouTube": (
        "youtube.com",
        "www.youtube.com",
        "m.youtube.com",
        "youtu.be",
        "www.youtu.be",
    ),
    "Facebook": (
        "facebook.com",
        "www.facebook.com",
        "m.facebook.com",
        "web.facebook.com",
        "fb.com",
        "fb.watch",
    ),
    "TikTok": (
        "tiktok.com",
        "www.tiktok.com",
        "m.tiktok.com",
        "vm.tiktok.com",
        "vt.tiktok.com",
    ),
    "Instagram": ("instagram.com", "www.instagram.com", "m.instagram.com"),
    "X / Twitter": (
        "x.com",
        "www.x.com",
        "m.x.com",
        "mobile.x.com",
        "twitter.com",
        "www.twitter.com",
        "m.twitter.com",
        "mobile.twitter.com",
    ),
    "Vimeo": ("vimeo.com", "www.vimeo.com", "player.vimeo.com"),
    "Dailymotion": (
        "dailymotion.com",
        "www.dailymotion.com",
        "touch.dailymotion.com",
        "dai.ly",
    ),
    "Streamable": ("streamable.com", "www.streamable.com"),
    "Google Share": ("share.google",),
}
_PLATFORM = {host: name for name, hosts in _HOSTS.items() for host in hosts}
_BAD_CHAR = re.compile(r"[\s\\\x00-\x1f\x7f]")
_SHARE_ID = r"[A-Za-z0-9_-]{3,100}"
_MAX_HTML = 1024 * 1024


def _parts(value):
    if not isinstance(value, str) or len(value) > 4096:
        raise ValueError(BAD_LINK)
    value = value.strip()
    if not value or _BAD_CHAR.search(value):
        raise ValueError(BAD_LINK)
    parts = urlsplit(
        value if re.match(r"[a-zA-Z][a-zA-Z0-9+.-]*://", value) else "https://" + value
    )
    if parts.scheme not in ("http", "https"):
        raise ValueError(BAD_LINK)
    return parts


def _query(parts):
    return parse_qs(parts.query, keep_blank_values=True, max_num_fields=80)


def _only(query, key):
    values = query.get(key, ())
    return values[0] if len(values) == 1 else ""


def platform(url):
    """Name the service of a normalized URL, before share expansion if needed."""
    try:
        return _PLATFORM[_parts(url).netloc.lower()]
    except (KeyError, ValueError):
        raise ValueError(BAD_LINK) from None


def normalize(value):
    try:
        parts = _parts(value)
        query = _query(parts)
    except ValueError:
        raise ValueError(BAD_LINK) from None
    host = parts.netloc.lower()
    path = parts.path.removesuffix("/")
    site = _PLATFORM.get(host)
    if site == "YouTube":
        if host.endswith("youtu.be"):
            video = path.removeprefix("/")
        elif path == "/watch":
            video = _only(query, "v")
        else:
            match = re.fullmatch(r"/(?:shorts|embed|live|v)/([\w-]+)", path)
            video = match[1] if match else ""
        if re.fullmatch(r"[a-zA-Z0-9_-]{11}", video):
            return YT + video
    elif site == "Facebook":
        if host == "fb.watch":
            if re.fullmatch("/" + _SHARE_ID, path):
                return SHORT + path[1:] + "/"
            raise ValueError(BAD_LINK)
        if re.fullmatch(r"/share/(?:v/|r/)?" + _SHARE_ID, path):
            return "https://www.facebook.com" + path + "/"
        if path in ("/watch", "/video.php", "/video/video.php"):
            video = _only(query, "v")
        else:
            match = re.fullmatch(
                r"/(?:reel|videos|[\w.-]+/videos(?:/[^/]+)?)/([0-9]+)", path
            )
            video = match[1] if match else ""
        if re.fullmatch(r"[0-9]{5,24}", video):
            return FB + video
    elif site == "TikTok":
        if host in ("vm.tiktok.com", "vt.tiktok.com"):
            if re.fullmatch("/" + _SHARE_ID, path):
                return "https://" + host + path + "/"
        elif re.fullmatch("/t/" + _SHARE_ID, path):
            return TIKTOK + path + "/"
        elif re.fullmatch(r"/(?:@[A-Za-z0-9_.-]{1,40}|share)/video/[0-9]{1,24}", path):
            return TIKTOK + path
        else:
            match = re.fullmatch(r"/embed/(?:v2/)?([0-9]{1,24})", path)
            if match:
                return TIKTOK + "/share/video/" + match[1]
    elif site == "Instagram":
        match = re.fullmatch(
            r"/(?:[A-Za-z0-9_.]{1,30}/)?(p|reel|reels)/([A-Za-z0-9_-]{1,32})", path
        )
        if match:
            kind = "p" if match[1] == "p" else "reel"
            return f"https://www.instagram.com/{kind}/{match[2]}/"
    elif site == "X / Twitter":
        match = re.fullmatch(
            r"/(?:[A-Za-z0-9_]{1,50}|i/web)/status/([0-9]{1,24})(/video/[1-9][0-9]?)?",
            path,
        )
        if match:
            return "https://x.com/i/web/status/" + match[1] + (match[2] or "")
    elif site == "Vimeo":
        prefix = "/video/" if host == "player.vimeo.com" else "/"
        match = re.fullmatch(prefix + r"([0-9]{1,20})", path)
        if match and "h" not in query:
            return "https://vimeo.com/" + match[1]
    elif site == "Dailymotion":
        prefix = "/" if host == "dai.ly" else r"/(?:embed/)?video/"
        match = re.fullmatch(prefix + r"([A-Za-z0-9]{1,24})(?:_[A-Za-z0-9_-]+)?", path)
        if match:
            return "https://www.dailymotion.com/video/" + match[1]
    elif site == "Streamable":
        match = re.fullmatch(r"/(?:[es]/)?([A-Za-z0-9]{1,24})", path)
        if match:
            return "https://streamable.com/" + match[1]
    elif site == "Google Share" and re.fullmatch("/" + _SHARE_ID, path):
        return GOOGLE_SHARE + path[1:]
    raise ValueError(BAD_LINK)


@contextmanager
def _response(url):
    with requests.Session() as session:
        session.trust_env = False
        if proxy := os.getenv("VIDEO_PROXY"):
            session.proxies.update({"https": proxy})
        with session.get(
            url,
            stream=True,
            timeout=(4, 7),
            allow_redirects=False,
            headers={"Accept-Encoding": "identity"},
        ) as response:
            yield response


def redirect(url):
    with _response(url) as response:
        if response.is_redirect:
            return response.headers["Location"]
    raise ValueError(BAD_SHARE)


def _google_page(url):
    deadline = monotonic() + 15
    body = bytearray()
    with _response(url) as response:
        media_type = response.headers.get("Content-Type", "").partition(";")[0].lower()
        encoding = response.headers.get("Content-Encoding", "identity").lower()
        if (
            response.status_code != 200
            or media_type != "text/html"
            or encoding != "identity"
        ):
            raise ValueError(BAD_SHARE)
        while True:
            chunk = response.raw.read1(16384)
            if monotonic() >= deadline or len(body) + len(chunk) > _MAX_HTML:
                raise ValueError(BAD_SHARE)
            if not chunk:
                return body.decode("utf-8", errors="replace")
            body.extend(chunk)


class _VideoLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.urls = []

    def handle_starttag(self, tag, attrs):
        if tag == "div":
            self.urls.extend(value for key, value in attrs if key == "data-vurl")


def _target(url, location):
    if not isinstance(location, str) or not location or _BAD_CHAR.search(location):
        raise ValueError(BAD_SHARE)
    return urljoin(url, location)


def _short_platform(url):
    if url.startswith((SHARE, SHORT)):
        return "Facebook"
    if url.startswith(
        (TIKTOK + "/t/", "https://vm.tiktok.com/", "https://vt.tiktok.com/")
    ):
        return "TikTok"
    return None


def _google_target(url, location, path):
    target = _target(url, location)
    parts = _parts(target)
    if (
        parts.scheme != "https"
        or parts.netloc.lower() != "www.google.com"
        or parts.path != path
        or parts.fragment
    ):
        raise ValueError(BAD_SHARE)
    return target, _query(parts)


def _expand_google(url, fetch, fetch_page):
    from catalog import identify

    bridge, query = _google_target(url, fetch(url), "/share.google")
    if query != {"q": [url.removeprefix(GOOGLE_SHARE)]}:
        raise ValueError(BAD_SHARE)
    search, query = _google_target(bridge, fetch(bridge), "/search")
    if (
        _only(query, "ibp") != "video"
        or not _only(query, "q")
        or not re.fullmatch(_SHARE_ID, _only(query, "docid"))
    ):
        raise ValueError(BAD_SHARE)
    parser = _VideoLinks()
    parser.feed(fetch_page(search))
    parser.close()
    videos = set()
    for candidate in parser.urls:
        if not candidate or not candidate.startswith(("https://", "http://")):
            raise ValueError(BAD_SHARE)
        normalized, _ = identify(candidate)
        if _short_platform(normalized) or normalized.startswith(GOOGLE_SHARE):
            raise ValueError(BAD_SHARE)
        videos.add(normalized)
    if len(videos) != 1:
        raise ValueError(BAD_SHARE)
    return videos.pop()


def expand(url, fetch=redirect, *, fetch_page=_google_page):
    """Resolve supported share URLs without following unchecked redirects."""
    url = normalize(url)
    short_site = _short_platform(url)
    try:
        if url.startswith(GOOGLE_SHARE):
            return _expand_google(url, fetch, fetch_page)
        if not short_site:
            return url
        seen = {url}
        for _ in range(4):
            target = normalize(_target(url, fetch(url)))
            if target in seen or platform(target) != short_site:
                break
            if not _short_platform(target):
                return target
            seen.add(target)
            url = target
    except (ValueError, requests.RequestException, HTTPError):
        pass
    raise ValueError(BAD_SHARE)
