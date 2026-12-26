import pytest

from catalog import KEYS, identify, resolve


def test_core_video_extractors():
    assert {
        "Youtube",
        "Facebook",
        "Vimeo",
        "Instagram",
        "TikTok",
        "Twitter",
        "Reddit",
        "Pinterest",
        "Streamable",
        "GoogleDrive",
        "TwitchClips",
        "Dailymotion",
    } <= KEYS
    assert (
        not {"Generic", "YoutubePlaylist", "KnownDRM", "TikTokUser", "YoutubeSearch"}
        & KEYS
    )
    url = "https://www.reddit.com/r/test/comments/abcde/test/"
    assert identify(url) == resolve(url) == (url, "Reddit")


@pytest.mark.parametrize(
    "url",
    [
        "https://127.0.0.1/example.mp4",
        "https://user@site.net/test",
        "https://example.com/file.mp4",
        "http://localhost/",
        "https://www.youtube.com/playlist?list=0123",
        "https://facebook.com/logout",
        "https://www.tiktok.com/@username",
    ],
)
def test_no_generic(url):
    with pytest.raises(ValueError):
        identify(url)
