"""End-to-end checks with tiny synthetic, non-musical files."""

import subprocess
import threading

import pytest

import engine


@pytest.mark.parametrize(
    "video,audio,expected,valid",
    [(3, 3, 3, True), (3, 1, 3, False), (1, 3, 3, False), (1, 1, 3, False)],
)
def test_complete_streams(tmp_path, video, audio, expected, valid):
    path = tmp_path / "media.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=128x96:rate=25:duration={video}",
            "-f",
            "lavfi",
            "-i",
            f"anullsrc=r=48000:cl=mono:d={audio}",
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            "-movflags",
            "+faststart",
            str(path),
        ],
        check=True,
    )

    def verify():
        return engine._verify(path, tmp_path, threading.Event(), True, expected)

    if valid:
        assert verify() == "96p"
        with path.open("r+b") as f:
            f.truncate(path.stat().st_size * 2 // 3)
    with pytest.raises(engine.DownloadError):
        verify()


@pytest.mark.parametrize("missing", ["audio", "video"])
def test_gap_before_last_packet(tmp_path, missing):
    path = tmp_path / "gap.mp4"
    gap = "not(between(t,1,3))"
    drop = (
        ["-af", f"aselect='{gap}'"]
        if missing == "audio"
        else ["-vf", f"select='{gap}'", "-fps_mode", "vfr"]
    )
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=128x96:rate=25:duration=5",
            "-f",
            "lavfi",
            "-i",
            "anullsrc=r=48000:cl=mono:d=5",
            *drop,
            "-c:v",
            "mpeg4",
            "-c:a",
            "aac",
            str(path),
        ],
        check=True,
    )
    with pytest.raises(engine.DownloadError):
        engine._verify(path, tmp_path, threading.Event(), True, 5)
