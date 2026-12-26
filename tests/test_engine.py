import json
import sys
import threading
import time

import pytest

import engine

PUBLIC_VIDEO = {
    "id": "clip123",
    "extractor_key": "Youtube",
    "title": "../CON",
    "height": 1080,
    "width": 1920,
    "vcodec": "av1",
    "acodec": "opus",
    "availability": "public",
    "live_status": "not_live",
}


def fake_download(monkeypatch, *, metadata=None, streams=("video", "audio")):
    calls = []

    def run(command, cwd, cancel, consume):
        calls.append(command)
        if "--dump-single-json" in command:
            consume(json.dumps(PUBLIC_VIDEO if metadata is None else metadata))
        elif "--load-info-json" in command:
            consume(
                'VD_PROGRESS:{"status":"downloading","downloaded_bytes":5,"total_bytes":10,"speed":2000}'
            )
            consume('VD_PROGRESS:{"status":"finished"}')
            media = cwd / "media.mkv"
            media.write_bytes(b"completed video")
            consume("VD_FILE:" + json.dumps(str(media)))
        elif command[0] == "ffmpeg":
            consume("out_time_us=1000000")
            consume("progress=end")
        else:
            consume(
                json.dumps(
                    {
                        "streams": [
                            {
                                "codec_type": kind,
                                "width": 1920,
                                "height": 1080,
                                "duration": "1",
                            }
                            for kind in streams
                        ],
                        "format": {"duration": "1"},
                    }
                )
            )
        return 0

    monkeypatch.setattr(engine, "_run", run)
    return calls


def test_download_preserves_existing_files_and_reports_progress(tmp_path, monkeypatch):
    calls = fake_download(monkeypatch)
    existing = tmp_path / "_CON.mkv"
    existing.write_bytes(b"existing")
    updates = []

    result = engine.download(
        "https://youtu.be/clip123",
        tmp_path,
        lambda **changes: updates.append(changes),
        threading.Event(),
    )

    assert result == tmp_path / "_CON (2).mkv"
    assert result.read_bytes() == b"completed video"
    assert existing.read_bytes() == b"existing"
    assert set(tmp_path.iterdir()) == {existing, result}
    assert any(change.get("quality") == "1080p" for change in updates)
    assert any(
        change.get("progress") is not None and 0 < change["progress"] < 95
        for change in updates
    )
    assert any(change.get("state") == "merging" for change in updates)
    assert all("--ignore-config" in command for command in calls[:2])
    assert all("--no-cookies-from-browser" in command for command in calls[:2])


@pytest.mark.parametrize(
    "flags",
    [
        {"_type": "playlist"},
        {"live_status": "is_live"},
        {"live_status": "post_live"},
        {"is_live": True},
        {"extractor_key": "Generic"},
        {"availability": "private"},
        {"availability": "unlisted"},
        {"has_drm": True},
        {"vcodec": "none"},
    ],
)
def test_rejects_ineligible_metadata_before_downloading(tmp_path, monkeypatch, flags):
    calls = fake_download(monkeypatch, metadata=PUBLIC_VIDEO | flags)

    with pytest.raises(engine.DownloadError):
        engine.download(
            "https://youtu.be/clip123", tmp_path, lambda **_: None, threading.Event()
        )

    assert len(calls) == 1
    assert list(tmp_path.iterdir()) == []


def test_missing_audio_cleans_up_without_publishing(tmp_path, monkeypatch):
    fake_download(monkeypatch, streams=("video",))

    with pytest.raises(engine.DownloadError, match="audio"):
        engine.download(
            "https://youtu.be/clip123", tmp_path, lambda **_: None, threading.Event()
        )

    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("acodec", [None, "none"])
def test_silent_source_is_allowed_when_no_audio_was_advertised(
    tmp_path, monkeypatch, acodec
):
    metadata = PUBLIC_VIDEO | {
        "extractor_key": "Facebook",
        "height": None,
        "vcodec": None,
        "acodec": acodec,
    }
    fake_download(monkeypatch, metadata=metadata, streams=("video",))
    updates = []

    result = engine.download(
        "https://www.facebook.com/watch/?v=123",
        tmp_path,
        lambda **changes: updates.append(changes),
        threading.Event(),
    )

    assert result.is_file()
    assert updates[-1]["quality"] == "1080p"


def test_engine_hides_urls_in_errors(tmp_path, monkeypatch):
    def failed_run(command, cwd, cancel, consume):
        consume("ERROR: unable to download https://youtu.be/private-token")
        return 1

    monkeypatch.setattr(engine, "_run", failed_run)
    with pytest.raises(engine.DownloadError) as exc_info:
        engine.download(
            "https://youtu.be/private-token",
            tmp_path,
            lambda **_: None,
            threading.Event(),
        )

    assert "private-token" not in str(exc_info.value)


def test_cancel_terminates_child_processes(tmp_path):
    cancel = threading.Event()
    sentinel = tmp_path / "survived.txt"
    grandchild = f'import time; time.sleep(2); open({str(sentinel)!r}, "w").close()'
    child = f'import subprocess, sys, time; subprocess.Popen([sys.executable, "-c", {grandchild!r}]); print("ready", flush=True); time.sleep(10)'

    def cancel_when_ready(line):
        if line == "ready":
            cancel.set()

    with pytest.raises(engine.Cancelled):
        engine._run([sys.executable, "-c", child], tmp_path, cancel, cancel_when_ready)

    assert cancel.is_set()
    time.sleep(2.2)
    assert not sentinel.exists()


@pytest.mark.parametrize("online,extra", [(True, 0), (True, 1), (False, 1)])
def test_combined_size_and_downloader_limit(tmp_path, monkeypatch, online, extra):
    if online:
        monkeypatch.setenv("VIDEO_PROXY", "http://proxy.invalid")
    else:
        monkeypatch.delenv("VIDEO_PROXY", raising=False)
    tracks = [{"filesize": 1024**3 - 42}, {"filesize": 42 + extra}]
    calls = fake_download(
        monkeypatch, metadata=PUBLIC_VIDEO | {"requested_formats": tracks}
    )
    if online and extra:
        with pytest.raises(engine.DownloadError, match="1 GB"):
            engine._inspect("https://youtu.be/clip123", tmp_path, threading.Event())
    else:
        engine._inspect("https://youtu.be/clip123", tmp_path, threading.Event())
    args = calls[0]
    if online:
        assert args[args.index("--max-filesize") + 1] == "1073741824"
        assert "1 GB" in str(engine._yt_error(["larger than max-filesize"]))
    else:
        assert "--max-filesize" not in args
