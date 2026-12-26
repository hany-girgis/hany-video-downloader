"""Fixed-origin hosted YouTube video and audio retrieval. No user sessions."""

import json
import os
import re
from threading import BoundedSemaphore

import requests

import engine

BASE = "https://app.argonfetch.dev"
LIMIT = 250 * 1024**2
UNAVAILABLE = "Could not retrieve this public YouTube video. Please try again later."
SLOTS = BoundedSemaphore(1)


def _read(endpoint, cancel, kind, params=None):
    engine._check_cancel(cancel)
    with requests.Session() as session:
        session.trust_env = False
        session.proxies = {"https": os.environ["VIDEO_PROXY"]}
        with session.get(
            endpoint,
            params=params,
            stream=True,
            allow_redirects=False,
            headers={"Accept-Encoding": "identity"},
            timeout=(6, 25),
        ) as res:
            content = (
                res.headers.get("Content-Type", "").partition(";")[0].strip().lower()
            )
            if (
                res.status_code != 200
                or content != kind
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


def _retrieve(url, cwd, update, cancel):
    embed = _metadata("https://www.youtube.com/oembed", url, cancel)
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
            for block in _read(endpoint, cancel, kind + "/mp4"):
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
