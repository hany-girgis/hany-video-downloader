import json
import math
import os
import re
import signal
import subprocess
import sys
import time
from pathlib import Path
from queue import Empty, Queue
from tempfile import TemporaryDirectory
from threading import Event, Thread

from catalog import KEYS as _EXTRACTORS
from catalog import NAMES

ONLINE_FILE_LIMIT = 1024**3
ONLINE_SIZE_ERROR = "This video exceeds the online limit of 1 GB."
# Audio and video can coexist with their merged output and sidecar files.
ONLINE_WORKSPACE = 2 * ONLINE_FILE_LIMIT + 128 * 1024**2


class DownloadError(Exception):
    pass


class VerificationRequired(DownloadError):
    pass


class Cancelled(DownloadError):
    pass


MEDIA_EXTENSIONS = {
    ".mkv",
    ".mp4",
    ".webm",
    ".mov",
    ".flv",
    ".m4v",
    ".ts",
    ".3gp",
    ".avi",
}
_RESERVED_NAME = re.compile(
    r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", re.IGNORECASE
)


def _check_cancel(cancel):
    if cancel.is_set():
        raise Cancelled("Download cancelled.")


class _WindowsJob:
    def __init__(self, pid):
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        for name, result, arguments in (
            ("CreateJobObjectW", wintypes.HANDLE, (ctypes.c_void_p, wintypes.LPCWSTR)),
            (
                "OpenProcess",
                wintypes.HANDLE,
                (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD),
            ),
            (
                "AssignProcessToJobObject",
                wintypes.BOOL,
                (wintypes.HANDLE, wintypes.HANDLE),
            ),
            ("TerminateJobObject", wintypes.BOOL, (wintypes.HANDLE, wintypes.UINT)),
            ("CloseHandle", wintypes.BOOL, (wintypes.HANDLE,)),
        ):
            function = getattr(kernel, name)
            function.restype = result
            function.argtypes = arguments

        self.kernel = kernel
        self.handle = kernel.CreateJobObjectW(None, None)
        if not self.handle:
            raise ctypes.WinError(ctypes.get_last_error())

        # AssignProcessToJobObject requires PROCESS_SET_QUOTA and PROCESS_TERMINATE.
        process = kernel.OpenProcess(0x0101, False, pid)
        try:
            if not process or not kernel.AssignProcessToJobObject(self.handle, process):
                raise ctypes.WinError(ctypes.get_last_error())
        except OSError:
            self.close()
            raise
        finally:
            if process:
                kernel.CloseHandle(process)

    def stop(self):
        self.kernel.TerminateJobObject(self.handle, 1)

    def close(self):
        self.kernel.CloseHandle(self.handle)


def _run(command, cwd, cancel, consume):
    _check_cancel(cancel)
    windows = os.name == "nt"
    startup = (
        {"creationflags": subprocess.CREATE_NO_WINDOW}
        if windows
        else {"start_new_session": True}
    )
    env = {**os.environ, **dict.fromkeys(("TEMP", "TMP", "TMPDIR"), str(cwd))}
    env["DENO_DIR"] = str(cwd / "deno-cache")
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **startup,
        )
    except FileNotFoundError:
        raise DownloadError(
            "A required download tool could not be found. Check the installation."
        ) from None
    except OSError:
        raise DownloadError("A download tool could not start.") from None

    lines = Queue()
    job = None
    reader = None

    def read_output():
        try:
            for line in process.stdout:
                lines.put(line.rstrip("\r\n"))
        finally:
            lines.put(None)

    try:
        if windows:
            try:
                job = _WindowsJob(process.pid)
            except OSError:
                if process.poll() is None:
                    raise DownloadError(
                        "Windows could not start a cancellable download process."
                    ) from None
        reader = Thread(target=read_output, daemon=True)
        reader.start()
        last_check = 0
        while True:
            _check_cancel(cancel)
            if os.getenv("VIDEO_PROXY") and time.monotonic() - last_check > 0.75:
                last_check = time.monotonic()
                size = 0
                for path in cwd.rglob("*"):
                    try:
                        size += path.stat().st_size
                    except FileNotFoundError:
                        continue
                if size > ONLINE_WORKSPACE:
                    raise DownloadError("Video exceeds the server storage limit.")
            try:
                line = lines.get(timeout=0.1)
            except Empty:
                if job is not None and process.poll() is not None:
                    job.stop()
                continue
            if line is None:
                break
            consume(line)
        while process.poll() is None:
            if cancel.wait(0.1):
                _check_cancel(cancel)
        _check_cancel(cancel)
        return process.returncode
    finally:
        if job is not None:
            job.stop()
            job.close()
        elif windows:
            if process.poll() is None:
                process.kill()
        elif process.poll() is None or cancel.is_set():
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        process.wait()
        if reader is not None:
            reader.join()
        process.stdout.close()


def _yt_dlp():
    return [
        sys.executable,
        "-I",
        str(Path(__file__).with_name("guarded.py")),
        "--ignore-config",
        "--no-plugin-dirs",
        "--no-cache-dir",
        "--no-cookies",
        "--no-cookies-from-browser",
        "--no-remote-components",
        "--no-playlist",
        "--flat-playlist",
        "--playlist-end",
        "1",
        "--no-live-from-start",
        "--no-allow-dynamic-mpd",
        "--no-allow-unplayable-formats",
        "--use-extractors",
        "|".join(re.escape(name) for name in NAMES),
        "--no-geo-bypass",
        "--hls-prefer-native",
        "--postprocessor-args",
        "Merger+ffmpeg_i:-protocol_whitelist file,pipe",
        "--postprocessor-args",
        "Merger+ffmpeg_i2:-protocol_whitelist file,pipe",
        "--proxy",
        os.getenv("VIDEO_PROXY", ""),
        *(
            ["--max-filesize", str(ONLINE_FILE_LIMIT), "--limit-rate", "6M"]
            if os.getenv("VIDEO_PROXY")
            else []
        ),
        "--js-runtimes",
        "node" if os.getenv("VIDEO_PROXY") else "deno",
        "--encoding",
        "utf-8",
        "--no-colors",
        "--newline",
        "--format",
        "bv*+ba/b/bv*",
        "--format-sort-force",
        "--format-sort",
        "res,fps,hdr,tbr",
        "--socket-timeout",
        "20",
        "--retries",
        "3",
        "--abort-on-unavailable-fragments",
        "--fragment-retries",
        "3",
        "--no-overwrites",
        "--merge-output-format",
        "mkv",
        "--output",
        "media.%(ext)s",
    ]


def _yt_error(lines):
    message = " ".join(lines).casefold()
    if "no module named yt_dlp" in message:
        return DownloadError("yt-dlp is missing from this installation.")
    if "max-filesize" in message or "larger than" in message:
        return DownloadError(ONLINE_SIZE_ERROR)
    if "drm" in message:
        return DownloadError("DRM-protected videos are unsupported.")
    if (
        "sign in to confirm" in message
        and "not a bot" in message
        and not any(
            k in message
            for k in (
                "private",
                "unlisted",
                "age-restricted",
                "confirm your age",
                "members only",
                "members-only",
                "premium only",
            )
        )
    ):
        return VerificationRequired(
            "YouTube requested verification on this network. Please try later."
        )
    if (
        "sign in" in message
        or "log in" in message
        or "login" in message
        or "private" in message
    ):
        return DownloadError(
            "This video is unavailable without signing in. Try a public video link."
        )
    if "ffmpeg" in message and ("not found" in message or "not installed" in message):
        return DownloadError(
            "FFmpeg is missing. Install it to combine video and audio."
        )
    if "timed out" in message or "connection" in message or "network" in message:
        return DownloadError(
            "Could not connect to the video site. Check your connection and try again."
        )
    return DownloadError(
        "This video could not be downloaded. Check the link and try again."
    )


def _inspect(url, cwd, cancel):
    lines = []
    code = _run(
        _yt_dlp() + ["--dump-single-json", "--skip-download", "--", url],
        cwd,
        cancel,
        lines.append,
    )
    if code:
        raise _yt_error(lines)
    for line in reversed(lines):
        if line.startswith("{"):
            try:
                info = json.loads(line)
            except ValueError:
                continue
            break
    else:
        raise DownloadError("The video site did not return readable information.")
    if info.get("_type") not in (None, "video") or info.get("entries") is not None:
        raise DownloadError("Paste a link to one video. Playlists are unsupported.")
    if info.get("extractor_key") not in _EXTRACTORS:
        raise DownloadError("Use a supported public video link.")
    if info.get("is_live") or info.get("live_status") in {
        "is_live",
        "is_upcoming",
        "post_live",
    }:
        raise DownloadError("Live streams and scheduled videos are unsupported.")
    if info.get("availability") not in (None, "public"):
        raise DownloadError("Only public videos are supported.")
    if (info.get("age_limit") or 0) >= 18:
        raise DownloadError("Age-restricted videos are unsupported.")
    selected = info.get("requested_formats") or [info]
    if info.get("has_drm") or any(item.get("has_drm") for item in selected):
        raise DownloadError("DRM-protected videos are unsupported.")
    if all(item.get("vcodec") == "none" for item in selected):
        raise DownloadError("This link has no downloadable video stream.")
    if any(
        i.get("protocol")
        not in (None, "http", "https", "http_dash_segments", "m3u8", "m3u8_native")
        for i in selected
    ):
        raise DownloadError("Unsupported video transport.")
    if (
        os.getenv("VIDEO_PROXY")
        and sum(i.get("filesize") or 0 for i in selected) > ONLINE_FILE_LIMIT
    ):
        raise DownloadError(ONLINE_SIZE_ERROR)
    return info, selected


def _quality(width, height):
    dimensions = [n for n in (width, height) if isinstance(n, int) and n > 0]
    return f"{min(dimensions)}p" if dimensions else ""


def _safe_stem(title):
    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]', "_", title)
    stem = stem.strip(" .")[:96].rstrip(" .")
    if _RESERVED_NAME.match(stem):
        stem = "_" + stem
    return stem or "Video"


def _transfer(cwd, info, selected, update, cancel):
    info_path = cwd / "checked.info.json"
    # yt-dlp otherwise re-extracts the page if its checked media URLs fail.
    info_path.write_text(json.dumps({**info, "webpage_url": None}), encoding="utf-8")
    lines = []
    result = None
    finished = 0
    progress = 0.0
    merging = False

    def merge():
        nonlocal merging
        if not merging:
            merging = True
            update(state="merging", progress=95, speed="")

    def consume(line):
        nonlocal result, finished, progress
        if line.startswith("VD_FILE:"):
            result = json.loads(line.removeprefix("VD_FILE:"))
        elif line == "VD_POST":
            merge()
        elif line.startswith("VD_PROGRESS:") and not merging:
            status = json.loads(line.removeprefix("VD_PROGRESS:"))
            if status.get("status") == "finished":
                finished += 1
                if finished >= len(selected):
                    merge()
            elif status.get("status") == "downloading":
                total = status.get("total_bytes") or status.get("total_bytes_estimate")
                if total:
                    ratio = min(1, (status.get("downloaded_bytes") or 0) / total)
                    progress = max(
                        progress, round(94 * (finished + ratio) / len(selected), 1)
                    )
                speed = status.get("speed")
                speed_text = (
                    f"{speed / 1_000_000:.1f} MB/s"
                    if speed and speed >= 1_000_000
                    else ""
                )
                if speed and speed < 1_000_000:
                    speed_text = f"{speed / 1000:.0f} KB/s"
                update(
                    progress=progress if total or progress else None, speed=speed_text
                )
        else:
            lines.append(line)

    command = _yt_dlp() + [
        "--load-info-json",
        str(info_path),
        "--quiet",
        "--progress",
        "--progress-delta",
        "0.25",
        "--progress-template",
        "download:VD_PROGRESS:%(progress)j",
        "--progress-template",
        "postprocess:VD_POST",
        "--print",
        "after_move:VD_FILE:%(filepath)j",
        "--no-simulate",
    ]
    try:
        if _run(command, cwd, cancel, consume):
            raise _yt_error(lines)
    except (TypeError, ValueError):
        raise DownloadError(
            "The downloader returned unreadable progress information."
        ) from None
    merge()
    if not isinstance(result, str):
        raise DownloadError("The download finished without producing a media file.")
    media = (cwd / result).resolve()
    if (
        media.parent != cwd
        or media.stem != "media"
        or media.suffix.casefold() not in MEDIA_EXTENSIONS
        or not media.is_file()
    ):
        raise DownloadError("The download did not produce a supported media file.")
    return media


def _gap_threshold(track):
    # A low or variable cadence can legitimately leave a long interval
    # between adjacent frames. Allow two intervals at the slower reported rate.
    threshold = 0.35
    for key in ("avg_frame_rate", "r_frame_rate"):
        numerator, _, denominator = str(track.get(key, "")).partition("/")
        if numerator.isdigit() and denominator.isdigit() and int(numerator) > 0:
            threshold = max(threshold, 2.1 * int(denominator) / int(numerator))
    return threshold


def _decoded_length(media, cwd, cancel, stream, track):
    # Read each track independently to EOF. A valid container can advertise
    # full length even when its last fragment or audio packets are missing.
    end = None
    complete = False
    gap = False
    video = stream == "0:V:0"

    def progress(line):
        nonlocal end, complete, gap
        if "Parsed_showinfo_" in line and "pts_time:" in line:
            gap = True
        if line.startswith("out_time_us=") and line[12:].isdigit():
            end = int(line[12:]) / 1_000_000
        if line == "progress=end":
            complete = True

    # Count actual audio samples instead of trusting the final timestamp.
    # For video, log only frames following a gap, without filling in frames.
    filters = (
        [
            "-filter_complex_threads",
            "1",
            "-filter_complex",
            f"[0:V:0]split[full][scan];[scan]select='gt(t-prev_t,{_gap_threshold(track):.6f})',showinfo=checksum=0,nullsink",
            "-map",
            "[full]",
            "-fps_mode",
            "passthrough",
        ]
        if video
        else ["-map", stream, "-af", "asetpts=N/SR/TB"]
    )
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "info" if video else "error",
        "-xerror",
        "-err_detect",
        "explode",
        "-threads",
        "1",
        "-filter_threads",
        "1",
        "-protocol_whitelist",
        "file",
        "-i",
        str(media),
        *filters,
        "-progress",
        "pipe:1",
        "-nostats",
        "-f",
        "null",
        "-",
    ]
    if _run(command, cwd, cancel, progress) or not complete or not end or gap:
        raise DownloadError(
            "Could not verify the entire video and audio. Please try again."
        )
    return end


def _verify(media, cwd, cancel, expect_audio, expected_duration=None):
    if os.getenv("VIDEO_PROXY") and media.stat().st_size > ONLINE_FILE_LIMIT:
        raise DownloadError(ONLINE_SIZE_ERROR)
    lines = []
    command = [
        "ffprobe",
        "-protocol_whitelist",
        "file,pipe",
        "-v",
        "error",
        "-show_entries",
        "stream=codec_type,width,height,duration,avg_frame_rate,r_frame_rate:stream_disposition=attached_pic:format=duration",
        "-of",
        "json",
        str(media),
    ]
    if _run(command, cwd, cancel, lines.append):
        raise DownloadError("The downloaded file could not be opened by FFprobe.")
    try:
        info = json.loads("\n".join(lines))
        duration = float(info["format"]["duration"])
        video = next(
            stream
            for stream in info["streams"]
            if stream.get("codec_type") == "video"
            and not stream.get("disposition", {}).get("attached_pic")
        )
        if expect_audio and not any(
            stream.get("codec_type") == "audio" for stream in info["streams"]
        ):
            raise DownloadError("The downloaded file does not contain audio.")
        quality = _quality(video.get("width"), video.get("height"))
        tracks = [(video, "0:V:0")]
        audio = next(
            (s for s in info["streams"] if s.get("codec_type") == "audio"), None
        )
        if audio:
            tracks.append((audio, "0:a:0"))
        lengths = []
        for track, selector in tracks:
            length = _decoded_length(media, cwd, cancel, selector, track)
            lengths.append(length)
            # Public metadata often rounds to whole seconds. Individual streams
            # and decoded timelines allow a tighter check for lost samples.
            declared = float(track.get("duration", length))
            if (
                not math.isfinite(declared)
                or abs(declared - length) > 0.25
                or abs(length - duration) > 0.35
                or (expected_duration and abs(length - float(expected_duration)) > 1.05)
                or abs(length - lengths[0]) > 0.35
            ):
                raise DownloadError(
                    "The video or audio was incomplete. Please try again later."
                )
    except (TypeError, ValueError, KeyError, StopIteration):
        raise DownloadError(
            "The downloaded file could not be verified as a playable video."
        ) from None
    if not quality or not math.isfinite(duration) or duration <= 0:
        raise DownloadError(
            "The downloaded file could not be verified as a playable video."
        )
    return quality


def _publish(media, directory, title, cancel):
    stem = _safe_stem(title)
    index = 1
    while True:
        _check_cancel(cancel)
        suffix = "" if index == 1 else f" ({index})"
        destination = directory / f"{stem}{suffix}{media.suffix.casefold()}"
        try:
            # Windows rename fails atomically if the destination already exists.
            if os.name == "nt":
                media.rename(destination)
            else:
                os.link(media, destination)
            return destination
        except FileExistsError:
            index += 1


def download(url: str, directory: Path, update, cancel: Event) -> Path:
    _check_cancel(cancel)
    update(state="checking", progress=None, speed="")
    try:
        directory = directory.resolve()
        directory.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".videodrop-", dir=directory) as temp:
            cwd = Path(temp).resolve()
            try:
                info, selected = _inspect(url, cwd, cancel)
            except VerificationRequired:
                if not (
                    os.getenv("VIDEO_PROXY")
                    and os.getenv("YOUTUBE_PROVIDER") == "argonfetch"
                    and re.fullmatch(
                        r"https://www\.youtube\.com/watch\?v=[A-Za-z0-9_-]{11}", url
                    )
                ):
                    raise
                import hosted_youtube

                media, title, duration = hosted_youtube.fetch(url, cwd, update, cancel)
                update(quality=_verify(media, cwd, cancel, True, duration))
                return _publish(media, directory, title, cancel)
            title = str(info.get("title") or "Video")
            update(
                state="downloading",
                title=title,
                quality=_quality(info.get("width"), info.get("height")),
                progress=0,
            )
            media = _transfer(cwd, info, selected, update, cancel)
            expect_audio = any(
                item.get("acodec") not in (None, "none") for item in selected
            )
            update(
                quality=_verify(media, cwd, cancel, expect_audio, info.get("duration"))
            )
            return _publish(media, directory, title, cancel)
    except OSError:
        raise DownloadError(
            "Could not save the video. Check the download folder and available disk space."
        ) from None
