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
