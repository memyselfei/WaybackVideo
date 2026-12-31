# -*- coding: utf-8 -*-
"""Wayback Twitter 视频存档检测与下载核心逻辑。"""
from __future__ import annotations

import html as html_lib
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import requests

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/124.0 Safari/537.36"
)

ARCHIVE_URL_RE = re.compile(
    r"^https?://web\.archive\.org/web/(\d{4,14})([a-z_]*)/(.+)$", re.I
)
# 匹配 video.twimg.com 链接，兼容被 Wayback 重写过的形式
VIDEO_URL_RE = re.compile(
    r"(?:(?:https?:)?//web\.archive\.org/web/[^/\s\"'<>\\]+/)?"
    r"(?:https?:)?//video\.twimg\.com/[^\s\"'<>\\]+",
    re.I,
)
PHOTO_URL_RE = re.compile(
    r"(?:(?:https?:)?//web\.archive\.org/web/[^/\s\"'<>\\]+/)?"
    r"(?:https?:)?//pbs\.twimg\.com/media/[^\s\"'<>\\]+",
    re.I,
)
PHOTO_ID_RE = re.compile(r"pbs\.twimg\.com/media/([A-Za-z0-9_-]+)")
STATUS_ID_RE = re.compile(r"/status(?:es)?/(\d+)", re.I)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


@dataclass
class SnapshotInfo:
    timestamp: str
    original: str = ""
    statuscode: str = ""
    mimetype: str = ""
    length: Optional[int] = None

    @property
    def display_time(self) -> str:
        ts = self.timestamp
        if len(ts) >= 14:
            return f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]} {ts[8:10]}:{ts[10:12]}:{ts[12:14]}"
        if len(ts) >= 8:
            return f"{ts[0:4]}-{ts[4:6]}-{ts[6:8]}"
        return ts


@dataclass
class VideoCandidate:
    url: str
    kind: str  # mp4 / m3u8
    archived_url: str = ""
    status: str = "pending"  # pending / available / not_archived / error
    size: Optional[int] = None
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "url": self.url,
            "kind": self.kind,
            "archived_url": self.archived_url,
            "status": self.status,
            "size": self.size,
            "detail": self.detail,
        }


@dataclass
class CheckResult:
    input_url: str
    ok: bool = False
    page_status: str = ""  # ok / error / invalid
    message: str = ""
    timestamp: str = ""
    original_url: str = ""
    page_title: str = ""
    candidates: List[VideoCandidate] = field(default_factory=list)
    photos: List[VideoCandidate] = field(default_factory=list)

    @property
    def has_downloadable(self) -> bool:
        return any(c.status == "available" for c in self.candidates)

    @property
    def has_downloadable_photo(self) -> bool:
        return any(p.status == "available" for p in self.photos)


def parse_wayback_url(url: str):
    """返回 (timestamp, original_url)；不是 Wayback 存档链接则返回 None。"""
    url = (url or "").strip()
    m = ARCHIVE_URL_RE.match(url)
    if not m:
        return None
    return m.group(1), m.group(3)


WAYBACK_ANY_RE = re.compile(
    r"^https?://(?:web\.)?archive\.org/web/[^/\s]+/(.+)$", re.I
)
WAYBACK_TS_RE = re.compile(r"^https?://(?:web\.)?archive\.org/web/(\d{8,14})", re.I)


def extract_target_url(url: str) -> Optional[str]:
    """从 Wayback 链接、日历页链接或原推链接中提取被存档的目标地址。"""
    raw = (url or "").strip()
    if not raw:
        return None
    if raw.lower().startswith(("web.archive.org/", "archive.org/web/")):
        raw = "https://" + raw.lstrip("/")
    m = WAYBACK_ANY_RE.match(raw)
    if m:
        raw = m.group(1).strip()
        if not raw.lower().startswith(("http://", "https://")):
            raw = "https://" + raw.lstrip("/")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return None
    return raw


def _target_variants(target: str) -> List[str]:
    """推特/x 的常见域名互相回退；去掉状态页无意义的查询参数。"""
    parsed = urlparse(target)
    host = (parsed.hostname or "").lower()
    path = parsed.path or "/"
    is_twitter = (
        host in ("twitter.com", "x.com", "mobile.twitter.com", "www.twitter.com", "www.x.com")
        or host.endswith(".twitter.com")
    )
    if not is_twitter:
        return [target]
    query = "" if "/status" in path.lower() else parsed.query
    variants = []

    def add(h: str):
        u = f"https://{h}{path}" + (f"?{query}" if query else "")
        if u not in variants:
            variants.append(u)

    if "/status" in path.lower():
        for h in ("twitter.com", "x.com"):
            add(h)
    else:
        if host.startswith("mobile."):
            add(host[len("mobile."):])
        elif host.startswith("www."):
            add(host[len("www."):])
        else:
            add(host)
    return variants or [target]


def snapshot_page_url(timestamp: str, original_url: str) -> str:
    return f"https://web.archive.org/web/{timestamp}/{original_url}"


CDX_URL = "https://web.archive.org/cdx/search/cdx"


def _parse_cdx_rows(rows) -> List[SnapshotInfo]:
    if not rows or not isinstance(rows, list):
        return []
    if rows and all(isinstance(x, str) for x in rows[0]):
        header = [x.strip().lower() for x in rows[0]]
        data_rows = rows[1:]
    else:
        header = ["timestamp", "original", "statuscode", "mimetype", "length"]
        data_rows = rows
    idx = {name: i for i, name in enumerate(header)}
    out: List[SnapshotInfo] = []
    seen = set()
    for row in data_rows:
        if not isinstance(row, list):
            continue

        def cell(name: str) -> str:
            i = idx.get(name)
            if i is None or i >= len(row):
                return ""
            return str(row[i] or "").strip()

        ts = re.sub(r"\D", "", cell("timestamp"))
        if len(ts) < 8:
            continue
        if len(ts) == 8:
            ts += "000000"
        ts = ts[:14]
        if ts in seen:
            continue
        seen.add(ts)
        length_raw = cell("length")
        length = int(length_raw) if length_raw.isdigit() else None
        out.append(SnapshotInfo(
            timestamp=ts,
            original=cell("original"),
            statuscode=cell("statuscode"),
            mimetype=cell("mimetype") or "text/html",
            length=length,
        ))
    out.sort(key=lambda s: s.timestamp)
    return out


def _fetch_cdx(target: str, sessions: List[requests.Session], limit: int = 2000):
    params = {
        "url": target,
        "output": "json",
        "fl": "timestamp,original,statuscode,mimetype,length",
        "collapse": "timestamp:14",
        "limit": str(limit),
    }
    last_err = ""
    for sess in sessions:
        try:
            resp = sess.get(CDX_URL, params=params, timeout=25)
            if resp.status_code != 200:
                last_err = f"CDX HTTP {resp.status_code}"
                continue
            text = resp.text.strip()
            if not text:
                return [], None
            rows = json.loads(text)
            return _parse_cdx_rows(rows), None
        except (requests.RequestException, ValueError) as exc:
            last_err = f"CDX 请求失败：{str(exc)[:160]}"
    return None, last_err or "CDX 请求失败"


def resolve_snapshots(url: str, session: requests.Session,
                      fallback_session: Optional[requests.Session] = None,
                      limit: int = 2000):
    """查询链接对应页面的全部 Wayback 存档时间。

    返回 (target_url, snapshots, error_message)。
    """
    target = extract_target_url(url)
    if not target:
        return None, [], "不是支持的链接（请粘贴推特原推或 Wayback 存档链接）"
    sessions = [session] + ([fallback_session] if fallback_session is not None else [])
    variants = _target_variants(target)
    all_snaps: dict[str, SnapshotInfo] = {}
    last_err = ""
    for variant in variants:
        rows, err = _fetch_cdx(variant, sessions, limit=limit)
        if err:
            last_err = err
            # 主域名都连不上通常是网络/代理问题，换 x.com/twitter.com 也一样超时
            break
        for snap in rows or []:
            if not snap.original:
                snap.original = variant
            if snap.timestamp not in all_snaps:
                all_snaps[snap.timestamp] = snap
        if all_snaps:
            break
    snaps = sorted(all_snaps.values(), key=lambda s: s.timestamp)
    if not snaps:
        msg = last_err or "没有找到这条链接的 Wayback 存档时间"
        return target, [], msg
    return target, snaps, ""


def pick_snapshots(snapshots: List[SnapshotInfo], mode: str = "保留最新") -> List[SnapshotInfo]:
    """按统一策略从全部存档时间里挑：保留最新 / 保留最旧 / 全部保留。"""
    if not snapshots:
        return []
    valid = [s for s in snapshots if s.statuscode in ("", "200")]
    pool = valid or list(snapshots)
    if mode in ("全部保留", "all"):
        return list(pool)
    if mode in ("保留最旧", "oldest"):
        return [pool[0]]
    if mode in ("保留最新", "latest"):
        return [pool[-1]]
    return [pool[-1]]


def analyze_snapshot(snapshot: SnapshotInfo, target_url: str,
                     session: requests.Session,
                     fallback_session: Optional[requests.Session] = None) -> CheckResult:
    original = snapshot.original or target_url
    url = snapshot_page_url(snapshot.timestamp, original)
    return analyze_link(url, session, fallback_session)


def detect_proxy():
    """读取环境变量 / Windows 系统代理 / 常见本地代理端口。"""
    for key in (
        "HTTPS_PROXY", "https_proxy", "HTTP_PROXY", "http_proxy",
        "ALL_PROXY", "all_proxy",
    ):
        value = os.environ.get(key)
        if value and value.strip():
            value = value.strip()
            return {"http": value, "https": value}

    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings",
            ) as key:
                try:
                    enabled, _ = winreg.QueryValueEx(key, "ProxyEnable")
                except FileNotFoundError:
                    enabled = 0
                try:
                    server, _ = winreg.QueryValueEx(key, "ProxyServer")
                except FileNotFoundError:
                    server = ""
                if enabled and server:
                    parts = {}
                    for seg in str(server).split(";"):
                        seg = seg.strip()
                        if not seg:
                            continue
                        if "=" in seg:
                            name, val = seg.split("=", 1)
                            parts[name.strip().lower()] = val.strip()
                        else:
                            parts["http"] = seg
                            parts["https"] = seg

                    def fix(v: str) -> str:
                        return v if v.lower().startswith("http") else "http://" + v

                    proxies = {}
                    if parts.get("http"):
                        proxies["http"] = fix(parts["http"])
                    if parts.get("https"):
                        proxies["https"] = fix(parts["https"])
                    if proxies:
                        return proxies
        except Exception:
            pass

    for port in (7890, 7897, 10809, 1080, 7891, 8889):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.15):
                pass
            value = f"http://127.0.0.1:{port}"
            return {"http": value, "https": value}
        except OSError:
            continue
    return None


def make_sessions(proxy_mode: str = "auto", manual_proxy: str = ""):
    """返回 (主 session, 直连回退 session)。"""
    primary = requests.Session()
    primary.headers.update({
        "User-Agent": UA,
        "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    })
    if proxy_mode == "direct":
        primary.trust_env = False
        primary.proxies = {}
    elif proxy_mode == "manual" and manual_proxy.strip():
        value = manual_proxy.strip()
        if not value.lower().startswith("http"):
            value = "http://" + value
        primary.proxies = {"http": value, "https": value}
    else:
        proxies = detect_proxy()
        if proxies:
            primary.proxies.update(proxies)

    direct = requests.Session()
    direct.headers.update(primary.headers)
    direct.trust_env = False
    direct.proxies = {}
    return primary, direct


def _decode_page(content: bytes) -> str:
    for enc in ("utf-8", "gb18030", "latin-1"):
        try:
            return content.decode(enc)
        except UnicodeDecodeError:
            continue
    return content.decode("utf-8", errors="replace")


def _clean_text(text: str) -> str:
    text = html_lib.unescape(html_lib.unescape(text))
    text = text.replace("\\/", "/").replace("\\u002F", "/").replace("\\u002f", "/")
    return text


def extract_video_candidates(page_text: str, timestamp: str) -> List[VideoCandidate]:
    text = _clean_text(page_text)
    found = {}
    for match in VIDEO_URL_RE.finditer(text):
        raw = match.group(0).strip()
        # 去掉末尾可能粘上的标点
        raw = raw.rstrip(").,;]}>\"'")
        if not raw:
            continue
        archived_url = ""
        if "web.archive.org/web/" in raw:
            archived_url = raw if raw.startswith("http") else "https:" + raw
            inner = re.search(r"(?:https?:)?//video\.twimg\.com/.+$", raw, re.I)
            if not inner:
                continue
            video_url = inner.group(0)
            if video_url.startswith("//"):
                video_url = "https:" + video_url
        else:
            video_url = raw if raw.startswith("http") else "https:" + raw
            archived_url = f"https://web.archive.org/web/{timestamp}id_/{video_url}"

        path = urlparse(video_url).path.lower()
        if path.endswith(".m3u8"):
            kind = "m3u8"
        elif path.endswith(".mp4"):
            kind = "mp4"
        else:
            continue
        key = video_url
        if key in found:
            continue
        found[key] = VideoCandidate(
            url=video_url, kind=kind, archived_url=archived_url
        )
    # mp4 排前面，更稳定
    items = sorted(found.values(), key=lambda c: (0 if c.kind == "mp4" else 1, c.url))
    return items


def _photo_quality(url: str) -> int:
    query = parse_qs(urlparse(url).query)
    name = (query.get("name") or [""])[0].lower()
    return {"orig": 4, "large": 3, "medium": 2, "small": 1}.get(name, 0)


def extract_photo_groups(page_text: str, timestamp: str) -> List[List[VideoCandidate]]:
    """从推文存档页提取 pbs.twimg.com/media/... 的照片，按媒体 ID 分组。"""
    text = _clean_text(page_text)
    grouped: dict[str, List[VideoCandidate]] = {}
    order: List[str] = []

    for match in PHOTO_URL_RE.finditer(text):
        raw = match.group(0).strip().rstrip(").,;]}>\"'")
        if not raw:
            continue
        archived_url = ""
        if "web.archive.org/web/" in raw:
            archived_url = raw if raw.startswith("http") else "https:" + raw
            inner = re.search(r"(?:https?:)?//pbs\.twimg\.com/.+$", raw, re.I)
            if not inner:
                continue
            url = inner.group(0)
            if url.startswith("//"):
                url = "https:" + url
        else:
            url = raw if raw.startswith("http") else "https:" + raw
            archived_url = f"https://web.archive.org/web/{timestamp}id_/{url}"
        id_match = PHOTO_ID_RE.search(url)
        if not id_match:
            continue
        media_id = id_match.group(1)
        query = parse_qs(urlparse(url).query)
        fmt = (query.get("format") or [""])[0].lower()
        if fmt not in ("jpg", "jpeg", "png", "webp"):
            ext = Path(urlparse(url).path).suffix.lower().lstrip(".")
            fmt = ext if ext in ("jpg", "jpeg", "png", "webp") else "jpg"
        if fmt == "jpeg":
            fmt = "jpg"
        if media_id not in grouped:
            grouped[media_id] = []
            order.append(media_id)
        # 同一 URL 去重
        if any(c.url == url for c in grouped[media_id]):
            continue
        grouped[media_id].append(
            VideoCandidate(url=url, kind="photo", archived_url=archived_url, detail=fmt)
        )

    groups: List[List[VideoCandidate]] = []
    for media_id in order:
        found = sorted(grouped[media_id], key=lambda c: -_photo_quality(c.url))
        fmt = found[0].detail or "jpg"
        variants: List[VideoCandidate] = []

        def add(url: str, archived: str):
            if any(v.url == url for v in variants):
                return
            variants.append(VideoCandidate(
                url=url, kind="photo", archived_url=archived, detail=fmt
            ))

        # 先试页面里实际出现、且 Wayback 重写过的版本（最容易命中）
        for c in found:
            add(c.url, c.archived_url)
        for name in ("orig", "large", "medium"):
            url = f"https://pbs.twimg.com/media/{media_id}?format={fmt}&name={name}"
            add(url, f"https://web.archive.org/web/{timestamp}id_/{url}")
        legacy = f"https://pbs.twimg.com/media/{media_id}.{fmt}"
        add(legacy, f"https://web.archive.org/web/{timestamp}id_/{legacy}")
        groups.append(variants)
    return groups


def site_folder_name(result: "CheckResult") -> str:
    host = (urlparse(result.original_url or result.input_url).hostname or "").lower()
    if host.startswith("www.") or host.startswith("mobile."):
        host = host.split(".", 1)[1] if "." in host else host
    aliases = {"x.com": "twitter.com"}
    host = aliases.get(host, host) or "unknown"
    safe = re.sub(r"[^a-z0-9.-]+", "_", host).strip(".")
    return safe or "unknown"


def photo_extension(candidate: VideoCandidate) -> str:
    query = parse_qs(urlparse(candidate.url).query)
    fmt = (query.get("format") or [""])[0].lower()
    if fmt in ("jpg", "jpeg", "png", "webp"):
        return "jpg" if fmt == "jpeg" else fmt
    ext = Path(urlparse(candidate.url).path).suffix.lower().lstrip(".")
    return ext if ext in ("jpg", "jpeg", "png", "webp") else "jpg"


def guess_photo_filename(result: CheckResult, photo: VideoCandidate, index: int) -> str:
    status = STATUS_ID_RE.search(result.original_url or result.input_url)
    stem = f"tweet_{status.group(1)}" if status else "wayback_photo"
    return f"{stem}_p{index}.{photo_extension(photo)}"


def probe_archived(candidate: VideoCandidate, session: requests.Session, timeout: int = 40) -> VideoCandidate:
    try:
        resp = session.get(
            candidate.archived_url, stream=True, timeout=timeout, allow_redirects=True
        )
        status_code = resp.status_code
        content_type = (resp.headers.get("Content-Type") or "").lower()
        content_length = resp.headers.get("Content-Length")
        resp.close()
        if status_code != 200:
            candidate.status = "not_archived"
            candidate.detail = f"HTTP {status_code}"
            return candidate
        if "text/html" in content_type:
            candidate.status = "not_archived"
            candidate.detail = "Wayback 返回了错误页面（未存档）"
            return candidate
        candidate.status = "available"
        if content_length and content_length.isdigit():
            candidate.size = int(content_length)
        candidate.detail = content_type or "ok"
    except requests.RequestException as exc:
        candidate.status = "error"
        candidate.detail = str(exc)[:200]
    return candidate


def analyze_link(url: str, session: requests.Session, fallback_session: Optional[requests.Session] = None) -> CheckResult:
    parsed = parse_wayback_url(url)
    if not parsed:
        return CheckResult(
            input_url=url, page_status="invalid",
            message="不是 Wayback 存档链接（应形如 https://web.archive.org/web/.../https://twitter.com/.../status/...）",
        )
    timestamp, original_url = parsed
    result = CheckResult(
        input_url=url, timestamp=timestamp, original_url=original_url
    )
    resp = None
    last_err = ""
    for sess in [session] + ([fallback_session] if fallback_session is not None else []):
        try:
            resp = sess.get(url, timeout=45, allow_redirects=True)
            break
        except requests.RequestException as exc:
            last_err = str(exc)
    if resp is None:
        result.page_status = "error"
        result.message = f"打开存档页失败：{last_err[:160]}（检查网络或代理）"
        return result
    if resp.status_code != 200:
        result.page_status = "error"
        result.message = f"存档页返回 HTTP {resp.status_code}，可能没有这个快照"
        return result
    page_text = _decode_page(resp.content)
    m = TITLE_RE.search(page_text)
    if m:
        result.page_title = re.sub(r"\s+", " ", html_lib.unescape(m.group(1))).strip()[:120]

    candidates = extract_video_candidates(page_text, timestamp)
    for cand in candidates:
        probe_archived(cand, session)
        if cand.status == "error" and fallback_session is not None:
            probe_archived(cand, fallback_session)
    result.candidates = candidates

    photos: List[VideoCandidate] = []
    for group in extract_photo_groups(page_text, timestamp):
        chosen = None
        for cand in group:
            probe_archived(cand, session)
            if cand.status == "error" and fallback_session is not None:
                probe_archived(cand, fallback_session)
            if cand.status == "available":
                chosen = cand
                break
        photos.append(chosen or group[0])
    result.photos = photos

    result.page_status = "ok"
    if not candidates and not photos:
        result.message = "未发现视频或照片：可能只是文字页，或存档里没有媒体代码（空壳）"
    else:
        if candidates:
            video_msg = "视频可下载" if result.has_downloadable else "视频未存档（空壳）"
        else:
            video_msg = "无视频"
        if photos:
            photo_ok = sum(1 for p in photos if p.status == "available")
            photo_msg = f"照片 {len(photos)} 张，{photo_ok} 张可下载"
        else:
            photo_msg = "无照片"
        result.message = f"{video_msg}；{photo_msg}"
    return result


def guess_filename(result: CheckResult, candidate: VideoCandidate, index: int = 0) -> str:
    status = STATUS_ID_RE.search(result.original_url or result.input_url)
    stem = f"tweet_{status.group(1)}" if status else "wayback_video"
    if index:
        stem += f"_{index}"
    return stem + ".mp4"


ARCHIVE_TS_RE = re.compile(r"/web/(\d{4,14})[a-z_]*/", re.I)


def _archive_url_for(url: str, timestamp: str) -> str:
    return f"https://web.archive.org/web/{timestamp}id_/{url}"


def parse_master_playlist(text: str, base_url: str) -> List[Tuple[int, str]]:
    """解析 master m3u8，返回按带宽从高到低排序的 (bandwidth, variant_url)。"""
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    variants = []
    for i, line in enumerate(lines):
        if not line.upper().startswith("#EXT-X-STREAM-INF"):
            continue
        bandwidth = 0
        m = re.search(r"BANDWIDTH=(\d+)", line)
        if m:
            bandwidth = int(m.group(1))
        j = i + 1
        while j < len(lines) and lines[j].startswith("#"):
            j += 1
        if j < len(lines):
            url = urljoin(base_url, lines[j])
            if url not in [u for _, u in variants]:
                variants.append((bandwidth, url))
    variants.sort(key=lambda x: -x[0])
    return variants


def parse_media_playlist(text: str, base_url: str) -> List[Tuple[str, str]]:
    """解析媒体 m3u8，返回 [(kind, url)]，kind 为 map 或 seg。"""
    entries = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXT-X-MAP"):
            m = re.search(r'URI="([^"]+)"', line)
            if m:
                entries.append(("map", urljoin(base_url, m.group(1))))
        elif not line.startswith("#"):
            entries.append(("seg", urljoin(base_url, line)))
    return entries


def find_ffmpeg() -> Optional[str]:
    try:
        import imageio_ffmpeg
        exe = imageio_ffmpeg.get_ffmpeg_exe()
        if exe and os.path.exists(exe):
            return exe
    except Exception:
        pass
    return shutil.which("ffmpeg")


def _fetch_text(url: str, sessions: List[requests.Session], timeout: int = 45):
    last_err = ""
    for sess in sessions:
        try:
            resp = sess.get(url, timeout=timeout)
            if resp.status_code != 200:
                last_err = f"HTTP {resp.status_code}"
                continue
            content_type = (resp.headers.get("Content-Type") or "").lower()
            text = _decode_page(resp.content)
            if "text/html" in content_type or text.lstrip().lower().startswith("<!doctype html"):
                last_err = "Wayback 返回了网页（未存档）"
                continue
            return text, None
        except requests.RequestException as exc:
            last_err = str(exc)[:160]
    return None, last_err or "请求失败"


def _download_http_to(url: str, dest: Path, sessions: List[requests.Session], timeout: int = 90,
                      on_bytes: Optional[Callable[[int], None]] = None) -> Optional[str]:
    last_err = ""
    for sess in sessions:
        try:
            with sess.get(url, stream=True, timeout=timeout) as resp:
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                content_type = (resp.headers.get("Content-Type") or "").lower()
                if "text/html" in content_type:
                    last_err = "Wayback 返回了网页（未存档）"
                    continue
                size = 0
                with open(dest, "wb") as f:
                    for chunk in resp.iter_content(256 * 1024):
                        if chunk:
                            f.write(chunk)
                            size += len(chunk)
                            if on_bytes:
                                on_bytes(size)
                if size <= 0:
                    last_err = "内容为空"
                    continue
                return None
        except requests.RequestException as exc:
            last_err = str(exc)[:160]
    return last_err or "下载失败"


def download_hls_video(
    candidate: VideoCandidate,
    dest_path: Path,
    session: requests.Session,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    fallback_session: Optional[requests.Session] = None,
) -> Path:
    """下载已存档的 m3u8：拉取所有片段，用 ffmpeg 合成 mp4；不行就退回 .ts。"""
    sessions = [session] + ([fallback_session] if fallback_session is not None else [])
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    m = ARCHIVE_TS_RE.search(candidate.archived_url)
    timestamp = m.group(1) if m else "2"

    text, err = _fetch_text(candidate.archived_url, sessions)
    if not text or "#EXTM3U" not in text.upper():
        raise RuntimeError(f"m3u8 播放列表未被存档：{err or '内容不是 m3u8'}")

    media_text = text
    media_url = candidate.url
    if "#EXT-X-STREAM-INF" in text.upper():
        variants = parse_master_playlist(text, candidate.url)
        media_text = None
        for _, variant_url in variants:
            vt, _ = _fetch_text(_archive_url_for(variant_url, timestamp), sessions)
            if vt and "#EXTM3U" in vt.upper():
                media_text = vt
                media_url = variant_url
                break
        if not media_text:
            raise RuntimeError("m3u8 子播放列表未被存档，无法下载")

    for raw in media_text.splitlines():
        line = raw.strip().upper()
        if line.startswith("#EXT-X-KEY") and "METHOD=NONE" not in line:
            raise RuntimeError("加密 m3u8（AES-128）暂不支持")

    entries = parse_media_playlist(media_text, media_url)
    seg_entries = [e for e in entries if e[0] == "seg"]
    if not seg_entries:
        raise RuntimeError("m3u8 里没有视频片段")
    entries = [e for e in entries if e[0] == "map"] + seg_entries

    tmpdir = Path(tempfile.mkdtemp(prefix="wayback_hls_", dir=str(dest_path.parent)))
    try:
        total_units = len(entries) + 1
        done_units = 1
        bytes_acc = 0

        def emit_progress():
            if progress_cb:
                progress_cb(done_units, total_units, bytes_acc)

        emit_progress()
        local_map = {}
        seg_files = []
        for kind, url in entries:
            path_ext = Path(urlparse(url).path).suffix.lower()
            if path_ext not in (".ts", ".m4s", ".mp4", ".aac", ".m4a"):
                path_ext = ".ts"
            if kind == "map":
                local_name = "init" + path_ext
            else:
                local_name = f"seg_{len(seg_files):05d}" + path_ext
                seg_files.append(local_name)

            def on_seg_bytes(_n: int, _seg_start=bytes_acc):
                nonlocal bytes_acc
                bytes_acc = _seg_start + _n
                emit_progress()

            derr = _download_http_to(_archive_url_for(url, timestamp), tmpdir / local_name, sessions,
                                     on_bytes=on_seg_bytes)
            if derr:
                raise RuntimeError(f"m3u8 片段未被存档（{local_name}）：{derr}")
            local_map[url] = local_name
            done_units += 1
            emit_progress()

        # 生成本地播放列表
        out_lines = []
        for raw in media_text.splitlines():
            line = raw.strip()
            if not line:
                continue
            upper = line.upper()
            if upper.startswith("#EXT-X-MAP"):
                mm = re.search(r'URI="([^"]+)"', line)
                if mm:
                    abs_url = urljoin(media_url, mm.group(1))
                    lname = local_map.get(abs_url)
                    if lname:
                        out_lines.append(f'#EXT-X-MAP:URI="{lname}"')
                        continue
                out_lines.append(line)
            elif line.startswith("#"):
                if upper.startswith("#EXT-X-ENDLIST"):
                    continue
                out_lines.append(line)
            else:
                abs_url = urljoin(media_url, line)
                out_lines.append(local_map.get(abs_url, line))
        if not any(l.upper().startswith("#EXT-X-ENDLIST") for l in out_lines):
            out_lines.append("#EXT-X-ENDLIST")
        local_m3u8 = tmpdir / "local.m3u8"
        local_m3u8.write_text("\n".join(out_lines) + "\n", encoding="utf-8")

        ffmpeg = find_ffmpeg()
        if ffmpeg:
            tmp_out = dest_path.with_name(dest_path.stem + ".tmp.mp4")
            cmd = [
                ffmpeg, "-y", "-loglevel", "error",
                "-allowed_extensions", "ALL",
                "-protocol_whitelist", "file,crypto,data,http,https,tcp,tls",
                "-i", str(local_m3u8), "-c", "copy",
                "-movflags", "+faststart", str(tmp_out),
            ]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            except Exception:
                proc = None
            if proc is not None and proc.returncode == 0 and tmp_out.exists() and tmp_out.stat().st_size > 0:
                os.replace(tmp_out, dest_path)
                if progress_cb:
                    progress_cb(total_units, total_units, bytes_acc)
                return dest_path
            try:
                if tmp_out.exists():
                    tmp_out.unlink()
            except OSError:
                pass

        # ffmpeg 不可用或合成失败：直接把 TS 拼接成 .ts（VLC 等播放器可播）
        ts_out = dest_path.with_suffix(".ts")
        with open(ts_out, "wb") as out:
            for name in seg_files:
                out.write((tmpdir / name).read_bytes())
        if ts_out.stat().st_size <= 0:
            raise RuntimeError("合并后的视频为空")
        if progress_cb:
            progress_cb(total_units, total_units, bytes_acc)
        return ts_out
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def download_video(
    candidate: VideoCandidate,
    dest_path: Path,
    session: requests.Session,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    fallback_session: Optional[requests.Session] = None,
) -> Path:
    """下载已确认存档的视频到 dest_path。失败抛 RuntimeError。"""
    if candidate.kind == "m3u8":
        return download_hls_video(candidate, dest_path, session, progress_cb, fallback_session)
    if candidate.kind not in ("mp4", "photo"):
        raise RuntimeError(f"不支持的媒体类型：{candidate.kind}")
    dest_path = Path(dest_path)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = dest_path.with_suffix(dest_path.suffix + ".part")
    last_err = ""
    sessions = [session] + ([fallback_session] if fallback_session is not None else [])
    for sess in sessions:
        try:
            with sess.get(candidate.archived_url, stream=True, timeout=90) as resp:
                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}"
                    continue
                total = int(resp.headers.get("Content-Length") or 0)
                done = 0
                with open(tmp_path, "wb") as f:
                    for chunk in resp.iter_content(chunk_size=256 * 1024):
                        if not chunk:
                            continue
                        f.write(chunk)
                        done += len(chunk)
                        if progress_cb:
                            progress_cb(done, total)
            if tmp_path.stat().st_size <= 0:
                last_err = "下载内容为空"
                continue
            os.replace(tmp_path, dest_path)
            return dest_path
        except requests.RequestException as exc:
            last_err = str(exc)[:200]
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
    raise RuntimeError(f"下载失败：{last_err}")


def format_size(size: Optional[int]) -> str:
    if not size:
        return ""
    value = float(size)
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return ""