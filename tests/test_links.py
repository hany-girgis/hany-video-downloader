from contextlib import nullcontext
from io import BytesIO
from types import SimpleNamespace

import pytest

import links
from links import expand, normalize, platform

YT = "https://www.youtube.com/watch?v=lX5iVyfF3N0"
FB = "https://www.facebook.com/watch/?v=1234567890"


@pytest.mark.parametrize(
    "url,expected",
    [
        ("youtu.be/lX5iVyfF3N0?si=abc", YT),
        ("https://m.youtube.com/shorts/lX5iVyfF3N0", YT),
        (YT + "&list=foo", YT),
        ("https://www.facebook.com/NASA/videos/1234567890/?utm_source=foo", FB),
        ("https://m.facebook.com/reel/1234567890/", FB),
        ("https://www.facebook.com/watch/?v=1234567890&ref=share", FB),
        (
            "https://www.facebook.com/share/v/Abc789/?mibextid=foo",
            "https://www.facebook.com/share/v/Abc789/",
        ),
    ],
)
def test_supported(url, expected):
    assert normalize(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        None,
        {},
        1,
        "",
        "file:///tmp/test",
        "https://localhost",
        "https://example.com",
        "https://youtube.com.example.org/watch?v=lX5iVyfF3N0",
        "https://www.youtube.com@127.0.0.1/watch?v=lX5iVyfF3N0",
        "http://localhost@youtu.be/lX5iVyfF3N0",
        "https://facebook.com/login",
        "https://youtube.com/playlist?list=abc",
        "youtube.com/watch?v=1",
        "https://www.facebook.com/l.php?u=http://localhost",
        "https://fb.watch/../",
        "https://[::",
        "https://youtube.com:8081/watch?v=lX5iVyfF3N0",
    ],
)
def test_rejected(url):
    with pytest.raises(ValueError):
        normalize(url)


def test_external_redirect_never_followed():
    seen = []

    def malicious(url):
        seen.append(url)
        return "http://127.0.0.1/"

    with pytest.raises(ValueError):
        expand("https://fb.watch/abc123/", fetch=malicious)
    assert seen == ["https://fb.watch/abc123/"]
    assert expand("https://fb.watch/abc123/", fetch=lambda _: FB) == FB


@pytest.mark.parametrize(
    "url,canonical,site",
    [
        ("youtu.be/lX5iVyfF3N0?url=https://example.org", YT, "YouTube"),
        ("fb.watch/abc123", "https://fb.watch/abc123/", "Facebook"),
        (
            "tiktok.com/@Example/video/7321234567890123456?lang=en",
            "https://www.tiktok.com/@Example/video/7321234567890123456",
            "TikTok",
        ),
        (
            "www.tiktok.com/t/ZT123abc?is_from_webapp=1",
            "https://www.tiktok.com/t/ZT123abc/",
            "TikTok",
        ),
        ("vm.tiktok.com/ZM123abc", "https://vm.tiktok.com/ZM123abc/", "TikTok"),
        ("vt.tiktok.com/ZS123abc", "https://vt.tiktok.com/ZS123abc/", "TikTok"),
        (
            "instagram.com/reels/Clip_ABC/?igsh=abc",
            "https://www.instagram.com/reel/Clip_ABC/",
            "Instagram",
        ),
        (
            "www.instagram.com/p/Post_123/",
            "https://www.instagram.com/p/Post_123/",
            "Instagram",
        ),
        (
            "www.instagram.com/example/reel/Clip_ABC/",
            "https://www.instagram.com/reel/Clip_ABC/",
            "Instagram",
        ),
        (
            "mobile.twitter.com/example/status/1234567890123?s=20",
            "https://x.com/i/web/status/1234567890123",
            "X / Twitter",
        ),
        (
            "x.com/example/status/1234567890123/video/2",
            "https://x.com/i/web/status/1234567890123/video/2",
            "X / Twitter",
        ),
        ("www.vimeo.com/12345678?share=copy", "https://vimeo.com/12345678", "Vimeo"),
        ("player.vimeo.com/video/12345678", "https://vimeo.com/12345678", "Vimeo"),
        (
            "dailymotion.com/video/x7abc3_test-title?playlist=x23",
            "https://www.dailymotion.com/video/x7abc3",
            "Dailymotion",
        ),
        ("dai.ly/x7abc3", "https://www.dailymotion.com/video/x7abc3", "Dailymotion"),
        (
            "www.streamable.com/e/abc123?src=tool",
            "https://streamable.com/abc123",
            "Streamable",
        ),
        (
            "share.google/JP5SZrudPOyFGyAtE?utm_source=share",
            "https://share.google/JP5SZrudPOyFGyAtE",
            "Google Share",
        ),
    ],
)
def test_supported_public_platforms(url, canonical, site):
    assert normalize(url) == canonical
    assert normalize(canonical) == canonical
    assert platform(canonical) == site


@pytest.mark.parametrize(
    "url",
    [
        "https://www.tiktok.com/@example",
        "https://www.tiktok.com/@example/photo/12345",
        "https://vm.tiktok.com/https://127.0.0.1/",
        "https://www.instagram.com/reels/audio/12345",
        "https://www.instagram.com/stories/example/12345",
        "https://www.instagram.com/reel/%2F",
        "https://www.instagram.com:443/reel/Abc123",
        "https://www.instagram.com./reel/Abc123",
        "https://x.com/example/status/media",
        "https://x.com/example/status/1234567890/photo/1",
        "https://vimeo.com/1234567890/private",
        "https://player.vimeo.com/video/1234567890?h=abc",
        "https://vimeo.com/showcase/1234567890",
        "https://www.dailymotion.com/playlist/x12345",
        "https://streamable.com/abc123.mp4",
        "https://streamable.com/abc123//",
        "https://share.google/../abc123",
        "https://share.google/@example.org",
        "https://www.google.com/search?ibp=video&docid=abc&q=some+query",
        YT + "&v=RKDu0B24pS0",
    ],
)
def test_rejects_non_video_or_malformed_links(url):
    with pytest.raises(ValueError):
        normalize(url)


def test_tiktok_short_chain():
    short = "https://vm.tiktok.com/ZM123abc/"
    next_short = "https://www.tiktok.com/t/ZT123abc/"
    video = "https://www.tiktok.com/@Example/video/7321234567890123456"
    targets = {short: next_short + "?share=1", next_short: video + "?tracker=123"}

    assert expand(short, fetch=targets.__getitem__) == video


@pytest.mark.parametrize(
    "location", [YT, "http://127.0.0.1/", "/ZM123abc/", " https://vm.tiktok.com/abc/"]
)
def test_tiktok_short_cannot_leave_platform_or_loop(location):
    seen = []

    def fetch(url):
        seen.append(url)
        return location

    url = "https://vm.tiktok.com/ZM123abc/"
    with pytest.raises(ValueError, match="public video URL"):
        expand(url, fetch=fetch)
    assert seen == [url]


GOOGLE_SHORT = "https://share.google/JP5SZrudPOyFGyAtE"
GOOGLE_BRIDGE = "https://www.google.com/share.google?q=JP5SZrudPOyFGyAtE"
GOOGLE_SEARCH = "https://www.google.com/search?q=demo&docid=D1feq7eqnrX54M&ibp=video"


@pytest.fixture
def google_fetch():
    steps = {GOOGLE_SHORT: GOOGLE_BRIDGE, GOOGLE_BRIDGE: GOOGLE_SEARCH}
    return steps.__getitem__


@pytest.mark.parametrize(
    "video",
    [
        "https://www.reddit.com/r/test/comments/abcde/test/",
        "https://www.twitch.tv/videos/123456789",
    ],
)
def test_google_resolves_catalog_video(google_fetch, video):
    html = f'<div data-vurl="{video}"></div>'
    assert expand(GOOGLE_SHORT, fetch=google_fetch, fetch_page=lambda _: html) == video


def test_google_resolves_explicit_video_marker(google_fetch):
    def page(url):
        assert url == GOOGLE_SEARCH
        return f"""
            <a href="{YT}">Unrelated search result</a>
            <script>let unrelated = '<div data-vurl="{YT}">';</script>
            <div data-vurl="https://www.youtube.com/watch?v=RKDu0B24pS0&amp;utm_source=share"></div>
        """

    assert expand(GOOGLE_SHORT, fetch=google_fetch, fetch_page=page) == (
        "https://www.youtube.com/watch?v=RKDu0B24pS0"
    )


@pytest.mark.parametrize(
    "html",
    [
        f'<a href="{YT}">Plain result</a>',
        f'<div data-vurl="{YT}"></div><div data-vurl="{FB}"></div>',
        '<div data-vurl="https://example.com/video"></div>',
        '<div data-vurl="https://vm.tiktok.com/ZM123abc/"></div>',
        f'<div data-vurl="{GOOGLE_SHORT}"></div>',
        '<div data-vurl="//www.youtube.com/watch?v=RKDu0B24pS0"></div>',
    ],
)
def test_google_rejects_missing_ambiguous_or_invalid_markers(google_fetch, html):
    with pytest.raises(ValueError, match="public video URL"):
        expand(GOOGLE_SHORT, fetch=google_fetch, fetch_page=lambda _: html)


@pytest.mark.parametrize(
    "location",
    [
        "https://google.com.evil.example/search?q=demo&docid=abc&ibp=video",
        "https://www.google.com@127.0.0.1/search?q=demo&docid=abc&ibp=video",
        "http://www.google.com/search?q=demo&docid=abc&ibp=video",
        "/search?q=demo&ibp=video",
        "/search?q=demo&docid=abc&ibp=video&ibp=any",
        "/search?q=demo&docid=abc",
        "/url?q=https://127.0.0.1/",
    ],
)
def test_google_checks_search_before_reading_page(location):
    calls = {GOOGLE_SHORT: GOOGLE_BRIDGE, GOOGLE_BRIDGE: location}

    def forbidden(_):
        pytest.fail("unchecked Google target was fetched")

    with pytest.raises(ValueError, match="public video URL"):
        expand(GOOGLE_SHORT, fetch=calls.__getitem__, fetch_page=forbidden)


def test_google_checks_bridge_matches_shared_token():
    seen = []

    def fetch(url):
        seen.append(url)
        return GOOGLE_BRIDGE.replace("JP5SZrudPOyFGyAtE", "another-token")

    with pytest.raises(ValueError, match="public video URL"):
        expand(GOOGLE_SHORT, fetch=fetch)
    assert seen == [GOOGLE_SHORT]


@pytest.mark.parametrize("url", [YT, FB, "https://vimeo.com/123456"])
def test_direct_links_do_not_fetch(url):
    def forbidden(_):
        pytest.fail("direct link was fetched")

    assert expand(url, fetch=forbidden, fetch_page=forbidden) == url


@pytest.mark.parametrize(
    "status,media_type,encoding,body,times",
    [
        (302, "text/html", "identity", b"<div></div>", (0,)),
        (200, "text/plain", "identity", b"<div></div>", (0,)),
        (200, "text/html", "gzip", b"<div></div>", (0,)),
        (200, "text/html", "identity", b"x" * (links._MAX_HTML + 1), None),
        (200, "text/html", "identity", b"<div></div>", (0, 16)),
    ],
)
def test_google_rejects_unexpected_or_unbounded_http_responses(
    monkeypatch, status, media_type, encoding, body, times
):
    response = SimpleNamespace(
        status_code=status,
        headers={"Content-Type": media_type, "Content-Encoding": encoding},
        raw=BytesIO(body),
    )
    monkeypatch.setattr(links, "_response", lambda _: nullcontext(response))
    clock = (lambda: 0) if times is None else iter(times).__next__
    monkeypatch.setattr(links, "monotonic", clock)

    with pytest.raises(ValueError, match="public video URL"):
        links._google_page(GOOGLE_SEARCH)
