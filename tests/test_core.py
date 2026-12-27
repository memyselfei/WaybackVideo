# -*- coding: utf-8 -*-
from core import extract_video_candidates, guess_filename, CheckResult, parse_wayback_url, format_size


FIXTURE = r'''
<html><head><title>Tweet / X</title></head><body>
<video poster="https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/abc.jpg" playsinline>
  <source src="https://video.twimg.com/ext_tw_video/1234567890/pu/vid/avc1/720x720/abc.mp4?tag=12" type="video/mp4">
</video>
<script>
  window.__INITIAL_STATE__ = {"video_url": "https:\/\/video.twimg.com\/amplify_video\/987654321\/vid\/avc1\/720x1280\/def.mp4"};
  var hls = "https://video.twimg.com\/ext_tw_video\/1234567890\/pu\/pl\/abc.m3u8";
</script>
</body></html>
'''


def test_parse_wayback_url():
    parsed = parse_wayback_url(
        "https://web.archive.org/web/20240102030405/https://twitter.com/user/status/1234567890"
    )
    assert parsed == ("20240102030405", "https://twitter.com/user/status/1234567890")
    assert parse_wayback_url("https://twitter.com/user/status/1") is None


def test_extract_video_candidates():
    cands = extract_video_candidates(FIXTURE, "20240102030405")
    urls = [c.url for c in cands]
    assert "https://video.twimg.com/ext_tw_video/1234567890/pu/vid/avc1/720x720/abc.mp4?tag=12" in urls
    assert "https://video.twimg.com/amplify_video/987654321/vid/avc1/720x1280/def.mp4" in urls
    assert any(c.kind == "m3u8" for c in cands)
    mp4s = [c for c in cands if c.kind == "mp4"]
    assert len(mp4s) == 2
    for c in cands:
        assert c.archived_url.startswith("https://web.archive.org/web/20240102030405id_/https://video.twimg.com/")


def test_extract_rewritten_archive_url():
    html = '<video src="https://web.archive.org/web/20240505000000id_/https://video.twimg.com/tweet_video/xyz.mp4"></video>'
    cands = extract_video_candidates(html, "20240101000000")
    assert len(cands) == 1
    assert cands[0].url == "https://video.twimg.com/tweet_video/xyz.mp4"
    assert cands[0].archived_url == "https://web.archive.org/web/20240505000000id_/https://video.twimg.com/tweet_video/xyz.mp4"


def test_guess_filename():
    r = CheckResult(input_url="", original_url="https://twitter.com/u/status/555666")
    c = extract_video_candidates(FIXTURE, "20240102030405")[0]
    assert guess_filename(r, c) == "tweet_555666.mp4"
    assert guess_filename(r, c, 2) == "tweet_555666_2.mp4"


def test_format_size():
    assert format_size(None) == ""
    assert format_size(123) == "123 B"
    assert format_size(2 * 1024 * 1024) == "2.0 MB"