"""Fixed-origin hosted YouTube video and audio retrieval. No user sessions."""

import json
import os
import re
from threading import BoundedSemaphore

import requests

import engine

BASE = "https://app.argonfetch.dev"
LIMIT = 250 * 1024**2
CHUNK_BYTES = 1024**2
UNAVAILABLE = "Could not retrieve this public YouTube video. Please try again later."
SLOTS = BoundedSemaphore(1)


class _HTTPStatus(engine.DownloadError):
    def __init__(self, status):
        super().__init__(UNAVAILABLE)
        self.status = status


def _read(endpoint, cancel, kind, params=None, *, span=None):
    engine._check_cancel(cancel)
    headers = {"Accept-Encoding": "identity", "Accept-Language": "en-US"}
    if span is not None:
        start, end, size = span
        headers["Range"] = f"bytes={start}-{end}"
    with requests.Session() as session:
        session.trust_env = False
        session.proxies = {"https": os.environ["VIDEO_PROXY"]}
        with session.get(
            endpoint,
            params=params,
            stream=True,
            allow_redirects=False,
            headers=headers,
            timeout=(6, 25),
        ) as res:
            content = (
                res.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            )
            if res.status_code != (200 if span is None else 206):
                raise _HTTPStatus(res.status_code)
            if span is not None and (
                res.headers.get("Content-Range") != f"bytes {start}-{end}/{size}"
                or res.headers.get("Content-Length", str(end - start + 1))
                != str(end - start + 1)
            ):
                raise engine.DownloadError(UNAVAILABLE)
            if (
                content != kind
                or res.headers.get("Content-Encoding", "identity") != "identity"
            ):
                raise engine.DownloadError(UNAVAILABLE)
            for chunk in res.iter_content(65536):
                engine._check_cancel(cancel)
                yield chunk


def _metadata(endpoint, url, cancel):
    data = bytearray()
    for block in _read(endpoint, cancel, "application/json", {"url": url}):
        data.extend(block)
        if len(data) > 262144:
            raise engine.DownloadError(UNAVAILABLE)
    info = json.loads(data)
    if not isinstance(info, dict) or any(
        info.get(x)
        for x in ("isLive", "isPrivate", "isUnlisted", "isAgeRestricted", "hasDrm")
    ):
        raise engine.DownloadError(UNAVAILABLE)
    return info


def _watch_metadata(url, cancel):
    """An oEmbed 401 alone cannot distinguish a private video from disabled embeds."""
    match = re.fullmatch(r"https://www\.youtube\.com/watch\?v=([A-Za-z0-9_-]{11})", url)
    if not match:
        raise engine.DownloadError(UNAVAILABLE)
    body = bytearray()
    for block in _read(url, cancel, "text/html"):
        body.extend(block)
        if len(body) > 4 * 1024**2:
            raise engine.DownloadError(UNAVAILABLE)
    html = body.decode("utf-8", errors="strict")

    def initial(name):
        matches = list(
            re.finditer(r"<script\b[^>]*>\s*var\s+" + name + r"\s*=\s*", html)
        )
        if len(matches) != 1:
            raise engine.DownloadError(UNAVAILABLE)
        value, end = json.JSONDecoder().raw_decode(html, matches[0].end())
        if not isinstance(value, dict) or not html[end:].lstrip().startswith(";"):
            raise engine.DownloadError(UNAVAILABLE)
        return value

    data = initial("ytInitialData")
    player = initial("ytInitialPlayerResponse")
    forbidden = {
        "isPrivate",
        "isUnlisted",
        "isAgeRestricted",
        "hasDrm",
        "isLive",
        "isLiveNow",
        "isLiveContent",
        "isUpcoming",
        "isMembersOnly",
        "isFamilySafe",
    }

    def verified_only(badges):
        items = badges if isinstance(badges, list) else [badges]
        return all(
            isinstance(badge, dict)
            and badge.get("metadataBadgeRenderer", {}).get("style")
            in {"BADGE_STYLE_TYPE_VERIFIED", "BADGE_STYLE_TYPE_VERIFIED_ARTIST"}
            for badge in items
        )

    def restricted(value, channel=None):
        if isinstance(value, dict):
            for key, item in value.items():
                if key in forbidden and (
                    item if key != "isFamilySafe" else item is False
                ):
                    return True
                if (
                    key in {"badge", "badges"}
                    and item
                    and (value is not channel or not verified_only(item))
                ):
                    return True
                if (
                    key in {"liveBroadcastDetails", "drmFamilies", "licenseInfos"}
                    and item
                ):
                    return True
                if restricted(item, channel):
                    return True
        elif isinstance(value, list):
            return any(restricted(item, channel) for item in value)
        return False

    if restricted(
        {key: value for key, value in data.items() if key != "contents"}
    ) or restricted(player):
        raise engine.DownloadError(UNAVAILABLE)
    status = player["playabilityStatus"]
    if status.get("status") != "OK":
        reason = status.get("reason", "").replace("’", "'").rstrip(".")
        if (
            status.get("status") != "LOGIN_REQUIRED"
            or reason != "Sign in to confirm you're not a bot"
        ):
            raise engine.DownloadError(UNAVAILABLE)
    details = player.get("videoDetails", {})
    if (
        details.get("videoId", match[1]) != match[1]
        or details.get("isCrawlable") is False
    ):
        raise engine.DownloadError(UNAVAILABLE)
    if data["currentVideoEndpoint"]["watchEndpoint"]["videoId"] != match[1]:
        raise engine.DownloadError(UNAVAILABLE)
    rows = data["contents"]["twoColumnWatchNextResults"]["results"]["results"][
        "contents"
    ]
    primary = [
        row["videoPrimaryInfoRenderer"]
        for row in rows
        if "videoPrimaryInfoRenderer" in row
    ]
    secondary = [
        row["videoSecondaryInfoRenderer"]
        for row in rows
        if "videoSecondaryInfoRenderer" in row
    ]
    if len(primary) != 1 or len(secondary) != 1:
        raise engine.DownloadError(UNAVAILABLE)
    channel = secondary[0]["owner"]["videoOwnerRenderer"]
    if restricted(primary[0]) or restricted(secondary[0], channel):
        raise engine.DownloadError(UNAVAILABLE)
    title = "".join(run["text"] for run in primary[0]["title"]["runs"])
    views = primary[0]["viewCount"]["videoViewCountRenderer"]["originalViewCount"]
    owner = channel["navigationEndpoint"]["browseEndpoint"]["browseId"]
    if (
        not title.strip()
        or not isinstance(views, str)
        or not re.fullmatch(r"[0-9]+", views)
        or not re.fullmatch(r"UC[A-Za-z0-9_-]{22}", owner)
    ):
        raise engine.DownloadError(UNAVAILABLE)
    return {"type": "video", "title": title}


def _tracks(info):
    def eligible(kind, codec):
        for track in info[kind]:
            if (
                isinstance(track, dict)
                and track.get("contentType", "").startswith(
                    f'{kind}/mp4; codecs="{codec}'
                )
                and re.fullmatch(r"[A-Za-z0-9_-]{4,120}", track.get("key", ""))
                and type(track.get("fileSizeBytes")) is int
                and track["fileSizeBytes"] > 0
                and not track.get("hasDrm")
            ):
                yield track

    videos = [
        v
        for v in eligible("video", "avc1.")
        if type(v.get("height")) is int and v["height"] > 0
    ]
    audio = max(eligible("audio", "mp4a."), key=lambda a: a["fileSizeBytes"])
    video = max(
        videos, key=lambda v: (v["height"], v.get("fps") or 0, v["fileSizeBytes"])
    )
    total = video["fileSizeBytes"] + audio["fileSizeBytes"]
    if total > LIMIT:
        raise engine.DownloadError("This video exceeds the online limit of 250 MB.")
    return video, audio, total


def _track_chunks(endpoint, cancel, kind, size):
    """Keep the same media key and only publish a range after verifying it."""
    for start in range(0, size, CHUNK_BYTES):
        end = min(size, start + CHUNK_BYTES) - 1
        expected = end - start + 1
        for attempt in range(3):
            data = bytearray()
            try:
                for block in _read(endpoint, cancel, kind, span=(start, end, size)):
                    if len(data) + len(block) > expected:
                        raise engine.DownloadError(UNAVAILABLE)
                    data.extend(block)
                if len(data) == expected:
                    engine._check_cancel(cancel)
                    yield bytes(data)
                    break
            except _HTTPStatus as exc:
                if exc.status not in (408, 500, 502, 503, 504):
                    raise
            except (
                requests.ConnectionError,
                requests.Timeout,
                requests.exceptions.ChunkedEncodingError,
            ):
                pass
            engine._check_cancel(cancel)
            if attempt == 2:
                raise engine.DownloadError(
                    "The YouTube transfer stopped before the file was complete. Please try again later."
                )
            if cancel.wait(1.0 * (3**attempt)):
                engine._check_cancel(cancel)


def _retrieve(url, cwd, update, cancel):
    try:
        embed = _metadata("https://www.youtube.com/oembed", url, cancel)
    except _HTTPStatus as exc:
        if exc.status != 401:
            raise
        embed = _watch_metadata(url, cancel)
    if embed.get("type") != "video" or not embed.get("title"):
        raise engine.DownloadError(UNAVAILABLE)
    info = _metadata(BASE + "/api/Fetch/GetPlayback", url, cancel)
    duration = info["durationSeconds"]
    if (
        info.get("requestedUrl") != url
        or type(duration) not in (int, float)
        or not 0 < duration <= 86400
    ):
        raise engine.DownloadError(UNAVAILABLE)
    video, audio, total = _tracks(info)
    title = str(embed["title"])[:300]
    update(state="downloading", title=title, quality=f"{video['height']}p", progress=0)
    done = 0
    for kind, track in (("video", video), ("audio", audio)):
        endpoint = BASE + "/api/Stream/Media/" + track["key"]
        with (cwd / (kind + ".mp4")).open("xb") as output:
            for block in _track_chunks(
                endpoint, cancel, kind + "/mp4", track["fileSizeBytes"]
            ):
                if output.tell() + len(block) > track["fileSizeBytes"]:
                    raise engine.DownloadError(UNAVAILABLE)
                output.write(block)
                done += len(block)
                update(progress=round(94 * done / total, 1))
            if output.tell() != track["fileSizeBytes"]:
                raise engine.DownloadError(
                    "YouTube returned an incomplete file. Please try again later."
                )
    return title, duration


def fetch(url, cwd, update, cancel):
    while not SLOTS.acquire(timeout=0.25):
        engine._check_cancel(cancel)
    try:
        title, duration = _retrieve(url, cwd, update, cancel)
    except (
        requests.RequestException,
        TypeError,
        KeyError,
        ValueError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        raise engine.DownloadError(UNAVAILABLE) from None
    finally:
        SLOTS.release()
    engine._check_cancel(cancel)
    update(state="merging", progress=95)
    command = ["ffmpeg", "-nostdin", "-v", "error", "-n"]
    for name in ("video.mp4", "audio.mp4"):
        command.extend(["-protocol_whitelist", "file", "-f", "mov", "-i", name])
    command.extend(
        [
            "-map",
            "0:v:0",
            "-map",
            "1:a:0",
            "-map_metadata",
            "-1",
            "-map_chapters",
            "-1",
            "-c",
            "copy",
            "-movflags",
            "+faststart",
            "media.mp4",
        ]
    )
    if engine._run(command, cwd, cancel, lambda _: None):
        raise engine.DownloadError("Could not combine the video and audio.")
    return cwd / "media.mp4", title, duration
