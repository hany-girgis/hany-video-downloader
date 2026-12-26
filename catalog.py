"""Select dedicated extractors from the installed build, never its generic fallback."""

import re
from urllib.parse import urlsplit

from yt_dlp.extractor import list_extractor_classes

import links

FEATURED = [
    "YouTube",
    "Facebook",
    "TikTok",
    "Instagram",
    "X",
    "Vimeo",
    "Dailymotion",
    "Streamable",
    "Reddit",
    "Twitch",
    "Pinterest",
    "Google Drive",
    "Google Share",
]
SKIP = re.compile(
    r"generic|commonmistakes|unsupported|testurl|search|:user|:feed|:playlist|:channel|:profile|"
    r"login|redirect|:live$|livestream|:stream$|:album|:collection|:series|:tab$|:shortener|"
    r"music|spotify|deezer|bandcamp|soundcloud|mixcloud|audiomack|audio|radio|podcast|"
    r"^(?:blob|podcasts|youtubetab|youtubefeed|youtubehistory|youtubeplaylist|facebookpluginsvideo)$",
    re.IGNORECASE,
)
CLASSES = tuple(
    ie
    for ie in list_extractor_classes()
    if ie.working()
    and ie._ENABLED
    and ie._VALID_URL
    and (
        ie.is_suitable(17)
        or ie.ie_key()
        in {
            "Youtube",
            "Twitter",
            "Reddit",
            "Dailymotion",
            "Bluesky",
            "KickClip",
            "KickVOD",
            "CDA",
            "Mxplayer",
            "OnDemandKorea",
            "YandexVideo",
        }
    )
    and ie._RETURN_TYPE != "playlist"
    and not SKIP.search(ie.IE_NAME)
    and not SKIP.search(ie.ie_key())
    and ie._module
    not in {"yt_dlp.extractor.unsupported", "yt_dlp.extractor.genericembeds"}
)
KEYS = {ie.ie_key() for ie in CLASSES}
NAMES = sorted({ie.IE_NAME for ie in CLASSES}, key=str.lower)
CORE = (
    "youtube.com",
    "youtu.be",
    "facebook.com",
    "fb.com",
    "fb.watch",
    "instagram.com",
    "share.google",
    "google.com",
    "tiktok.com",
    "twitter.com",
    "x.com",
    "dailymotion.com",
    "dai.ly",
    "vimeo.com",
    "streamable.com",
)


def extra(raw):
    if (
        not isinstance(raw, str)
        or len(raw) > 2048
        or re.search(r"[\s\\\x00-\x1f\x7f]", raw)
    ):
        return None
    try:
        url = urlsplit(raw)
    except ValueError:
        return None
    host = url.netloc.lower()
    if (
        url.scheme not in ("http", "https")
        or not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]{0,62}\.)+[a-z]{2,40}", host)
        or any(host == h or host.endswith("." + h) for h in CORE if h != "google.com")
        or host in ("google.com", "www.google.com")
        or host.endswith(
            (
                ".internal",
                ".local",
                ".localhost",
                ".onion",
                ".test",
                ".invalid",
                ".arpa",
                ".home",
            )
        )
    ):
        return None
    if len(url.path) < 2 or re.search(
        r"(?:^|&)(?:access_token|authorization|password|cookie|api_key|token)=",
        url.query,
        re.IGNORECASE,
    ):
        return None
    clean = url._replace(scheme="https", netloc=host, fragment="").geturl()
    for ie in CLASSES:
        if ie.suitable(clean):
            return clean, ie.IE_NAME
    return None


def identify(raw):
    try:
        normalized = links.normalize(raw)
    except ValueError:
        found = extra(raw)
        if found:
            return found
        raise ValueError("Use a public video link from a supported site.") from None
    return normalized, links.platform(normalized)


def resolve(url):
    if url.startswith(
        (
            "https://share.google/",
            "https://www.facebook.com/share/",
            "https://fb.watch/",
            "https://vm.tiktok.com/",
            "https://vt.tiktok.com/",
            "https://www.tiktok.com/t/",
        )
    ):
        return identify(links.expand(url))
    return identify(url)
