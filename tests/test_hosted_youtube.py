import json
from threading import Event

import pytest

import engine
import hosted_youtube as provider

URL = "https://www.youtube.com/watch?v=lX5iVyfF3N0"
BOT = "ERROR: [youtube] test: Sign in to confirm you’re not a bot"
VIDEO = {
    "key": "safe_video",
    "height": 1080,
    "contentType": 'video/mp4; codecs="avc1.640028"',
    "fileSizeBytes": 20,
}
AUDIO = {
    "key": "safe_audio",
    "contentType": 'audio/mp4; codecs="mp4a.40.2"',
    "fileSizeBytes": 20,
}


@pytest.mark.parametrize(
    "url,online,message",
    [
        (URL, False, BOT),
        (URL, True, "Private video. Sign in"),
        (URL, True, "Sign in to confirm your age"),
        (URL, True, "DRM"),
        (URL, True, "private video " + BOT),
        (URL + "&token=redacted", True, BOT),
        ("https://vimeo.com/12345", True, BOT),
    ],
)
def test_no_external_processing(monkeypatch, tmp_path, url, online, message):
    monkeypatch.setenv("VIDEO_PROXY", "http://exit-only:3128" if online else "")
    monkeypatch.setenv("YOUTUBE_PROVIDER", "argonfetch")
    monkeypatch.setattr(engine, "_run", lambda a, b, c, emit: emit(message) or 1)
    monkeypatch.setattr(
        provider, "fetch", lambda *_: pytest.fail("unexpected external call")
    )
    with pytest.raises(engine.DownloadError):
        engine.download(url, tmp_path, lambda **_: None, Event())


class Reply:
    status_code = 200

    def __init__(self, content, kind):
        self.content = content
        self.headers = {"Content-Type": kind}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def iter_content(self, *args, **kwargs):
        yield self.content


@pytest.mark.parametrize(
    "problem",
    [
        "none",
        "embed_disabled",
        "verified_channel",
        "redirect",
        "key",
        "truncated",
        "wrong_id",
        "oversize",
        "short_audio",
        "short_video",
        "damaged",
        "short_both",
        "cancel",
        "private",
        "live",
        "bad_mime",
        "no_audio",
        "disabled",
    ],
)
def test_hosted_tracks(monkeypatch, tmp_path, problem):
    cancel = Event()
    monkeypatch.setenv("VIDEO_PROXY", "http://exit-only:3128")
    monkeypatch.setenv(
        "YOUTUBE_PROVIDER", "argonfetch" if problem != "disabled" else ""
    )
    calls = []

    def get(session, url, **kw):
        assert not kw["allow_redirects"] and session.trust_env is False
        assert not session.cookies
        calls.append(url)
        if url == "https://www.youtube.com/oembed":
            resp = Reply(b'{"type":"video","title":"Mars"}', "application/json")
            if problem in {"private", "embed_disabled", "verified_channel"}:
                resp.status_code = 401
            return resp
        if url == URL:
            data = public_watch_data() if problem != "private" else {}
            if problem == "verified_channel":
                rows = data["contents"]["twoColumnWatchNextResults"]["results"][
                    "results"
                ]["contents"]
                rows[1]["videoSecondaryInfoRenderer"]["owner"]["videoOwnerRenderer"][
                    "badges"
                ] = [{"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_VERIFIED"}}]
            return Reply(watch_html(data), "text/html")
        if url == provider.BASE + "/api/Fetch/GetPlayback":
            assert kw["params"] == {"url": URL}
            v = VIDEO.copy()
            if problem == "key":
                v["key"] = "../evil"
            if problem == "oversize":
                v["fileSizeBytes"] = 1024**3 + 1
            data = {
                "video": [dict(v, height=360), v],
                "audio": [] if problem == "no_audio" else [AUDIO],
                "durationSeconds": 89,
                "title": "Mars",
                "requestedUrl": URL,
                "isLive": problem == "live",
            }
            if problem == "wrong_id":
                data["requestedUrl"] = "https://example.org"
            reply = Reply(json.dumps(data).encode(), "application/json")
            if problem == "redirect":
                reply.status_code = 302
            return reply
        assert url in [
            provider.BASE + "/api/Stream/Media/safe_" + k for k in ["audio", "video"]
        ]
        if problem == "cancel":
            cancel.set()
        reply = Reply(
            b"x" * (18 if problem == "truncated" else 20),
            "text/html"
            if problem == "bad_mime"
            else ("audio/mp4" if url.endswith("audio") else "video/mp4"),
        )
        assert kw["headers"]["Range"] == "bytes=0-19"
        reply.status_code = 206
        reply.headers["Content-Range"] = "bytes 0-19/20"
        return reply

    def run(cmd, cwd, event, emit):
        if "--dump-single-json" in cmd:
            emit(BOT)
            return 1
        if "-progress" in cmd:
            short = problem == "short_both" or (
                problem == "short_video" and "[full]" in cmd
            )
            emit("out_time_us=50000000" if short else "out_time_us=89000000")
            emit("progress=end")
            return int(problem == "damaged")
        if cmd[0] == "ffmpeg":
            assert cmd.count("-protocol_whitelist") == 2 and cmd.count("file") == 2
            assert cmd.count("mov") == 2
            (cwd / "media.mp4").write_bytes(b"video")
            return 0
        assert cmd[0] == "ffprobe"
        emit(
            json.dumps(
                {
                    "format": {"duration": "89"},
                    "streams": [
                        {
                            "codec_type": "video",
                            "width": 1920,
                            "height": 1080,
                            "duration": 89,
                        },
                        {
                            "codec_type": "audio",
                            "duration": 60 if problem == "short_audio" else 89,
                        },
                    ],
                }
            )
        )
        return 0

    monkeypatch.setattr(provider.requests.Session, "get", get)
    monkeypatch.setattr(engine, "_run", run)
    updates = []

    def download():
        return engine.download(URL, tmp_path, lambda **x: updates.append(x), cancel)

    if problem in {"none", "embed_disabled", "verified_channel"}:
        assert download().name == "Mars.mp4"
        assert updates[-1]["quality"] == "1080p"
        assert len(calls) == (4 if problem == "none" else 5)
    else:
        with pytest.raises(
            engine.Cancelled if problem == "cancel" else engine.DownloadError
        ):
            download()
        assert list(tmp_path.iterdir()) == []
        if problem == "disabled":
            assert not calls
        if problem == "private":
            assert len(calls) == 2
        if problem in {"key", "wrong_id", "oversize", "redirect", "live", "no_audio"}:
            assert len(calls) == 2


@pytest.mark.parametrize("extra", [0, 1])
def test_combined_hosted_tracks_size_boundary(extra):
    video = dict(VIDEO, fileSizeBytes=1024**3 - 20 + extra)
    audio = AUDIO.copy()
    info = {"video": [video], "audio": [audio]}

    if extra:
        with pytest.raises(engine.DownloadError, match="1 GB"):
            provider._tracks(info)
    else:
        assert provider._tracks(info) == (video, audio, 1024**3)


def public_watch_data():
    return {
        "currentVideoEndpoint": {"watchEndpoint": {"videoId": "lX5iVyfF3N0"}},
        "contents": {
            "twoColumnWatchNextResults": {
                "results": {
                    "results": {
                        "contents": [
                            {
                                "videoPrimaryInfoRenderer": {
                                    "title": {"runs": [{"text": "Mars"}]},
                                    "viewCount": {
                                        "videoViewCountRenderer": {
                                            "originalViewCount": "4399"
                                        }
                                    },
                                }
                            },
                            {
                                "videoSecondaryInfoRenderer": {
                                    "owner": {
                                        "videoOwnerRenderer": {
                                            "navigationEndpoint": {
                                                "browseEndpoint": {
                                                    "browseId": "UC" + "a" * 22
                                                }
                                            }
                                        }
                                    }
                                }
                            },
                        ]
                    }
                }
            }
        },
    }


def watch_html(data):
    player = {
        "playabilityStatus": {
            "status": "LOGIN_REQUIRED",
            "reason": "Sign in to confirm you’re not a bot",
        }
    }
    return (
        "<script>var ytInitialData = " + json.dumps(data) + ";</script>"
        "<script>var ytInitialPlayerResponse = " + json.dumps(player) + ";</script>"
    ).encode()


@pytest.mark.parametrize(
    "problem",
    [
        "wrong_id",
        "missing_owner",
        "missing_player",
        "age_check",
        "unavailable",
        "malformed",
        "badge",
        "mixed_badges",
        "live",
        "private",
        "unlisted",
        "age",
        "drm",
        "members",
        "duplicate",
        "oversize",
        "403",
    ],
)
def test_watch_verification_fails_closed(monkeypatch, tmp_path, problem):
    monkeypatch.setenv("VIDEO_PROXY", "http://exit-only:3128")
    data = public_watch_data()
    rows = data["contents"]["twoColumnWatchNextResults"]["results"]["results"][
        "contents"
    ]
    if problem == "wrong_id":
        data["currentVideoEndpoint"]["watchEndpoint"]["videoId"] = "other"
    if problem == "missing_owner":
        rows.pop()
    if problem == "badge":
        rows[0]["videoPrimaryInfoRenderer"]["badges"] = [{"label": "Members only"}]
    if problem == "mixed_badges":
        rows[1]["videoSecondaryInfoRenderer"]["owner"]["videoOwnerRenderer"][
            "badges"
        ] = [
            {"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_VERIFIED"}},
            {"metadataBadgeRenderer": {"style": "BADGE_STYLE_TYPE_MEMBERS_ONLY"}},
        ]
    for name, flag in {
        "live": "isLive",
        "private": "isPrivate",
        "unlisted": "isUnlisted",
        "age": "isAgeRestricted",
        "drm": "hasDrm",
        "members": "isMembersOnly",
    }.items():
        if problem == name:
            data[flag] = True
    html = watch_html(data)
    if problem == "missing_player":
        html = html.split(b"<script>var ytInitialPlayerResponse")[0]
    if problem == "age_check":
        html = html.replace(b"Sign in to confirm", b"Confirm your age")
    if problem == "unavailable":
        html = html.replace(b"LOGIN_REQUIRED", b"UNPLAYABLE")
    if problem == "malformed":
        html = html.replace(b"ytInitialData = {", b"ytInitialData = !!!")
    if problem == "duplicate":
        html += html
    if problem == "oversize":
        html = b" " * (4 * 1024**2 + 1)
    calls = []

    def get(session, url, **kwargs):
        calls.append(url)
        assert not kwargs["allow_redirects"]
        assert session.proxies == {"https": "http://exit-only:3128"}
        if url == "https://www.youtube.com/oembed":
            reply = Reply(b"", "application/json")
            reply.status_code = 403 if problem == "403" else 401
            return reply
        assert url == URL
        return Reply(html, "text/html")

    monkeypatch.setattr(provider.requests.Session, "get", get)
    with pytest.raises(engine.DownloadError):
        provider.fetch(URL, tmp_path, lambda **_: None, Event())
    assert len(calls) == (1 if problem == "403" else 2)
    assert not list(tmp_path.iterdir())


class TrackReply(Reply):
    def __init__(self, content, start=0, end=3, total=10, kind="video/mp4"):
        super().__init__(content, kind)
        self.status_code = 206
        self.headers["Content-Range"] = f"bytes {start}-{end}/{total}"
        self.closed = False

    def __exit__(self, *args):
        self.closed = True

    def iter_content(self, *args, **kwargs):
        for item in self.content:
            if isinstance(item, Exception):
                raise item
            yield item


@pytest.fixture
def track_request(monkeypatch):
    monkeypatch.setenv("VIDEO_PROXY", "http://exit-only:3128")
    monkeypatch.setattr(provider, "CHUNK_BYTES", 4)
    calls = []
    replies = []

    def install(respond):
        def get(session, url, **kwargs):
            assert url == provider.BASE + "/api/Stream/Media/safe_video"
            assert not kwargs["allow_redirects"]
            assert session.trust_env is False
            assert not session.cookies
            assert session.proxies == {"https": "http://exit-only:3128"}
            assert kwargs["headers"]["Accept-Encoding"] == "identity"
            bounds = kwargs["headers"]["Range"].removeprefix("bytes=")
            start, end = map(int, bounds.split("-"))
            calls.append((start, end))
            reply = respond(start, end, len(calls))
            replies.append(reply)
            return reply

        monkeypatch.setattr(provider.requests.Session, "get", get)
        return calls, replies

    return install


def read_track(cancel=None, kind="video/mp4", size=10):
    return provider._track_chunks(
        provider.BASE + "/api/Stream/Media/safe_video",
        cancel if cancel is not None else Event(),
        kind,
        size,
    )


@pytest.mark.parametrize("kind", ["video/mp4", "audio/mp4"])
def test_track_chunks_preserve_exact_bytes(track_request, kind):
    source = b"0123456789"
    calls, replies = track_request(
        lambda start, end, _: TrackReply(
            [source[start : start + 1], source[start + 1 : end + 1]],
            start,
            end,
            kind=kind,
        )
    )
    chunks = list(read_track(kind=kind))
    assert chunks == [b"0123", b"4567", b"89"]
    assert b"".join(chunks) == source
    assert calls == [(0, 3), (4, 7), (8, 9)]
    assert all(reply.closed for reply in replies)


@pytest.mark.parametrize("failure", ["connect", "read", "short", "server"])
def test_track_retries_failed_chunk_without_duplicate_bytes(track_request, failure):
    source = b"0123456789"

    def respond(start, end, attempt):
        if attempt == 2:
            if failure == "connect":
                raise provider.requests.ConnectionError("connection dropped")
            if failure == "read":
                return TrackReply(
                    [b"45", provider.requests.exceptions.ChunkedEncodingError("drop")],
                    start,
                    end,
                )
            if failure == "short":
                return TrackReply([b"45"], start, end)
            reply = TrackReply([b"error"], start, end)
            reply.status_code = 503
            return reply
        return TrackReply([source[start : end + 1]], start, end)

    calls, replies = track_request(respond)
    assert list(read_track()) == [b"0123", b"4567", b"89"]
    assert calls == [(0, 3), (4, 7), (4, 7), (8, 9)]
    assert all(reply.closed for reply in replies)


@pytest.mark.parametrize(
    "content_range",
    ["bytes 1-3/10", "bytes 0-2/10", "bytes 0-3/11", "bytes 0-3/*", "invalid"],
)
def test_track_rejects_mismatched_ranges_without_retry(track_request, content_range):
    def respond(*_):
        reply = TrackReply([b"0123"])
        reply.headers["Content-Range"] = content_range
        return reply

    calls, replies = track_request(respond)
    with pytest.raises(engine.DownloadError):
        list(read_track())
    assert calls == [(0, 3)]
    assert all(reply.closed for reply in replies)


@pytest.mark.parametrize("problem", ["ignored", "mime", "encoding", "missing_range"])
def test_track_rejects_invalid_response_without_retry(track_request, problem):
    def respond(*_):
        reply = TrackReply([b"0123"])
        if problem == "ignored":
            reply.status_code = 200
        elif problem == "mime":
            reply.headers["Content-Type"] = "text/html"
        elif problem == "encoding":
            reply.headers["Content-Encoding"] = "gzip"
        else:
            del reply.headers["Content-Range"]
        return reply

    calls, replies = track_request(respond)
    with pytest.raises(engine.DownloadError):
        list(read_track())
    assert calls == [(0, 3)]
    assert all(reply.closed for reply in replies)


@pytest.mark.parametrize("failure", ["short", "read", "connect", "server"])
def test_track_permanent_failure_has_three_attempt_limit(track_request, failure):
    def respond(start, end, _):
        if failure == "connect":
            raise provider.requests.ConnectionError("connection dropped")
        items = [b"01"]
        if failure == "read":
            items.append(provider.requests.exceptions.ChunkedEncodingError("drop"))
        reply = TrackReply(items, start, end)
        if failure == "server":
            reply.status_code = 503
        return reply

    calls, replies = track_request(respond)
    chunks = read_track()
    with pytest.raises(engine.DownloadError):
        next(chunks)
    assert calls == [(0, 3)] * 3
    assert all(reply.closed for reply in replies)


def test_track_cancel_between_chunks_stops_requests(track_request):
    cancel = Event()
    calls, replies = track_request(
        lambda start, end, _: TrackReply([b"0123"], start, end)
    )
    chunks = read_track(cancel)
    assert next(chunks) == b"0123"
    cancel.set()
    with pytest.raises(engine.Cancelled):
        next(chunks)
    assert calls == [(0, 3)]
    assert all(reply.closed for reply in replies)


def test_track_cancel_during_partial_read_never_yields_partial_chunk(track_request):
    cancel = Event()

    class CancelReply(TrackReply):
        def iter_content(self, *args, **kwargs):
            yield b"01"
            cancel.set()
            yield b"23"

    calls, replies = track_request(lambda *_: CancelReply([]))
    with pytest.raises(engine.Cancelled):
        next(read_track(cancel))
    assert calls == [(0, 3)]
    assert all(reply.closed for reply in replies)
