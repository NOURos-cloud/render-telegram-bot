from __future__ import annotations

import importlib.util
import inspect
import ipaddress
import json
import math
import os
import re
import shutil
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

import httpx
import requests
from yt_dlp import YoutubeDL

# curl_cffi impersonation: pass an ImpersonateTarget OBJECT (a plain
# string is also accepted by yt-dlp, but the object form is what
# YoutubeDL validates). Guarded: old yt-dlp without the module just
# means no impersonation.
try:
    from yt_dlp.networking.impersonate import ImpersonateTarget
except Exception:
    ImpersonateTarget = None

from cookies_vault import CookieError, CookieVault

# Cloudflare WARP egress (optional): when the host's datacenter IP is
# blocked by YouTube, downloads go through WARP's SOCKS5/HTTP proxy
# instead. Imported defensively - if warp.py is missing or broken,
# everything just uses direct egress as before.
try:
    from warp import ensure_warp as _ensure_warp
    from warp import warp_http_proxy as _warp_http_proxy
    from warp import rotate_warp as _rotate_warp
except Exception:
    _ensure_warp = None
    _warp_http_proxy = None
    _rotate_warp = None

# ffmpeg for yt-dlp merges: imageio-ffmpeg bundles a static ffmpeg
# binary (no ffprobe — not needed: merging is plain `ffmpeg -c copy`).
# Resolved once at import; None when the package is missing, in which
# case yt-dlp falls back to a system ffmpeg on PATH.
def _resolve_ffmpeg_location() -> str | None:
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return None


FFMPEG_LOCATION = _resolve_ffmpeg_location()


# Torrent downloads (libtorrent) are OFF unless TORRENT_ENABLED=1:
# several free hosts treat P2P as a grey area in their terms, so the
# /dl torrent path stays disabled by default. Video downloads (yt-dlp)
# are unaffected. Set TORRENT_ENABLED=1 on hosts where torrents are
# allowed to restore the old behaviour.
def torrent_enabled() -> bool:
    return os.environ.get("TORRENT_ENABLED", "0").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    )

Progress = Callable[[int, int], None]

HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; TelegramDownloadBot/1.0)"}
VIDEO_HOSTS = (
    "youtube.com",
    "youtu.be",
    "youtube-nocookie.com",
    "tiktok.com",
    "instagram.com",
    "facebook.com",
    "fb.watch",
    "x.com",
    "twitter.com",
    "vimeo.com",
    "dailymotion.com",
    "twitch.tv",
    "soundcloud.com",
    "reddit.com",
    "bilibili.com",
    "streamable.com",
    "odysee.com",
)
COOKIE_REQUIRED_HOSTS = ("youtube.com", "youtu.be", "youtube-nocookie.com")
MIN_MULTICONNECTION = 2 * 1024 * 1024
DEFAULT_CONNECTIONS = 8
_FOLLOW_REDIRECTS = "follow_redirects" in inspect.signature(httpx.Client.__init__).parameters


def _new_client(timeout: float = 60.0) -> httpx.Client:
    kwargs = {"headers": HEADERS, "timeout": timeout}
    if _FOLLOW_REDIRECTS:
        kwargs["follow_redirects"] = True
    try:
        return httpx.Client(**kwargs)
    except Exception:
        # A malformed proxy env var (e.g. bracketed IPv6 in NO_PROXY)
        # makes httpx fail at construction; retry without env proxies.
        return httpx.Client(trust_env=False, **kwargs)


@dataclass
class DownloadResult:
    url: str
    backend: str
    files: list[str]
    profile: str | None = None


class _Meter:
    def __init__(self, total: int, callback: Progress | None) -> None:
        self.total = total
        self.callback = callback
        self.done = 0
        self._lock = threading.Lock()

    def add(self, amount: int) -> None:
        with self._lock:
            self.done += amount
            if self.callback and self.total:
                self.callback(min(self.done, self.total), self.total)


def normalize_url(url: str) -> str:
    url = url.strip()
    if url.startswith("magnet:"):
        return url
    if "://" not in url:
        host = url.split("/", 1)[0].split("?", 1)[0].split(":", 1)[0]
        try:
            ipaddress.ip_address(host)
            return "http://" + url
        except ValueError:
            return "https://" + url
    return url


def classify(url: str) -> str:
    value = normalize_url(url)
    lowered = value.lower()
    if lowered.startswith("magnet:") or lowered.endswith(".torrent") or ".torrent?" in lowered:
        return "torrent"
    host = (urlparse(value).hostname or "").lower().rstrip(".")
    if any(host == name or host.endswith("." + name) for name in VIDEO_HOSTS):
        return "media"
    return "direct"


def needs_cookies(url: str) -> bool:
    host = (urlparse(normalize_url(url)).hostname or "").lower().rstrip(".")
    return any(host == name or host.endswith("." + name) for name in COOKIE_REQUIRED_HOSTS)


def _safe_name(name: str) -> str:
    name = unquote(name).replace("\\", "/").split("/")[-1]
    name = re.sub(r"[\x00-\x1f\x7f]", "", name)
    name = re.sub(r'[<>:"/\\|?*]', "_", name).strip(" .")
    if name.startswith("."):
        name = "_" + name
    return name[:180] or f"download_{int(time.time())}"


def _unique_path(directory: Path, filename: str) -> Path:
    candidate = directory / filename
    if not candidate.exists():
        return candidate
    stem, suffix = Path(filename).stem, Path(filename).suffix
    for index in range(1, 1000):
        candidate = directory / f"{stem} ({index}){suffix}"
        if not candidate.exists():
            return candidate
    return directory / f"{stem} ({time.time_ns()}){suffix}"


def _filename_from(headers: dict[str, str], url: str) -> str:
    disposition = headers.get("content-disposition", "")
    match = re.search(r"filename\*\s*=\s*UTF-8''([^;]+)", disposition, re.I)
    if match:
        return _safe_name(match.group(1).strip().strip('"'))
    match = re.search(r'filename\s*=\s*"([^"]+)"', disposition, re.I)
    if match:
        return _safe_name(match.group(1))
    match = re.search(r"filename\s*=\s*([^;]+)", disposition, re.I)
    if match:
        return _safe_name(match.group(1))
    return _safe_name(unquote(urlparse(url).path.rsplit("/", 1)[-1]))


def _probe_headers(client: httpx.Client, url: str) -> dict[str, str]:
    try:
        response = client.head(url)
        if response.status_code < 400:
            return dict(response.headers)
    except httpx.HTTPError:
        pass
    with client.stream("GET", url) as response:
        response.raise_for_status()
        return dict(response.headers)


def _range_capable(client: httpx.Client, url: str, headers: dict[str, str]) -> bool:
    if headers.get("accept-ranges", "").lower() == "bytes":
        return True
    try:
        with client.stream("GET", url, headers={"Range": "bytes=0-0"}) as response:
            return response.status_code == 206
    except httpx.HTTPError:
        return False


def _fetch_range(client: httpx.Client, url: str, start: int, end: int, fd: int, meter: _Meter) -> None:
    with client.stream("GET", url, headers={"Range": f"bytes={start}-{end}"}) as response:
        if response.status_code != 206:
            raise RuntimeError("server ignored range request")
        offset = start
        for block in response.iter_bytes():
            os.pwrite(fd, block, offset)
            offset += len(block)
            meter.add(len(block))


def download_direct(
    url: str,
    output_dir: str = "downloads",
    connections: int = DEFAULT_CONNECTIONS,
    progress: Progress | None = None,
) -> Path:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    value = normalize_url(url)

    with _new_client() as client:
        headers = _probe_headers(client, value)
        path = _unique_path(directory, _filename_from(headers, value))
        total = int(headers.get("content-length") or 0)
        parallel = total >= MIN_MULTICONNECTION and _range_capable(client, value, headers)

        if parallel:
            workers = max(2, min(connections, math.ceil(total / MIN_MULTICONNECTION)))
            step = math.ceil(total / workers)
            spans = [(start, min(start + step - 1, total - 1)) for start in range(0, total, step)]
            meter = _Meter(total, progress)
            try:
                with path.open("wb") as handle:
                    handle.truncate(total)
                    with ThreadPoolExecutor(max_workers=workers) as pool:
                        futures = [
                            pool.submit(_fetch_range, client, value, start, end, handle.fileno(), meter)
                            for start, end in spans
                        ]
                        for future in as_completed(futures):
                            future.result()
                if path.stat().st_size == total:
                    return path
                raise RuntimeError("incomplete parallel download")
            except Exception:
                path.unlink(missing_ok=True)

        meter = _Meter(total, progress)
        with client.stream("GET", value) as response:
            response.raise_for_status()
            with path.open("wb") as handle:
                for block in response.iter_bytes():
                    handle.write(block)
                    meter.add(len(block))
        if total and path.stat().st_size != total:
            raise RuntimeError("incomplete download")
        return path


def _is_login_wall(exc) -> bool:
    """TikTok demands a login from flagged egress IPs even for public
    videos ("TikTok is requiring login for access to this content"),
    and blocks some posts by IP outright ("Your IP address is
    blocked from accessing this post"). A different egress route
    may pass where the direct one cannot."""
    msg = str(exc).lower()
    return any(s in msg for s in (
        "requiring login", "login required", "log in to", "sign in",
        "ip address is blocked", "blocked from accessing",
    ))


def _media_options(output_dir: Path) -> dict:
    # Same yt-dlp settings as the main bot handler: short %(id)s filenames
    # (a %(title)s template breaks on long Facebook post titles),
    # separate video+audio streams merged with ffmpeg (the merged
    # format 18 is 403-blocked from datacenter IPs; bv+ba works),
    # 720p cap (نور's quality rule; oversize results are fitted to
    # the send cap at send time — dynamic in local Bot API mode), and the
    # tv/web_embedded/android_vr player clients that get past YouTube's
    # bot-check. concurrent_fragment_downloads speeds downloads up.
    # No merge_output_format: forcing mp4 breaks opus audio
    # (ffmpeg -c copy fails); yt-dlp picks .mp4 for av1/aac and
    # .webm for vp9/opus, and the bot sends both as video.
    options = {
        "format": FORMAT_720,
        "outtmpl": str(output_dir / "%(id)s.%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "overwrites": True,
        "retries": 2,
        "extractor_retries": 1,
        "fragment_retries": 3,
        "socket_timeout": 20,
        "format_sort": ["res:720"],
        "geo_bypass": True,
        "nocheckcertificate": True,
        "concurrent_fragment_downloads": 8,
        "extractor_args": {
            "youtube": {
                "player_client": ["tv", "web_embedded", "android_vr", "tv_downgraded", "web"],
                "player_skip": ["webpage"],
                # No PO-token provider can run on Botkeep (bgutil
                # server measured 224MB RSS + 225MB deps on a 512MB
                # host). fetch_pot=never stops yt-dlp from wasting
                # attempts on a dead 127.0.0.1:4416 provider; clients
                # that work without GVS POTs carry the download.
                "fetch_pot": ["never"],
            }
        },
    }
    if FFMPEG_LOCATION:
        options["ffmpeg_location"] = FFMPEG_LOCATION
    return options


_TIKTOK_RESOLVER_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
}
def _max_send_bytes() -> int:
    # Download-side size filter, aligned with main.py's authority:
    # local mode counts only when the local Bot API server is
    # actually serving (BOT_API_READY=1, set by main.py alongside its
    # _bot_api_ready flag). Env BOT_API_LOCAL alone is not enough —
    # if the server failed to start, downloads must stay at the
    # cloud 50MB the send side can actually deliver.
    ready = (os.environ.get("BOT_API_LOCAL") == "1"
             and os.environ.get("BOT_API_READY") == "1")
    return 2000 * 1024 * 1024 if ready else 50 * 1024 * 1024


def _resolver_proxies() -> list:
    """Proxy attempts for resolver HTTP calls: direct first, then the
    WARP egress. tikwm sits behind Cloudflare, which 403s some
    datacenter IPs; the WARP egress is Cloudflare's own network."""
    attempts = [None]
    proxy = _ensure_warp() if _ensure_warp else None
    if proxy:
        attempts.append(proxy.replace("socks5://", "socks5h://"))
    return attempts


def _resolver_get_json(url: str, params: dict) -> tuple[dict, str]:
    """Returns (payload, via) where via is "direct" or "warp".
    On total failure, rotate the WARP identity once (fresh egress
    IP) and retry through WARP — tikwm 403s some egress IPs."""
    last_exc = None
    for proxy in _resolver_proxies():
        try:
            kwargs = {"params": params, "headers": _TIKTOK_RESOLVER_UA, "timeout": 40}
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            resp = requests.get(url, **kwargs)
            resp.raise_for_status()
            if proxy:
                print("[tiktok] resolver api via warp", flush=True)
            return resp.json(), ("warp" if proxy else "direct")
        except Exception as exc:
            last_exc = exc
    if _rotate_warp is not None:
        try:
            _new_proxy = _rotate_warp()
        except Exception:
            _new_proxy = None
        if _new_proxy:
            _p = _new_proxy.replace("socks5://", "socks5h://")
            try:
                resp = requests.get(
                    url, params=params, headers=_TIKTOK_RESOLVER_UA,
                    proxies={"http": _p, "https": _p}, timeout=40)
                resp.raise_for_status()
                print("[tiktok] resolver api via warp-rotated", flush=True)
                return resp.json(), "warp"
            except Exception as exc:
                last_exc = exc
    raise last_exc


def _download_url_to(url: str, path: Path) -> tuple[int, str]:
    """Stream a direct media URL to disk; returns (bytes, via).
    Direct first, WARP egress as a fallback."""
    last_exc = None
    for proxy in _resolver_proxies():
        try:
            written = 0
            kwargs = {"headers": _TIKTOK_RESOLVER_UA, "stream": True, "timeout": 60}
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            with requests.get(url, **kwargs) as resp:
                resp.raise_for_status()
                with open(path, "wb") as fh:
                    for chunk in resp.iter_content(1 << 16):
                        fh.write(chunk)
                        written += len(chunk)
            if proxy:
                print("[tiktok] resolver file via warp", flush=True)
            return written, ("warp" if proxy else "direct")
        except Exception as exc:
            last_exc = exc
    raise last_exc


def download_tiktok_resolver(url: str, output_dir) -> tuple[list[str], dict]:
    """Last-resort TikTok route via the tikwm resolver API (free, no
    login): TikTok's own endpoints wall flagged egress IPs, the
    resolver resolves from its side and returns direct CDN links
    (no watermark). Returns (files, info); raises on failure."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    # tikwm's free API allows 1 request/second: ride out the limit
    # message with a short wait instead of failing the download.
    payload = None
    api_via = "direct"
    for _attempt in range(3):
        payload, api_via = _resolver_get_json("https://www.tikwm.com/api/", {"url": url, "hd": "1"})
        if payload.get("code") == 0:
            break
        if "limit" not in str(payload.get("msg", "")).lower():
            break
        time.sleep(1.2)
    if payload.get("code") != 0 or not payload.get("data"):
        raise RuntimeError(f"tiktok resolver failed: {payload.get('msg')}")
    data = payload["data"]
    video_id = str(data.get("id") or int(time.time()))
    author = data.get("author") or {}
    info = {
        "title": data.get("title") or "",
        "uploader": author.get("unique_id") or "",
        "duration": data.get("duration"),
        "resolver_via": api_via,
    }
    images = data.get("images") or []
    if images:
        files = []
        for index, image_url in enumerate(images[:10]):
            path = directory / f"{video_id}_{index}.jpg"
            _size, file_via = _download_url_to(image_url, path)
            if file_via == "warp":
                info["resolver_via"] = "warp"
            files.append(str(path))
        return files, info
    play = data.get("hdplay") or data.get("play")
    if not play:
        raise RuntimeError("tiktok resolver returned no play URL")
    path = directory / f"{video_id}.mp4"
    size, file_via = _download_url_to(play, path)
    if file_via == "warp":
        info["resolver_via"] = "warp"
    # نور's quality rule: keep the HD rendition even over 50MB;
    # the sender fits oversize videos to the send cap at the same
    # resolution (dynamic disk cap in local Bot API mode).
    return [str(path)], info


# --- Instagram fallbacks (2026-12-03) -------------------------------------
# Two failure classes the plain yt-dlp route cannot handle:
# 1. Photo posts / carousels: yt-dlp raises "No video formats found!"
#    per photo entry. The unprocessed extraction (process=False) still
#    carries each entry's image candidates, so the photos can be
#    fetched directly at full size.
# 2. Login-walled posts: Instagram answers anonymous requests with an
#    "empty media response" for some public posts. A third-party
#    resolver (snapinsta / saveig ajaxSearch) resolves from its own
#    side, the same trick the TikTok resolver uses. No cookies, ever.

_IG_IMPERSONATE = None  # None = unprobed; False = unavailable


def _ig_impersonate_chrome():
    """A Chrome impersonate target that resolves with the installed
    curl_cffi (probed once), or None when impersonation is unusable."""
    global _IG_IMPERSONATE
    if _IG_IMPERSONATE is None:
        _IG_IMPERSONATE = False
        if ImpersonateTarget is not None:
            try:
                target = ImpersonateTarget.from_str("chrome")
                YoutubeDL({"impersonate": target, "quiet": True, "no_warnings": True})
                _IG_IMPERSONATE = target
            except Exception:
                _IG_IMPERSONATE = False
    return _IG_IMPERSONATE or None


def _ig_route_variants() -> list:
    """(label, extra yt-dlp opts) egress variants for Instagram, in
    order: WARP, direct, then each again with Chrome impersonation."""
    variants = []
    warp = _ensure_warp() if _ensure_warp else None
    if warp:
        variants.append(("warp", {"proxy": warp}))
    variants.append(("direct", {}))
    imp = _ig_impersonate_chrome()
    if imp:
        if warp:
            variants.append(("warp+impersonate", {"proxy": warp, "impersonate": imp}))
        variants.append(("direct+impersonate", {"impersonate": imp}))
    return variants


def _ig_best_image_url(entry: dict) -> str | None:
    """Full-size image URL for one photo entry: prefer a thumbnail
    candidate with no _sNNNxNNN/_pNNNxNNN sizing in its stp param
    (that is the original), else the largest sized candidate."""
    thumbs = [t for t in (entry.get("thumbnails") or []) if t.get("url")]
    if not thumbs:
        return None
    full = None
    sized = []
    for thumb in thumbs:
        url = thumb["url"]
        match = re.search(r"stp=([^&]+)", url)
        stp = match.group(1) if match else ""
        size_match = re.search(r"[_](?:s|p)(\d+)x(\d+)", stp)
        if size_match:
            sized.append((int(size_match.group(1)) * int(size_match.group(2)), url))
        else:
            full = url  # last unsized candidate wins (largest listed last)
    if full:
        return full
    if sized:
        return max(sized)[1]
    return thumbs[-1]["url"]


def _ig_entry_video_url(entry: dict) -> str | None:
    """Best direct video URL for a video entry inside a mixed
    carousel (height <= 720 preferred, mirroring the main format)."""
    formats = [
        f for f in (entry.get("formats") or [])
        if f.get("url") and f.get("vcodec") not in (None, "none")
    ]
    if not formats:
        return None
    capped = [f for f in formats if (f.get("height") or 0) <= 720]
    pool = capped or formats
    return max(pool, key=lambda f: (f.get("height") or 0))["url"]


def download_instagram_photos(url: str, output_dir) -> tuple[list[str], dict]:
    """Photo-post / carousel fallback: extract unprocessed info and
    download every entry's full-size image (and the video of any
    video entry in a mixed carousel). Returns (files, info)."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    last_exc = None
    info_raw = None
    via = None
    for label, extra in _ig_route_variants():
        opts = {
            "quiet": True,
            "no_warnings": True,
            "nocheckcertificate": True,
            "socket_timeout": 30,
            "retries": 2,
            **extra,
        }
        try:
            with YoutubeDL(opts) as ydl:
                info_raw = ydl.extract_info(url, download=False, process=False)
            via = label
            break
        except Exception as exc:
            last_exc = exc
            print(f"[instagram] photo extract via {label} failed: {exc}", flush=True)
    if not info_raw:
        raise RuntimeError(f"instagram photo extract failed: {last_exc}")
    entries = info_raw.get("entries") or [info_raw]
    files = []
    for entry in entries[:10]:
        if not isinstance(entry, dict):
            continue
        entry_id = re.sub(r"[^A-Za-z0-9_-]", "_", str(entry.get("id") or len(files)))
        video_url = _ig_entry_video_url(entry)
        if video_url:
            path = directory / f"{entry_id}.mp4"
            try:
                size, _via = _download_url_to(video_url, path)
                if size >= 10 * 1024:
                    files.append(str(path))
                    continue
            except Exception as exc:
                print(f"[instagram] carousel video {entry_id} failed: {exc}", flush=True)
        image_url = _ig_best_image_url(entry)
        if not image_url:
            continue
        path = directory / f"{entry_id}.jpg"
        try:
            size, _via = _download_url_to(image_url, path)
        except Exception as exc:
            print(f"[instagram] photo {entry_id} failed: {exc}", flush=True)
            continue
        if size < 10 * 1024:
            path.unlink(missing_ok=True)
            continue
        files.append(str(path))
    if not files:
        raise RuntimeError("instagram photo fallback found no downloadable media")
    info = {
        "title": info_raw.get("title") or "Instagram",
        "uploader": info_raw.get("uploader") or "",
        "ig_via": f"photos:{via}",
    }
    print(f"[instagram] photo fallback got {len(files)} files via {via}", flush=True)
    return files, info


_IG_RESOLVER_ENDPOINTS = (
    "https://snapinsta.app/api/ajaxSearch",
    "https://v1.saveig.app/api/ajaxSearch",
)
_IG_RESOLVER_UA = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36",
    "Content-Type": "application/x-www-form-urlencoded",
    "X-Requested-With": "XMLHttpRequest",
}


def _ig_resolver_proxies() -> list:
    """Resolver egress order for Instagram: direct first (WARP's
    SOCKS route cannot reach some resolver hosts — observed
    "Host unreachable" for snapinsta.app on 2026-12-03), then WARP.
    Returns [(proxy_or_None, via_label)]."""
    attempts = [(None, "direct")]
    warp = _ensure_warp() if _ensure_warp else None
    if warp:
        attempts.append((warp.replace("socks5://", "socks5h://"), "warp"))
    return attempts


_IG_COBALT_ENDPOINTS = (
    "https://cobalt-api.meowing.de/",
    "https://api.cobalt.best/",
    "https://cobalt.api.timelessnesses.me/",
    "https://api.cobalt.tools/",
)


def _ig_cobalt_attempt(url: str, directory: Path, post_id: str, errors: list):
    """Cobalt community instances: POST {url} -> {status, url} or a
    picker. Returns (files, info) or None; appends failures."""
    for endpoint in _IG_COBALT_ENDPOINTS:
        for proxy, via in _ig_resolver_proxies():
            try:
                kwargs = {
                    "json": {"url": url},
                    "headers": {"Accept": "application/json",
                                "User-Agent": _IG_RESOLVER_UA["User-Agent"]},
                    "timeout": 25,
                    # one community instance serves a self-signed cert
                    "verify": "timelessnesses" not in endpoint,
                }
                if proxy:
                    kwargs["proxies"] = {"http": proxy, "https": proxy}
                resp = requests.post(endpoint, **kwargs)
                resp.raise_for_status()
                payload = resp.json()
                media_url = payload.get("url")
                if not media_url and payload.get("picker"):
                    media_url = (payload["picker"][0] or {}).get("url")
                if not media_url:
                    errors.append(f"cobalt {endpoint} via {via}: no url ({payload.get('status')})")
                    continue
                path = directory / f"{post_id}.mp4"
                size, _fvia = _download_url_to(media_url, path)
                if size < 10 * 1024 or size > _max_send_bytes():
                    errors.append(f"cobalt {endpoint} via {via}: size {size}")
                    continue
                info = {"title": "Instagram", "ig_via": f"cobalt:{via}"}
                print(f"[instagram] cobalt got file via {via} ({endpoint})", flush=True)
                return [str(path)], info
            except Exception as exc:
                errors.append(f"cobalt {endpoint} via {via}: {exc}")
    return None


def _ig_embed_attempt(url: str, directory: Path, post_id: str, errors: list):
    """Instagram embed page scrape: /embed/captioned/ sometimes
    carries video_versions/display_url JSON even when the API route
    is walled. Uses curl_cffi Chrome impersonation when available."""
    match = re.search(r"instagram\.com/(?:p|reel|tv)/([A-Za-z0-9_-]+)", url)
    if not match:
        return None
    _code = match.group(1)
    embed_urls = (
        f"https://www.instagram.com/p/{_code}/embed/captioned/",
        f"https://www.instagram.com/p/{_code}/embed/",
        f"https://www.instagram.com/reel/{_code}/embed/captioned/",
    )
    for embed_url in embed_urls:
        for proxy, via in _ig_resolver_proxies():
            try:
                try:
                    from curl_cffi import requests as _cffi_requests
                    kwargs = {"impersonate": "chrome", "timeout": 25,
                              "headers": {"Referer": "https://www.instagram.com/"}}
                    if proxy:
                        kwargs["proxy"] = proxy
                    resp = _cffi_requests.get(embed_url, **kwargs)
                    text = resp.text
                except Exception:
                    kwargs = {"headers": {"User-Agent": _IG_RESOLVER_UA["User-Agent"],
                                          "Referer": "https://www.instagram.com/"},
                              "timeout": 25}
                    if proxy:
                        kwargs["proxies"] = {"http": proxy, "https": proxy}
                    resp = requests.get(embed_url, **kwargs)
                    resp.raise_for_status()
                    text = resp.text
                text = (text.replace("\\/", "/").replace("&amp;", "&")
                        .replace("\\u0026", "&"))
                # video_versions: [{url, width, height, type}...]
                _versions = re.findall(
                    r'"url"\s*:\s*"(https?://[^"]+\.mp4[^"]*)"', text)
                video = None
                if _versions:
                    video = _versions[0]
                else:
                    _m = re.search(r'"video_url"\s*:\s*"(https?://[^"]+)"', text)
                    if _m:
                        video = _m.group(1)
                if video:
                    path = directory / f"{post_id}.mp4"
                    size, _fvia = _download_url_to(video, path)
                    if 10 * 1024 <= size <= _max_send_bytes():
                        info = {"title": "Instagram", "ig_via": f"embed:{via}"}
                        print(f"[instagram] embed scrape got video via {via}", flush=True)
                        return [str(path)], info
                    errors.append(f"embed via {via}: video size {size}")
                    continue
                image = re.search(r'"display_url"\s*:\s*"(https?://[^"]+)"', text)
                if image:
                    path = directory / f"{post_id}_0.jpg"
                    size, _fvia = _download_url_to(image.group(1), path)
                    if size >= 10 * 1024:
                        info = {"title": "Instagram", "ig_via": f"embed:{via}"}
                        print(f"[instagram] embed scrape got image via {via}", flush=True)
                        return [str(path)], info
                errors.append(f"embed {embed_url} via {via}: no media in page")
            except Exception as exc:
                errors.append(f"embed {embed_url} via {via}: {exc}")
    return None


_IG_TOKEN_RESOLVERS = (
    ("https://fastdl.app/en", "https://fastdl.app/api/convert"),
    ("https://igram.world/", "https://igram.world/api/convert"),
)


def _ig_token_resolver_attempt(url: str, directory: Path, post_id: str, errors: list):
    """fastdl/igram-style resolvers: GET the home page, scrape the
    form token, POST {url, token} to the convert API, parse links."""
    for home, api in _IG_TOKEN_RESOLVERS:
        for proxy, via in _ig_resolver_proxies():
            try:
                _proxies = {"http": proxy, "https": proxy} if proxy else None
                _session = requests.Session()
                _page = _session.get(home, proxies=_proxies, timeout=25,
                                     headers={"User-Agent": _IG_RESOLVER_UA["User-Agent"]})
                _page.raise_for_status()
                _token_m = re.search(r'name=["\']token["\'][^>]*value=["\']([^"\']+)',
                                     _page.text)
                _data = {"url": url}
                if _token_m:
                    _data["token"] = _token_m.group(1)
                _resp = _session.post(api, data=_data, proxies=_proxies, timeout=25,
                                      headers={"User-Agent": _IG_RESOLVER_UA["User-Agent"],
                                               "Referer": home,
                                               "X-Requested-With": "XMLHttpRequest"})
                _resp.raise_for_status()
                videos, images = _ig_parse_resolver_links(_resp.text)
                if not videos and not images:
                    errors.append(f"token-resolver {api} via {via}: no links")
                    continue
                if videos:
                    path = directory / f"{post_id}.mp4"
                    size, _fvia = _download_url_to(videos[0], path)
                    if 10 * 1024 <= size <= _max_send_bytes():
                        info = {"title": "Instagram", "ig_via": f"token:{via}"}
                        print(f"[instagram] token resolver got video via {via} ({api})",
                              flush=True)
                        return [str(path)], info
                    errors.append(f"token-resolver {api} via {via}: size {size}")
                    continue
                files = []
                for index, image_url in enumerate(images[:10]):
                    path = directory / f"{post_id}_{index}.jpg"
                    try:
                        size, _fvia = _download_url_to(image_url, path)
                    except Exception:
                        continue
                    if size >= 10 * 1024:
                        files.append(str(path))
                if files:
                    info = {"title": "Instagram", "ig_via": f"token:{via}"}
                    return files, info
                errors.append(f"token-resolver {api} via {via}: image downloads failed")
            except Exception as exc:
                errors.append(f"token-resolver {api} via {via}: {exc}")
    return None


def _ig_parse_resolver_links(payload_text: str) -> tuple[list[str], list[str]]:
    """Pull (video_urls, image_urls) out of an ajaxSearch response:
    JSON with an HTML "data" field, or raw HTML. Download buttons
    carry the CDN links as hrefs."""
    text = payload_text or ""
    try:
        payload = json.loads(text)
        if isinstance(payload, dict):
            text = str(payload.get("data") or payload.get("html") or text)
    except Exception:
        pass
    text = text.replace("&amp;", "&").replace("\\/", "/")
    urls = re.findall(r"https?://[^\s\"'<>]+", text)
    videos, images = [], []
    for link in urls:
        low = link.lower()
        if ".mp4" in low and link not in videos:
            videos.append(link)
        elif (".jpg" in low or ".jpeg" in low or ".png" in low or ".webp" in low) \
                and "cdninstagram" in low and link not in images:
            images.append(link)
    return videos, images


_IG_SHORTCODE_ALPHABET = (
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"
)


def _ig_shortcode_to_media_id(shortcode: str) -> int | None:
    try:
        value = 0
        for char in shortcode:
            value = value * 64 + _IG_SHORTCODE_ALPHABET.index(char)
        return value
    except Exception:
        return None


def _ig_feed_attempt(url: str, directory: Path, post_id: str, errors: list):
    """Owner-feed route (anonymous, no login): resolve the post
    owner, walk their public feed (api/v1/feed/user) with a
    Chrome-impersonating session, and pull the target item's
    video_versions / image URLs from the feed JSON. Instagram
    walls the per-media endpoints for anonymous callers, but the
    feed endpoint still serves public items. Returns
    (files, info) or None."""
    match = re.search(r"instagram\.com/(?:[^/]+/)?(?:p|reel|reels|tv)/"
                      r"([A-Za-z0-9_-]+)", url)
    if not match:
        return None
    shortcode = match.group(1)
    media_id = _ig_shortcode_to_media_id(shortcode)
    try:
        from curl_cffi import requests as _cr
    except Exception as exc:
        errors.append(f"feed: curl_cffi unavailable: {exc}")
        return None
    _api_headers = {"x-ig-app-id": "936619743392459",
                    "x-requested-with": "XMLHttpRequest"}
    for proxy, via in _ig_resolver_proxies():
        try:
            session = _cr.Session(impersonate="chrome")
            if proxy:
                session.proxies = {"http": proxy, "https": proxy}
            # Warm anonymous cookies (csrftoken/ig_did/mid).
            session.get("https://www.instagram.com/", timeout=25)
            # Owner username: oEmbed first, then embed page.
            username = None
            try:
                _oe = session.get(
                    "https://www.instagram.com/api/v1/oembed/",
                    params={"url": url}, headers=_api_headers, timeout=25)
                if _oe.status_code == 200:
                    _author_url = (_oe.json() or {}).get("author_url") or ""
                    username = _author_url.rstrip("/").rsplit("/", 1)[-1] or None
            except Exception:
                pass
            if not username:
                try:
                    _em = session.get(
                        f"https://www.instagram.com/reel/{shortcode}/embed/captioned/",
                        timeout=25)
                    _m = re.search(r'"username":"([^"]+)"', _em.text)
                    if _m:
                        username = _m.group(1)
                except Exception:
                    pass
            if not username:
                try:
                    _pp = session.get(
                        f"https://www.instagram.com/reel/{shortcode}/",
                        timeout=25)
                    _m = re.search(r'"username":"([^"]+)"', _pp.text)
                    if _m:
                        username = _m.group(1)
                except Exception:
                    pass
            if not username:
                _um = re.search(
                    r"instagram\.com/([A-Za-z0-9._]{2,30})/"
                    r"(?:p|reel|reels|tv)/", url)
                if _um and _um.group(1) not in ("p", "reel", "reels", "tv"):
                    username = _um.group(1)
            if not username:
                # GraphQL media query (same persisted query the
                # logged-out web client uses): even when the media
                # itself is gated, the response may carry the
                # owner's username for the feed walk.
                try:
                    _pp = session.get(
                        f"https://www.instagram.com/reel/{shortcode}/",
                        timeout=25)
                    _lsd = re.search(r'"LSD",\[\],\{"token":"([^"]+)"',
                                     _pp.text)
                    _csrf = session.cookies.get("csrftoken") or ""
                    _gq = session.post(
                        "https://www.instagram.com/api/graphql",
                        headers={**_api_headers,
                                 "X-FB-Friendly-Name":
                                     "PolarisLoggedOutDesktopWWWPostRootContentQuery",
                                 "X-CSRFToken": _csrf,
                                 "X-FB-LSD": _lsd.group(1) if _lsd else "",
                                 "referer":
                                     f"https://www.instagram.com/reel/{shortcode}/",
                                 "Content-Type":
                                     "application/x-www-form-urlencoded"},
                        data={"lsd": _lsd.group(1) if _lsd else "",
                              "fb_api_caller_class": "RelayModern",
                              "fb_api_req_friendly_name":
                                  "PolarisLoggedOutDesktopWWWPostRootContentQuery",
                              "server_timestamps": "true",
                              "variables": json.dumps(
                                  {"media_id": str(media_id)},
                                  separators=(",", ":")),
                              "doc_id": "27130156389949648"},
                        timeout=25)
                    if _gq.status_code == 200:
                        _media = ((_gq.json() or {}).get("data") or {}) \
                            .get("xig_polaris_media") or {}
                        _product = _media.get("if_not_gated_logged_out") or {}
                        _vv = _product.get("video_versions") or []
                        if _vv:
                            _best = max(_vv, key=lambda v: v.get("width") or 0)
                            if _best.get("url"):
                                path = directory / f"{post_id}.mp4"
                                size, _fvia = _download_url_to(_best["url"], path)
                                if 10 * 1024 <= size <= _max_send_bytes():
                                    info = {"title": "Instagram",
                                            "ig_via": f"graphql:{via}",
                                            "resolver_via": via}
                                    print(f"[instagram] graphql route got video via {via}", flush=True)
                                    return [str(path)], info
                        _m = re.search(r'"username":"([^"]+)"',
                                       json.dumps(_media))
                        if _m:
                            username = _m.group(1)
                except Exception as exc:
                    errors.append(f"feed via {via}: graphql username step: {exc}")
            if not username:
                # Shortcode persisted GraphQL query (xdt_shortcode_media):
                # a different persisted query than the logged-out
                # media_id one above. It can carry the media itself
                # (video_url / sidecar children) or at least the
                # owner for posts the media_id query gates to null.
                # Runs in the same warmed session (fresh LSD +
                # csrftoken), which passes GraphQL's gate where
                # stateless calls get rate-limited (1675004).
                try:
                    _pp = session.get(
                        f"https://www.instagram.com/reel/{shortcode}/",
                        timeout=25)
                    _lsd = re.search(r'"LSD",\[\],\{"token":"([^"]+)"',
                                     _pp.text)
                    _csrf = session.cookies.get("csrftoken") or ""
                    _lsd_tok = _lsd.group(1) if _lsd else ""
                    _gq = session.post(
                        "https://www.instagram.com/api/graphql",
                        headers={**_api_headers,
                                 "X-CSRFToken": _csrf,
                                 "X-FB-LSD": _lsd_tok,
                                 "x-asbd-id": "129477",
                                 "referer":
                                     f"https://www.instagram.com/reel/{shortcode}/",
                                 "origin": "https://www.instagram.com",
                                 "Content-Type":
                                     "application/x-www-form-urlencoded"},
                        data={"lsd": _lsd_tok,
                              "fb_api_caller_class": "RelayModern",
                              "server_timestamps": "true",
                              "variables": json.dumps(
                                  {"shortcode": shortcode},
                                  separators=(",", ":")),
                              "doc_id": "10015901848480474"},
                        timeout=25)
                    if _gq.status_code == 200:
                        _xdt = ((_gq.json() or {}).get("data") or {}) \
                            .get("xdt_shortcode_media") or {}
                        _edges = ((_xdt.get("edge_sidecar_to_children")
                                   or {}).get("edges") or [])
                        if _edges:
                            _nodes = [e.get("node") or {} for e in _edges]
                        elif _xdt:
                            _nodes = [_xdt]
                        else:
                            _nodes = []
                        _videos, _images = [], []
                        for _node in _nodes:
                            if _node.get("video_url"):
                                _videos.append(_node["video_url"])
                            elif _node.get("display_url"):
                                _images.append(_node["display_url"])
                        if _videos:
                            path = directory / f"{post_id}.mp4"
                            size, _fvia = _download_url_to(_videos[0], path)
                            if 10 * 1024 <= size <= _max_send_bytes():
                                info = {"title": "Instagram",
                                        "ig_via": f"graphql-shortcode:{via}",
                                        "resolver_via": via}
                                print(f"[instagram] graphql-shortcode route got video via {via}", flush=True)
                                return [str(path)], info
                            errors.append(
                                f"feed via {via}: graphql-shortcode video size {size}")
                        elif _images:
                            _files = []
                            for _idx, _img in enumerate(_images[:10]):
                                _path = directory / f"{post_id}_{_idx}.jpg"
                                try:
                                    _size, _fvia = _download_url_to(
                                        _img, _path)
                                except Exception:
                                    continue
                                if _size >= 10 * 1024:
                                    _files.append(str(_path))
                            if _files:
                                info = {"title": "Instagram",
                                        "ig_via": f"graphql-shortcode:{via}",
                                        "resolver_via": via}
                                print(f"[instagram] graphql-shortcode route got {len(_files)} images via {via}", flush=True)
                                return _files, info
                        _owner = (_xdt.get("owner") or {}).get("username")
                        if _owner:
                            username = _owner
                        else:
                            errors.append(
                                f"feed via {via}: graphql-shortcode no media/owner")
                    else:
                        errors.append(
                            f"feed via {via}: graphql-shortcode HTTP {_gq.status_code}")
                except Exception as exc:
                    errors.append(
                        f"feed via {via}: graphql-shortcode step: {exc}")
            if not username:
                errors.append(f"feed via {via}: owner username not found")
                continue
            # Owner numeric id from the profile page HTML.
            user_id = None
            _prof = session.get(f"https://www.instagram.com/{username}/",
                                timeout=25)
            _m = re.search(r"profilePage_(\d+)", _prof.text) or \
                re.search(r'"id":"(\d{6,})"', _prof.text)
            if _m:
                user_id = _m.group(1)
            if not user_id:
                _wpi = session.get(
                    "https://www.instagram.com/api/v1/users/web_profile_info/",
                    params={"username": username}, headers=_api_headers,
                    timeout=25)
                if _wpi.status_code == 200:
                    user_id = str(((_wpi.json() or {}).get("data") or {})
                                  .get("user", {}).get("id") or "") or None
            if not user_id:
                errors.append(f"feed via {via}: owner id not found for @{username}")
                continue
            # Walk the owner feed (12/page, paced, stop on wall).
            item = None
            max_id = None
            for _page in range(6):
                _params = {"count": 12}
                if max_id:
                    _params["max_id"] = max_id
                _feed = session.get(
                    f"https://www.instagram.com/api/v1/feed/user/{user_id}/",
                    params=_params,
                    headers={**_api_headers,
                             "referer": f"https://www.instagram.com/{username}/"},
                    timeout=25)
                if _feed.status_code != 200:
                    errors.append(
                        f"feed via {via}: feed HTTP {_feed.status_code}")
                    break
                _data = _feed.json() or {}
                for _it in _data.get("items") or []:
                    if str(_it.get("pk")) == str(media_id) or \
                            _it.get("code") == shortcode:
                        item = _it
                        break
                if item:
                    break
                max_id = _data.get("next_max_id")
                if not max_id:
                    break
                time.sleep(1.5)
            if not item:
                errors.append(f"feed via {via}: post not in owner feed pages")
                continue
            # Collect media URLs from the feed item.
            videos, images = [], []

            def _collect(node):
                _vv = node.get("video_versions") or []
                if _vv:
                    _best = max(_vv, key=lambda v: v.get("width") or 0)
                    if _best.get("url"):
                        videos.append(_best["url"])
                        return
                _cands = ((node.get("image_versions2") or {})
                          .get("candidates") or [])
                if _cands:
                    _best = max(_cands, key=lambda c: c.get("width") or 0)
                    if _best.get("url"):
                        images.append(_best["url"])

            if item.get("carousel_media"):
                for _child in item["carousel_media"]:
                    _collect(_child)
            else:
                _collect(item)
            if not videos and not images:
                errors.append(f"feed via {via}: no media URLs in feed item")
                continue
            files = []
            if videos:
                path = directory / f"{post_id}.mp4"
                size, _fvia = _download_url_to(videos[0], path)
                if size < 10 * 1024 or size > _max_send_bytes():
                    errors.append(f"feed via {via}: video size {size}")
                    continue
                files.append(str(path))
            else:
                for index, image_url in enumerate(images[:10]):
                    path = directory / f"{post_id}_{index}.jpg"
                    try:
                        size, _fvia = _download_url_to(image_url, path)
                    except Exception:
                        continue
                    if size >= 10 * 1024:
                        files.append(str(path))
                if not files:
                    errors.append(f"feed via {via}: image downloads failed")
                    continue
            info = {"title": "Instagram", "ig_via": f"feed:{via}",
                    "resolver_via": via}
            print(f"[instagram] feed route got {len(files)} files via {via}",
                  flush=True)
            return files, info
        except Exception as exc:
            errors.append(f"feed via {via}: {exc}")
            print(f"[instagram] feed route via {via} failed: {exc}", flush=True)
    return None


def _ig_getchify_attempt(url: str, directory: Path, post_id: str, errors: list):
    """Getchify resolver route (free web tool, no login): POST the
    link to its resolve API, poll each item's status URL, then
    download the resolved file. Returns (files, info) or None."""
    _base = "https://getchify.com/instagram-video-downloader/api"
    for proxy, via in _ig_resolver_proxies():
        try:
            kwargs = {"json": {"url": url}, "timeout": 40,
                      "headers": {"User-Agent": "Mozilla/5.0",
                                  "Referer": "https://getchify.com/instagram-video-downloader"}}
            if proxy:
                kwargs["proxies"] = {"http": proxy, "https": proxy}
            resp = requests.post(f"{_base}/resolve", **kwargs)
            if resp.status_code != 200:
                errors.append(f"getchify via {via}: HTTP {resp.status_code}")
                continue
            payload = resp.json() or {}
            items = payload.get("items") or []
            if not items:
                errors.append(f"getchify via {via}: no items")
                continue
            files = []
            for index, item in enumerate(items[:10]):
                media_url = None
                for _key in ("url", "downloadUrl", "download_url",
                             "mediaUrl", "fileUrl"):
                    if item.get(_key):
                        media_url = item[_key]
                        break
                status_url = item.get("statusUrl")
                if not media_url and status_url:
                    _full = ("https://getchify.com" + status_url
                             if status_url.startswith("/") else status_url)
                    for _try in range(12):
                        time.sleep(3)
                        try:
                            _skw = {"timeout": 25,
                                    "headers": {"User-Agent": "Mozilla/5.0"}}
                            if proxy:
                                _skw["proxies"] = {"http": proxy, "https": proxy}
                            _sr = requests.get(_full, **_skw)
                            _sd = _sr.json() or {}
                        except Exception:
                            continue
                        for _key in ("url", "downloadUrl", "download_url",
                                     "mediaUrl", "fileUrl"):
                            if _sd.get(_key):
                                media_url = _sd[_key]
                                break
                        if media_url:
                            break
                        if str(_sd.get("state") or _sd.get("status") or "") \
                                .lower() in ("failed", "error"):
                            break
                if not media_url:
                    continue
                is_video = str(item.get("type") or "").lower() == "video"
                path = directory / (f"{post_id}.mp4" if is_video and index == 0
                                    else f"{post_id}_{index}.jpg")
                try:
                    size, _fvia = _download_url_to(media_url, path)
                except Exception:
                    continue
                if size >= 10 * 1024 and size <= _max_send_bytes():
                    files.append(str(path))
            if not files:
                errors.append(f"getchify via {via}: no downloadable items")
                continue
            info = {"title": payload.get("title") or "Instagram",
                    "ig_via": f"getchify:{via}", "resolver_via": via}
            print(f"[instagram] getchify got {len(files)} files via {via}",
                  flush=True)
            return files, info
        except Exception as exc:
            errors.append(f"getchify via {via}: {exc}")
            print(f"[instagram] getchify via {via} failed: {exc}", flush=True)
    return None


def download_instagram_resolver(url: str, output_dir) -> tuple[list[str], dict]:
    """Last-resort Instagram route via snapinsta/saveig-style
    resolvers (free, no login): they resolve from their own side, so
    Instagram's anonymous login wall does not apply. Returns
    (files, info); raises on failure."""
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    post_id = re.sub(r"[^A-Za-z0-9_-]", "_", url.rstrip("/").rsplit("/", 1)[-1]) or "instagram"
    errors = []
    for endpoint in _IG_RESOLVER_ENDPOINTS:
        for proxy, via in _ig_resolver_proxies():
            try:
                kwargs = {
                    "data": {"q": url, "t": "media", "lang": "en"},
                    "headers": {**_IG_RESOLVER_UA, "Referer": endpoint.rsplit("/api/", 1)[0] + "/"},
                    "timeout": 25,
                }
                if proxy:
                    kwargs["proxies"] = {"http": proxy, "https": proxy}
                resp = requests.post(endpoint, **kwargs)
                resp.raise_for_status()
                videos, images = _ig_parse_resolver_links(resp.text)
                if not videos and not images:
                    errors.append(f"{endpoint} via {via}: no links in response")
                    continue
                files = []
                if videos:
                    path = directory / f"{post_id}.mp4"
                    size, _fvia = _download_url_to(videos[0], path)
                    if size < 10 * 1024 or size > _max_send_bytes():
                        errors.append(f"{endpoint} via {via}: video size {size}")
                        continue
                    files.append(str(path))
                else:
                    for index, image_url in enumerate(images[:10]):
                        path = directory / f"{post_id}_{index}.jpg"
                        try:
                            size, _fvia = _download_url_to(image_url, path)
                        except Exception:
                            continue
                        if size >= 10 * 1024:
                            files.append(str(path))
                    if not files:
                        errors.append(f"{endpoint} via {via}: image downloads failed")
                        continue
                info = {"title": "Instagram", "ig_via": f"resolver:{via}", "resolver_via": via}
                print(f"[instagram] resolver got {len(files)} files via {via} ({endpoint})", flush=True)
                return files, info
            except Exception as exc:
                errors.append(f"{endpoint} via {via}: {exc}")
                print(f"[instagram] resolver {endpoint} via {via} failed: {exc}", flush=True)
    # ajaxSearch resolvers failed: try the owner-feed route, the
    # embed-page scrape, the Getchify resolver, the token
    # resolvers (fastdl/igram), then cobalt instances.
    for _attempt in (_ig_feed_attempt, _ig_embed_attempt,
                     _ig_getchify_attempt, _ig_token_resolver_attempt,
                     _ig_cobalt_attempt):
        _result = _attempt(url, directory, post_id, errors)
        if _result:
            return _result
    raise RuntimeError("instagram resolver failed: " + "; ".join(errors)[:3000])


def _extract_media(url: str, options: dict) -> list[str]:
    with YoutubeDL(options) as ydl:
        info = ydl.extract_info(url, download=True)
        return _collect_downloaded(ydl, info)


def _extract_from_info(info: dict, options: dict) -> list[str]:
    """Download from an already-extracted info dict (extraction
    race winner) — no second extraction."""
    import copy as _copy
    with YoutubeDL(options) as ydl:
        result = ydl.process_ie_result(_copy.deepcopy(info),
                                       download=True)
        return _collect_downloaded(ydl, result)


def _collect_downloaded(ydl, info) -> list[str]:
    items = info.get("entries", [info]) if isinstance(info, dict) else [info]
    files: list[str] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        candidates = [
            entry.get("filepath")
            for entry in item.get("requested_downloads", [])
            if isinstance(entry, dict) and entry.get("filepath")
        ]
        try:
            candidates.append(ydl.prepare_filename(item))
        except Exception:
            pass
        for candidate in candidates:
            if candidate and Path(candidate).is_file() and candidate not in files:
                files.append(candidate)
    return files


def _node_path() -> str | None:
    """Path to a usable Node >= 22, or None. First the
    nodejs-wheel-binaries wheel (formerly bundled with pytubefix), then
    a system node. Never raises."""
    candidates: list[str] = []
    try:
        import nodejs_wheel.executable as _nw

        candidates.append(os.path.join(_nw.ROOT_DIR, "bin", "node"))
    except Exception:
        pass
    which = shutil.which("node")
    if which:
        candidates.append(which)
    for path in candidates:
        if not (os.path.isfile(path) and os.access(path, os.X_OK)):
            continue
        try:
            import subprocess

            out = subprocess.run(
                [path, "--version"], capture_output=True, text=True, timeout=5
            ).stdout.strip()
            if out.startswith("v"):
                major = int(out[1:].split(".", 1)[0])
                if major >= 22:
                    return path
        except Exception:
            continue
    return None


_JS_RUNTIME_LOGGED = False


def _js_runtime_options() -> dict:
    # yt-dlp needs a JS runtime to decipher YouTube signatures /
    # n-challenges (yt-dlp-ejs scripts). Prefer Node (full JS engine,
    # handles YouTube's deciphering best): the nodejs-wheel-binaries
    # wheel first (in requirements.txt so Botkeep has a real Node),
    # then a system node, then quickjs (pip package), then deno/bun.
    global _JS_RUNTIME_LOGGED
    node = _node_path()
    if node:
        result = {"js_runtimes": {"node": {"path": node}}}
        label = f"node ({node})"
    elif importlib.util.find_spec("quickjs") is not None:
        result = {"js_runtimes": {"quickjs": {}}}
        label = "quickjs"
    else:
        result, label = {}, "none"
        for name in ("deno", "bun"):
            if shutil.which(name):
                result = {"js_runtimes": {name: {}}}
                label = name
                break
    if not _JS_RUNTIME_LOGGED:
        _JS_RUNTIME_LOGGED = True
        print(f"[youtube] js_runtime={label} pot=disabled(fetch_pot=never)",
              flush=True)
    return result


def _progress_hook(callback: Progress | None):
    if callback is None:
        return None

    def hook(data: dict) -> None:
        if data.get("status") != "downloading":
            return
        total = data.get("total_bytes") or data.get("total_bytes_estimate") or 0
        done = data.get("downloaded_bytes") or 0
        if total:
            callback(done, total)

    return hook


# Player clients that get past YouTube's datacenter-IP bot-check without
# cookies (verified from a datacenter IP, no cookies). visionos is the
# key one; the rest are fallbacks. mweb / tv_samsung
# are extra untried clients (web_creator deliberately NOT added: it
# needs auth). None = yt-dlp's default client list from _media_options.
# ["web_safari", "android"] goes FIRST (2026-11-30): it is the set
# that actually downloaded in the last two fallbacks
# ([youtube] worked clients=['web_safari', 'android']), while
# [tv, android_vr] only proved itself for metadata extraction
# (it fails audio downloads with "format not available").
_COOKIELESS_CLIENTS = (
    ["web_safari", "android"],
    ["tv", "android_vr"],
    ["visionos", "android_vr"],
    ["android_vr"],
    ["mweb"],
    ["mweb", "tv"],
    ["tv_samsung"],
    ["tv_samsung", "visionos"],
    None,
)

# Client set that worked on the most recent successful download
# (in-memory, per process). download_youtube tries it first, so repeat
# downloads skip the sets that are currently bot-checked instead of
# re-paying for them on every tap.
_LAST_WORKING_CLIENTS = None

# Last probe spec that returned rich formats, egress included:
# (clients tuple, use_proxy). Direct egress wins consistently
# while the WARP IP is bot-checked (2026-12-12), so the probe
# must remember WHICH egress worked, not just the client set.
_LAST_WORKING_SPEC = None

# Negative cache: (clients, use_proxy) -> monotonic time of last
# YouTube bot-check on that egress. Bot-checked specs are skipped
# for 10 min instead of re-burning ~7-24s per download; WARP
# rotation clears the proxy-egress entries (fresh IP).
_PROBE_BOTCHECK: dict = {}
_PROBE_BOTCHECK_TTL = 600

# Route memory (speed pass 2026-12-05): per (clients, proxy?) combo,
# last success/failure timestamps + failure streak. Acceptance
# evidence: ~8s burned on dead routes (web_safari/android "format
# not available", tv/android_vr 403) before the winning route ran.
# Combos that just failed sink to the back of the order; combos that
# just worked lead. Memory is per-process and time-decayed.
_ROUTE_MEMORY: dict = {}


def _route_key(clients, proxy) -> tuple:
    return (tuple(clients) if clients else (), bool(proxy))


def _route_record(clients, proxy, ok: bool) -> None:
    key = _route_key(clients, proxy)
    rec = _ROUTE_MEMORY.setdefault(
        key, {"ok_at": 0.0, "fail_at": 0.0, "fails": 0})
    if ok:
        rec["ok_at"] = time.monotonic()
        rec["fails"] = 0
    else:
        rec["fail_at"] = time.monotonic()
        rec["fails"] += 1


def _route_rank(clients, proxy) -> tuple:
    """Sort key: recently-working first, recently-failing last."""
    rec = _ROUTE_MEMORY.get(_route_key(clients, proxy))
    if not rec:
        return (1, 0.0)
    now = time.monotonic()
    if rec["ok_at"] and now - rec["ok_at"] < 1800:
        return (0, -rec["ok_at"])
    if rec["fails"] >= 2 and now - rec["fail_at"] < 600:
        return (2, rec["fail_at"])
    if rec["fails"] >= 1 and now - rec["fail_at"] < 300:
        return (2, rec["fail_at"])
    return (1, 0.0)


def _order_client_sets(client_sets, proxy):
    return sorted(client_sets,
                  key=lambda c: _route_rank(c, proxy))

# curl_cffi impersonation targets, rotated per attempt (object form,
# not strings). chrome = newest chrome available, chrome-136 and
# safari-18.0 are pinned versions that exist in curl_cffi >= 0.11.
_IMPERSONATE_TARGETS: tuple = (
    (ImpersonateTarget("chrome"), ImpersonateTarget("chrome", "136"), ImpersonateTarget("safari", "18.0"))
    if ImpersonateTarget is not None
    else ()
)

_impersonate_targets_cache: list | None = None


def _available_impersonate_targets() -> list:
    """Impersonate targets that actually resolve with the installed
    curl_cffi (probed once per process with a throwaway YoutubeDL,
    which raises at construction for an unavailable target). Empty
    when curl_cffi is missing or nothing resolves: callers then just
    skip impersonation instead of breaking the download."""
    global _impersonate_targets_cache
    if _impersonate_targets_cache is not None:
        return _impersonate_targets_cache
    ok = []
    for target in _IMPERSONATE_TARGETS:
        try:
            YoutubeDL({"impersonate": target, "quiet": True, "no_warnings": True})
            ok.append(target)
        except Exception:
            continue
    _impersonate_targets_cache = ok
    if ok:
        print(f"[download] impersonate targets: {[str(t) for t in ok]}", flush=True)
    return ok


_IPV6_OK: bool | None = None


def _ipv6_available() -> bool:
    """True when this host can open a TCP connection to YouTube over
    IPv6 (cached per process, never raises). On IPv4-only hosts this
    is False and the IPv6 attempt below is skipped entirely."""
    global _IPV6_OK
    if _IPV6_OK is not None:
        return _IPV6_OK
    _IPV6_OK = False
    try:
        infos = socket.getaddrinfo("www.youtube.com", 443, socket.AF_INET6, socket.SOCK_STREAM)
        if infos:
            sock = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
            sock.settimeout(3)
            try:
                sock.connect((infos[0][4][0], 443))
                _IPV6_OK = True
            finally:
                sock.close()
    except Exception:
        _IPV6_OK = False
    print(f"[youtube] ipv6_available={_IPV6_OK}", flush=True)
    return _IPV6_OK


# --- Disk safety for large downloads (2026-12-05 acceptance fix) ---
# Botkeep disk is 1GB total. A bv+ba download peaks at ~2x the final
# size (separate streams + merged output), and the old 3-way race
# tripled that again — a 270MB video blew the disk with ENOSPC.
# Rules now: probe the expected size first; large downloads run
# routes SEQUENTIALLY with loser/partial cleanup between attempts;
# the race only runs when the disk can hold every racer's peak.
#
# Round 3 (2026-12-05 retest): statvfs lied three ways at once —
# disk_usage(bot home) reported the host FS (54GB free), the panel
# showed 578.9/1024MB, and disk_usage(/tmp/downloads) said 100MB —
# while quota enforcement disagreed with all of them and ENOSPC hit
# anyway. Free space is now measured truthfully: walked usage of the
# bot home tree (hardlink-aware, block-based) against the 1GB quota,
# combined with statvfs on the download dir:
#   effective_free = min(statvfs_free, quota - walked_usage)
# Top consumers are logged at startup and on every ENOSPC so a
# disagreement is diagnosable from the console alone.
_DISK_SAFETY_BYTES = 200 * 1024 * 1024
_LARGE_DOWNLOAD_BYTES = 150 * 1024 * 1024
_EXPECTED_SIZE_CACHE: dict = {}
_DURATION_CB = None


def set_duration_callback(cb):
    global _DURATION_CB
    _DURATION_CB = cb
_BOT_HOME = Path(__file__).resolve().parent
_USAGE_CACHE: dict = {"at": 0.0, "total": 0, "children": {}}
_USAGE_TTL_S = 60.0
_USAGE_LOCK = threading.Lock()
_USAGE_REFRESHING = [False]


def _quota_bytes(quota_bytes=None) -> int:
    if quota_bytes is not None:
        return int(quota_bytes)
    try:
        mb = int(os.environ.get("DISK_QUOTA_MB", "1024"))
    except Exception:
        mb = 1024
    return mb * 1024 * 1024 if mb > 0 else 0


def _walk_usage(root) -> tuple:
    """Hardlink-aware disk usage of a tree: (total_bytes, {child: bytes})
    where child keys are immediate children of root (dirs aggregate
    their subtree). Uses st_blocks*512 (real allocation, sparse-safe)
    when available, else st_size. Hardlinked files count once."""
    root = Path(root)
    total = 0
    children: dict = {}
    seen_inodes = set()
    try:
        entries = list(root.iterdir())
    except OSError:
        return 0, {}
    # Files before dirs: a hardlinked file's blocks are attributed
    # to its top-level file entry, not whichever dir walks first.
    entries.sort(key=lambda e: 1 if (e.is_dir() and not e.is_symlink()) else 0)
    for entry in entries:
        subtotal = 0
        try:
            if entry.is_dir() and not entry.is_symlink():
                for dirpath, _dirnames, filenames in os.walk(entry):
                    for name in filenames:
                        p = os.path.join(dirpath, name)
                        try:
                            st = os.lstat(p)
                        except OSError:
                            continue
                        if st.st_nlink > 1:
                            key = (st.st_dev, st.st_ino)
                            if key in seen_inodes:
                                continue
                            seen_inodes.add(key)
                        subtotal += (st.st_blocks * 512
                                     if getattr(st, "st_blocks", 0)
                                     else st.st_size)
            else:
                st = os.lstat(entry)
                if st.st_nlink > 1:
                    key = (st.st_dev, st.st_ino)
                    if key in seen_inodes:
                        subtotal = 0
                    else:
                        seen_inodes.add(key)
                        subtotal = (st.st_blocks * 512
                                    if getattr(st, "st_blocks", 0)
                                    else st.st_size)
                else:
                    subtotal = (st.st_blocks * 512
                                if getattr(st, "st_blocks", 0)
                                else st.st_size)
        except OSError:
            continue
        children[entry.name] = subtotal
        total += subtotal
    return total, children


def _walked_usage(home=None, *, force=False) -> tuple:
    home = Path(home) if home is not None else _BOT_HOME
    now = time.monotonic()
    if home == _BOT_HOME and _USAGE_CACHE["at"]:
        if not force and now - _USAGE_CACHE["at"] < _USAGE_TTL_S:
            return _USAGE_CACHE["total"], _USAGE_CACHE["children"]
        if not force:
            # Stale-while-revalidate, single-flight: walking the
            # .local tree (481MB, thousands of files) on slow
            # disk from several threads at once starved sends
            # for minutes (نور 2026-12-12 OK.ru stall: no prep
            # log line at all). Serve stale, refresh in bg.
            with _USAGE_LOCK:
                if not _USAGE_REFRESHING[0]:
                    _USAGE_REFRESHING[0] = True

                    def _refresh():
                        try:
                            _t, _c = _walk_usage(home)
                            _USAGE_CACHE.update(
                                {"at": time.monotonic(),
                                 "total": _t, "children": _c})
                        finally:
                            _USAGE_REFRESHING[0] = False
                    threading.Thread(target=_refresh,
                                     daemon=True).start()
            return _USAGE_CACHE["total"], _USAGE_CACHE["children"]
    total, children = _walk_usage(home)
    if home == _BOT_HOME:
        _USAGE_CACHE.update({"at": now, "total": total, "children": children})
    return total, children


def disk_report(directory, *, home=None, quota_bytes=None, force=False) -> dict:
    """Truthful free-space report for a download directory.

    effective_free = min(statvfs_free(directory), quota - walked),
    where walked is the bot home tree usage; if the download dir
    lives outside the home tree its own usage is added to walked
    (quota enforcement may cover both — conservative). quota=0
    disables the quota term (statvfs only)."""
    directory = Path(directory)
    home = Path(home) if home is not None else _BOT_HOME
    quota = _quota_bytes(quota_bytes)
    # statvfs needs an existing path: fall back to the nearest
    # existing ancestor (the download dir may not exist yet).
    _sv_path = directory
    while not _sv_path.exists() and _sv_path.parent != _sv_path:
        _sv_path = _sv_path.parent
    try:
        statvfs_free = shutil.disk_usage(str(_sv_path)).free
    except Exception:
        statvfs_free = 0
    walked, children = _walked_usage(home, force=force)
    try:
        inside = directory.resolve().is_relative_to(home.resolve())
    except Exception:
        inside = False
    if not inside:
        extra, _ = _walk_usage(directory)
        walked += extra
        children = dict(children)
        children[str(directory)] = extra
    quota_free = max(0, quota - walked) if quota > 0 else None
    effective = statvfs_free if quota_free is None else min(statvfs_free, quota_free)
    top = sorted(children.items(), key=lambda kv: -kv[1])[:10]
    return {
        "statvfs_free": statvfs_free,
        "walked": walked,
        "quota": quota,
        "quota_free": quota_free,
        "effective_free": effective,
        "top": top,
    }


def disk_free_bytes(directory, **kw) -> int:
    return disk_report(directory, **kw)["effective_free"]


def _disk_free(directory) -> int:
    return disk_free_bytes(directory)


def _mb(n) -> int:
    return int(n) // (1024 * 1024)


def log_top_consumers(tag="disk", n=10, *, directory=None, home=None,
                      quota_bytes=None) -> dict:
    """Log the largest home-tree consumers + the free-space breakdown.
    Called at startup and on ENOSPC: when the numbers disagree, this
    line says where the space actually went."""
    rep = disk_report(directory or _BOT_HOME, home=home,
                      quota_bytes=quota_bytes, force=True)
    top = ", ".join(f"{name}={_mb(size)}MB"
                    for name, size in rep["top"][:n] if size > 0)
    qf = rep["quota_free"]
    print(f"[disk] {tag}: free={_mb(rep['effective_free'])}MB "
          f"(statvfs={_mb(rep['statvfs_free'])}MB "
          f"quota_free={_mb(qf) if qf is not None else 'n/a'}MB "
          f"walked={_mb(rep['walked'])}MB/{_mb(rep['quota'])}MB) "
          f"top: {top}", flush=True)
    return rep


def _disk_log(tag, directory):
    rep = disk_report(directory)
    eff = rep["effective_free"]
    qf = rep["quota_free"]
    # Breakdown only when the sources disagree materially: that
    # disagreement is exactly what hid the round-2 failure.
    if qf is not None and abs(rep["statvfs_free"] - qf) > 20 * 1024 * 1024:
        print(f"[disk] {tag}: free={_mb(eff)}MB "
              f"(statvfs={_mb(rep['statvfs_free'])}MB quota_free={_mb(qf)}MB "
              f"walked={_mb(rep['walked'])}MB)", flush=True)
    else:
        print(f"[disk] {tag}: free={_mb(eff)}MB", flush=True)


def _is_enospc(exc) -> bool:
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return True
    return "no space left" in str(exc).lower()


# --- Active-path registry + admission control (round 3) ---
# نور's order: "حل مشكلة الملئ دي خلى التنضيف شغال ع طول او
# مايخليهوش يتملي" — cleanup always running, never let it fill.
# The janitor (main.py, every 2 min) deletes stale temp artifacts
# but must NEVER touch files an in-flight download is using: every
# download registers its paths here first. Admission control runs
# before any download starts: reserve the route's peak; if free <
# reserve + 100MB safety, run the janitor immediately; if still
# insufficient, pick a smaller route or fail fast — never start a
# download that cannot fit (a stuck-full disk from a YouTube
# attempt must never block a small Instagram reel).
_ACTIVE_PATHS: dict = {}
_ACTIVE_LOCK = threading.Lock()
_JANITOR_HOOK = None
_ADMIT_SAFETY_BYTES = 100 * 1024 * 1024


def register_active(path) -> None:
    """Refcounted: two jobs may register the same dir; the path
    stays protected until the last one unregisters."""
    with _ACTIVE_LOCK:
        p = os.path.abspath(str(path))
        _ACTIVE_PATHS[p] = _ACTIVE_PATHS.get(p, 0) + 1


def unregister_active(path) -> None:
    with _ACTIVE_LOCK:
        p = os.path.abspath(str(path))
        n = _ACTIVE_PATHS.get(p, 0) - 1
        if n <= 0:
            _ACTIVE_PATHS.pop(p, None)
        else:
            _ACTIVE_PATHS[p] = n


def is_active(path) -> bool:
    """True when path is, contains, or lives under a registered
    active path (janitor/cleanup must skip it)."""
    p = os.path.abspath(str(path))
    with _ACTIVE_LOCK:
        snapshot = list(_ACTIVE_PATHS)
    for a in snapshot:
        if p == a or p.startswith(a + os.sep) or a.startswith(p + os.sep):
            return True
    return False


def set_janitor_hook(fn) -> None:
    global _JANITOR_HOOK
    _JANITOR_HOOK = fn


def run_janitor() -> int:
    """Run one janitor cycle (main.py registers it). Returns bytes
    freed, 0 when no hook is registered."""
    if _JANITOR_HOOK is None:
        return 0
    try:
        freed, _free = _JANITOR_HOOK()
        return int(freed or 0)
    except Exception as exc:
        print(f"[janitor] hook failed: {exc}", flush=True)
        return 0


def admit(directory, reserve_bytes, *, tag="download",
          safety_bytes=_ADMIT_SAFETY_BYTES) -> tuple:
    """Admission control: (ok, free_bytes). If free < reserve +
    safety, run the janitor immediately and re-measure. Never
    green-light a download whose peak cannot fit."""
    reserve = max(0, int(reserve_bytes or 0))
    rep = disk_report(directory)
    free = rep["effective_free"]
    if free < reserve + safety_bytes:
        print(f"[admit] {tag}: free={_mb(free)}MB < reserve="
              f"{_mb(reserve)}MB+safety; running janitor", flush=True)
        run_janitor()
        rep = disk_report(directory, force=True)
        free = rep["effective_free"]
    ok = free >= reserve + safety_bytes
    print(f"[admit] {tag}: reserve={_mb(reserve)}MB free={_mb(free)}MB "
          f"ok={ok}", flush=True)
    return ok, free


def _snapshot_files(directory) -> set:
    out = set()
    try:
        for dirpath, _dirnames, filenames in os.walk(directory):
            for name in filenames:
                out.add(os.path.join(dirpath, name))
    except OSError:
        pass
    return out


def _clean_new_files(directory, before: set) -> int:
    """Delete files under directory that were not in the before
    snapshot (a failed attempt's streams/partials), then prune dirs
    left empty. Returns bytes freed."""
    freed = 0
    try:
        for dirpath, _dirnames, filenames in os.walk(directory):
            for name in filenames:
                p = os.path.join(dirpath, name)
                if p not in before and not is_active(p):
                    try:
                        freed += os.path.getsize(p)
                        os.remove(p)
                    except OSError:
                        pass
        for dirpath, _dirnames, _filenames in os.walk(directory, topdown=False):
            if Path(dirpath) == Path(directory) or is_active(dirpath):
                continue
            try:
                os.rmdir(dirpath)
            except OSError:
                pass
    except OSError:
        pass
    return freed


_PART_SUFFIXES = (".part", ".ytdl")


def _clean_partials(directory) -> int:
    """Delete partial-download artifacts under directory recursively:
    *.part, *.ytdl, *.part-Frag* and race*/attempt dirs. Returns
    bytes freed."""
    freed = 0
    directory = Path(directory)
    try:
        for p in directory.glob("race*"):
            if p.is_dir() and not is_active(p):
                sz, _ = _walk_usage(p)
                freed += sz
                _clean_attempt_dir(p)
    except OSError:
        pass
    try:
        for dirpath, _dirnames, filenames in os.walk(directory):
            for name in filenames:
                if name.endswith(_PART_SUFFIXES) or ".part-Frag" in name:
                    p = os.path.join(dirpath, name)
                    if is_active(p):
                        continue
                    try:
                        freed += os.path.getsize(p)
                        os.remove(p)
                    except OSError:
                        pass
    except OSError:
        pass
    return freed


def recover_enospc(directory, *, before=None, home=None,
                   quota_bytes=None) -> int:
    """ENOSPC recovery: clear ALL partials (race dirs, *.part, and —
    when a before-snapshot is given — every file the failed attempt
    created), re-measure truthfully, and log top consumers so the
    cause is never a silent stuck-at-1MB. Returns effective free."""
    freed = _clean_partials(directory)
    if before is not None:
        freed += _clean_new_files(directory, before)
    rep = log_top_consumers("ENOSPC recovery", directory=directory,
                            home=home, quota_bytes=quota_bytes)
    print(f"[disk] ENOSPC recovery freed={_mb(freed)}MB "
          f"free_now={_mb(rep['effective_free'])}MB", flush=True)
    return rep["effective_free"]


# Processing lane (نور's three-lane spec, 2026-12-05): merges and
# re-encodes serialized on the 0.5-vCore host so CPU work never
# starves the download lane. 2 -> 1 on 2026-12-12: two ffmpeg
# jobs + extractors thrashing half a core made every stage
# crawl (24.5s meta probe, RAM pinned 100%). One heavy CPU job
# at a time finishes sooner than two sharing. main.py shares
# this semaphore for its own ffmpeg runs.
PROCESSING_SEM = threading.Semaphore(1)


def _ffmpeg_exe() -> str:
    return FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"


def _ffmpeg_stream_merge(urls, out_path, *, http_proxy=None, tag="stream-merge",
                         stall_s=30.0, hard_cap_s=900.0, max_bytes=None,
                         directory=None, user_agent=None) -> str:
    """Merge network inputs with ffmpeg stream-copy WITHOUT first
    downloading them: peak disk = output size only (vs ~2x for
    download-then-merge — the 643MB blocker on the 1GB quota).
    Aborts on stall (no output growth for stall_s), hard cap,
    max_bytes, or critically low free space. Writes to out+'.part'
    and renames on success; deletes the partial on failure.
    Returns out_path; raises RuntimeError with the ffmpeg tail."""
    import subprocess

    out_path = str(out_path)
    part = out_path + ".part"
    register_active(out_path)
    register_active(part)
    try:
        with PROCESSING_SEM:
            return _ffmpeg_stream_merge_inner(
                urls, out_path, part, http_proxy=http_proxy, tag=tag,
                stall_s=stall_s, hard_cap_s=hard_cap_s,
                max_bytes=max_bytes, directory=directory,
                user_agent=user_agent)
    finally:
        unregister_active(out_path)
        unregister_active(part)


def _ffmpeg_stream_merge_inner(urls, out_path, part, *, http_proxy=None,
                               tag="stream-merge", stall_s=30.0,
                               hard_cap_s=900.0, max_bytes=None,
                               directory=None, user_agent=None) -> str:
    import subprocess

    is_mp4 = out_path.lower().endswith((".mp4", ".m4v", ".mov"))
    cmd = [_ffmpeg_exe(), "-y", "-nostdin"]
    for u in urls:
        if http_proxy:
            cmd += ["-http_proxy", http_proxy]
        if user_agent:
            cmd += ["-user_agent", user_agent]
        cmd += ["-reconnect", "1", "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5", "-i", u]
    cmd += ["-c", "copy"]
    if is_mp4:
        cmd += ["-movflags", "+faststart"]
    # The output is a ".part" file: ffmpeg cannot infer the muxer
    # from that extension — name the format explicitly.
    cmd += ["-f", "mp4" if is_mp4 else "matroska", part]
    t0 = time.monotonic()
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True,
                            errors="replace")
    last_size = 0
    last_growth = time.monotonic()
    err_tail = ""
    try:
        while True:
            rc = proc.poll()
            try:
                size = os.path.getsize(part)
            except OSError:
                size = 0
            now = time.monotonic()
            if size > last_size:
                last_size = size
                last_growth = now
            if max_bytes and size > max_bytes:
                proc.kill()
                raise RuntimeError(
                    f"{tag}: output {_mb(size)}MB exceeds disk-safe max "
                    f"{_mb(max_bytes)}MB")
            if directory is not None and size > 0:
                if disk_free_bytes(directory) < 30 * 1024 * 1024:
                    proc.kill()
                    raise RuntimeError(f"{tag}: no space left "
                                       f"(free <30MB during merge; "
                                       f"ENOSPC guard)")
            if rc is not None:
                break
            if now - last_growth > stall_s:
                proc.kill()
                raise RuntimeError(f"{tag}: stalled {stall_s:.0f}s at "
                                   f"{_mb(size)}MB")
            # Throughput floor (نور: speed above all): a merge
            # crawling under 0.4MB/s after a 45s grace period is a
            # throttled single connection — abort so the caller can
            # switch to parallel ranges / instance proxy instead of
            # waiting out the hard cap. Measured 2026-12-05: direct
            # googlevideo stream-merge ran ~0.08MB/s.
            _elapsed = now - t0
            if _elapsed > 45 and size > 0 and \
                    size / _elapsed < 0.4 * 1024 * 1024 and \
                    (not max_bytes or size < max_bytes * 0.5):
                proc.kill()
                raise RuntimeError(
                    f"{tag}: too slow "
                    f"({size / _elapsed / 1048576:.2f}MB/s at "
                    f"{_mb(size)}MB); switching route")
            if now - t0 > hard_cap_s:
                proc.kill()
                raise RuntimeError(f"{tag}: hard cap {hard_cap_s:.0f}s hit")
            time.sleep(0.5)
        _out, err_tail = proc.communicate(timeout=10)
    except RuntimeError:
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    except Exception as exc:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            os.remove(part)
        except OSError:
            pass
        raise RuntimeError(f"{tag}: {type(exc).__name__}: {exc}") from exc
    if proc.returncode != 0 or not os.path.exists(part) or os.path.getsize(part) == 0:
        try:
            os.remove(part)
        except OSError:
            pass
        raise RuntimeError(f"{tag}: ffmpeg rc={proc.returncode} "
                           f"{(err_tail or '')[-200:]}")
    os.replace(part, out_path)
    dt = max(time.monotonic() - t0, 0.1)
    size = os.path.getsize(out_path)
    print(f"[merge] {tag}: ok {_mb(size)}MB in {dt:.0f}s "
          f"({size / dt / 1048576:.1f}MB/s, streaming)", flush=True)
    return out_path


def _ranges_download(url, dest, *, user_agent=None, http_proxy=None,
                     deadline=None, tag="ranges", allow_slow=False,
                     workers=8, chunk_mb=8, cancel=None,
                     known_size=0) -> int:
    """Parallel-range download to a file (round 4). Returns bytes
    written; raises RuntimeError on failure. Throughput floor:
    projected >90s after a 20s grace aborts (unless allow_slow)
    so a throttled route fails fast to the next strategy."""
    import requests as _rq
    from concurrent.futures import ThreadPoolExecutor as _TPE

    headers = {"User-Agent": user_agent} if user_agent else {}
    proxies = ({"http": http_proxy, "https": http_proxy}
               if http_proxy else None)
    # Keep-alive session (2026-12-12): bare requests.get per range
    # paid a fresh TCP+TLS handshake for every chunk — with dozens
    # of small ranges against throttled googlevideo that handshake
    # tax rivalled the transfer itself. One pooled session reuses
    # connections across ranges (and the size probe).
    _sess = _rq.Session()
    try:
        from requests.adapters import HTTPAdapter as _HA
        _ad = _HA(pool_connections=4,
                  pool_maxsize=max(8, workers + 4),
                  max_retries=0)
        _sess.mount("https://", _ad)
        _sess.mount("http://", _ad)
    except Exception:
        pass
    # Size probe via a 1-byte range request. Tight timeouts
    # (2026-12-12): a doomed egress burned 15.1s here (connect
    # timeout) while the working route waited; googlevideo
    # answers a probe in well under a second when reachable.
    # Skipped entirely when the extractor already gave the exact
    # size (innertube contentLength): one less RTT, and a dead
    # egress then fails on real ranges instead of the probe.
    total = int(known_size or 0)
    if total <= 0:
        try:
            r = _sess.get(url, headers={**headers, "Range": "bytes=0-0"},
                          timeout=(6, 12), proxies=proxies, stream=True)
            cr = r.headers.get("Content-Range") or ""
            r.close()
            if "/" in cr:
                total = int(cr.rsplit("/", 1)[1])
            elif r.headers.get("Content-Length"):
                total = int(r.headers["Content-Length"])
        except Exception as exc:
            raise RuntimeError(f"{tag}: size probe failed: {exc}") from exc
    if total <= 0:
        raise RuntimeError(f"{tag}: size unknown, ranges unsupported")
    # Chunk plan (2026-12-12): googlevideo throttling is
    # per-connection (unsolved `n` on innertube URLs), so small
    # files want many small ranges in flight, not 16 big ones:
    # a 4MB pair at 256KB chunks/8 workers took 12.3s. Target
    # ~48 ranges, floor 128KB (below that handshake/HTTP overhead
    # dominates even pooled), cap chunk_mb for large files.
    chunk = max(128 * 1024,
                min(chunk_mb * 1024 * 1024, total // 48))
    ranges = [(s, min(s + chunk, total) - 1)
              for s in range(0, total, chunk)]
    workers = max(1, min(workers, len(ranges)))
    dest = str(dest)
    with open(dest, "wb") as f:
        f.truncate(total)
    done = [0]
    lock = threading.Lock()
    abort = threading.Event()
    t0 = time.monotonic()

    def _one(rng):
        s, e = rng
        if abort.is_set() or (cancel is not None and cancel.is_set()):
            return
        last = None
        for _attempt in range(3):
            try:
                with _sess.get(url,
                               headers={**headers,
                                        "Range": f"bytes={s}-{e}"},
                               timeout=(10, 45), proxies=proxies,
                               stream=True) as rr:
                    if rr.status_code not in (200, 206):
                        raise IOError(f"http {rr.status_code}")
                    got = 0
                    with open(dest, "r+b") as f:
                        f.seek(s)
                        for c in rr.iter_content(chunk_size=256 * 1024):
                            if abort.is_set() or (
                                    cancel is not None
                                    and cancel.is_set()):
                                raise IOError("aborted")
                            if c:
                                f.write(c)
                                got += len(c)
                if got != e - s + 1:
                    raise IOError(f"range {s}-{e} got {got}B")
                break
            except Exception as exc:
                last = exc
                if cancel is not None and cancel.is_set():
                    raise RuntimeError(f"{tag}: cancelled") from exc
                if _attempt == 2:
                    abort.set()
                    raise RuntimeError(f"{tag}: {exc}") from exc
                time.sleep(1)
        with lock:
            done[0] += e - s + 1
            _el = time.monotonic() - t0
            if not allow_slow and _el > 20 and 0 < done[0] < total:
                _proj = total / (done[0] / _el)
                if _proj > 90:
                    abort.set()
                    raise RuntimeError(
                        f"{tag}: too slow projected {_proj:.0f}s "
                        f"({done[0] / _el / 1048576:.2f}MB/s)")
        if deadline and time.monotonic() > deadline:
            abort.set()
            raise RuntimeError(f"{tag}: deadline hit")

    try:
        with _TPE(max_workers=workers) as ex:
            list(ex.map(_one, ranges))
    except Exception:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise
    if done[0] != total:
        try:
            os.remove(dest)
        except OSError:
            pass
        raise RuntimeError(f"{tag}: incomplete {done[0]}/{total}B")
    dt = max(time.monotonic() - t0, 0.1)
    print(f"[ranges] {tag}: ok {_mb(total)}MB in {dt:.1f}s "
          f"({total / dt / 1048576:.2f}MB/s, "
          f"{len(ranges)} ranges/{workers} workers)",
          flush=True)
    return total


def _ffmpeg_pipe_merge(video_url, audio_url, out_path, *,
                       audio_proxy_url=None, video_proxy_url=None,
                       http_proxy=None, tag="pipe-merge",
                       stall_s=30.0, hard_cap_s=900.0, max_bytes=None,
                       directory=None, user_agent=None) -> str:
    """Ranges-speed merge at streaming peak (round 4): the audio
    stream is range-downloaded to a small file, the video stream
    is range-fetched in parallel and fed to ffmpeg through a FIFO
    in order — peak disk = audio file + output (+30MB margin),
    vs 2x pair for download-then-merge and single-connection
    throttling (~0.07MB/s measured) for plain streaming merge.
    Aborts on stall, throughput floor, max_bytes, or free<30MB.
    Returns out_path; raises RuntimeError on failure."""
    import subprocess

    out_path = str(out_path)
    part = out_path + ".part"
    directory = str(directory or os.path.dirname(out_path) or ".")
    audio_path = os.path.join(directory, f"pipe_{os.path.basename(out_path)}.audio")
    fifo = os.path.join(directory, f"pipe_{os.path.basename(out_path)}.fifo")
    register_active(out_path)
    register_active(part)
    register_active(audio_path)
    register_active(fifo)
    try:
        with PROCESSING_SEM:
            return _ffmpeg_pipe_merge_inner(
                video_url, audio_url, out_path, part, audio_path, fifo,
                audio_proxy_url=audio_proxy_url,
                video_proxy_url=video_proxy_url,
                http_proxy=http_proxy, tag=tag, stall_s=stall_s,
                hard_cap_s=hard_cap_s, max_bytes=max_bytes,
                directory=directory, user_agent=user_agent)
    finally:
        unregister_active(out_path)
        unregister_active(part)
        unregister_active(audio_path)
        unregister_active(fifo)
        for p in (audio_path, fifo):
            try:
                os.remove(p)
            except OSError:
                pass


def _ffmpeg_pipe_merge_inner(video_url, audio_url, out_path, part,
                             audio_path, fifo, *, audio_proxy_url=None,
                             video_proxy_url=None, http_proxy=None,
                             tag="pipe-merge", stall_s=30.0,
                             hard_cap_s=900.0, max_bytes=None,
                             directory=None, user_agent=None) -> str:
    import subprocess
    import requests as _rq
    from concurrent.futures import ThreadPoolExecutor as _TPE

    t0 = time.monotonic()
    # 1) Audio via parallel ranges (small; direct, then proxy).
    try:
        _ranges_download(audio_url, audio_path, user_agent=user_agent,
                         http_proxy=http_proxy, tag=f"{tag} audio")
    except Exception:
        if not audio_proxy_url:
            raise
        _ranges_download(audio_proxy_url, audio_path,
                         user_agent=user_agent, http_proxy=http_proxy,
                         tag=f"{tag} audio-proxy", allow_slow=True)
    _t_audio = time.monotonic() - t0

    # 2) Video size probe for the range plan.
    headers = {"User-Agent": user_agent} if user_agent else {}
    proxies = ({"http": http_proxy, "https": http_proxy}
               if http_proxy else None)

    def _probe_total(u):
        r = _rq.get(u, headers={**headers, "Range": "bytes=0-0"},
                    timeout=(6, 12), proxies=proxies, stream=True)
        cr = r.headers.get("Content-Range") or ""
        r.close()
        if "/" in cr:
            return int(cr.rsplit("/", 1)[1])
        return int(r.headers.get("Content-Length") or 0)

    vurl = video_url
    try:
        total = _probe_total(vurl)
    except Exception:
        total = 0
    if total <= 0 and video_proxy_url:
        vurl = video_proxy_url
        total = _probe_total(vurl)
    if total <= 0:
        raise RuntimeError(f"{tag}: video size unknown, pipe unsupported")

    # Adaptive chunk (نور 2026-12-11): a fixed 8MB chunk made a
    # 3MB Short a single throttled connection (~0.6MB/s). Size
    # chunks so ~16 ranges fetch in parallel at any file size.
    chunk = max(256 * 1024, min(8 * 1024 * 1024, total // 16))
    ranges = [(s, min(s + chunk, total) - 1)
              for s in range(0, total, chunk)]
    window = 16  # max chunks fetched ahead of the writer (RAM bound)
    slots = threading.Semaphore(window)
    results = {}
    results_lock = threading.Lock()
    abort = threading.Event()
    written = [0]
    fetch_error = []

    def _fetch(idx_rng):
        idx, (s, e) = idx_rng
        slots.acquire()
        if abort.is_set():
            slots.release()
            return
        last = None
        for _attempt in range(3):
            try:
                with _rq.get(vurl,
                             headers={**headers,
                                      "Range": f"bytes={s}-{e}"},
                             timeout=(15, 60), proxies=proxies,
                             stream=True) as rr:
                    if rr.status_code not in (200, 206):
                        raise IOError(f"http {rr.status_code}")
                    data = rr.content
                if len(data) != e - s + 1:
                    raise IOError(f"range {s}-{e} got {len(data)}B")
                with results_lock:
                    results[idx] = data
                return
            except Exception as exc:
                last = exc
                if abort.is_set():
                    slots.release()
                    return
                time.sleep(1)
        fetch_error.append(str(last))
        abort.set()
        slots.release()

    try:
        os.mkfifo(fifo)
    except FileExistsError:
        pass
    is_mp4 = out_path.lower().endswith((".mp4", ".m4v", ".mov"))
    cmd = [_ffmpeg_exe(), "-y", "-nostdin", "-i", fifo, "-i", audio_path,
           "-c", "copy"]
    if is_mp4:
        cmd += ["-movflags", "+faststart"]
    cmd += ["-f", "mp4" if is_mp4 else "matroska", part]
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                            stderr=subprocess.PIPE, text=True,
                            errors="replace")

    def _writer():
        # Opens the FIFO (blocks until ffmpeg reads), then writes
        # chunks strictly in order as fetchers complete them.
        try:
            with open(fifo, "wb") as f:
                for idx in range(len(ranges)):
                    while True:
                        with results_lock:
                            data = results.pop(idx, None)
                        if data is not None:
                            break
                        if abort.is_set():
                            return
                        time.sleep(0.05)
                    f.write(data)
                    written[0] += len(data)
                    slots.release()
        except (BrokenPipeError, OSError):
            abort.set()

    writer = threading.Thread(target=_writer, daemon=True)
    writer.start()
    fetch_pool = _TPE(max_workers=16)
    for item in enumerate(ranges):
        fetch_pool.submit(_fetch, item)
    fetch_pool.shutdown(wait=False)

    last_size = 0
    last_growth = time.monotonic()
    try:
        while True:
            rc = proc.poll()
            try:
                size = os.path.getsize(part)
            except OSError:
                size = 0
            now = time.monotonic()
            if size > last_size:
                last_size = size
                last_growth = now
            if fetch_error:
                proc.kill()
                raise RuntimeError(f"{tag}: video fetch failed: "
                                   f"{fetch_error[0][:120]}")
            if max_bytes and size > max_bytes:
                proc.kill()
                raise RuntimeError(
                    f"{tag}: output {_mb(size)}MB exceeds disk-safe max "
                    f"{_mb(max_bytes)}MB")
            if directory is not None and size > 0:
                if disk_free_bytes(directory) < 30 * 1024 * 1024:
                    proc.kill()
                    raise RuntimeError(f"{tag}: no space left "
                                       f"(free <30MB during merge; "
                                       f"ENOSPC guard)")
            if rc is not None:
                break
            if now - last_growth > stall_s and written[0] < total:
                proc.kill()
                raise RuntimeError(f"{tag}: stalled {stall_s:.0f}s at "
                                   f"{_mb(size)}MB")
            _elapsed = now - t0
            if _elapsed > 45 and written[0] > 0 and written[0] < total \
                    and written[0] / _elapsed < 0.4 * 1024 * 1024:
                proc.kill()
                raise RuntimeError(
                    f"{tag}: too slow "
                    f"({written[0] / _elapsed / 1048576:.2f}MB/s); "
                    f"switching route")
            if now - t0 > hard_cap_s:
                proc.kill()
                raise RuntimeError(f"{tag}: hard cap {hard_cap_s:.0f}s hit")
            time.sleep(0.5)
        _out, err_tail = proc.communicate(timeout=10)
    except RuntimeError:
        abort.set()
        try:
            proc.wait(timeout=5)
        except Exception:
            pass
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    except Exception as exc:
        abort.set()
        try:
            proc.kill()
        except Exception:
            pass
        try:
            os.remove(part)
        except OSError:
            pass
        raise RuntimeError(f"{tag}: {type(exc).__name__}: {exc}") from exc
    writer.join(timeout=10)
    if proc.returncode != 0 or not os.path.exists(part) \
            or os.path.getsize(part) == 0:
        try:
            os.remove(part)
        except OSError:
            pass
        raise RuntimeError(f"{tag}: ffmpeg rc={proc.returncode} "
                           f"{(err_tail or '')[-200:]}")
    os.replace(part, out_path)
    dt = max(time.monotonic() - t0, 0.1)
    size = os.path.getsize(out_path)
    print(f"[merge] {tag}: ok {_mb(size)}MB in {dt:.0f}s "
          f"(audio {_t_audio:.0f}s, pipe-ranges "
          f"{size / dt / 1048576:.1f}MB/s)", flush=True)
    return out_path


def _needed_bytes(expected: int, *, parallel_routes: int = 1) -> int:
    """Peak disk a download-then-merge (ranges) route needs:
    streams + merge output (~2x the final size) per concurrent
    route, plus a 30MB margin (round 4: route requirement only —
    no stacked send-side safety; the file:// send cap accounts
    for the file's own bytes separately)."""
    if expected <= 0:
        return 0
    return expected * 2 * max(1, parallel_routes) + 30 * 1024 * 1024


def _needed_stream_bytes(expected: int) -> int:
    """Peak disk for a streaming merge: the output only, plus a
    small margin (ffmpeg faststart pass + filesystem slack)."""
    if expected <= 0:
        return 0
    return expected + 30 * 1024 * 1024


def _needed_pipe_bytes(pair_bytes: int, audio_bytes: int) -> int:
    """Peak disk for the pipe-ranges merge: audio file + output
    (the video never lands on disk), plus the 30MB margin."""
    if pair_bytes <= 0:
        return 0
    return pair_bytes + max(0, int(audio_bytes or 0)) + 30 * 1024 * 1024


# --- Route circuit-breakers (round 3, pressure handling) ---
# A route failing 3x consecutively is skipped for 5 minutes; other
# routes take over instantly. In-flight work is never interrupted.
_BREAKERS: dict = {}
_BREAKER_LOCK = threading.Lock()
_BREAKER_FAIL_LIMIT = 3
_BREAKER_COOLDOWN_S = 300.0


def breaker_allow(name: str) -> bool:
    with _BREAKER_LOCK:
        b = _BREAKERS.get(name)
        if not b:
            return True
        return time.monotonic() >= b.get("until", 0.0)


def breaker_success(name: str) -> None:
    with _BREAKER_LOCK:
        if name in _BREAKERS:
            _BREAKERS[name] = {"fails": 0, "until": 0.0}


def breaker_fail(name: str) -> None:
    with _BREAKER_LOCK:
        b = _BREAKERS.setdefault(name, {"fails": 0, "until": 0.0})
        b["fails"] += 1
        if b["fails"] >= _BREAKER_FAIL_LIMIT:
            b["until"] = time.monotonic() + _BREAKER_COOLDOWN_S
            b["fails"] = 0
            print(f"[breaker] route {name} skipped for "
                  f"{_BREAKER_COOLDOWN_S:.0f}s after "
                  f"{_BREAKER_FAIL_LIMIT} consecutive failures",
                  flush=True)


def _fmt_size(f) -> int:
    return int(f.get("filesize") or f.get("filesize_approx") or 0)


def _fmt_size(f, duration=0) -> int:
    """Format size in bytes: exact filesize when present, else a
    bitrate x duration estimate (round 4: tv/android_vr extractions
    often carry no filesize on the formats list, which made
    _pick_pair return nothing and the large fast-path reject a
    296MB pair against 452MB free). tbr/vbr/abr are kbit/s."""
    size = int(f.get("filesize") or f.get("filesize_approx") or 0)
    if size:
        return size
    if duration:
        tbr = f.get("tbr") or f.get("vbr") or f.get("abr") or 0
        try:
            tbr = float(tbr)
        except (TypeError, ValueError):
            tbr = 0
        if tbr > 0:
            return int(tbr * 125 * duration * 1.05)
    return 0



# 720p-class format selectors (speed/quality pass 2026-12-05):
# "720p" means the SHORT side <= 720. A vertical Short is
# 720x1280 (height=1280), so height<=720 alone excluded every
# 720p vertical stream and Shorts silently fell back to 360p
# itag18 — below نور's 720 floor. Both orientations are listed.
FORMAT_720 = ("bv*[height<=720][width<=1280][ext=mp4]+ba[ext=m4a]/"
              "bv*[width<=720][height<=1280][ext=mp4]+ba[ext=m4a]/"
              "bv*[height<=720][width<=1280]+ba/"
              "bv*[width<=720][height<=1280]+ba/"
              "b[height<=720][width<=1280]/"
              "b[width<=720][height<=1280]/b")
FORMAT_720_PROG = ("b[height<=720][width<=1280]/"
                   "b[width<=720][height<=1280]/b")


def _class_height(f) -> int:
    """720p-class height: the short side (min of width/height)
    when both are known, else height. Vertical 720x1280 -> 720."""
    h = int(f.get("height") or 0)
    w = int(f.get("width") or 0)
    if h and w:
        return min(h, w)
    return h

def _pick_pair(formats, *, max_height=720, prefer="small", duration=0):
    """Pick a (video_fmt, audio_fmt, total_bytes) pair from yt-dlp
    formats at the highest height <= max_height. prefer='small'
    takes the smallest pair at that height (vp9/opus — half the
    mp4/avc size at 720p); prefer='mp4' takes avc+m4a. Sizes fall
    back to bitrate x duration estimates when filesize is absent.
    Returns (None, None, 0) when no sized/estimable pair exists."""
    auds = [f for f in formats
            if f.get("acodec") not in (None, "none")
            and f.get("vcodec") in (None, "none") and _fmt_size(f, duration)]
    vids = [f for f in formats
            if f.get("vcodec") not in (None, "none")
            and 0 < _class_height(f) <= max_height
            and _fmt_size(f, duration)]
    if not auds or not vids:
        return None, None, 0
    height = max(_class_height(f) for f in vids)
    vids = [f for f in vids if _class_height(f) == height]
    # Sizeless formats at the chosen class height (visionos avc
    # carries no filesize/tbr): estimate from the sized siblings
    # (x1.3 for avc) so the mp4 preference can still pick avc
    # instead of falling to av1/vp9. Admission stays safe: the
    # pipe merge aborts at max_bytes.
    if duration:
        _sized = [_fmt_size(f, duration) for f in vids]
        _avg = sum(_sized) / len(_sized) if _sized else 0
        if _avg:
            for f in formats:
                if (f.get("vcodec") not in (None, "none")
                        and _class_height(f) == height
                        and not _fmt_size(f, duration)
                        and _direct_format_url(f)):
                    f = dict(f)
                    f["filesize_approx"] = int(_avg * 1.3)
                    vids.append(f)
    if prefer == "mp4":
        # Codec order avc -> vp9 -> av1 (نور 2026-12-11): vp9 is
        # ~25% smaller but forces a full re-encode to MP4 at
        # send time (33s for a 10s Short on 0.5 vCore) — avc
        # sends as-is. av1 decodes worst, last.
        def _mp4_key(f):
            _vc = str(f.get("vcodec") or "")
            if _vc.startswith(("avc1", "h264")):
                _rank = 0
            elif _vc.startswith(("vp9", "vp09")):
                _rank = 1
            elif _vc.startswith("av01"):
                _rank = 2
            else:
                _rank = 3
            return (_rank, _fmt_size(f, duration))
        vids.sort(key=_mp4_key)
        # Audio must match the container: webm (vp9/av1 video)
        # needs opus; mp4 (avc) takes m4a.
        _v0c = str(vids[0].get("vcodec") or "")
        if _v0c.startswith(("vp9", "vp09", "av01")):
            auds.sort(key=lambda f: (
                0 if str(f.get("acodec") or "").startswith("opus") else 1,
                _fmt_size(f, duration)))
        else:
            auds.sort(key=lambda f: (0 if f.get("ext") == "m4a" else 1,
                                     _fmt_size(f, duration)))
    else:
        vids.sort(key=lambda f: _fmt_size(f, duration))
        auds.sort(key=lambda f: _fmt_size(f, duration))
    v, a = vids[0], auds[0]
    return v, a, _fmt_size(v, duration) + _fmt_size(a, duration)


def _pick_pair_unsized(formats, *, max_height=720):
    """Last-resort pair pick when NO format carries a size or a
    bitrate: highest height <= max_height with a direct URL, best
    audio by bitrate/abr. Size is unknown (0) — the caller runs a
    guarded streaming merge (mid-download free-space abort)."""
    auds = [f for f in formats
            if f.get("acodec") not in (None, "none")
            and f.get("vcodec") in (None, "none") and _direct_format_url(f)]
    vids = [f for f in formats
            if f.get("vcodec") not in (None, "none")
            and 0 < _class_height(f) <= max_height
            and _direct_format_url(f)]
    if not auds or not vids:
        return None, None, 0
    height = max(_class_height(f) for f in vids)
    vids = [f for f in vids if _class_height(f) == height]
    vids.sort(key=lambda f: float(f.get("tbr") or f.get("vbr") or 0))
    auds.sort(key=lambda f: float(f.get("abr") or f.get("tbr") or 0),
              reverse=True)
    return vids[0], auds[0], 0


# --- Direct Innertube probe (نور 2026-12-12: no video >10s;
# first-time Short extraction ~18s via yt-dlp + node n-sig on
# 0.5 vCore, repeat 6.1s from cache). One plain HTTPS POST to
# the player API with a no-JS client (visionos/android_vr/ios,
# REQUIRE_JS_PLAYER=False in yt-dlp's own definitions) returns
# the format ladder in ~1-2s when the egress is not bot-checked
# — no webpage fetch, no signature/n solving. It races the
# yt-dlp probe: innertube starts first (CPU-light), yt-dlp
# starts after a 2.5s stagger if innertube has not already won,
# first rich-enough (720-class pair) result wins, loser is
# abandoned without blocking. Cobalt public instances now
# require JWT auth and Invidious/Piped public instances 403/502
# (measured 2026-12-12 from the dev VM, whose egress is itself
# bot-checked) — neither is a usable anonymous route.
_INNERTUBE_API_KEY = "AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8"
_INNERTUBE_CLIENTS_ORDER = ("visionos", "android_vr",
                           "android", "ios")
_INNERTUBE_BOTCHECK: dict = {}   # (client, egress) -> monotonic ts
_INNERTUBE_STAGGER_S = 2.5  # alt routes win ~1.3s; don't launch yt-dlp (node n-sig CPU) until they fail/2.5s


def _yt_video_id(url) -> str:
    m = re.search(
        r"(?:v=|youtu\.be/|shorts/|live/|embed/|v/)"
        r"([A-Za-z0-9_-]{11})(?![A-Za-z0-9_-])", url or "")
    if m:
        return m.group(1)
    m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})",
                  url or "")
    return m.group(1) if m else ""


def _innertube_format(f) -> dict | None:
    """Convert one Innertube streamingData format to the yt-dlp
    format-dict shape _pick_pair/_direct_format_url consume.
    Ciphered formats (no plain url) are dropped — deciphering
    is exactly the JS work this route exists to skip."""
    url = f.get("url") or ""
    if not url.startswith("http"):
        return None
    mime = str(f.get("mimeType") or "")
    codecs = ""
    m = re.search(r'codecs="([^"]+)"', mime)
    if m:
        codecs = m.group(1)
    parts = [p.strip() for p in codecs.split(",") if p.strip()]
    is_video = mime.startswith("video/")
    is_audio = mime.startswith("audio/")
    if not (is_video or is_audio):
        return None
    vcodec = acodec = "none"
    if is_video:
        vcodec = parts[0] if parts else "unknown"
        if len(parts) > 1:
            acodec = parts[1]
    else:
        acodec = parts[0] if parts else "unknown"
    ext = "mp4"
    if "webm" in mime:
        ext = "webm"
    elif "mp4" in mime:
        ext = "m4a" if is_audio else "mp4"
    try:
        size = int(f.get("contentLength") or 0)
    except (TypeError, ValueError):
        size = 0
    return {
        "format_id": str(f.get("itag") or ""),
        "url": url, "protocol": "https", "ext": ext,
        "width": int(f.get("width") or 0),
        "height": int(f.get("height") or 0),
        "vcodec": vcodec, "acodec": acodec,
        "filesize": size or None,
        "tbr": (float(f.get("bitrate") or 0) / 1000.0) or None,
        "abr": (float(f.get("bitrate") or 0) / 1000.0)
               if is_audio else None,
    }



# visitor_data (نور 2026-12-12): a fresh visitorData from the
# YouTube homepage often lifts LOGIN_REQUIRED on datacenter
# egress. Fetched once, cached 6h, passed to Innertube context
# + X-Goog-Visitor-Id and to yt-dlp extractor_args. Fetch is
# background/lazy so it never serially taxes a download: the
# first probe may wait <=1.5s for it, later ones read cache.
_VISITOR_DATA = {"value": "", "ts": -1e18, "egress": None}
_VISITOR_LOCK = threading.Lock()
_VISITOR_TTL_S = 6 * 3600


def _fetch_visitor_data(egress_proxy):
    ua = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
          "AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")
    kwargs = {"headers": {"User-Agent": ua,
                          "Accept-Language": "en-US"},
              "timeout": (3, 5)}
    if egress_proxy:
        kwargs["proxies"] = {"http": egress_proxy,
                             "https": egress_proxy}
    resp = requests.get("https://www.youtube.com/", **kwargs)
    resp.raise_for_status()
    m = re.search(r'"visitorData":"([^"]+)"', resp.text)
    if not m:
        m = re.search(r'"VISITOR_DATA":"([^"]+)"', resp.text)
    return m.group(1) if m else ""


def _visitor_data(proxy, wait_s=0.0):
    """Cached visitorData or "". Refreshes in a background
    thread when stale; wait_s bounds a first-fetch wait."""
    now = time.monotonic()
    with _VISITOR_LOCK:
        if (_VISITOR_DATA["value"]
                and now - _VISITOR_DATA["ts"] < _VISITOR_TTL_S):
            return _VISITOR_DATA["value"]
        if _VISITOR_DATA.get("fetching"):
            fut = _VISITOR_DATA["fetching"]
        else:
            from concurrent.futures import ThreadPoolExecutor
            pool = ThreadPoolExecutor(max_workers=1)

            def _job():
                # Direct first; WARP egress as fallback (a
                # visitorData minted on either egress is
                # accepted on both in practice).
                for egress in (None, _warp_http_proxy()
                               if (proxy and _warp_http_proxy)
                               else None):
                    try:
                        vd = _fetch_visitor_data(egress)
                    except Exception as exc:
                        print("[youtube] visitor_data fetch "
                              f"{'warp' if egress else 'direct'}"
                              f" failed: {str(exc)[:80]}",
                              flush=True)
                        continue
                    if vd:
                        with _VISITOR_LOCK:
                            _VISITOR_DATA.update(
                                value=vd, ts=time.monotonic(),
                                egress=bool(egress),
                                fetching=None)
                        print("[youtube] visitor_data cached "
                              f"via {'warp' if egress else 'direct'}",
                              flush=True)
                        return vd
                with _VISITOR_LOCK:
                    _VISITOR_DATA["fetching"] = None
                    # Negative-stamp 10 min via ts on empty.
                    _VISITOR_DATA["ts"] = time.monotonic() - \
                        _VISITOR_TTL_S + 600
                return ""

            fut = pool.submit(_job)
            _VISITOR_DATA["fetching"] = fut
            pool.shutdown(wait=False)
    if wait_s > 0:
        try:
            return fut.result(timeout=wait_s) or ""
        except Exception:
            return _VISITOR_DATA["value"] or ""
    return _VISITOR_DATA["value"] or ""


# Invidious race (نور 2026-12-12): public instances are mostly
# dead/auth-walled (measured: nadeko 403, chocolatemoo53 500,
# others unreachable), but the instance list rotates and a
# healthy one answers in ~1s CPU-light. Race up to 4 in
# parallel with a hard 3s cap; all-fail negative-caches the
# whole route for 30 min so it never taxes downloads.
_INVIDIOUS_FALLBACK = ("yt.chocolatemoo53.com",
                       "inv.nadeko.net",
                       "invidious.nerdvpn.de")
_INVIDIOUS_STATE = {"hosts": [], "ts": -1e18, "neg_until": 0.0}
_INVIDIOUS_LOCK = threading.Lock()


def _invidious_hosts():
    now = time.monotonic()
    with _INVIDIOUS_LOCK:
        if now - _INVIDIOUS_STATE["ts"] < 6 * 3600:
            return list(_INVIDIOUS_STATE["hosts"])
    hosts = []
    try:
        resp = requests.get(
            "https://api.invidious.io/instances.json",
            timeout=(3, 4))
        resp.raise_for_status()
        for name, meta in resp.json():
            if (isinstance(meta, dict) and meta.get("api")
                    and meta.get("type") == "https"):
                hosts.append(name)
    except Exception as exc:
        print(f"[youtube] invidious list failed: "
              f"{str(exc)[:80]}", flush=True)
    for h in _INVIDIOUS_FALLBACK:
        if h not in hosts:
            hosts.append(h)
    with _INVIDIOUS_LOCK:
        _INVIDIOUS_STATE.update(hosts=hosts[:6],
                                ts=time.monotonic())
    return hosts[:6]


def _invidious_format(f):
    """Invidious adaptiveFormat -> pair-picker dict shape."""
    url = f.get("url") or ""
    if not url.startswith("http"):
        return None
    mime = str(f.get("type") or "")
    return _innertube_format({
        "url": url, "mimeType": mime,
        "itag": f.get("itag"),
        "width": f.get("width"), "height": f.get("height"),
        "contentLength": f.get("clen") or f.get("size"),
        "bitrate": f.get("bitrate"),
    })


def _invidious_probe(video_id):
    """Parallel instance race; (cache, max_class_h) or None.
    Hard cap ~3s; never raises."""
    if time.monotonic() < _INVIDIOUS_STATE["neg_until"]:
        return None
    hosts = _invidious_hosts()[:4]
    if not hosts:
        return None
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import wait as _wait
    from concurrent.futures import FIRST_COMPLETED as _FC

    def _one(host):
        resp = requests.get(
            f"https://{host}/api/v1/videos/{video_id}",
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=(2, 3))
        resp.raise_for_status()
        data = resp.json()
        fmts = []
        for f in (data.get("adaptiveFormats") or []) + \
                (data.get("formatStreams") or []):
            conv = _invidious_format(f)
            if conv:
                fmts.append(conv)
        if not fmts:
            raise RuntimeError("no formats")
        duration = int(data.get("lengthSeconds") or 0)
        _v, _a, small = _pick_pair(fmts, prefer="small",
                                   duration=duration)
        _vm, _am, mp4_pair = _pick_pair(fmts, prefer="mp4",
                                        duration=duration)
        cache = {"mp4_pair": mp4_pair, "small_pair": small,
                 "alt_route": True,
                 "duration": duration, "formats": fmts,
                 "id": video_id,
                 "width": int((_vm or _v or {}).get("width")
                              or 0),
                 "height": int((_vm or _v or {}).get("height")
                               or 0),
                 "title": data.get("title") or "",
                 "thumbnail": ""}
        max_class_h = max(
            (_class_height(f) for f in fmts
             if f["vcodec"] != "none"), default=0)
        return host, cache, max_class_h

    t0 = time.monotonic()
    pool = ThreadPoolExecutor(max_workers=len(hosts))
    futs = {pool.submit(_one, h): h for h in hosts}
    try:
        pending = set(futs)
        while pending:
            remain = 3.0 - (time.monotonic() - t0)
            if remain <= 0:
                break
            done, pending = _wait(pending, timeout=remain,
                                  return_when=_FC)
            for fut in done:
                try:
                    host, cache, max_class_h = fut.result()
                except Exception:
                    continue
                print(f"[youtube] invidious {host} ok "
                      f"max_class_h={max_class_h} "
                      f"took={time.monotonic() - t0:.1f}s",
                      flush=True)
                return cache, max_class_h
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    with _INVIDIOUS_LOCK:
        _INVIDIOUS_STATE["neg_until"] = time.monotonic() + 1800
    print("[youtube] invidious race failed; route "
          "negative-cached 30min", flush=True)
    return None


def _innertube_probe_once(video_id, client_name, egress_proxy,
                          visitor_data=""):
    """One player-API POST. Returns (cache_dict, max_class_h)
    or raises. egress_proxy None = direct."""
    from yt_dlp.extractor.youtube._video import INNERTUBE_CLIENTS
    cdef = INNERTUBE_CLIENTS[client_name]
    ctx = json.loads(json.dumps(cdef["INNERTUBE_CONTEXT"]))
    client = ctx.setdefault("client", {})
    client.setdefault("hl", "en")
    client.setdefault("gl", "US")
    if visitor_data:
        client["visitorData"] = visitor_data
    ua = client.pop("userAgent", None) or "Mozilla/5.0"
    body = {"context": ctx, "videoId": video_id,
            "racyCheckOk": True, "contentCheckOk": True}
    headers = {
        "Content-Type": "application/json", "User-Agent": ua,
        "X-YouTube-Client-Name":
            str(cdef.get("INNERTUBE_CONTEXT_CLIENT_NAME") or ""),
        "X-YouTube-Client-Version":
            str(client.get("clientVersion") or ""),
        "Origin": "https://www.youtube.com",
    }
    if visitor_data:
        headers["X-Goog-Visitor-Id"] = visitor_data
    kwargs = {"json": body, "headers": headers,
              "timeout": (3, 4)}
    if egress_proxy:
        kwargs["proxies"] = {"http": egress_proxy,
                             "https": egress_proxy}
    resp = requests.post(
        "https://www.youtube.com/youtubei/v1/player"
        f"?key={_INNERTUBE_API_KEY}&prettyPrint=false", **kwargs)
    resp.raise_for_status()
    data = resp.json()
    status = (data.get("playabilityStatus") or {})
    if status.get("status") != "OK":
        raise RuntimeError(
            f"innertube {status.get('status')}: "
            f"{str(status.get('reason'))[:80]}")
    sd = data.get("streamingData") or {}
    fmts = []
    for f in (sd.get("adaptiveFormats") or []) + \
            (sd.get("formats") or []):
        conv = _innertube_format(f)
        if conv:
            fmts.append(conv)
    if not fmts:
        raise RuntimeError("innertube: no plain-url formats")
    details = data.get("videoDetails") or {}
    duration = int(details.get("lengthSeconds") or 0)
    thumbs = (details.get("thumbnail") or {}).get("thumbnails") or []
    _v, _a, small = _pick_pair(fmts, prefer="small",
                               duration=duration)
    _vm, _am, mp4_pair = _pick_pair(fmts, prefer="mp4",
                                    duration=duration)
    if not mp4_pair:
        # Muxed-only ladder: mp4_pair = best muxed <=720-class.
        muxed = [f for f in fmts
                 if f["vcodec"] != "none" and f["acodec"] != "none"
                 and 0 < _class_height(f) <= 720]
        if muxed:
            best = max(muxed, key=_class_height)
            mp4_pair = _fmt_size(best, duration)
            _vm = best
    cache = {"mp4_pair": mp4_pair, "small_pair": small,
             "alt_route": True,
             "duration": duration, "formats": fmts,
             "id": video_id,
             "width": int((_vm or _v or {}).get("width") or 0),
             "height": int((_vm or _v or {}).get("height") or 0),
             "title": details.get("title") or "",
             "thumbnail": (thumbs[-1].get("url") if thumbs else "")}
    max_class_h = max(
        (_class_height(f) for f in fmts if f["vcodec"] != "none"),
        default=0)
    return cache, max_class_h


def _innertube_probe(video_id, proxy):
    """Try no-JS clients direct-first; on a direct bot-check,
    one WARP-egress attempt (yt-dlp is bot-checked there, but
    the API route is unverified on that egress — cheap to test,
    negative-cached 10 min either way). Returns
    (cache, max_class_h) for the first OK response, else None.
    Never raises."""
    t0 = time.monotonic()
    vd = _visitor_data(proxy, wait_s=1.5)
    attempts = [(c, None) for c in _INNERTUBE_CLIENTS_ORDER]
    http_proxy = None
    if proxy and _warp_http_proxy is not None:
        try:
            http_proxy = _warp_http_proxy()
        except Exception:
            http_proxy = None
    if http_proxy:
        attempts.append((_INNERTUBE_CLIENTS_ORDER[0], http_proxy))
    now = time.monotonic()
    for client_name, egress in attempts:
        key = (client_name, bool(egress), bool(vd))
        if now - _INNERTUBE_BOTCHECK.get(key, 0) < 600:
            continue
        try:
            cache, max_class_h = _innertube_probe_once(
                video_id, client_name, egress, vd)
        except Exception as exc:
            msg = str(exc).lower()
            if "login_required" in msg or "not a bot" in msg:
                _INNERTUBE_BOTCHECK[key] = time.monotonic()
            print(f"[youtube] innertube probe client={client_name} "
                  f"egress={'warp' if egress else 'direct'} "
                  f"failed took={time.monotonic() - t0:.1f}s: "
                  f"{str(exc)[:100]}", flush=True)
            if "timed out" in msg or "timeout" in msg:
                # Egress-level stall: cycling clients only
                # burns background threads; yt-dlp race is
                # already running.
                break
            continue
        print(f"[youtube] innertube probe client={client_name} "
              f"egress={'warp' if egress else 'direct'} ok "
              f"max_class_h={max_class_h} "
              f"took={time.monotonic() - t0:.1f}s", flush=True)
        return cache, max_class_h
    return None


# n-sig solving for alt-route URLs (نور 2026-12-12: innertube
# extraction 1.3s rich but merge 17.1s for ~4MB — googlevideo
# throttles per-connection when the `n` parameter is unsolved,
# and 48 ranges/24 workers only partly bypass it). yt-dlp's own
# EJS challenge solver (node) transforms n; video+audio share
# one player, so one bulk solve per download. Solved mapping
# cached per (player_url, n); player URL cached 6h from
# iframe_api. Hard budget: solving must never tax the download
# more than ~3s — on timeout/failure the unsolved URLs merge
# as before (ranges parallelism is the fallback bypass).
_NSOLVE_CACHE: dict = {}        # (player_url, n) -> solved n
_NSOLVE_LOCK = threading.Lock()
_NSOLVE_NEG_UNTIL = [0.0]
_PLAYER_JS_URL = {"url": "", "ts": -1e18}


def _player_js_url():
    now = time.monotonic()
    if (_PLAYER_JS_URL["url"]
            and now - _PLAYER_JS_URL["ts"] < 6 * 3600):
        return _PLAYER_JS_URL["url"]
    resp = requests.get("https://www.youtube.com/iframe_api",
                        headers={"User-Agent": "Mozilla/5.0"},
                        timeout=(3, 4))
    resp.raise_for_status()
    m = re.search(r"player\\?/([0-9a-fA-F]{8})\\?/", resp.text)
    if not m:
        raise RuntimeError("player id not in iframe_api")
    # yt-dlp's default player variant is 'tv'; the main ias
    # player crashes the EJS solver (addOnDisposeCallback).
    url = (f"https://www.youtube.com/s/player/{m.group(1)}"
           "/tv-player-ias.vflset/tv-player-ias.js")
    _PLAYER_JS_URL.update(url=url, ts=now)
    return url


def _nsolve_bulk(challenges, directory, video_id):
    """One EJS bulk solve via yt-dlp's jsc director. Returns
    {n: solved}. Raises on any failure."""
    from yt_dlp.extractor.youtube.jsc._director import (
        initialize_jsc_director)
    from yt_dlp.extractor.youtube.jsc.provider import (
        JsChallengeRequest, JsChallengeType, NChallengeInput)
    player_url = _player_js_url()
    with _NSOLVE_LOCK:
        cached = {n: _NSOLVE_CACHE[(player_url, n)]
                  for n in challenges
                  if (player_url, n) in _NSOLVE_CACHE}
    todo = [n for n in challenges if n not in cached]
    if not todo:
        return cached
    options = {"quiet": True, "no_warnings": True,
               "skip_download": True, "socket_timeout": 4,
               "retries": 0, "extractor_retries": 0,
               "cachedir": str(Path(directory) / ".ytdlp-cache")}
    options.update(_js_runtime_options())
    with YoutubeDL(options) as ydl:
        ie = ydl.get_info_extractor("Youtube")
        director = initialize_jsc_director(ie)
        results = director.bulk_solve([JsChallengeRequest(
            type=JsChallengeType.N,
            input=NChallengeInput(player_url=player_url,
                                  challenges=todo),
            video_id=video_id or None)])
    solved = dict(cached)
    for _req, resp in results:
        for n, out in (resp.output.results or {}).items():
            if out and out != n:
                solved[n] = out
    if len(solved) < len(challenges):
        raise RuntimeError(
            f"nsolve incomplete {len(solved)}/{len(challenges)}")
    with _NSOLVE_LOCK:
        for n, out in solved.items():
            _NSOLVE_CACHE[(player_url, n)] = out
        if len(_NSOLVE_CACHE) > 500:
            _NSOLVE_CACHE.clear()
            for n, out in solved.items():
                _NSOLVE_CACHE[(player_url, n)] = out
    return solved


def _solve_n_urls(urls, directory, video_id="",
                  budget_s=4.0):
    """Replace `n` in alt-route googlevideo URLs with solved
    values. Any failure/timeout returns the original URLs."""
    from urllib.parse import parse_qsl, urlencode, urlsplit, \
        urlunsplit
    parsed = []
    challenges = []
    for u in urls:
        sp = urlsplit(u)
        qs = parse_qsl(sp.query, keep_blank_values=True)
        n = next((v for k, v in qs if k == "n"), "")
        parsed.append((sp, qs, n))
        if n and n not in challenges:
            challenges.append(n)
    if not challenges:
        return urls
    if time.monotonic() < _NSOLVE_NEG_UNTIL[0]:
        return urls
    t0 = time.monotonic()
    box = {}

    def _job():
        try:
            box["solved"] = _nsolve_bulk(
                challenges, directory, video_id)
        except Exception as exc:
            box["error"] = exc

    th = threading.Thread(target=_job, daemon=True)
    th.start()
    th.join(budget_s)
    if th.is_alive() or "solved" not in box:
        _NSOLVE_NEG_UNTIL[0] = time.monotonic() + 600
        print(f"[nsolve] failed/timeout in "
              f"{time.monotonic() - t0:.1f}s "
              f"({str(box.get('error'))[:100]}); unsolved URLs",
              flush=True)
        return urls
    solved = box["solved"]
    out_urls = []
    for (sp, qs, n), u in zip(parsed, urls):
        if n and n in solved:
            qs = [(k, solved[n] if k == "n" else v)
                  for k, v in qs]
            u = urlunsplit(sp._replace(query=urlencode(qs)))
        out_urls.append(u)
    print(f"[nsolve] solved {len(solved)} n in "
          f"{time.monotonic() - t0:.1f}s", flush=True)
    return out_urls


def _nsolve_prewarm(cache, directory):
    """Background-solve every n in an alt-route ladder the
    moment the probe wins, so merge-time solving is a cache
    hit (cold solve measured 3.4s on a fast VM; 0.5 vCore
    will be slower). Fire-and-forget; failures just leave
    merge-time solving to try within its budget."""
    if not cache or not cache.get("alt_route"):
        return
    if time.monotonic() < _NSOLVE_NEG_UNTIL[0]:
        return
    from urllib.parse import parse_qsl, urlsplit
    challenges = []
    for f in cache.get("formats") or []:
        u = f.get("url") or ""
        if "n=" not in u:
            continue
        n = next((v for k, v in parse_qsl(urlsplit(u).query)
                  if k == "n"), "")
        if n and n not in challenges:
            challenges.append(n)
    if not challenges:
        return

    def _job():
        t0 = time.monotonic()
        try:
            solved = _nsolve_bulk(challenges, directory,
                                  cache.get("id") or "")
            print(f"[nsolve] prewarm solved {len(solved)} n "
                  f"in {time.monotonic() - t0:.1f}s", flush=True)
        except Exception as exc:
            print(f"[nsolve] prewarm failed: "
                  f"{str(exc)[:100]}", flush=True)

    threading.Thread(target=_job, daemon=True).start()


# Startup prewarm (نور 2026-12-12: first YT download after a
# restart took 12.0s vs 4.2s repeat — cold visitor_data fetch,
# player-JS fetch and node n-solve all landed on that first
# job). Warm every cache in one background thread at startup
# so the first real download behaves like a repeat. Once per
# process, daemon, never blocks startup or a job; each step
# fails silently into the existing negative caches.
_YT_PREWARM_LOCK = threading.Lock()
_YT_PREWARM_STARTED = [False]


def prewarm_youtube(directory):
    """Fire-and-forget startup warmup; returns True if started."""
    with _YT_PREWARM_LOCK:
        if _YT_PREWARM_STARTED[0]:
            return False
        _YT_PREWARM_STARTED[0] = True

    def _job():
        t0 = time.monotonic()
        # Let polling/health come up first; prewarm is pure
        # background and must not contend with startup.
        time.sleep(2)
        marks = []
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        # visitor_data (truthy proxy arg enables the WARP
        # fallback egress inside the fetch job).
        try:
            vd = _visitor_data("prewarm", wait_s=10)
            marks.append(f"vd={'ok' if vd else 'empty'}")
        except Exception as exc:
            marks.append(f"vd=err({str(exc)[:40]})")
        # Player JS URL + one dummy bulk solve: fetches/caches
        # the player code and starts node once, so the first
        # real solve is a warm-cache hit.
        try:
            _player_js_url()
            marks.append("player=ok")
        except Exception as exc:
            marks.append(f"player=err({str(exc)[:40]})")
        if time.monotonic() >= _NSOLVE_NEG_UNTIL[0]:
            try:
                _nsolve_bulk(["AbC123xYz-9_"], directory, "")
                marks.append("nsolve=ok")
            except Exception as exc:
                marks.append(f"nsolve=err({str(exc)[:40]})")
        # First-download serial costs outside the probe: the
        # impersonate-target probe (throwaway YoutubeDL per
        # target) and the Invidious instance list fetch.
        try:
            _available_impersonate_targets()
            marks.append("impersonate=ok")
        except Exception:
            marks.append("impersonate=err")
        try:
            _invidious_hosts()
            marks.append("invidious=ok")
        except Exception:
            marks.append("invidious=err")
        print(f"[youtube] prewarm done in "
              f"{time.monotonic() - t0:.1f}s "
              f"({' '.join(marks)})", flush=True)

    threading.Thread(target=_job, daemon=True).start()
    return True


# Persistent probe cache: restarts must not cold-start
# extraction for repeat videos (نور 2026-12-12). Small JSON in
# the downloads dir, rich results only, TTL 4h (googlevideo
# URLs expire ~6h after issue; a stale hit would waste a merge
# attempt before falling through to re-extraction), capped.
_PROBE_DISK_TTL_S = 4 * 3600
_PROBE_DISK_MAX = 200
_PROBE_DISK_LOCK = threading.Lock()
_PROBE_DISK_LOADED: dict = {}   # dir str -> {video_id: entry}


def _probe_disk_path(directory):
    return Path(directory) / ".yt_probe_cache.json"


def _probe_disk_load(directory) -> dict:
    key = str(directory)
    with _PROBE_DISK_LOCK:
        if key in _PROBE_DISK_LOADED:
            return _PROBE_DISK_LOADED[key]
        entries = {}
        try:
            raw = json.loads(
                _probe_disk_path(directory).read_text())
            if isinstance(raw, dict):
                entries = raw
        except Exception:
            entries = {}
        _PROBE_DISK_LOADED[key] = entries
        return entries


def _probe_disk_get(directory, video_id):
    if not video_id:
        return None
    entries = _probe_disk_load(directory)
    ent = entries.get(video_id)
    if not ent:
        return None
    if time.time() - float(ent.get("ts") or 0) > _PROBE_DISK_TTL_S:
        return None
    cache = ent.get("cache") or {}
    if not cache.get("formats"):
        return None
    return cache


def _probe_disk_put(directory, cache) -> None:
    video_id = (cache or {}).get("id") or ""
    if not video_id or not cache.get("formats"):
        return
    # Rich only: never persist a starved ladder.
    max_class_h = max(
        (_class_height(f) for f in cache["formats"]
         if f.get("vcodec") not in (None, "none")), default=0)
    if max_class_h < 720:
        return
    try:
        entries = _probe_disk_load(directory)
        with _PROBE_DISK_LOCK:
            entries[video_id] = {"ts": time.time(), "cache": cache}
            if len(entries) > _PROBE_DISK_MAX:
                for old in sorted(
                        entries,
                        key=lambda k: entries[k].get("ts") or 0
                )[:len(entries) - _PROBE_DISK_MAX]:
                    entries.pop(old, None)
            path = _probe_disk_path(directory)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(entries))
            tmp.replace(path)
    except Exception:
        pass


def _probe_expected_size(url, directory, proxy) -> tuple:
    """Best-effort expected download sizes (bytes) from a
    metadata-only extraction: (mp4_first_pair, smallest_720p_pair).
    The mp4/avc pair can be 2x the vp9/opus pair at 720p (561MB vs
    286MB on the acceptance video) — the orchestrator picks vp9
    when only it fits the disk. (0, 0) = unknown. Cached per URL;
    the full format list + duration are cached alongside so the
    large-file fast path can stream-merge from the probe's URLs
    without a second extraction."""
    if url in _EXPECTED_SIZE_CACHE:
        c = _EXPECTED_SIZE_CACHE[url]
        return c["mp4_pair"], c["small_pair"]
    _video_id = _yt_video_id(url)
    _disk_cache = _probe_disk_get(directory, _video_id)
    if _disk_cache is not None:
        print(f"[disk] probe disk-cache hit id={_video_id} "
              f"duration={_disk_cache.get('duration')}s",
              flush=True)
        _EXPECTED_SIZE_CACHE[url] = _disk_cache
        _EXPECTED_SIZE_CACHE.setdefault(
            "id:" + _video_id, _disk_cache)
        _nsolve_prewarm(_disk_cache, directory)
        if _DURATION_CB is not None and _disk_cache.get("duration"):
            try:
                _DURATION_CB(url, _disk_cache["duration"])
            except Exception:
                pass
        return _disk_cache["mp4_pair"], _disk_cache["small_pair"]
    cache = {"mp4_pair": 0, "small_pair": 0, "duration": 0, "formats": []}
    # Probe with the most recently working client set first (speed
    # pass: the fixed tv/android_vr probe hit bot-check at
    # acceptance while another combo worked seconds later).
    # Quality pass (2026-12-05): some combos (tv/android_vr,
    # web_safari/android, mweb) return ONLY itag18 (360p) for
    # Shorts while visionos returns the full ladder incl.
    # 720x1280 — a "successful" but format-starved extraction
    # silently broke the 720 floor. Probe sets now try visionos
    # early and keep going while the result is starved (max
    # 720-class height < 720), keeping the richest result.
    _probe_sets = []
    if _LAST_WORKING_CLIENTS:
        _probe_sets.append(list(_LAST_WORKING_CLIENTS))
    for _cand in (["visionos", "android_vr"], ["tv", "android_vr"]):
        if _cand not in _probe_sets:
            _probe_sets.append(_cand)
    _best_cache = None
    _best_class_h = -1
    _best_spec = None

    def _probe_one(_spec):
        _pset, _use_proxy = _spec
        options = _media_options(Path(directory))
        options.update(_js_runtime_options())
        options["skip_download"] = True
        options["socket_timeout"] = 6
        options["retries"] = 0
        # No extractor retry inside a probe: the race itself is
        # the redundancy, and a retry doubles a hanging
        # client's cost (نور 2026-12-12: ~42s probe stage).
        options["extractor_retries"] = 0
        options["format"] = FORMAT_720
        # Extraction-only cuts (2026-12-12 profile): the override
        # used to drop _media_options' player_skip, so every probe
        # fetched the full watch webpage (locally 12.6s vs 1.4s to
        # the same failure) plus a per-client ytcfg config fetch.
        # skip dash/hls: the pair picker only uses plain-https
        # formats, manifest fetch/parse is pure cost here.
        _ea = {"player_client": _pset,
               "fetch_pot": ["never"],
               "player_skip": ["webpage"],
               "skip": ["dash", "hls"]}
        _vd = _visitor_data(proxy)
        if _vd:
            _ea["visitor_data"] = [_vd]
        options["extractor_args"] = {"youtube": _ea}
        # Persistent yt-dlp cache (player JS for n-sig solving)
        # beside the downloads so repeat extractions skip the
        # player download; small, janitor-safe.
        options["cachedir"] = str(Path(directory) / ".ytdlp-cache")
        if _use_proxy and proxy:
            options["proxy"] = proxy
        _pt0 = time.monotonic()
        with YoutubeDL(options) as ydl:
            info = ydl.extract_info(url, download=False)
        print(f"[disk] probe extract clients={_pset} "
              f"proxy={_use_proxy} took={time.monotonic() - _pt0:.1f}s",
              flush=True)
        fmts = info.get("requested_formats") or []
        if not fmts and info.get("format_id"):
            fmts = [info]
        mp4_first = sum(_fmt_size(f, int(info.get("duration") or 0))
                        for f in fmts)
        all_fmts = info.get("formats") or []
        _v, _a, smallest = _pick_pair(
            all_fmts, prefer="small",
            duration=int(info.get("duration") or 0))
        _vf = _v
        _cache = {"mp4_pair": mp4_first, "small_pair": smallest,
                  "duration": int(info.get("duration") or 0),
                  "formats": all_fmts, "id": info.get("id") or "",
                  "width": int(info.get("width") or
                               (_vf or {}).get("width") or 0),
                  "height": int(info.get("height") or
                                (_vf or {}).get("height") or 0),
                  "title": info.get("title") or "",
                  "thumbnail": info.get("thumbnail") or ""}
        _max_class_h = max(
            (_class_height(f) for f in all_fmts
             if f.get("vcodec") not in (None, "none")), default=0)
        print(f"[disk] probe: mp4_pair={mp4_first // (1024 * 1024)}MB "
              f"smallest720_pair={smallest // (1024 * 1024)}MB "
              f"duration={_cache['duration']}s clients={_pset} "
              f"max_class_h={_max_class_h}", flush=True)
        return _cache, _max_class_h, smallest

    # Staggered probe (نور 2026-12-12: first-time Short probe
    # stage ~24s, repeat 6.1s from cache; WARP size-probe fails
    # consistently, direct wins). Launching 2 extractors at once
    # on 0.5 vCore makes both node n-sig solvers thrash. Instead:
    # best spec alone first (last-working set+egress), next spec
    # only on failure/starved or after a 7s head start with no
    # rich result; max 2 concurrent. Bot-checked specs are
    # skipped via the 10-min negative cache.
    from concurrent.futures import ThreadPoolExecutor as _TPE3
    from concurrent.futures import wait as _cf_wait
    from concurrent.futures import FIRST_COMPLETED as _FC
    _probe_specs = []
    # Single-client specs lead (2026-12-12): yt-dlp queries EVERY
    # listed client sequentially within one extraction, so a
    # 2-client combo pays 2 player-API calls + 2 n-sig solves even
    # when the first client already returned the full ladder.
    # visionos alone returns the full ladder incl. 720x1280
    # (quality pass 2026-12-05); combos stay as later specs.
    if _LAST_WORKING_SPEC and len(_LAST_WORKING_SPEC[0]) == 1:
        _probe_specs.append((list(_LAST_WORKING_SPEC[0]),
                             bool(_LAST_WORKING_SPEC[1])))
    if proxy:
        _probe_specs.append((["visionos"], False))
        _probe_specs.append((["tv"], False))
        _probe_specs.append((["visionos", "android_vr"], False))
        _probe_specs.append((["tv", "android_vr"], False))
    if _LAST_WORKING_SPEC:
        _probe_specs.append((list(_LAST_WORKING_SPEC[0]),
                             bool(_LAST_WORKING_SPEC[1])))
    for _ps in _probe_sets:
        _probe_specs.append((_ps, True))
    _seen_specs = set()
    _deduped_specs = []
    for _sp in _probe_specs:
        _k = (tuple(_sp[0]), _sp[1])
        if _k not in _seen_specs:
            _seen_specs.add(_k)
            _deduped_specs.append(_sp)
    # Recently-working routes lead, recently-failing sink; the
    # sort is stable so egress diversity order survives ties.
    # Within a rank, fewer clients first: a proven combo must not
    # outrank its own single-client variant (half the extraction).
    # A single client from the last-working combo on the same
    # egress inherits the combo's proven rank.
    def _spec_rank(_sp):
        _r = _route_rank(_sp[0], _sp[1] and proxy)
        if (len(_sp[0]) == 1 and _LAST_WORKING_SPEC
                and _sp[0][0] in _LAST_WORKING_SPEC[0]
                and bool(_sp[1]) == bool(_LAST_WORKING_SPEC[1])):
            _cr = _route_rank(list(_LAST_WORKING_SPEC[0]),
                              _sp[1] and proxy)
            if _cr < _r:
                _r = _cr
        return (_r, len(_sp[0]))

    _probe_specs = sorted(_deduped_specs, key=_spec_rank)
    _now = time.monotonic()
    _fresh_specs = [
        _sp for _sp in _probe_specs
        if _now - _PROBE_BOTCHECK.get(
            (tuple(_sp[0]), _sp[1]), 0) > _PROBE_BOTCHECK_TTL]
    if _fresh_specs:
        _probe_specs = _fresh_specs
    _rich = None
    _bot_checked = [0]
    # Direct Innertube race (نور 2026-12-12 >10s bar): starts
    # first, CPU-light; yt-dlp probe launches after a 2s
    # stagger if alt routes have not already produced a rich
    # (720-class) ladder. A slow/dead API route therefore
    # delays the yt-dlp path by at most the stagger.
    _innertube_fut = None
    _innertube_cache = None
    _innertube_class_h = -1
    _innertube_pool = None
    _alt_futs = []
    if _video_id:
        _innertube_pool = _TPE3(max_workers=2)
        _innertube_fut = _innertube_pool.submit(
            _innertube_probe, _video_id, proxy)
        _alt_futs.append(_innertube_pool.submit(
            _invidious_probe, _video_id))
        # FIRST_COMPLETED loop (2026-12-12): the old wait used
        # the default ALL_COMPLETED, so a rich innertube result
        # at 0.7s still waited for the doomed Invidious race
        # (up to the 2.5s stagger) before the merge could
        # start. Break the moment a rich ladder exists; the
        # stagger only bounds how long yt-dlp launch waits
        # when no alt route has produced one.
        _alt_deadline = time.monotonic() + _INNERTUBE_STAGGER_S
        while True:
            _wait_futs = ([_innertube_fut] if _innertube_fut
                          else []) + list(_alt_futs)
            if not _wait_futs:
                break
            _remain_alt = _alt_deadline - time.monotonic()
            if _remain_alt <= 0:
                break
            _done_it, _ = _cf_wait(
                _wait_futs, timeout=_remain_alt,
                return_when=_FC)
            if not _done_it:
                break
            for _af in list(_alt_futs):
                if _af in _done_it:
                    _alt_futs.remove(_af)
                    try:
                        _res_alt = _af.result()
                    except Exception:
                        _res_alt = None
                    if (_res_alt
                            and _res_alt[1] > _innertube_class_h):
                        (_innertube_cache,
                         _innertube_class_h) = _res_alt
            if _innertube_fut is not None and \
                    _innertube_fut in _done_it:
                try:
                    _res_it = _innertube_fut.result()
                except Exception:
                    _res_it = None
                _innertube_fut = None
                if (_res_it
                        and _res_it[1] > _innertube_class_h):
                    _innertube_cache, _innertube_class_h = _res_it
            if (_innertube_cache is not None
                    and _innertube_class_h >= 720
                    and (_innertube_cache.get("small_pair")
                         or _innertube_cache.get("mp4_pair"))):
                break
    if (_innertube_cache is not None
            and _innertube_class_h >= 720
            and (_innertube_cache.get("small_pair")
                 or _innertube_cache.get("mp4_pair"))):
        cache = _innertube_cache
        print("[youtube] innertube probe won race; yt-dlp "
              "probe skipped", flush=True)
        _nsolve_prewarm(cache, directory)
        _EXPECTED_SIZE_CACHE[url] = cache
        _EXPECTED_SIZE_CACHE.setdefault(
            "id:" + _video_id, cache)
        _probe_disk_put(directory, cache)
        if _DURATION_CB is not None and cache.get("duration"):
            try:
                _DURATION_CB(url, cache["duration"])
            except Exception:
                pass
        if _innertube_pool is not None:
            _innertube_pool.shutdown(wait=False)
        return cache["mp4_pair"], cache["small_pair"]
    _pool = _TPE3(max_workers=2)
    try:
        _pending = {}   # fut -> spec
        _next = 0
        _deadline = time.monotonic() + 30
        _head_start_until = None
        while True:
            # Launch while a slot is free and (first spec, or a
            # spec just failed/starved, or head start expired).
            while (_next < len(_probe_specs)
                   and len(_pending) < 2
                   and (_next == 0 or not _pending
                        or (_head_start_until is not None
                            and time.monotonic()
                            >= _head_start_until))):
                _sp = _probe_specs[_next]
                _next += 1
                _pending[_pool.submit(_probe_one, _sp)] = _sp
                if len(_pending) == 1:
                    _head_start_until = time.monotonic() + 7
            if not _pending:
                break
            _remain = _deadline - time.monotonic()
            if _remain <= 0:
                break
            _wait_s = _remain
            if (_next < len(_probe_specs) and len(_pending) < 2
                    and _head_start_until is not None):
                _wait_s = min(
                    _wait_s,
                    max(0.05, _head_start_until
                        - time.monotonic()))
            if _innertube_fut is not None or _alt_futs:
                _wait_s = min(_wait_s, 0.4)
            _done, _ = _cf_wait(list(_pending), timeout=_wait_s,
                                return_when=_FC)
            for _af in list(_alt_futs):
                if _af.done():
                    _alt_futs.remove(_af)
                    try:
                        _res_alt = _af.result()
                    except Exception:
                        _res_alt = None
                    if _res_alt and _res_alt[1] > _innertube_class_h:
                        (_innertube_cache,
                         _innertube_class_h) = _res_alt
            if (_innertube_fut is not None
                    and _innertube_fut.done()):
                try:
                    _res_it = _innertube_fut.result()
                except Exception:
                    _res_it = None
                _innertube_fut = None
                if _res_it and _res_it[1] > _innertube_class_h:
                    _innertube_cache, _innertube_class_h = _res_it
            if (_innertube_cache is not None
                    and _innertube_class_h >= 720
                    and (_innertube_cache.get("small_pair")
                         or _innertube_cache.get("mp4_pair"))):
                print("[youtube] alt-route probe won race "
                      "during yt-dlp probe", flush=True)
                break
            for _fut in _done:
                _pset, _use_proxy = _pending.pop(_fut)
                _egress = bool(_use_proxy and proxy)
                try:
                    _cache, _max_class_h, smallest = _fut.result()
                except Exception as exc:
                    _route_record(_pset, _egress, False)
                    if "sign in to confirm" in str(exc).lower():
                        _bot_checked[0] += 1
                        _PROBE_BOTCHECK[
                            (tuple(_pset), _use_proxy)] = \
                            time.monotonic()
                    print(f"[disk] probe failed clients={_pset} "
                          f"proxy={_use_proxy} "
                          f"(size unknown): {str(exc)[:120]}",
                          flush=True)
                    continue
                if _max_class_h > _best_class_h:
                    _best_class_h = _max_class_h
                    _best_cache = _cache
                    _best_pset = _pset
                    _best_spec = (_pset, _use_proxy)
                if smallest or _max_class_h >= 720:
                    _rich = (_cache, _pset, _use_proxy)
                    break
                _route_record(_pset, _egress, False)
                print(f"[disk] probe starved clients={_pset} "
                      f"(max_class_h={_max_class_h})", flush=True)
            if _rich is not None:
                break
    finally:
        # NEVER wait for losing extractors: pool
        # shutdown(wait=True) blocked until every loser
        # finished — the ~42s probe stage on a 10s Short
        # (نور 2026-12-12). Losers die on their own socket
        # timeouts in the background.
        try:
            _pool.shutdown(wait=False, cancel_futures=True)
        except TypeError:
            _pool.shutdown(wait=False)
        if _innertube_pool is not None:
            _innertube_pool.shutdown(wait=False)
    if (_rich is None and _innertube_cache is not None
            and _innertube_class_h >= 720
            and (_innertube_cache.get("small_pair")
                 or _innertube_cache.get("mp4_pair"))):
        cache = _innertube_cache
    elif _rich is not None:
        cache, _best_pset, _best_proxy = _rich
        _route_record(_best_pset, bool(_best_proxy and proxy),
                      True)
        globals()["_LAST_WORKING_CLIENTS"] = list(_best_pset)
        globals()["_LAST_WORKING_SPEC"] = (
            tuple(_best_pset), bool(_best_proxy))
    elif _best_cache is not None:
        # Starved winner (720 floor at risk): one sequential
        # retry with the visionos set before accepting it
        # (2026-12-11: race timeout accepted a 360p starved
        # probe and the download fell to itag18).
        if _best_class_h < 720:
            # Bot-checked WARP egress: rotate once for a fresh
            # IP, then retry visionos on the new egress.
            _rotated = False
            if _bot_checked[0] and _rotate_warp is not None:
                try:
                    print("[disk] probe bot-checked; rotating "
                          "WARP", flush=True)
                    _rotate_warp()
                    _rotated = True
                    # Fresh WARP IP: proxy-egress bot-checks no
                    # longer apply.
                    for _k in [k for k in _PROBE_BOTCHECK
                               if k[1]]:
                        del _PROBE_BOTCHECK[_k]
                except Exception as _re:
                    print(f"[disk] WARP rotate failed: "
                          f"{str(_re)[:100]}", flush=True)
            # Retry on the egress that is not bot-checked:
            # fresh WARP after rotation, else direct.
            _retry_proxy = _rotated or not proxy
            try:
                _c2, _h2, _s2 = _probe_one(
                    (["visionos", "android_vr"], _retry_proxy))
                if _h2 > _best_class_h:
                    _best_cache, _best_class_h = _c2, _h2
                    _best_pset = ["visionos", "android_vr"]
                    _best_spec = (_best_pset, _retry_proxy)
            except Exception as _e2:
                print(f"[disk] probe starved-retry failed: "
                      f"{str(_e2)[:100]}", flush=True)
        cache = _best_cache
        globals()["_LAST_WORKING_SPEC"] = (
            tuple(_best_spec[0]), bool(_best_spec[1]))
        globals()["_LAST_WORKING_CLIENTS"] = list(_best_pset)
    elif _bot_checked[0] and _rotate_warp is not None and proxy:
        # Bot-check on every direct spec and nothing usable:
        # rotate WARP for a fresh IP and re-probe once via the
        # new egress (innertube first, then one yt-dlp spec).
        # Bounded: rotation + ~4s innertube + one extraction.
        try:
            print("[disk] probe bot-checked everywhere; "
                  "rotating WARP for re-probe", flush=True)
            _rotate_warp()
            for _k in [k for k in _PROBE_BOTCHECK if k[1]]:
                del _PROBE_BOTCHECK[_k]
            for _k in [k for k in _INNERTUBE_BOTCHECK if k[1]]:
                del _INNERTUBE_BOTCHECK[_k]
            _res_rot = _innertube_probe(_video_id, proxy) \
                if _video_id else None
            if _res_rot and _res_rot[1] >= 720:
                cache = _res_rot[0]
            else:
                _c2, _h2, _s2 = _probe_one(
                    (["visionos", "android_vr"], True))
                cache = _c2
                globals()["_LAST_WORKING_SPEC"] = (
                    ("visionos", "android_vr"), True)
                globals()["_LAST_WORKING_CLIENTS"] = [
                    "visionos", "android_vr"]
        except Exception as _e3:
            print(f"[disk] rotation re-probe failed: "
                  f"{str(_e3)[:100]}", flush=True)
            if _innertube_cache is not None:
                cache = _innertube_cache
    elif _innertube_cache is not None:
        # yt-dlp produced nothing; a starved innertube ladder
        # (source genuinely <720, or API-side starvation) is
        # still better than no formats at all.
        cache = _innertube_cache
    _EXPECTED_SIZE_CACHE[url] = cache
    _probe_disk_put(directory, cache)
    _nsolve_prewarm(cache, directory)
    if cache.get("id"):
        _EXPECTED_SIZE_CACHE.setdefault(
            "id:" + cache["id"], cache)
    if _DURATION_CB is not None and cache.get("duration"):
        try:
            _DURATION_CB(url, cache["duration"])
        except Exception:
            pass
    return cache["mp4_pair"], cache["small_pair"]


def yt_probe_meta(url):
    """Duration/dims/title/thumb from the probe cache so the send
    path skips ffprobe entirely (نور 2026-12-12: 24.5s meta probe
    on a 3MB Short because cookiefree info carried no dims)."""
    c = _EXPECTED_SIZE_CACHE.get(url)
    if not c:
        import re as _re
        _m = _re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})",
                        url or "")
        if _m:
            c = _EXPECTED_SIZE_CACHE.get("id:" + _m.group(1))
    if not c:
        return {}
    return {k: c.get(k) for k in
            ("duration", "width", "height", "title", "thumbnail")}


def _direct_format_url(f):
    """A directly-fetchable media URL for a yt-dlp format, or None
    for manifest-based formats (DASH/HLS) ffmpeg cannot stream-copy
    from a bare URL the same way."""
    u = f.get("url") or ""
    proto = str(f.get("protocol") or "")
    if not u.startswith("http"):
        return None
    if proto in ("m3u8", "m3u8_native", "http_dash_segments", "dash"):
        return None
    if f.get("manifest_url") and proto not in ("https", "http"):
        return None
    return u


def _pair_urls(v, a):
    vu = _direct_format_url(v) if v else None
    au = _direct_format_url(a) if a else None
    if vu and au:
        return [vu, au]
    return None


def _pair_ext(v, a) -> str:
    """Output container for a stream-copied pair: webm for
    vp9/av1+opus (mp4 stream-copy of opus is unreliable), else mp4."""
    vc = str((v or {}).get("vcodec") or "")
    ac = str((a or {}).get("acodec") or "")
    if vc.startswith(("vp9", "vp09", "av01")) or ac.startswith("opus"):
        return "webm"
    return "mp4"


def _file_merge_pair(video_url, audio_url, out_path, *,
                     http_proxy=None, tag="file-merge",
                     directory=None, cancel=None, workers=24,
                     video_size=0, audio_size=0) -> str:
    """Small-pair merge (نور 2026-12-11): download both streams
    with parallel ranges concurrently, then ffmpeg copy-merge
    file->file. The FIFO pipe merge serializes audio first and
    its in-order writer stalls behind the slowest range;
    googlevideo throttling made a 4MB Short take 46s."""
    import subprocess
    out_path = str(out_path)
    directory = str(directory or os.path.dirname(out_path) or ".")
    _vp = out_path + ".vpart"
    _ap = out_path + ".apart"
    _part = out_path + ".part"
    for _p in (_vp, _ap, _part):
        register_active(_p)
    try:
        # PROCESSING_SEM guards only the ffmpeg step below, NOT
        # the downloads (2026-12-12): wrapping the whole merge
        # serialized the egress race — a doomed WARP attempt held
        # the sem 15.1s failing its size probe while the working
        # direct attempt queued behind it. Downloads are network
        # work; only ffmpeg copy-merge is CPU/IO-heavy.
        _errs = {}

        def _dl(_u, _d, _t, _sz):
            try:
                _ranges_download(_u, _d, http_proxy=http_proxy,
                                 tag=_t, workers=workers,
                                 cancel=cancel, known_size=_sz)
            except Exception as _e:
                _errs[_t] = _e

        _tv = threading.Thread(
            target=_dl, args=(video_url, _vp, f"{tag} video",
                              video_size),
            daemon=True)
        _ta = threading.Thread(
            target=_dl, args=(audio_url, _ap, f"{tag} audio",
                              audio_size),
            daemon=True)
        _tv.start()
        _ta.start()
        _tv.join()
        _ta.join()
        if _errs:
            raise RuntimeError(
                f"{tag}: {list(_errs.values())[0]}")
        if cancel is not None and cancel.is_set():
            raise RuntimeError(f"{tag}: cancelled")
        _is_mp4 = out_path.lower().endswith(
            (".mp4", ".m4v", ".mov"))
        _cmd = [_ffmpeg_exe(), "-y", "-nostdin", "-i", _vp,
                "-i", _ap, "-c", "copy"]
        if _is_mp4:
            _cmd += ["-movflags", "+faststart"]
        _cmd += ["-f", "mp4" if _is_mp4 else "matroska", _part]
        with PROCESSING_SEM:
            _r = subprocess.run(_cmd, stdout=subprocess.DEVNULL,
                                stderr=subprocess.PIPE, text=True,
                                errors="replace", timeout=300)
        if _r.returncode != 0 or not os.path.exists(_part) \
                or os.path.getsize(_part) == 0:
            raise RuntimeError(
                f"{tag}: ffmpeg merge failed: "
                f"{(_r.stderr or '')[-200:]}")
        os.replace(_part, out_path)
        return out_path
    finally:
        for _p in (_vp, _ap, _part):
            unregister_active(_p)
            try:
                os.remove(_p)
            except OSError:
                pass


# Last egress that delivered a YT pair, keyed by whether
# extraction went through WARP (URLs bind to extraction egress,
# so the winner differs per extraction route). Preferred route
# gets a head start in the race; the other only starts if the
# preferred has not finished within the stagger — no doubled
# bandwidth/CPU on 0.5 vCore when the usual route works.
_YT_EGRESS_LAST = {}
_YT_EGRESS_LOCK = threading.Lock()
_YT_EGRESS_STAGGER_S = 3.0
# Egress labels whose googlevideo size-probe just failed (WARP
# fails consistently on Botkeep): don't burn race CPU/bandwidth
# re-trying them for 10 min; they still run if the preferred
# attempt fails.
_YT_EGRESS_NEG: dict = {}
_YT_EGRESS_NEG_TTL = 600


def _stream_merge_pair(url, directory, *, clients, proxy, pair,
                       max_bytes, tag, nsolve=False):
    """Streaming-merge a picked (v, a) pair. googlevideo URLs are
    bound to the extraction egress: try direct first, then via the
    WARP HTTP proxy when the extraction went through WARP. Returns
    [path]; raises RuntimeError on failure."""
    v, a, total = pair
    urls = _pair_urls(v, a)
    if not urls:
        raise RuntimeError("format URLs are manifest-based, cannot stream-merge")
    if nsolve:
        # Alt-route (innertube/invidious) URLs carry unsolved
        # `n` -> per-connection googlevideo throttling. Solve
        # once for the pair (budgeted, falls back unsolved).
        # yt-dlp-extracted URLs are already solved; re-solving
        # would corrupt them, hence the explicit flag.
        urls = _solve_n_urls(urls, directory,
                             video_id=_yt_video_id(url))
    vid = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url or "")
    name = (vid.group(1) if vid else "video") + "." + _pair_ext(v, a)
    out = str(Path(directory) / name)
    http_proxy = None
    if proxy and _warp_http_proxy is not None:
        try:
            http_proxy = _warp_http_proxy()
        except Exception:
            http_proxy = None
    attempts = [(None, "direct")]
    if http_proxy:
        attempts.append((http_proxy, "warp-http-proxy"))
    # Speed pass (2026-12-05): googlevideo URLs are bound to the
    # extraction egress. When extraction went through WARP, the
    # direct attempt is doomed (403) — try the WARP HTTP proxy
    # first instead of burning an attempt on it.
    if proxy and http_proxy:
        attempts.reverse()
    # Last-working egress for this extraction route goes first
    # (2026-12-12: direct kept winning after WARP extraction
    # while the reversed order burned the stagger on WARP).
    with _YT_EGRESS_LOCK:
        _last_label = _YT_EGRESS_LAST.get(bool(proxy))
    if _last_label and len(attempts) > 1:
        attempts.sort(key=lambda _a: _a[1] != _last_label)
    last_exc = None
    # Pipe-ranges first (round 4): ranges speed at audio+output
    # peak. Plain streaming merge is single-connection and
    # throttled (~0.07MB/s measured) — it stays as the fallback
    # when the pipe peak does not fit or ranges are unsupported.
    _alen = _fmt_size(a, 0)
    _free_now = disk_free_bytes(directory)
    _need_pipe = _needed_pipe_bytes(total, _alen) if total else 0
    _pipe_ok = (not total) or _free_now >= _need_pipe
    print(f"[disk] fit route=pipe pair={_mb(total)}MB "
          f"need={_mb(_need_pipe)}MB free={_mb(_free_now)}MB "
          f"ok={_pipe_ok}", flush=True)
    if _pipe_ok:
        # Race the egress attempts (نور 2026-12-11/12): sequential
        # warp-then-direct burned 15.1s on a doomed route. The
        # preferred (last-working) egress gets a 3s head start;
        # the other starts only if it has not finished, first
        # success wins, loser is cancelled and abandoned without
        # blocking (shutdown wait=False — the old `with` pool
        # waited for the loser even after a winner).
        _small = bool(total) and total <= 64 * 1024 * 1024

        def _attempt(_hp_label, _cancel=None, _workers=24):
            _hp, _label = _hp_label
            _out_i = out + f".{_label}"
            _t0 = time.monotonic()
            try:
                if _small:
                    _file_merge_pair(
                        urls[0], urls[1], _out_i, http_proxy=_hp,
                        tag=f"{tag} file via {_label}",
                        directory=directory, cancel=_cancel,
                        workers=_workers,
                        # Exact sizes only (innertube
                        # contentLength); approx would truncate.
                        video_size=int(v.get("filesize") or 0),
                        audio_size=int(a.get("filesize") or 0))
                else:
                    _ffmpeg_pipe_merge(
                        urls[0], urls[1], _out_i, http_proxy=_hp,
                        tag=f"{tag} pipe via {_label}",
                        max_bytes=max_bytes, directory=directory)
                print(f"[youtube] route=pipe-merge clients={clients} "
                      f"via={_label} elapsed={time.monotonic() - _t0:.1f}s ok",
                      flush=True)
                return _out_i
            except Exception as _exc:
                # Stamp the egress negative cache on probe failure
                # AND on connection-level range failure (known-size
                # downloads skip the probe, so a dead egress now
                # surfaces there). Throttling aborts ("too slow",
                # "deadline") do not stamp — the egress works.
                _es = str(_exc)
                if ("size probe failed" in _es
                        or "Connection" in _es
                        or "timed out" in _es
                        or "http 403" in _es):
                    with _YT_EGRESS_LOCK:
                        _YT_EGRESS_NEG[_label] = time.monotonic()
                print(f"[youtube] route=pipe-merge clients={clients} "
                      f"via={_label} elapsed={time.monotonic() - _t0:.1f}s "
                      f"failed: {str(_exc)[:140]}", flush=True)
                for _p in (_out_i, _out_i + ".part"):
                    try:
                        os.remove(_p)
                    except OSError:
                        pass
                raise

        def _won(_label, _path):
            with _YT_EGRESS_LOCK:
                _YT_EGRESS_LAST[bool(proxy)] = _label
            os.replace(_path, out)
            return [out]

        # Racing doubles disk peak; only race small pairs when
        # both outputs fit. Pipe pairs (>64MB) stay sequential
        # preferred-first: racing them doubles disk + the 16-chunk
        # RAM window on a 512MB host.
        _race = (_small and len(attempts) > 1
                 and _free_now >= 2 * _need_pipe + 30 * 1024 * 1024)
        if not _race:
            for _a in attempts:
                try:
                    return _won(_a[1], _attempt(_a))
                except Exception as exc:
                    last_exc = exc
                    if _is_enospc(exc):
                        raise RuntimeError(
                            f"pipe-merge failed: {exc}") from exc
        else:
            from concurrent.futures import (ThreadPoolExecutor as _TPE2,
                                            wait as _fwait,
                                            FIRST_COMPLETED as _FC)
            _pool = _TPE2(max_workers=len(attempts))
            _cancels = {}
            _futs = {}

            def _submit(_a, _w=12):
                _c = threading.Event()
                _cancels[_a[1]] = _c
                # Range workers per stream (2026-12-12):
                # googlevideo throttling is per-connection, so
                # parallelism is the bypass — threads mostly wait
                # on sockets, 0.5 vCore handles dozens. A lone
                # attempt (other egress neg-cached) gets 24; two
                # truly racing attempts get 12 each.
                _futs[_pool.submit(_attempt, _a, _c, _w)] = _a

            try:
                with _YT_EGRESS_LOCK:
                    _neg2 = (time.monotonic()
                             - _YT_EGRESS_NEG.get(attempts[1][1], 0)
                             < _YT_EGRESS_NEG_TTL)
                _submit(attempts[0], 24 if _neg2 else 12)
                _done, _pending = _fwait(
                    list(_futs),
                    timeout=(None if _neg2
                             else _YT_EGRESS_STAGGER_S),
                    return_when=_FC)
                if not _done and not _neg2:
                    _submit(attempts[1])
                while _futs:
                    _done, _pending = _fwait(
                        list(_futs), return_when=_FC)
                    for _fut in _done:
                        _a = _futs.pop(_fut)
                        try:
                            _path = _fut.result()
                        except Exception as _exc:
                            last_exc = _exc
                            if _is_enospc(_exc):
                                raise RuntimeError(
                                    f"pipe-merge failed: {_exc}"
                                ) from _exc
                            if not _futs and len(_cancels) == 1:
                                # Preferred failed inside the
                                # stagger: start the other now,
                                # alone at full workers.
                                _submit(attempts[1], 24)
                            continue
                        # Winner: cancel + abandon losers, clean
                        # their outputs when they actually stop.
                        for _lf, _la in list(_futs.items()):
                            _cancels[_la[1]].set()

                            def _cleanup(_lf=_lf, _la=_la):
                                try:
                                    _lp = _lf.result()
                                    os.remove(_lp)
                                except Exception:
                                    pass
                                for _p in (out + f".{_la[1]}",
                                           out + f".{_la[1]}.part",
                                           out + f".{_la[1]}.vpart",
                                           out + f".{_la[1]}.apart"):
                                    try:
                                        os.remove(_p)
                                    except OSError:
                                        pass

                            threading.Thread(
                                target=_cleanup, daemon=True).start()
                        return _won(_a[1], _path)
            finally:
                _pool.shutdown(wait=False, cancel_futures=True)
    for hp, label in attempts:
        t0 = time.monotonic()
        try:
            _ffmpeg_stream_merge(urls, out, http_proxy=hp,
                                 tag=f"{tag} via {label}",
                                 max_bytes=max_bytes, directory=directory)
            print(f"[youtube] route=stream-merge clients={clients} "
                  f"via={label} elapsed={time.monotonic() - t0:.1f}s ok",
                  flush=True)
            return [out]
        except Exception as exc:
            last_exc = exc
            print(f"[youtube] route=stream-merge clients={clients} "
                  f"via={label} elapsed={time.monotonic() - t0:.1f}s "
                  f"failed: {str(exc)[:140]}", flush=True)
    raise RuntimeError(f"stream-merge failed: {last_exc}")


def _clean_attempt_dir(path) -> None:
    try:
        shutil.rmtree(str(path), ignore_errors=True)
    except Exception:
        pass


def download_youtube(
    url: str,
    output_dir: str = "downloads",
    *,
    progress: Progress | None = None,
    format_id: str | None = None,
    max_attempts: int | None = None,
    pre_info: dict | None = None,
) -> list[str]:
    """Download a YouTube URL without cookies. Tries yt-dlp with
    cookieless player clients (visionos/android_vr etc., with a JS
    runtime for signature/PO-token deciphering), requesting separate
    video+audio streams merged with ffmpeg.
    Uses the same safe yt-dlp settings as _media_options (short %(id)s
    filenames, nocheckcertificate).
    max_attempts limits how many client sets are tried (fail fast: the
    audio-only attempt uses 2, the Innertube/direct passes are skipped
    then). The client set that worked last time is always tried first.
    Raises RuntimeError if every attempt fails."""
    _fn_t0 = time.monotonic()
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    hook = _progress_hook(progress)
    last_error: Exception | None = None

    # WARP egress (if up): route yt-dlp through the SOCKS5 proxy so
    # YouTube sees Cloudflare's IP instead of the host's flagged one.
    # Resolved once per download, not per client attempt.
    proxy = _ensure_warp() if _ensure_warp else None
    if proxy:
        print(f"[download] using WARP proxy for YouTube: {proxy}", flush=True)

    targets = _available_impersonate_targets()
    attempt_no = 0

    def _isolated_extract(options, tag):
        """Run one yt-dlp attempt in its own temp dir: files move to
        the output dir only on success; the dir is wiped in finally
        on every path (success, failure, timeout). Registered active
        so the janitor never touches it mid-flight."""
        _tdir = directory / f"attempt-{tag}-{int(time.time() * 1000) % 100000}"
        _tdir.mkdir(parents=True, exist_ok=True)
        register_active(_tdir)
        try:
            _opts = dict(options)
            _opts["outtmpl"] = str(_tdir / "%(id)s.%(ext)s")
            files = _extract_media(url, _opts)
            if not files:
                raise RuntimeError("no files were produced")
            moved = []
            for _f in files:
                _dst = directory / Path(_f).name
                try:
                    Path(_f).replace(_dst)
                except OSError:
                    shutil.move(_f, _dst)
                moved.append(str(_dst))
            return moved
        finally:
            _clean_attempt_dir(_tdir)
            unregister_active(_tdir)

    # IPv6 egress (if the host has it): YouTube's datacenter-IP block
    # is on the egress IP, and a v6 address lives in a different
    # reputation pool. One attempt over IPv6 before the IPv4
    # rotation. Self-gating: skipped entirely on IPv4-only hosts.
    # Skipped when a proxy is set (SOCKS to 127.0.0.1 is IPv4).
    if not proxy and _ipv6_available():
        options = _media_options(directory)
        options.update(_js_runtime_options())
        options["format"] = format_id or FORMAT_720
        options["source_address"] = "::"  # yt-dlp: bind to IPv6 (== --force-ipv6)
        options["extractor_args"] = {"youtube": {"player_client": ["visionos", "android_vr"], "fetch_pot": ["never"], "player_skip": ["webpage"]}}
        if hook:
            options["progress_hooks"] = [hook]
        try:
            files = _isolated_extract(options, "ipv6")
            if files:
                print("[youtube] IPv6 egress worked", flush=True)
                return files
        except Exception as exc:
            last_error = exc
            print(f"[youtube] IPv6 attempt failed: {exc}", flush=True)

    # Fail-fast support (2026-11-30): a doomed audio-only attempt used
    # to burn ~40s cycling through bot-checked clients before the video
    # fallback even started. max_attempts caps the sets tried here.
    # The last working client set goes first: repeat downloads usually
    # hit the same client, so this skips the failing ones instead of
    # re-paying for them on every tap.
    global _LAST_WORKING_CLIENTS
    _dl_t0 = time.monotonic()
    # Stage split (2026-12-12: download_s=12.0 vs probe-pair
    # took=8.8 — the gap sat before _dl_t0 in ensure_warp /
    # impersonate-target probing on the first job after a
    # restart). Log it whenever it is non-trivial.
    if _dl_t0 - _fn_t0 > 0.3:
        print(f"[youtube] pre-stage "
              f"{_dl_t0 - _fn_t0:.1f}s (warp+targets)",
              flush=True)
    client_sets = list(_COOKIELESS_CLIENTS)
    if _LAST_WORKING_CLIENTS is not None and _LAST_WORKING_CLIENTS in client_sets:
        client_sets.remove(_LAST_WORKING_CLIENTS)
        client_sets.insert(0, _LAST_WORKING_CLIENTS)
    # Speed pass (2026-12-05): order by route memory — combos that
    # just worked lead, combos that just failed (403 / format-not-
    # available) sink, instead of re-burning seconds on dead routes
    # every download.
    client_sets = _order_client_sets(client_sets, proxy)
    if max_attempts is not None:
        client_sets = client_sets[:max_attempts]
    def _race_attempt(spec):
        _clients, _proxy, _idx = spec
        _tdir = directory / f"race{_idx}_{int(time.time() * 1000) % 100000}"
        _tdir.mkdir(parents=True, exist_ok=True)
        register_active(_tdir)
        try:
            options = _media_options(_tdir)
            options.update(_js_runtime_options())
            options["format"] = format_id or FORMAT_720
            if _proxy:
                options["proxy"] = _proxy
            if _clients is not None:
                options["extractor_args"] = {"youtube": {"player_client": _clients, "fetch_pot": ["never"], "player_skip": ["webpage"]}}
            if targets:
                options["impersonate"] = targets[_idx % len(targets)]
            files = _extract_media(url, options)
            if not files:
                raise RuntimeError("no files were produced")
            moved = []
            for _f in files:
                _dst = directory / Path(_f).name
                try:
                    Path(_f).replace(_dst)
                except OSError:
                    import shutil as _sh
                    _sh.move(_f, _dst)
                moved.append(str(_dst))
            return moved, _clients
        finally:
            # The attempt cleans its OWN dir (round-3 fix: the
            # sequential loop used to clean a differently-named dir,
            # leaving the real partials behind — free stuck at 1MB).
            _clean_attempt_dir(_tdir)
            unregister_active(_tdir)

    # Disk-aware orchestration (2026-12-05): probe the expected size,
    # then race only when the disk can hold every racer's peak
    # (streams + merge). Large or disk-tight downloads run routes
    # sequentially, cleaning each attempt's partials before the next.
    #
    # Round 3, speed first (نور: "اهم حاجه السرعه"): large files get
    # ONE <=10s cookiefree probe (extraction only, from the probe
    # cache when it succeeded). Bot-check/403/no-URLs -> raise
    # immediately so main.py goes straight to the Invidious
    # streaming-merge route — no sequential client cycling (the
    # 239.9s burn). One retry max per route, short timeouts.
    _disk_log("before download", directory)
    # Speed pass (2026-12-05): when the caller already extracted
    # this video (card probe), seed the size cache from that info
    # and skip the probe extraction entirely — the probe used to
    # re-fetch the same player response (and could bot-check while
    # the card probe had just succeeded).
    if pre_info is not None and url not in _EXPECTED_SIZE_CACHE:
        try:
            _dur0 = int(pre_info.get("duration") or 0)
            _all0 = pre_info.get("formats") or []
            _v0, _a0, _small0 = _pick_pair(_all0, prefer="small",
                                           duration=_dur0)
            _vm0, _am0, _mp40 = _pick_pair(_all0, prefer="mp4",
                                           duration=_dur0)
            _EXPECTED_SIZE_CACHE[url] = {
                "mp4_pair": _mp40, "small_pair": _small0,
                "duration": _dur0, "formats": _all0,
                "id": pre_info.get("id") or "",
                "width": int(pre_info.get("width") or
                             (_vm0 or {}).get("width") or 0),
                "height": int(pre_info.get("height") or
                              (_vm0 or {}).get("height") or 0),
                "title": pre_info.get("title") or "",
                "thumbnail": pre_info.get("thumbnail") or ""}
            _route_record(["tv", "android_vr"], proxy, True)
            print(f"[disk] probe seeded from pre-info: "
                  f"mp4_pair={_mp40 // (1024 * 1024)}MB "
                  f"smallest720_pair={_small0 // (1024 * 1024)}MB "
                  f"duration={_dur0}s", flush=True)
            # Starved seed (card probe clients returned itag18
            # only): drop it so the real probe (visionos-first)
            # can find the 720-class ladder.
            _seed_class_h = max(
                (_class_height(f) for f in _all0
                 if f.get("vcodec") not in (None, "none")), default=0)
            if _all0 and not _small0 and _seed_class_h < 720:
                print(f"[disk] pre-info seed starved "
                      f"(max_class_h={_seed_class_h}); real probe "
                      f"will run", flush=True)
                _EXPECTED_SIZE_CACHE.pop(url, None)
        except Exception as _seed_e:
            print(f"[disk] pre-info seed failed: {str(_seed_e)[:100]}",
                  flush=True)
    _t_probe0 = time.monotonic()
    _exp_mp4, _exp_small = _probe_expected_size(url, directory, proxy)
    print(f"[youtube] probe stage "
          f"{time.monotonic() - _t_probe0:.1f}s", flush=True)
    _probe = _EXPECTED_SIZE_CACHE.get(url) or {}
    _duration = int(_probe.get("duration") or 0)
    _free = _disk_free(directory)
    _expected = _exp_small or _exp_mp4
    _is_large = (
        _expected > _LARGE_DOWNLOAD_BYTES
        or (_expected == 0 and _duration >= 1200)
        or (_expected > 0 and _free < _needed_bytes(_expected))
    )
    # Speed pass (2026-12-05): small/medium videos download
    # straight from the probe's formats (pipe-ranges merge) —
    # ONE extraction total. The race orchestration below
    # re-extracts per attempt; for a 5MB Short that doubled the
    # latency نور felt. Any failure here falls through to the
    # race unchanged. Large videos keep their fail-fast block.
    if not _is_large and not format_id:
        _fmts0 = _probe.get("formats") or []
        if _fmts0:
            # mp4 pair first (existing preference); vp9 pair only
            # when the mp4 pair cannot fit the pipe peak.
            _v0 = _a0 = None
            _tot0 = 0
            _ok0 = False
            _free0 = _free
            for _prefer0 in ("mp4", "small"):
                _v0, _a0, _tot0 = _pick_pair(
                    _fmts0, max_height=720, prefer=_prefer0,
                    duration=_duration)
                if not (_v0 and _tot0):
                    continue
                _need0 = _needed_pipe_bytes(
                    _tot0, _fmt_size(_a0, _duration))
                _ok0, _free0 = admit(
                    directory, _need0, tag="yt probe-pair pipe",
                    safety_bytes=0)
                print(f"[disk] fit route=pipe pair={_mb(_tot0)}MB "
                      f"need={_mb(_need0)}MB free={_mb(_free0)}MB "
                      f"ok={_ok0} (probe-pair fast path)",
                      flush=True)
                if _ok0:
                    break
            if _v0 and _tot0 and _ok0 and breaker_allow("yt-stream-merge"):
                    _t_pp = time.monotonic()
                    try:
                        _files0 = _stream_merge_pair(
                            url, directory,
                            clients=["tv", "android_vr"],
                            proxy=proxy, pair=(_v0, _a0, _tot0),
                            max_bytes=max(
                                0, _free0 - 30 * 1024 * 1024),
                            tag="yt probe-pair",
                            nsolve=bool(_probe.get("alt_route")))
                        breaker_success("yt-stream-merge")
                        _route_record(["tv", "android_vr"], proxy, True)
                        print(f"[youtube] probe-pair fast path "
                              f"took={time.monotonic() - _dl_t0:.1f}s "
                              f"(merge {time.monotonic() - _t_pp:.1f}s)",
                              flush=True)
                        _disk_log("after probe-pair", directory)
                        return _files0
                    except Exception as _pp_e:
                        breaker_fail("yt-stream-merge")
                        print(f"[youtube] probe-pair fast path "
                              f"failed ({str(_pp_e)[:120]}); "
                              f"race orchestration", flush=True)
                        if _is_enospc(_pp_e):
                            _free = recover_enospc(directory)
    if _is_large and not format_id:
        _t_probe = time.monotonic()
        _pair = None
        _fmts = _probe.get("formats") or []
        if _fmts:
            # Admission control: reserve the streaming-merge peak
            # (output only). Round 4: the reserve IS the route
            # requirement (pair + 30MB) — admit() must not stack
            # another 100MB safety on top (that double-count plus
            # the send-side 200MB rejected a 296MB pair at 452MB
            # free). Sizes may be bitrate estimates; the merge's
            # mid-download free-space abort guards estimation error.
            _sized_pair_seen = False
            for _max_h, _prefer in ((720, "small"), (720, "mp4"),
                                    (480, "small"), (360, "small")):
                _v, _a, _tot = _pick_pair(_fmts, max_height=_max_h,
                                          prefer=_prefer,
                                          duration=_duration)
                if not (_v and _tot):
                    continue
                _sized_pair_seen = True
                # Pipe-ranges merge is the speed route (ranges
                # speed, peak = audio + output); plain streaming
                # is the disk-tight fallback. Admit the pipe
                # requirement first, then the stream requirement.
                _alen = _fmt_size(_a, _duration)
                _need_pipe = _needed_pipe_bytes(_tot, _alen)
                _ok, _free = admit(directory, _need_pipe,
                                   tag=f"yt-large {_max_h}p pipe",
                                   safety_bytes=0)
                print(f"[disk] fit route=pipe pair={_mb(_tot)}MB "
                      f"need={_mb(_need_pipe)}MB free={_mb(_free)}MB "
                      f"ok={_ok}", flush=True)
                if not _ok:
                    _need = _needed_stream_bytes(_tot)
                    _ok, _free = admit(directory, _need,
                                       tag=f"yt-large {_max_h}p",
                                       safety_bytes=0)
                    print(f"[disk] fit route=stream pair={_mb(_tot)}MB "
                          f"need={_mb(_need)}MB free={_mb(_free)}MB "
                          f"ok={_ok}", flush=True)
                if _ok:
                    if _max_h < 720:
                        print(f"[admit] yt-large: disk-forced {_max_h}p "
                              f"pair ({_mb(_tot)}MB) — 720p cannot fit "
                              f"free={_mb(_free)}MB", flush=True)
                    _pair = (_v, _a, _tot)
                    _expected = _tot
                    break
            if _pair is None and not _sized_pair_seen:
                # No sized/estimable pair at all: guarded attempt
                # with an unsized pair (direct URLs exist). NOT
                # used when a sized pair existed but failed the
                # fit — that pair is known-oversize, not unknown.
                # Streaming merge aborts if free drops under 30MB
                # mid-download; the caller then janitors and
                # retries once.
                _v, _a, _tot = _pick_pair_unsized(_fmts)
                if _v is not None:
                    _free = _disk_free(directory)
                    print(f"[disk] fit route=stream pair=unknown "
                          f"need=guarded free={_mb(_free)}MB "
                          f"ok={_free >= 60 * 1024 * 1024}", flush=True)
                    if _free >= 60 * 1024 * 1024:
                        _pair = (_v, _a, 0)
                        _expected = 0
        if _pair is not None:
            print(f"[youtube] large fast-path: probe ok in "
                  f"{time.monotonic() - _t_probe:.1f}s pair="
                  f"{_mb(_expected)}MB free={_mb(_free)}MB "
                  f"streaming merge", flush=True)
            if not breaker_allow("yt-stream-merge"):
                print("[youtube] large fast-path: stream-merge route "
                      "circuit-open; failing fast to fallback", flush=True)
                raise RuntimeError(
                    "cookie-free YouTube download failed: stream-merge "
                    "route circuit-open")
            _merge_exc = None
            for _try in (1, 2):
                try:
                    _files = _stream_merge_pair(
                        url, directory, clients=["tv", "android_vr"],
                        proxy=proxy, pair=_pair,
                        max_bytes=max(0, _free - 30 * 1024 * 1024),
                        tag="yt stream-merge",
                        nsolve=bool(_probe.get("alt_route")))
                    _merge_exc = None
                    break
                except Exception as _exc:
                    _merge_exc = _exc
                    # Mid-download free-space abort: janitor +
                    # recovery, then ONE retry (round 4).
                    if _is_enospc(_exc) and _try == 1:
                        _free = recover_enospc(directory)
                        print(f"[youtube] large fast-path: ENOSPC "
                              f"abort, recovered free={_mb(_free)}MB; "
                              f"retrying stream-merge once",
                              flush=True)
                        continue
                    break
            if _merge_exc is None:
                breaker_success("yt-stream-merge")
                _LAST_WORKING_CLIENTS = ["tv", "android_vr"]
                _disk_log("after stream-merge", directory)
                return _files
            breaker_fail("yt-stream-merge")
            last_error = _merge_exc
            print(f"[youtube] large fast-path stream-merge failed "
                  f"after {time.monotonic() - _dl_t0:.1f}s: "
                  f"{str(_merge_exc)[:140]}; failing fast to fallback",
                  flush=True)
            raise RuntimeError(
                f"cookie-free YouTube download failed: {_merge_exc}"
            ) from _merge_exc
        # No usable pair from the probe (bot-check, manifest-only
        # formats, or nothing fits): fail fast. Cycling more client
        # sets is exactly what burned 239.9s in the retest.
        _why = ("probe extraction failed/bot-check" if not _fmts
                else "no streamable pair fits disk")
        print(f"[youtube] large fast-path: {_why} after "
              f"{time.monotonic() - _dl_t0:.1f}s; failing fast to "
              f"fallback", flush=True)
        raise RuntimeError(f"cookie-free YouTube download failed: {_why}")
    _expected = _exp_mp4
    if (_exp_small and _exp_mp4
            and _free < _needed_bytes(_exp_mp4)
            and _free >= _needed_bytes(_exp_small)
            and not format_id):
        print(f"[disk] mp4 pair ({_exp_mp4 // (1024 * 1024)}MB) too big "
              f"for free={_free // (1024 * 1024)}MB; using vp9/opus 720p "
              f"pair ({_exp_small // (1024 * 1024)}MB)", flush=True)
        format_id = ("bv*[height<=720][width<=1280][vcodec^=vp9]+ba[acodec^=opus]/"
                     "bv*[width<=720][height<=1280][vcodec^=vp9]+ba[acodec^=opus]/"
                     + FORMAT_720)
        _expected = _exp_small
    _race_specs = []
    for _i, _c in enumerate(client_sets[:2]):
        _race_specs.append((_c, proxy, _i))
    if proxy and client_sets:
        _race_specs.append((client_sets[0], None, 2))
    _race_ok = (
        _expected > 0
        and _expected <= _LARGE_DOWNLOAD_BYTES
        and _free >= _needed_bytes(_expected, parallel_routes=len(_race_specs))
    )
    if _expected > _LARGE_DOWNLOAD_BYTES:
        print(f"[disk] large download ({_expected // (1024 * 1024)}MB): "
              f"sequential routes, no race", flush=True)
    elif _expected > 0 and not _race_ok:
        print(f"[disk] tight disk (free={_free // (1024 * 1024)}MB, "
              f"race needs={_needed_bytes(_expected, parallel_routes=len(_race_specs)) // (1024 * 1024)}MB): "
              f"sequential routes", flush=True)
    elif _expected == 0:
        # Unknown size: race only with comfortable free space.
        _race_ok = _free >= 600 * 1024 * 1024
        print(f"[disk] size unknown; race={'yes' if _race_ok else 'no'} "
              f"(free={_free // (1024 * 1024)}MB)", flush=True)
    if _expected > 0 and _free < _needed_bytes(_expected):
        # Even one bv+ba route may not fit: fall back to a single
        # progressive stream (no merge peak) for every attempt.
        print(f"[disk] free={_free // (1024 * 1024)}MB < merge need="
              f"{_needed_bytes(_expected) // (1024 * 1024)}MB: "
              f"using progressive single-stream format", flush=True)
        format_id = format_id or FORMAT_720_PROG
    # Admission control (round 3): reserve the chosen route's peak.
    # Janitor runs inside admit() when short; downgrade the route
    # (race -> sequential -> progressive) rather than starting a
    # download that cannot fit.
    _reserve = (_needed_bytes(_expected, parallel_routes=len(_race_specs))
                if _race_ok else _needed_bytes(_expected))
    if format_id == FORMAT_720_PROG:
        _reserve = _needed_stream_bytes(_expected)
    if _expected == 0:
        _reserve = 150 * 1024 * 1024
    _ok, _free = admit(directory, _reserve, tag="yt")
    if not _ok and _race_ok:
        _race_ok = False
        _ok, _free = admit(directory, _needed_bytes(_expected),
                           tag="yt sequential")
    if not _ok and format_id != FORMAT_720_PROG and _expected > 0:
        format_id = FORMAT_720_PROG
        _ok, _free = admit(directory, _needed_stream_bytes(_expected),
                           tag="yt progressive")
    if not _ok:
        raise RuntimeError(
            f"cookie-free YouTube download failed: admission denied "
            f"(free={_mb(_free)}MB cannot fit reserve={_mb(_reserve)}MB)")
    def _spec_options(spec, tdir=None, skip=False):
        _clients, _proxy, _idx = spec
        options = _media_options(tdir or directory)
        options.update(_js_runtime_options())
        options["format"] = format_id or FORMAT_720
        if skip:
            options["skip_download"] = True
            options["socket_timeout"] = 15
            options["retries"] = 0
            options["extractor_retries"] = 1
        if _proxy:
            options["proxy"] = _proxy
        if _clients is not None:
            options["extractor_args"] = {"youtube": {"player_client": _clients, "fetch_pot": ["never"], "player_skip": ["webpage"]}}
        if targets:
            options["impersonate"] = targets[_idx % len(targets)]
        return options

    def _race_extract(spec):
        """Extraction only (no download) for one race spec."""
        options = _spec_options(spec, skip=True)
        with YoutubeDL(options) as ydl:
            return ydl.extract_info(url, download=False)

    def _info_class_h(info):
        return max((_class_height(f) for f in (info or {}).get("formats") or []
                    if f.get("vcodec") not in (None, "none")), default=0)

    def _race_attempt_from_info(spec, info):
        _clients, _proxy, _idx = spec
        _tdir = directory / f"race{_idx}_{int(time.time() * 1000) % 100000}"
        _tdir.mkdir(parents=True, exist_ok=True)
        register_active(_tdir)
        try:
            options = _spec_options(spec, tdir=_tdir)
            files = _extract_from_info(info, options)
            if not files:
                raise RuntimeError("no files were produced")
            moved = []
            for _f in files:
                _dst = directory / Path(_f).name
                try:
                    Path(_f).replace(_dst)
                except OSError:
                    import shutil as _sh
                    _sh.move(_f, _dst)
                moved.append(str(_dst))
            return moved, _clients
        finally:
            _clean_attempt_dir(_tdir)
            unregister_active(_tdir)

    if _race_ok and _race_specs:
        # Speed pass F3 (2026-12-05): race EXTRACTION only, then
        # download once from the winner. The old race downloaded
        # 2-3 full copies concurrently — losers burned uplink/CPU
        # on the 0.5-vCore host and the winner's quality was
        # nondeterministic (itag18 360p vs vp9 pair). Winner =
        # first extraction carrying a 720-class ladder; a starved
        # first success waits up to 6s for a richer one.
        from concurrent.futures import ThreadPoolExecutor as _TPE2, as_completed as _asc2
        _winner = None  # (spec, info)
        _first_ok = None
        _ex2 = _TPE2(max_workers=len(_race_specs))
        _futs2 = {_ex2.submit(_race_extract, _s): _s for _s in _race_specs}
        try:
            _deadline = None
            for _fut in _asc2(_futs2, timeout=60):
                _spec = _futs2[_fut]
                try:
                    _info = _fut.result()
                except Exception as _exc:
                    last_error = _exc
                    _route_record(_spec[0], _spec[1], False)
                    continue
                if not _info:
                    continue
                _ch = _info_class_h(_info)
                print(f"[youtube] extract-race clients={_spec[0]} "
                      f"max_class_h={_ch} took={time.monotonic() - _dl_t0:.1f}s",
                      flush=True)
                if _ch >= 720:
                    _winner = (_spec, _info)
                    break
                if _first_ok is None:
                    _first_ok = (_spec, _info)
                    _deadline = time.monotonic() + 6
                if _deadline and time.monotonic() > _deadline:
                    break
        except Exception as _rx_e:
            print(f"[youtube] extract-race failed: {str(_rx_e)[:120]}",
                  flush=True)
        finally:
            _ex2.shutdown(wait=False, cancel_futures=True)
        _winner = _winner or _first_ok
        if _winner is not None:
            _wspec, _winfo = _winner
            try:
                _files, _clients = _race_attempt_from_info(_wspec, _winfo)
                _LAST_WORKING_CLIENTS = _clients
                _route_record(_clients, _wspec[1], True)
                print(f"[youtube] extract-race winner clients={_clients} "
                      f"took={time.monotonic() - _dl_t0:.1f}s", flush=True)
                _disk_log("after extract-race win", directory)
                return _files
            except Exception as _we:
                last_error = _we
                _route_record(_wspec[0], _wspec[1], False)
                print(f"[youtube] extract-race winner download "
                      f"failed: {str(_we)[:140]}; download race",
                      flush=True)
        # Fallback: the original download race.
        from concurrent.futures import ThreadPoolExecutor as _TPE, as_completed as _asc
        _ex = _TPE(max_workers=len(_race_specs))
        _futs = {_ex.submit(_race_attempt, _s): _s for _s in _race_specs}
        _winner_dir = None
        try:
            for _fut in _asc(_futs):
                try:
                    _files, _clients = _fut.result()
                except Exception as _exc:
                    last_error = _exc
                    _route_record(_futs[_fut][0], _futs[_fut][1], False)
                    continue
                if _files:
                    _LAST_WORKING_CLIENTS = _clients
                    _route_record(_clients, _futs[_fut][1], True)
                    print(f"[youtube] race worked clients={_clients} took={time.monotonic() - _dl_t0:.1f}s", flush=True)
                    _disk_log("after race win", directory)
                    return _files
        finally:
            _ex.shutdown(wait=False, cancel_futures=True)
            # Immediately reclaim loser dirs: on a 1GB disk their
            # partials are the difference between success and ENOSPC.
            for _p in directory.glob("race*"):
                if _p.is_dir():
                    _clean_attempt_dir(_p)
    else:
        # Sequential: the first two client sets (the would-be racers)
        # run one at a time in isolated dirs. Each attempt cleans its
        # own dir (see _race_attempt); ENOSPC triggers full recovery
        # + top-consumer logging instead of blind retries.
        for _spec in _race_specs:
            _t_att = time.monotonic()
            try:
                # Cap each set at 35s (نور 2026-12-11): a
                # format-not-available set burned 71s in JS
                # challenge solving before failing.
                _box = {}

                def _att(_s=_spec):
                    try:
                        _box["r"] = _race_attempt(_s)
                    except Exception as _e:
                        _box["e"] = _e

                _th = threading.Thread(target=_att, daemon=True)
                _th.start()
                _th.join(timeout=35)
                if _th.is_alive():
                    raise RuntimeError(
                        "attempt exceeded 35s cap")
                if "e" in _box:
                    raise _box["e"]
                _files, _clients = _box["r"]
            except Exception as _exc:
                last_error = _exc
                _route_record(_spec[0], _spec[1], False)
                print(f"[youtube] route=sequential clients={_spec[0]} "
                      f"elapsed={time.monotonic() - _t_att:.1f}s failed: "
                      f"{str(_exc)[:160]}", flush=True)
                if _is_enospc(_exc):
                    _free = recover_enospc(directory)
                else:
                    _disk_log("after failed attempt cleanup", directory)
                continue
            if _files:
                _LAST_WORKING_CLIENTS = _clients
                _route_record(_clients, _spec[1], True)
                print(f"[youtube] sequential worked clients={_clients} took={time.monotonic() - _dl_t0:.1f}s", flush=True)
                _disk_log("after download", directory)
                return _files
    _enospc_seen = 0
    # F14 fast-fail: the probe extraction already failed on every
    # probe set (bot-check) — cycling more client sets for minutes
    # is the burn نور measured. Raise to the caller's fallback
    # (Invidious) instead.
    if not (_probe.get("formats")):
        print("[youtube] probe extraction failed on all sets; "
              "failing fast to fallback", flush=True)
        raise RuntimeError(
            f"cookie-free YouTube download failed: {last_error}")
    for clients in client_sets[2:]:
        if time.monotonic() - _dl_t0 > 120:
            print(f"[youtube] cookiefree budget 120s hit; failing fast",
                  flush=True)
            break
        _bname = f"yt-clients:{','.join(clients) if clients else 'default'}"
        if not breaker_allow(_bname):
            print(f"[youtube] route {_bname} circuit-open; skipping",
                  flush=True)
            continue
        options = _media_options(directory)
        options.update(_js_runtime_options())
        options["format"] = format_id or FORMAT_720
        if proxy:
            options["proxy"] = proxy
        if clients is not None:
            options["extractor_args"] = {"youtube": {"player_client": clients, "fetch_pot": ["never"], "player_skip": ["webpage"]}}
        if targets:
            options["impersonate"] = targets[attempt_no % len(targets)]
        attempt_no += 1
        if hook:
            options["progress_hooks"] = [hook]
        _t_att = time.monotonic()
        try:
            files = _isolated_extract(options, f"c{attempt_no}")
        except Exception as exc:
            breaker_fail(_bname)
            _route_record(clients, proxy, False)
            last_error = exc
            print(f"[youtube] route=client-cycle clients={clients} "
                  f"elapsed={time.monotonic() - _t_att:.1f}s failed: "
                  f"{str(exc)[:140]}", flush=True)
            if _is_enospc(exc):
                _enospc_seen += 1
                _free = recover_enospc(directory)
                if _enospc_seen >= 2:
                    print("[disk] second ENOSPC: giving up to fallback",
                          flush=True)
                    break
                format_id = FORMAT_720_PROG
                print("[disk] ENOSPC: switching remaining attempts to "
                      "progressive single-stream", flush=True)
            if ("requested format is not available" in str(exc).lower()
                    and format_id == FORMAT_720_PROG):
                # The progressive format does not exist for this
                # video; cycling more clients with it is pure waste.
                print("[youtube] progressive format unavailable; "
                      "failing fast to fallback", flush=True)
                break
            continue
        if files:
            breaker_success(_bname)
            _route_record(clients, proxy, True)
            _LAST_WORKING_CLIENTS = clients
            print(f"[youtube] worked clients={clients} attempt={attempt_no}/{len(client_sets)} took={time.monotonic() - _dl_t0:.1f}s", flush=True)
            return files
        last_error = RuntimeError("no files were produced")

    if max_attempts is not None:
        raise RuntimeError(f"cookie-free YouTube download failed: {last_error}") from last_error

    # One more pass with an explicit Innertube host (the direct
    # youtubei.googleapis.com endpoint). Same clients + format cap as
    # the first attempt; a different innertube route from the default.
    options = _media_options(directory)
    options.update(_js_runtime_options())
    options["format"] = format_id or FORMAT_720
    if proxy:
        options["proxy"] = proxy
    options["extractor_args"] = {
        "youtube": {
            "player_client": ["visionos", "android_vr"],
            "fetch_pot": ["never"],
            "player_skip": ["webpage"],
            "innertube_host": "youtubei.googleapis.com",
        }
    }
    if targets:
        options["impersonate"] = targets[attempt_no % len(targets)]
    if hook:
        options["progress_hooks"] = [hook]
    try:
        files = _isolated_extract(options, "innertube")
        if files:
            _LAST_WORKING_CLIENTS = ["visionos", "android_vr"]
            print(f"[youtube] worked innertube-host took={time.monotonic() - _dl_t0:.1f}s", flush=True)
            return files
        last_error = RuntimeError("no files were produced")
    except Exception as exc:
        last_error = exc
        if _is_enospc(exc):
            recover_enospc(directory)

    # Last resort: direct egress, no WARP proxy. When WARP itself
    # hiccups (SOCKS5 failures in the log), the host's own IP may
    # still work — the battery proved it for regular videos.
    options = _media_options(directory)
    options.update(_js_runtime_options())
    options["format"] = format_id or FORMAT_720
    options["extractor_args"] = {"youtube": {"player_client": ["tv", "android_vr"], "fetch_pot": ["never"], "player_skip": ["webpage"]}}
    if hook:
        options["progress_hooks"] = [hook]
    try:
        files = _isolated_extract(options, "direct")
        if files:
            _LAST_WORKING_CLIENTS = ["tv", "android_vr"]
            print(f"[youtube] worked direct-egress (no proxy) took={time.monotonic() - _dl_t0:.1f}s", flush=True)
            return files
        last_error = RuntimeError("no files were produced")
    except Exception as exc:
        last_error = exc
        if _is_enospc(exc):
            recover_enospc(directory)

    raise RuntimeError(f"cookie-free YouTube download failed: {last_error}") from last_error


def download_media(
    url: str,
    output_dir: str = "downloads",
    *,
    vault: CookieVault | None = None,
    allow_cookie_fallback: bool = False,
    prefer_cookies: bool = False,
) -> tuple[list[str], str | None]:
    directory = Path(output_dir)
    directory.mkdir(parents=True, exist_ok=True)
    base = _media_options(directory)
    profiles: list[object] = []

    if vault is not None and (prefer_cookies or allow_cookie_fallback):
        try:
            profiles = list(vault.iter_available())
        except CookieError:
            pass

    attempts: list[object] = profiles + [None] if prefer_cookies else [None] + profiles

    last_error: Exception | None = None
    for entry in attempts:
        options = dict(base)
        try:
            if entry is None:
                files = _extract_media(url, options)
            else:
                with vault.cookie_file(entry.name) as cookie_path:
                    options["cookiefile"] = str(cookie_path)
                    files = _extract_media(url, options)
                vault.mark_success(entry.name)
            if files:
                return files, None if entry is None else entry.name
            last_error = RuntimeError("no media files were produced")
        except Exception as exc:
            last_error = exc
            if entry is not None:
                vault.mark_failure(entry.name)

    # TikTok login wall: TikTok demands a login from flagged egress
    # IPs even for public videos. Retry through the WARP egress (a
    # different IP), then WARP + alternate API hostname + browser
    # impersonation, then the alternate route direct.
    if "tiktok.com" in url and last_error is not None and _is_login_wall(last_error):
        proxy = _ensure_warp() if _ensure_warp else None
        targets = _available_impersonate_targets()
        routes = []
        if proxy:
            routes.append({"proxy": proxy})
        for host in ("api22-normal-c-alisg.tiktokv.com",
                     "api16-normal-c-useast2a.tiktokv.com",
                     "api31-normal-useast1a.tiktokv.com"):
            alt = {"extractor_args": {**base.get("extractor_args", {}),
                                      "tiktok": {"api_hostname": [host]}}}
            if targets:
                alt["impersonate"] = targets[0]
            if proxy:
                routes.append({"proxy": proxy, **alt})
            routes.append(dict(alt))
        for route in routes:
            options = dict(base)
            options.update(route)
            try:
                files = _extract_media(url, options)
                if files:
                    return files, None
            except Exception as exc:
                last_error = exc
                if not _is_login_wall(exc) and "impersonat" not in str(exc).lower():
                    break
        # Last resort: the tikwm resolver (resolves from its own
        # side, so the egress-IP wall does not apply).
        try:
            files, _info = download_tiktok_resolver(url, directory)
            if files:
                return files, None
        except Exception as exc:
            last_error = exc

    raise RuntimeError(f"media download failed: {last_error}") from last_error


def download_torrent(url: str, output_dir: str = "downloads", timeout: int | None = None) -> list[str]:
    try:
        import libtorrent as lt
    except ImportError as exc:
        raise RuntimeError("torrent support requires libtorrent (pip install libtorrent==2.0.11)") from exc

    budget = float(timeout or os.environ.get("TORRENT_TIMEOUT", "300"))
    directory = Path(output_dir) / f"torrent-{int(time.time())}"
    directory.mkdir(parents=True, exist_ok=True)

    session = lt.session()
    session.listen_on(6881, 6891)
    session.start_dht()
    session.start_lsd()
    session.start_upnp()
    session.start_natpmp()
    for router, port in (("router.bittorrent.com", 6881), ("dht.transmissionbt.com", 6881)):
        session.add_dht_router(router, port)

    params = {
        "save_path": str(directory),
        "storage_mode": lt.storage_mode_t.storage_mode_sparse,
    }
    if normalize_url(url).startswith("magnet:"):
        handle = lt.add_magnet_uri(session, url, params)
    else:
        with _new_client(timeout=30.0) as client:
            response = client.get(normalize_url(url))
            response.raise_for_status()
        info = lt.torrent_info(lt.bdecode(response.content))
        handle = session.add_torrent({"ti": info, **params})

    deadline = time.monotonic() + budget
    while time.monotonic() < deadline:
        status = handle.status()
        if status.progress >= 1.0 or status.is_seeding:
            break
        session.pop_alerts()
        time.sleep(1)
    session.pause()

    return [
        str(path)
        for path in directory.rglob("*")
        if path.is_file() and path.stat().st_size > 0 and not path.name.endswith(".part")
    ]


def download(
    url: str,
    vault: CookieVault | None = None,
    output_dir: str = "downloads",
    *,
    connections: int = DEFAULT_CONNECTIONS,
    allow_cookie_fallback: bool = False,
    progress: Progress | None = None,
) -> DownloadResult:
    value = normalize_url(url)
    backend = classify(value)

    if backend == "direct":
        files = [str(download_direct(value, output_dir, connections, progress))]
        profile = None
    elif backend == "torrent":
        if not torrent_enabled():
            raise RuntimeError(
                "torrent downloads are disabled on this host "
                "(set TORRENT_ENABLED=1 to allow magnet/.torrent links)"
            )
        files = download_torrent(value, output_dir)
        profile = None
    else:
        files, profile = download_media(
            value,
            output_dir,
            vault=vault,
            allow_cookie_fallback=allow_cookie_fallback,
            prefer_cookies=vault is not None and needs_cookies(value),
        )

    if not files:
        raise RuntimeError("no files were downloaded")
    return DownloadResult(url=value, backend=backend, files=files, profile=profile)
