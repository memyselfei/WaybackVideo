# -*- coding: utf-8 -*-
from core import (
    extract_video_candidates, extract_photo_groups, guess_filename, CheckResult,
    parse_wayback_url, format_size, parse_master_playlist, parse_media_playlist,
    site_folder_name, guess_photo_filename,
    extract_target_url, _parse_cdx_rows, _target_variants, snapshot_page_url,
    pick_snapshots,
)


FIXTURE = r'''
<html><head><title>Tweet / X</title></head><body>
<video poster="https://pbs.twimg.com/ext_tw_video_thumb/1/pu/img/abc.jpg" playsinline>
  <source src="https://video.twimg.com/ext_tw_video/1234567890/pu/vid/avc1/720x720/abc.mp4?tag=12" type="video/mp4">
</video>
<img src="https://pbs.twimg.com/media/PHOTO1?format=jpg&name=large">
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


def test_parse_master_playlist():
    text = """#EXTM3U
#EXT-X-STREAM-INF:BANDWIDTH=632000,RESOLUTION=480x270
low/pl.m3u8
#EXT-X-STREAM-INF:BANDWIDTH=2176000,RESOLUTION=1280x720
high/pl.m3u8
"""
    variants = parse_master_playlist(
        text, "https://video.twimg.com/ext_tw_video/1/pu/"
    )
    assert len(variants) == 2
    assert variants[0][0] == 2176000
    assert variants[0][1] == "https://video.twimg.com/ext_tw_video/1/pu/high/pl.m3u8"
    assert variants[1][0] == 632000


def test_extract_photo_groups():
    html = '''
    <img src="https://web.archive.org/web/20240101000000im_/https://pbs.twimg.com/media/ABC123?format=jpg&amp;name=large">
    <img src="https://pbs.twimg.com/media/ABC123?format=jpg&name=small">
    <img src="https://pbs.twimg.com/media/DEF456?format=png&amp;name=orig">
    <img src="https://pbs.twimg.com/profile_images/123/avatar.jpg">
    <img src="https://pbs.twimg.com/ext_tw_video_thumb/999/pu/img/poster.jpg">
    '''
    groups = extract_photo_groups(html, "20240101000000")
    assert len(groups) == 2
    # 第一张：large 排在 small 前面，并且优先用存档里重写过的链接
    assert groups[0][0].url == "https://pbs.twimg.com/media/ABC123?format=jpg&name=large"
    assert "web.archive.org/web/20240101000000im_/https://pbs.twimg.com/media/ABC123" in groups[0][0].archived_url
    assert groups[0][1].url.endswith("name=small")
    assert groups[1][0].url == "https://pbs.twimg.com/media/DEF456?format=png&name=orig"


def test_site_folder_and_photo_filename():
    r1 = CheckResult(input_url="", original_url="https://x.com/u/status/777888")
    r2 = CheckResult(input_url="", original_url="https://twitter.com/u/status/777888")
    assert site_folder_name(r1) == "twitter.com"
    assert site_folder_name(r2) == "twitter.com"
    group = extract_photo_groups('<img src="https://pbs.twimg.com/media/XYZ?format=png&name=orig">', "20240101000000")
    photo = group[0][0]
    assert guess_photo_filename(r1, photo, 2) == "tweet_777888_p2.png"


def test_extract_target_and_snapshot_url():
    assert extract_target_url(
        "https://web.archive.org/web/20210829123456/https://twitter.com/user/status/123"
    ) == "https://twitter.com/user/status/123"
    assert extract_target_url(
        "https://web.archive.org/web/2021*/https://x.com/user/status/123?s=20"
    ) == "https://x.com/user/status/123?s=20"
    assert extract_target_url("https://twitter.com/user/status/123") == \
        "https://twitter.com/user/status/123"
    assert extract_target_url("not a url") is None
    assert snapshot_page_url("20210829123456", "https://twitter.com/u/status/1") == \
        "https://web.archive.org/web/20210829123456/https://twitter.com/u/status/1"


def test_parse_cdx_rows_and_variants():
    rows = [
        ["timestamp", "original", "statuscode", "mimetype", "length"],
        ["20210829123456", "https://twitter.com/u/status/1", "200", "text/html", "1234"],
        ["20210829123456", "https://twitter.com/u/status/1", "301", "text/html", "100"],
        ["20210830112233", "https://twitter.com/u/status/1", "200", "text/html", ""],
    ]
    snaps = _parse_cdx_rows(rows)
    assert [s.timestamp for s in snaps] == ["20210829123456", "20210830112233"]
    assert snaps[0].statuscode == "200"
    assert snaps[0].length == 1234
    assert snaps[0].display_time == "2021-08-29 12:34:56"
    variants = _target_variants("https://x.com/u/status/123?s=20")
    assert variants == [
        "https://twitter.com/u/status/123",
        "https://x.com/u/status/123",
    ]


def test_pick_snapshots_modes():
    rows = [
        ["timestamp", "original", "statuscode", "mimetype", "length"],
        ["20210829123456", "https://twitter.com/u/status/1", "200", "text/html", "1"],
        ["20210830112233", "https://twitter.com/u/status/1", "200", "text/html", "1"],
        ["20210831190000", "https://twitter.com/u/status/1", "404", "text/html", "1"],
    ]
    snaps = _parse_cdx_rows(rows)
    assert [s.timestamp for s in pick_snapshots(snaps, "保留最新")] == ["20210830112233"]
    assert [s.timestamp for s in pick_snapshots(snaps, "保留最旧")] == ["20210829123456"]
    assert [s.timestamp for s in pick_snapshots(snaps, "全部保留")] == [
        "20210829123456", "20210830112233",
    ]


def test_parse_media_playlist():
    text = """#EXTM3U
#EXT-X-VERSION:7
#EXT-X-MAP:URI="init.mp4"
#EXTINF:2.0,
seg1.m4s
#EXTINF:2.0,
https://video.twimg.com/a/seg2.m4s
#EXT-X-ENDLIST
"""
    entries = parse_media_playlist(text, "https://video.twimg.com/ext_tw_video/1/pu/pl/")
    assert entries == [
        ("map", "https://video.twimg.com/ext_tw_video/1/pu/pl/init.mp4"),
        ("seg", "https://video.twimg.com/ext_tw_video/1/pu/pl/seg1.m4s"),
        ("seg", "https://video.twimg.com/a/seg2.m4s"),
    ]