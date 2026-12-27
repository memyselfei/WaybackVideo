# -*- coding: utf-8 -*-
"""Wayback Twitter 视频存档检测与下载核心逻辑。"""
from __future__ import annotations

import html as html_lib
import os
import re
import socket
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, List, Optional
from urllib.parse import urljoin, urlparse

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
STATUS_ID_RE = re.compile(r"/status(?:es)?/(\d+)", re.I)
TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.I | re.S)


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

    @property
    def has_downloadable(self) -> bool:
        return any(c.status == "available" for c in self.candidates)


def parse_wayback_url(url: str):
    """返回 (timestamp, original_url)；不是 Wayback 存档链接则返回 None。"""
    url = (url or "").strip()
    m = ARCHIVE_URL_RE.match(url)
    if not m:
        return None
    return m.group(1), m.group(3)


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
    result.page_status = "ok"
    if not candidates:
        result.message = "未发现视频链接：可能只是图片/文字页，或存档里没有视频代码（空壳）"
    elif result.has_downloadable:
        result.message = "视频文件已被 Wayback 存档，可以下载"
    else:
        result.message = "空壳：页面里有视频地址，但视频文件本身没被存档"
    return result


def guess_filename(result: CheckResult, candidate: VideoCandidate, index: int = 0) -> str:
    status = STATUS_ID_RE.search(result.original_url or result.input_url)
    stem = f"tweet_{status.group(1)}" if status else "wayback_video"
    if index:
        stem += f"_{index}"
    return stem + ".mp4"


def download_video(
    candidate: VideoCandidate,
    dest_path: Path,
    session: requests.Session,
    progress_cb: Optional[Callable[[int, int], None]] = None,
    fallback_session: Optional[requests.Session] = None,
) -> Path:
    """下载已确认存档的 mp4 到 dest_path。失败抛 RuntimeError。"""
    if candidate.kind != "mp4":
        raise RuntimeError("当前仅直接下载 mp4，m3u8 需另行处理")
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