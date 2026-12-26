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
                v["fileSizeBytes"] = 300 * 1024**2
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
        return Reply(
            b"x" * (18 if problem == "truncated" else 20),
            "text/html"
            if problem == "bad_mime"
            else ("audio/mp4" if url.endswith("audio") else "video/mp4"),
        )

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
