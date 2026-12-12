import os
import json
import shutil
import tempfile
import subprocess
import sys
import threading
import time
import re
import glob
import secrets

from flask import Flask, jsonify, request
import requests
import telebot

# DNS hardening (نور 2026-12-11: "كله بطيئ"): Botkeep egress
# DNS intermittently times out ("Resolving timed out after
# 8003 milliseconds" killed IG extraction), and every stage
# pays it. Cache getaddrinfo results for Python-side fetches
# and point the system resolver at fast public resolvers when
# writable (libcurl/curl_cffi reads resolv.conf).
try:
    import socket as _socket
    _DNS_CACHE = {}
    _DNS_LOCK = threading.Lock()
    _real_getaddrinfo = _socket.getaddrinfo

    def _cached_getaddrinfo(host, port, *a, **kw):
        _key = (host, port)
        _now = time.monotonic()
        with _DNS_LOCK:
            _hit = _DNS_CACHE.get(_key)
            if _hit and _now - _hit[0] < 300:
                return _hit[1]
        try:
            _res = _real_getaddrinfo(host, port, *a, **kw)
        except Exception:
            # DoH fallback (2026-12-11: UDP DNS on the egress
            # times out in bursts — "Resolving timed out" /
            # Errno -3 killed extraction). Resolve over HTTPS
            # to 1.1.1.1 by IP, bypassing UDP 53 entirely.
            _res = _doh_getaddrinfo(host, port)
            if not _res:
                raise
        with _DNS_LOCK:
            _DNS_CACHE[_key] = (_now, _res)
        return _res

    def _doh_getaddrinfo(host, port):
        try:
            import urllib.request as _ur
            import json as _json
            _req = _ur.Request(
                f"https://1.1.1.1/dns-query?name={host}&type=A",
                headers={"Accept": "application/dns-json"})
            with _ur.urlopen(_req, timeout=5) as _r:
                _d = _json.loads(_r.read())
            _out = []
            for _ans in _d.get("Answer") or []:
                if _ans.get("type") == 1 and _ans.get("data"):
                    _out.append((_socket.AF_INET,
                                 _socket.SOCK_STREAM, 6, "",
                                 (_ans["data"], port or 443)))
            return _out or None
        except Exception:
            return None

    _socket.getaddrinfo = _cached_getaddrinfo
    _DNS_STATUS = "cache-on"
    try:
        with open("/etc/resolv.conf", "r") as _rf:
            _rc = _rf.read()
        if "1.1.1.1" not in _rc:
            with open("/etc/resolv.conf", "w") as _rf:
                _rf.write("nameserver 1.1.1.1\n"
                          "nameserver 8.8.8.8\n"
                          "options timeout:2 attempts:2\n")
            _DNS_STATUS += " resolv=1.1.1.1"
        else:
            _DNS_STATUS += " resolv=already-fast"
    except Exception as _de:
        _DNS_STATUS += f" resolv=readonly({str(_de)[:40]})"
    globals()["_DNS_STATUS"] = _DNS_STATUS
except Exception as _de:
    globals()["_DNS_STATUS"] = f"failed({str(_de)[:60]})"
from yt_dlp import YoutubeDL

# OpenCode's universal downloader (direct files + torrents + media).
# Imported defensively: if it ever fails to load, the main catch-all
# handler below keeps working and /dl just reports unavailable.
try:
    from cookies_vault import CookieVault
    from downloader import FFMPEG_LOCATION as _FFMPEG_LOCATION
    from downloader import FORMAT_720 as _FORMAT_720
    from downloader import FORMAT_720_PROG as _FORMAT_720_PROG
    from downloader import classify as classify_url
    from downloader import download as download_any
    from downloader import download_youtube as download_youtube_cookiefree
    from downloader import set_duration_callback as _set_duration_cb
    from downloader import download_tiktok_resolver as _tiktok_resolver
    from downloader import download_instagram_photos as _ig_photos
    from downloader import download_instagram_resolver as _ig_resolver
    from downloader import torrent_enabled as _torrent_enabled
    from downloader import disk_free_bytes as _dl_disk_free
    from downloader import disk_report as _dl_disk_report
    from downloader import log_top_consumers as _dl_log_top
    from downloader import recover_enospc as _dl_recover_enospc
    from downloader import _ffmpeg_stream_merge as _dl_stream_merge
    from downloader import _ffmpeg_pipe_merge as _dl_pipe_merge
    from downloader import _needed_pipe_bytes as _dl_needed_pipe
    from downloader import register_active as _dl_register_active
    from downloader import unregister_active as _dl_unregister_active
    from downloader import is_active as _dl_is_active
    from downloader import set_janitor_hook as _dl_set_janitor_hook
    from downloader import _snapshot_files as _dl_snapshot_files
    from downloader import _clean_new_files as _dl_clean_new_files
    from downloader import breaker_allow as _dl_breaker_allow
    from downloader import breaker_success as _dl_breaker_success
    from downloader import breaker_fail as _dl_breaker_fail
    from downloader import PROCESSING_SEM as _dl_processing_sem
    from downloader import yt_probe_meta as _yt_probe_meta
    from downloader import prewarm_youtube as _dl_prewarm_yt
    _UNIVERSAL_DL = True
    _YT_COOKIEFREE = True
except Exception as _dl_err:
    print(f"Universal downloader unavailable: {_dl_err}", flush=True)
    CookieVault = None
    _FFMPEG_LOCATION = None
    _FORMAT_720 = ("bv*[height<=720][width<=1280][ext=mp4]+ba[ext=m4a]/"
                   "bv*[width<=720][height<=1280][ext=mp4]+ba[ext=m4a]/"
                   "bv*[height<=720][width<=1280]+ba/"
                   "bv*[width<=720][height<=1280]+ba/"
                   "b[height<=720][width<=1280]/"
                   "b[width<=720][height<=1280]/b")
    _FORMAT_720_PROG = ("b[height<=720][width<=1280]/"
                        "b[width<=720][height<=1280]/b")
    classify_url = None
    download_any = None
    download_youtube_cookiefree = None
    _tiktok_resolver = None
    _ig_photos = None
    _ig_resolver = None
    _torrent_enabled = lambda: True
    _dl_disk_free = None
    _dl_disk_report = None
    _dl_log_top = None
    _dl_recover_enospc = None
    _dl_stream_merge = None
    _dl_pipe_merge = None
    _dl_needed_pipe = lambda pair, alen: pair + alen + 30 * 1024 * 1024
    _dl_register_active = lambda p: None
    _dl_unregister_active = lambda p: None
    _dl_is_active = lambda p: False
    _dl_set_janitor_hook = lambda fn: None
    _dl_prewarm_yt = None
    _dl_snapshot_files = None
    _dl_clean_new_files = None
    _dl_breaker_allow = lambda name: True
    _dl_breaker_success = lambda name: None
    _dl_breaker_fail = lambda name: None
    _UNIVERSAL_DL = False
    _YT_COOKIEFREE = False

# Cloudflare WARP egress (optional): when the host's datacenter IP is
# blocked by YouTube / Instagram geo-blocks, downloads go through
# WARP's SOCKS5 proxy instead. Defensive import - if warp.py is
# missing or broken, downloads just use direct egress as before.
try:
    from warp import ensure_warp as _ensure_warp
    from warp import rotate_warp as _rotate_warp
except Exception:
    _ensure_warp = None
    _rotate_warp = None

# Browser impersonation for yt-dlp (curl_cffi): helps the TikTok
# webpage path pass bot detection from a datacenter IP. Guarded the
# same way as downloader.py: no module, no impersonation.
try:
    from yt_dlp.networking.impersonate import ImpersonateTarget as _ImpersonateTarget
except Exception:
    _ImpersonateTarget = None

BOT_TOKEN = os.environ.get("BOT_TOKEN")
if not BOT_TOKEN:
    raise RuntimeError("BOT_TOKEN environment variable is required")

bot = telebot.TeleBot(BOT_TOKEN, threaded=True, num_threads=16)


class _CrashGuard(telebot.ExceptionHandler):
    """One request's exception must never kill the process or other
    requests: log it and mark it handled."""

    def handle(self, exception):
        print(f"[crash-guard] handler exception contained: "
              f"{type(exception).__name__}: {str(exception)[:200]}",
              flush=True)
        return True


bot.exception_handler = _CrashGuard()

# --- Local Bot API server (نور, 2026-12-05) -------------------------------
# Optional self-hosted telegram-bot-api (--local) lifts the cloud 50MB
# upload / 20MB getFile limits (competitor bots send 270MB files this
# way). Strictly gated by env BOT_API_LOCAL=1; any failure falls back
# loudly to the cloud API with today's 50MB behavior. The binary is
# fetched at startup from base64 chunks committed in the repo
# (botapi-bin/chunks) and verified against pinned SHA-256 hashes.
# api_id/api_hash arrive via env TG_API_ID/TG_API_HASH and are passed
# to the server through its subprocess env, never argv.
_BOT_API_LOCAL = os.environ.get("BOT_API_LOCAL") == "1"
_BOT_API_BASE_DIR = os.path.dirname(os.path.abspath(__file__))
_BOT_API_BIN_DIR = os.path.join(_BOT_API_BASE_DIR, "botapi-bin")
_BOT_API_BIN = os.path.join(_BOT_API_BIN_DIR, "telegram-bot-api")
_BOT_API_DATA_DIR = os.path.join(_BOT_API_BASE_DIR, "botapi-data")
_BOT_API_MARKER = os.path.join(_BOT_API_DATA_DIR, ".migrated")
_BOT_API_PORT = 8081
_BOT_API_CHUNK_BASE = ("https://raw.githubusercontent.com/NOURos-cloud/"
                       "render-telegram-bot/main/botapi-bin/chunks")
_BOT_API_CHUNKS = 41
_BOT_API_GZIP_SHA256 = "647d42a773b8ca8e7ba699e71f2ad741116c1470d04d4a3f9c31196ebd6b021a"
_BOT_API_BIN_SHA256 = "9ed2154547b0c202ea7230920c1d4b96a9bd31599d880eacffe40b1c6f135100"
_bot_api_proc = None
_bot_api_ready = False


def _x_local_active():
    """True only when the local Bot API server is actually serving.
    This is THE authority for send caps: downloader.py mirrors it via
    the BOT_API_READY env flag set/cleared alongside _bot_api_ready."""
    return _BOT_API_LOCAL and _bot_api_ready


def _bot_api_set_ready(ready):
    global _bot_api_ready
    _bot_api_ready = bool(ready)
    if ready:
        os.environ["BOT_API_READY"] = "1"
    else:
        os.environ.pop("BOT_API_READY", None)


def _bot_api_mode_line():
    """One unambiguous startup line: mode + effective caps + free disk.
    Free disk is the TRUTHFUL number (quota - walked usage), not raw
    statvfs, which reported the host FS (54GB) on Botkeep."""
    free_mb = -1
    detail = ""
    try:
        if _dl_disk_report is not None:
            rep = _dl_disk_report(_BOT_API_BASE_DIR, force=True)
            free_mb = rep["effective_free"] // (1024 * 1024)
            qf = rep["quota_free"]
            detail = (f" walked={rep['walked'] // (1024 * 1024)}MB"
                      f"/{rep['quota'] // (1024 * 1024)}MB"
                      f" quota_free={qf // (1024 * 1024) if qf is not None else 'n/a'}MB"
                      f" statvfs={rep['statvfs_free'] // (1024 * 1024)}MB")
        else:
            free_mb = shutil.disk_usage(_BOT_API_BASE_DIR).free // (1024 * 1024)
    except Exception:
        free_mb = -1
    if _x_local_active():
        # Round 4: file:// sends need no temp copy (the local
        # server reads the file in place), so the send cap is
        # free + file_size − 30MB margin; the startup display
        # shows the file_size=0 basis. The 200MB safety survives
        # only on the multipart path (server temp copy), halved.
        cap_mb = min(2000, max(50, free_mb - 30))
        mp_mb = max(50, (free_mb - 200) // 2)
        return (f"[botapi] LOCAL MODE LIVE: server=127.0.0.1:{_BOT_API_PORT} "
                f"send_cap={cap_mb}MB multipart_cap={mp_mb}MB "
                f"free_disk={free_mb}MB{detail}")
    return (f"[botapi] CLOUD MODE: server=api.telegram.org send_cap=50MB "
            f"free_disk={free_mb}MB{detail} (BOT_API_LOCAL={'1' if _BOT_API_LOCAL else '0'})")


def _bot_api_sha256(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def _bot_api_prune_chunks():
    """Once the binary is verified in place, the 41 base64 chunks
    (~20MB) are dead weight on a 1GB quota: installation downloads
    them from GitHub raw, never from the local copies. Keep
    manifest.json. Returns bytes freed."""
    freed = 0
    chunks_dir = os.path.join(_BOT_API_BIN_DIR, "chunks")
    try:
        for name in os.listdir(chunks_dir):
            if name.startswith("part-") and name.endswith(".b64"):
                p = os.path.join(chunks_dir, name)
                try:
                    freed += os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    pass
    except OSError:
        pass
    if freed:
        print(f"[botapi] pruned binary chunks: freed {freed // 1048576}MB",
              flush=True)
    return freed


def _bot_api_ensure_binary():
    """Download + verify the telegram-bot-api binary if missing/stale."""
    try:
        if (os.path.exists(_BOT_API_BIN)
                and _bot_api_sha256(_BOT_API_BIN) == _BOT_API_BIN_SHA256):
            os.chmod(_BOT_API_BIN, 0o755)
            _bot_api_prune_chunks()
            return True
    except Exception:
        pass
    try:
        import base64
        import gzip as _gzip
        import hashlib
        import io
        os.makedirs(_BOT_API_BIN_DIR, exist_ok=True)
        print("[botapi] downloading telegram-bot-api binary chunks...", flush=True)
        b64_parts = []
        for i in range(_BOT_API_CHUNKS):
            r = requests.get(f"{_BOT_API_CHUNK_BASE}/part-{i:03d}.b64", timeout=120)
            r.raise_for_status()
            b64_parts.append(r.content)
        gz_bytes = base64.b64decode(b"".join(b64_parts))
        if hashlib.sha256(gz_bytes).hexdigest() != _BOT_API_GZIP_SHA256:
            print("[botapi] ERROR: gzip SHA256 mismatch, refusing binary", flush=True)
            return False
        tmp = _BOT_API_BIN + ".tmp"
        with _gzip.GzipFile(fileobj=io.BytesIO(gz_bytes)) as gz, open(tmp, "wb") as f:
            shutil.copyfileobj(gz, f, length=1024 * 1024)
        del gz_bytes, b64_parts
        if _bot_api_sha256(tmp) != _BOT_API_BIN_SHA256:
            print("[botapi] ERROR: binary SHA256 mismatch, refusing binary", flush=True)
            os.remove(tmp)
            return False
        os.chmod(tmp, 0o755)
        os.replace(tmp, _BOT_API_BIN)
        print("[botapi] binary verified and installed", flush=True)
        _bot_api_prune_chunks()
        return True
    except Exception as exc:
        print(f"[botapi] ERROR: binary download failed: {exc}", flush=True)
        return False


def _bot_api_start_server():
    """Spawn telegram-bot-api --local and wait for its port."""
    global _bot_api_proc
    api_id = os.environ.get("TG_API_ID", "").strip()
    api_hash = os.environ.get("TG_API_HASH", "").strip()
    if not api_id or not api_hash:
        print("[botapi] ERROR: TG_API_ID/TG_API_HASH env missing", flush=True)
        return False
    os.makedirs(os.path.join(_BOT_API_DATA_DIR, "tmp"), exist_ok=True)
    env = dict(os.environ)
    env["TELEGRAM_API_ID"] = api_id
    env["TELEGRAM_API_HASH"] = api_hash
    try:
        _bot_api_proc = subprocess.Popen(
            [_BOT_API_BIN, "--local", "--http-port", str(_BOT_API_PORT),
             "--dir", _BOT_API_DATA_DIR,
             "--temp-dir", os.path.join(_BOT_API_DATA_DIR, "tmp")],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except Exception as exc:
        print(f"[botapi] ERROR: cannot spawn server: {exc}", flush=True)
        return False
    import socket
    deadline = time.time() + 60
    while time.time() < deadline:
        if _bot_api_proc.poll() is not None:
            print(f"[botapi] ERROR: server exited early rc={_bot_api_proc.returncode}",
                  flush=True)
            return False
        try:
            with socket.create_connection(("127.0.0.1", _BOT_API_PORT), timeout=2):
                print("[botapi] local server listening on 8081", flush=True)
                return True
        except OSError:
            time.sleep(1)
    print("[botapi] ERROR: server did not listen within 60s", flush=True)
    return False


def _bot_api_cloud_logout():
    """One-time migration step: log the bot out of the cloud API.
    Returns True when the bot is (now or already) off the cloud."""
    try:
        r = requests.post(f"https://api.telegram.org/bot{BOT_TOKEN}/logOut", timeout=30)
        body = r.json()
        if body.get("ok"):
            print("[botapi] cloud logOut ok", flush=True)
            return True
        desc = str(body.get("description", "")).lower()
        if r.status_code == 401 or "local" in desc or "logged out" in desc:
            # Already migrated (e.g. marker lost in a redeploy sync).
            print(f"[botapi] cloud logOut: already off cloud ({desc[:80]})", flush=True)
            return True
        print(f"[botapi] cloud logOut refused: {desc[:120]}", flush=True)
        return False
    except Exception as exc:
        print(f"[botapi] cloud logOut failed: {exc}", flush=True)
        return False


def _bot_api_local_logout():
    try:
        r = requests.post(
            f"http://127.0.0.1:{_BOT_API_PORT}/bot{BOT_TOKEN}/logOut", timeout=30)
        ok = bool(r.json().get("ok"))
        print(f"[botapi] local logOut -> ok={ok}", flush=True)
        return ok
    except Exception as exc:
        print(f"[botapi] local logOut failed: {exc}", flush=True)
        return False


def _bot_api_stop_server():
    if _bot_api_proc is not None and _bot_api_proc.poll() is None:
        _bot_api_proc.terminate()
        try:
            _bot_api_proc.wait(timeout=5)
        except Exception:
            _bot_api_proc.kill()


def _bot_api_supervise():
    restarts = 0
    while True:
        time.sleep(10)
        if _bot_api_proc is None or _bot_api_proc.poll() is None:
            continue
        # Server died: local mode is NOT live until a restart succeeds.
        # Clear readiness immediately so send caps and downloader
        # filters stop assuming 127.0.0.1:8081 answers.
        _bot_api_set_ready(False)
        restarts += 1
        print(f"[botapi] ERROR: local server died (rc={_bot_api_proc.returncode}), "
              f"restart #{restarts}", flush=True)
        if _bot_api_start_server():
            _bot_api_set_ready(True)
            print(_bot_api_mode_line(), flush=True)
        else:
            print("[botapi] ERROR: restart failed; bot degraded until server returns",
                  flush=True)
            time.sleep(30)


def _bot_api_setup():
    """Startup gate for local mode. True only when local mode is live;
    every failure path leaves the bot on the cloud API (50MB)."""
    global _bot_api_ready
    migrated = os.path.exists(_BOT_API_MARKER)
    if not _BOT_API_LOCAL:
        if migrated:
            # Reverse migration: the bot is logged in on the local
            # server; log it out there so cloud polling works again.
            print("[botapi] BOT_API_LOCAL off but marker present; reversing migration",
                  flush=True)
            if _bot_api_ensure_binary() and _bot_api_start_server():
                if _bot_api_local_logout():
                    try:
                        os.remove(_BOT_API_MARKER)
                    except OSError:
                        pass
                _bot_api_stop_server()
            else:
                print("[botapi] ERROR: cannot reverse migration; cloud polling may fail",
                      flush=True)
        print(_bot_api_mode_line(), flush=True)
        return False
    if not _bot_api_ensure_binary():
        print("[botapi] FALLBACK: cloud API (50MB) — binary unavailable", flush=True)
        print(_bot_api_mode_line(), flush=True)
        return False
    if not _bot_api_start_server():
        print("[botapi] FALLBACK: cloud API (50MB) — server failed to start", flush=True)
        print(_bot_api_mode_line(), flush=True)
        return False
    if not migrated:
        if not _bot_api_cloud_logout():
            print("[botapi] FALLBACK: cloud API — migration logOut failed", flush=True)
            _bot_api_stop_server()
            print(_bot_api_mode_line(), flush=True)
        return False
        try:
            with open(_BOT_API_MARKER, "w") as f:
                f.write("migrated\n")
        except OSError as exc:
            print(f"[botapi] ERROR: cannot write migration marker: {exc}", flush=True)
            print(_bot_api_mode_line(), flush=True)
        return False
    import telebot.apihelper as _apihelper
    _apihelper.API_URL = "http://127.0.0.1:8081/bot{0}/{1}"
    _apihelper.FILE_URL = "http://127.0.0.1:8081/file/bot{0}/{1}"
    # Large uploads return only after the server finishes sending to
    # Telegram's DC; the 30s default would time out mid-upload.
    _apihelper.READ_TIMEOUT = 3600
    _apihelper.CONNECT_TIMEOUT = 30
    try:
        me = bot.get_me()
        print(f"[botapi] local getMe ok: @{me.username}", flush=True)
    except Exception as exc:
        # Bad api credentials / login failure: undo the migration so
        # the bot keeps working on the cloud API (next cloud poll
        # re-authenticates after the earlier logOut).
        print(f"[botapi] ERROR: local getMe failed: {exc}; reverting to cloud", flush=True)
        _apihelper.API_URL = None
        _apihelper.FILE_URL = None
        _apihelper.READ_TIMEOUT = 30
        _apihelper.CONNECT_TIMEOUT = 15
        try:
            os.remove(_BOT_API_MARKER)
        except OSError:
            pass
        _bot_api_stop_server()
        print(_bot_api_mode_line(), flush=True)
        return False
    _bot_api_set_ready(True)
    threading.Thread(target=_bot_api_supervise, daemon=True).start()
    print(_bot_api_mode_line(), flush=True)
    return True

# Bot username footer: every MEDIA caption the bot sends ends with
# the bot's username, so forwarded media keeps the bot's name
# attached. Plain text messages (wait notices, errors, replies,
# alerts) carry no footer. Additive wrapper: existing send calls
# are untouched.
_BOT_USERNAME_FOOTER = "@Dmanager_app"
_TRANSIENT_NOTICE_PREFIXES = ("جارٍ التحميل", "جارٍ تحميل يوتيوب", "بحمل الفيديو")


def _with_bot_username(text):
    if text is None:
        return _BOT_USERNAME_FOOTER
    text = str(text)
    if not text:
        return _BOT_USERNAME_FOOTER
    if text.endswith(_BOT_USERNAME_FOOTER):
        return text
    if text.startswith(_TRANSIENT_NOTICE_PREFIXES):
        return text
    return text + "\n" + _BOT_USERNAME_FOOTER


def _fmt_mmss(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return ""
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m:02d}:{s:02d}"


def _clean_title(title):
    # نور (2026-12-06): captions show the title only, no hashtag
    # spam ("خلي اي فيديو يتبعت بالعنوان بس منغير الهشتاجات").
    t = re.sub(r"#\S+", "", str(title or ""))
    t = re.sub(r"\s+", " ", t).strip(" |·-–—")
    return t.strip()


def _media_caption(title=None, artist=None, duration=None):
    # Caption style: title line, then artist • duration line. The bot
    # username footer is appended after by the send wrapper.
    lines = []
    title = _clean_title(title)
    if title:
        lines.append(f"🎬 {title[:950]}")
    dur = _fmt_mmss(duration)
    if artist and dur:
        lines.append(f"👤 {artist} · 🕐 {dur}")
    elif artist:
        lines.append(f"👤 {artist}")
    elif dur:
        lines.append(f"🕐 {dur}")
    return "\n".join(lines)


def _install_username_footer(bot_obj):
    def wrap_text(name, index):
        orig = getattr(bot_obj, name)

        def wrapped(*args, **kwargs):
            if "text" in kwargs:
                kwargs["text"] = _with_bot_username(kwargs["text"])
            elif len(args) > index:
                args = args[:index] + (_with_bot_username(args[index]),) + args[index + 1:]
            return orig(*args, **kwargs)

        setattr(bot_obj, name, wrapped)

    def wrap_caption(name):
        orig = getattr(bot_obj, name)

        def wrapped(*args, **kwargs):
            kwargs["caption"] = _with_bot_username(kwargs.get("caption"))
            return orig(*args, **kwargs)

        setattr(bot_obj, name, wrapped)

    def wrap_caption_arg(name):
        orig = getattr(bot_obj, name)

        def wrapped(*args, **kwargs):
            if "caption" in kwargs:
                kwargs["caption"] = _with_bot_username(kwargs["caption"])
            elif args:
                args = (_with_bot_username(args[0]),) + args[1:]
            return orig(*args, **kwargs)

        setattr(bot_obj, name, wrapped)

    # Media captions only: text messages (notices, errors, replies)
    # stay plain, with no username footer.
    wrap_caption_arg("edit_message_caption")
    for _name in ("send_video", "send_photo", "send_document", "send_audio", "send_voice"):
        wrap_caption(_name)


_install_username_footer(bot)

app = Flask(__name__)

# Log ring buffer (2026-12-11): Botkeep console WebSocket broke
# (node10 TLS), leaving diagnostics blind. Tee stdout into a
# bounded ring so /selftest/log can serve recent stage lines.
import collections as _collections
_LOG_RING = _collections.deque(maxlen=600)
_LOG_RING_LOCK = threading.Lock()


class _LogTee:
    def __init__(self, _real):
        self._real = _real
        self._buf = ""

    def write(self, _s):
        try:
            self._real.write(_s)
        except Exception:
            pass
        try:
            self._buf += _s
            while "\n" in self._buf:
                _line, self._buf = self._buf.split("\n", 1)
                if _line.strip():
                    with _LOG_RING_LOCK:
                        _LOG_RING.append(_line[:400])
        except Exception:
            pass
        return len(_s)

    def flush(self):
        try:
            self._real.flush()
        except Exception:
            pass


try:
    sys.stdout = _LogTee(sys.stdout)
except Exception:
    pass

print(f"[dns] {globals().get('_DNS_STATUS', 'unknown')}",
      flush=True)

# Downloads live INSIDE the bot home tree (round 3): Botkeep's 1GB
# quota is enforced on the home tree, while /tmp/downloads reported
# a different statvfs world (100MB) that disagreed with both the
# panel and enforcement — large downloads died with ENOSPC while
# every gauge showed space. Same tree = one truthful accounting.
# DOWNLOAD_DIR env overrides; /tmp is the last-resort fallback.
DOWNLOAD_DIR = os.environ.get("DOWNLOAD_DIR") or os.path.join(
    _BOT_API_BASE_DIR, "downloads")
try:
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
except OSError:
    DOWNLOAD_DIR = "/tmp/downloads"
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    print("[disk] WARNING: home downloads dir unwritable, using /tmp/downloads",
          flush=True)
try:
    _now0 = __import__("time").time()
    for _n0 in os.listdir(DOWNLOAD_DIR):
        if _n0.endswith(".ttf"):
            continue
        _p0 = os.path.join(DOWNLOAD_DIR, _n0)
        try:
            if os.path.isfile(_p0):
                os.remove(_p0)
        except OSError:
            pass
except Exception:
    pass

# Boot time (for /health uptime).
_BOT_STARTED_AT = time.time()

# YouTube cookies (optional, from Railway Variables YOUTUBE_COOKIES and
# YOUTUBE_COOKIES_2): paste the contents of a youtube.com cookies.txt
# export here as a secret. yt-dlp uses them to pass YouTube's
# "Sign in to confirm you're not a bot" check, which blocks datacenter
# IPs like Railway's. The bot tries the first set, and if YouTube rejects
# it with a sign-in error it automatically tries the second set (exported
# from a different Google account). Never commit cookies.
def _load_cookies(env_name, filename):
    path = os.path.join(DOWNLOAD_DIR, filename)
    if os.environ.get(env_name):
        with open(path, "w") as _f:
            _f.write(os.environ[env_name])
        print(f"Cookies loaded from {env_name}", flush=True)
        return path
    if os.path.exists(path):
        print(f"Cookies loaded from file {filename}", flush=True)
        return path
    return None


_COOKIES_PATH = _load_cookies("YOUTUBE_COOKIES", "youtube_cookies.txt")
_COOKIES_PATH_2 = _load_cookies("YOUTUBE_COOKIES_2", "youtube_cookies2.txt")
if not _COOKIES_PATH:
    print("No YouTube cookies configured", flush=True)

# Instagram cookies (optional, Railway Variable INSTAGRAM_COOKIES):
# same idea as YouTube - Instagram's API refuses unauthenticated
# requests from datacenter IPs, so a logged-in session makes reels
# download reliably. Export instagram.com cookies.txt the same way
# (Kiwi + Get cookies.txt LOCALLY) and paste as a secret.
_IG_COOKIES_PATH = _load_cookies("INSTAGRAM_COOKIES", "instagram_cookies.txt")
if not _IG_COOKIES_PATH:
    print("No Instagram cookies configured", flush=True)

# Cookie vault for the /dl command: seed it from the same YouTube cookie
# env vars, so /dl can use cookies for YouTube without a separate
# COOKIES_JSON variable. The vault file lives in /tmp and is re-seeded
# from env vars on every startup (Railway's filesystem is ephemeral).
_vault = None
if _UNIVERSAL_DL:
    try:
        _vault = CookieVault(path=os.path.join(DOWNLOAD_DIR, "vault.json"))
        for _name, _env in (("youtube1", "YOUTUBE_COOKIES"), ("youtube2", "YOUTUBE_COOKIES_2")):
            _content = os.environ.get(_env)
            if _content:
                try:
                    _vault.add(_name, _content, replace=True)
                    print(f"Vault seeded: {_name}", flush=True)
                except Exception as _e:
                    print(f"Vault seed {_name} failed: {_e}", flush=True)
    except Exception as _e:
        print(f"Cookie vault unavailable: {_e}", flush=True)
        _vault = None

# Admin chat for failure alerts (optional, Railway Variable ADMIN_CHAT_ID):
# when YouTube downloads fail with a sign-in error (cookies dead), the bot
# sends a short alert here so the cookies can be renewed quickly.
ADMIN_CHAT_ID = os.environ.get("ADMIN_CHAT_ID")

URL_RE = re.compile(r"https?://\S+")


@app.get("/")
def keep_alive():
    return "OK", 200


@app.get("/health")
def health():
    return {"status": "ok"}, 200


# Self-test: run the TikTok resolver route from THIS server's egress
# against one fixed public video and report the outcome, so the fix
# can be verified from outside without a Telegram test message.
# Fixed URL (no user input) and a 60s cooldown keep it cheap.
_SELFTEST_URL = "https://www.tiktok.com/@ad.s_104/video/7713662830242827541"
_SELFTEST_LOCK = threading.Lock()
_SELFTEST_LAST = {"at": 0.0, "result": None}


@app.get("/selftest/tiktok")
def selftest_tiktok():
    if _tiktok_resolver is None:
        return {"ok": False, "error": "resolver unavailable"}, 200
    now = time.time()
    with _SELFTEST_LOCK:
        if _SELFTEST_LAST["result"] is not None and now - _SELFTEST_LAST["at"] < 60:
            return {**_SELFTEST_LAST["result"], "cached": True}, 200
        started = time.time()
        tmpdir = tempfile.mkdtemp(prefix="selftest-")
        try:
            files, info = _tiktok_resolver(_SELFTEST_URL, tmpdir)
            size = os.path.getsize(files[0]) if files else 0
            result = {
                "ok": bool(files),
                "via": info.get("resolver_via", "direct"),
                "bytes": size,
                "seconds": round(time.time() - started, 1),
            }
        except Exception as e:
            result = {
                "ok": False,
                "error": str(e)[:200],
                "seconds": round(time.time() - started, 1),
            }
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        _SELFTEST_LAST.update(at=now, result=result)
        return result, 200


# Self-test: run the full Instagram chain (routes, photo fallback,
# resolver) from THIS server's egress against a given Instagram URL
# into a temp dir and report the outcome, so IG fixes can be
# verified from outside without a Telegram test message. Sends
# nothing to Telegram. One URL at a time, 60s cache per URL.
_IG_SELFTEST_LOCK = threading.Lock()
_IG_SELFTEST_LAST = {"url": None, "at": 0.0, "result": None}


@app.route("/selftest/probe", methods=["GET", "POST"])
def selftest_probe():
    """Server-side fetch probe for diagnosing resolver egress from
    this host: GET ?url=...&find=... or POST JSON
    {url, json|form, proxy, find, headers, ua}. Returns status +
    first 800 chars + regex matches. No Telegram sends."""
    import requests as _rq
    if request.method == "POST":
        _body = request.get_json(silent=True) or {}
        _url = (_body.get("url") or "").strip()
        _proxy = _body.get("proxy")
        _proxies = {"http": _proxy, "https": _proxy} if _proxy else None
        _headers = {"User-Agent": _body.get("ua") or "Mozilla/5.0"}
        if isinstance(_body.get("headers"), dict):
            _headers.update({str(k): str(v)
                             for k, v in _body["headers"].items()})
        try:
            if _body.get("json") is not None:
                _headers.setdefault("Accept", "application/json")
                _r = _rq.post(_url, json=_body["json"], proxies=_proxies,
                              headers=_headers, timeout=25)
            elif _body.get("form") is not None:
                _headers.setdefault("X-Requested-With", "XMLHttpRequest")
                _r = _rq.post(_url, data=_body["form"], proxies=_proxies,
                              headers=_headers, timeout=25)
            else:
                _r = _rq.get(_url, proxies=_proxies,
                             headers=_headers, timeout=25)
            return {"ok": True, "status": _r.status_code,
                    "text": _r.text[:800],
                    "find": ([m[:300] for m in
                              re.findall(_body["find"], _r.text)[:20]]
                             if _body.get("find") else None)}, 200
        except Exception as e:
            return {"ok": False, "error": str(e)[:500]}, 200
    _url = (request.args.get("url") or "").strip()
    if not _url.startswith("http"):
        return {"ok": False, "error": "url required"}, 200
    _find = request.args.get("find")
    _proxy = request.args.get("proxy")
    _proxies = {"http": _proxy, "https": _proxy} if _proxy else None
    _headers = {"User-Agent": request.args.get("ua") or "Mozilla/5.0"}
    if request.args.get("igapp"):
        _headers["x-ig-app-id"] = "936619743392459"
    try:
        _r = _rq.get(_url, proxies=_proxies, headers=_headers, timeout=25)
        return {"ok": True, "status": _r.status_code,
                "text": _r.text[:800],
                "find": ([m[:300] for m in re.findall(_find, _r.text)[:20]]
                         if _find else None)}, 200
    except Exception as e:
        return {"ok": False, "error": str(e)[:500]}, 200


@app.get("/selftest/igfast")
def selftest_igfast():
    """MTProto overlapped-upload probe: extract+download with
    part upload, report stage times; sends nothing."""
    url = (request.args.get("url") or "").strip()
    if "instagram.com" not in url:
        return {"ok": False, "error": "url must be an instagram.com link"}, 200
    started = time.time()
    tmpdir = tempfile.mkdtemp(prefix="igfast-")
    try:
        _fn, _info = _x_ig_extract_route(url, tmpdir)
        _mtf = (_info or {}).get("mt_file")
        return {"ok": bool(_fn), "mt_ready": _MT["ready"],
                "mt_file": bool(_mtf),
                "bytes": os.path.getsize(_fn) if _fn else 0,
                "seconds": round(time.time() - started, 1)}, 200
    except Exception as e:
        return {"ok": False, "error": str(e)[:200],
                "mt_ready": _MT["ready"],
                "seconds": round(time.time() - started, 1)}, 200
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@app.get("/selftest/log")
def selftest_log():
    _pat = (request.args.get("q") or "").strip().lower()
    with _LOG_RING_LOCK:
        _lines = list(_LOG_RING)
    if _pat:
        _lines = [l for l in _lines if _pat in l.lower()]
    else:
        _keys = ("[yt", "[send]", "[timing]", "[lane]", "extract",
                 "[mt]", "[ram]", "[meta]", "youtube", "took",
                 "failed", "Traceback")
        _lines = [l for l in _lines
                  if any(k in l for k in _keys)]
    return {"ok": True, "lines": _lines[-80:]}, 200


@app.get("/selftest/youtube")
def selftest_youtube():
    url = (request.args.get("url") or "").strip()
    if "youtu" not in url:
        return {"ok": False, "error": "url must be a youtube link"}, 200
    started = time.time()
    tmpdir = tempfile.mkdtemp(prefix="ytprobe_", dir=DOWNLOAD_DIR)
    try:
        _t0 = time.monotonic()
        files = download_youtube_cookiefree(url, output_dir=tmpdir)
        _dl_s = time.monotonic() - _t0
        _fn = files[0] if files else None
        return {"ok": bool(_fn),
                "bytes": os.path.getsize(_fn) if _fn else 0,
                "download_s": round(_dl_s, 1),
                "seconds": round(time.time() - started, 1)}, 200
    except Exception as e:
        return {"ok": False, "error": str(e)[:300],
                "seconds": round(time.time() - started, 1)}, 200
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


@app.get("/selftest/instagram")
def selftest_instagram():
    url = (request.args.get("url") or "").strip()
    if "instagram.com" not in url:
        return {"ok": False, "error": "url must be an instagram.com link"}, 200
    now = time.time()
    with _IG_SELFTEST_LOCK:
        if (_IG_SELFTEST_LAST["result"] is not None
                and _IG_SELFTEST_LAST["url"] == url
                and now - _IG_SELFTEST_LAST["at"] < 60):
            return {**_IG_SELFTEST_LAST["result"], "cached": True}, 200
        started = time.time()
        tmpdir = tempfile.mkdtemp(prefix="ig-selftest-")
        try:
            _opts = {
                "format": _FORMAT_720,
                "quiet": True,
                "noplaylist": True,
                "geo_bypass": True,
                "nocheckcertificate": True,
                "socket_timeout": 30,
                "retries": 2,
                "fragment_retries": 2,
            }
            if _FFMPEG_LOCATION:
                _opts["ffmpeg_location"] = _FFMPEG_LOCATION
            _filename, _info = _download_instagram_chain(url, _opts, tmpdir)
            _files = []
            for _name in sorted(os.listdir(tmpdir)):
                _path = os.path.join(tmpdir, _name)
                if os.path.isfile(_path):
                    _files.append({"name": _name, "bytes": os.path.getsize(_path)})
            result = {
                "ok": bool(_files),
                "via": (_info or {}).get("ig_via", "unknown"),
                "files": _files,
                "seconds": round(time.time() - started, 1),
            }
        except Exception as e:
            result = {
                "ok": False,
                "via": None,
                "files": [],
                "error": str(e)[:4000],
                "seconds": round(time.time() - started, 1),
            }
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        _IG_SELFTEST_LAST.update(url=url, at=now, result=result)
        return result, 200


# ---------------------------------------------------------------------------
# Force-join gate: users must subscribe to the channel before using the bot.
# Membership is checked live via getChatMember (the bot must be an admin in
# the channel). A chat_member update unlocks the user the moment they join,
# and every action re-checks (120s cache), so leaving the channel re-gates.
# If membership cannot be checked yet (bot not channel admin), the gate
# fails open so the bot never bricks; /selftest/channel reports the state.
# ---------------------------------------------------------------------------
CHANNEL_USERNAME = os.environ.get("CHANNEL_USERNAME", "oh0on")
_GATE_CACHE_TTL = 900  # chat_member handler pops on join/leave
_gate_cache = {}  # user_id -> (allowed, checked_at)
_gate_broken = False
_gate_pending = {}  # user_id -> ts of last gate message from THIS bot
_GATE_PENDING_TTL = 24 * 3600


def _channel_member(user_id):
    global _gate_broken
    now = time.time()
    cached = _gate_cache.get(user_id)
    if cached and now - cached[1] < _GATE_CACHE_TTL:
        return cached[0]
    try:
        member = bot.get_chat_member(f"@{CHANNEL_USERNAME}", user_id)
        status = member.status
        allowed = status in ("member", "administrator", "creator") or (
            status == "restricted" and bool(getattr(member, "is_member", False))
        )
        _gate_broken = False
    except Exception:
        _gate_broken = True
        return True  # fail open until the bot is a channel admin
    _gate_cache[user_id] = (allowed, now)
    return allowed


def _gate_allowed(user_id):
    if user_id is None:
        return True
    if ADMIN_CHAT_ID and str(user_id) == str(ADMIN_CHAT_ID):
        return True
    return _channel_member(user_id)


def _gate_keyboard():
    kb = telebot.types.InlineKeyboardMarkup()
    kb.add(
        telebot.types.InlineKeyboardButton(
            "📢 اشترك في القناة", url=f"https://t.me/{CHANNEL_USERNAME}"
        )
    )
    kb.add(
        telebot.types.InlineKeyboardButton(
            "✅ اشتركت، فعّل البوت", callback_data="gate_verify"
        )
    )
    return kb


def _send_gate(chat_id, user_id=None):
    if user_id is not None:
        # Remember this bot gated the user, so only THIS bot sends the
        # instant-unlock welcome when they join the channel.
        _gate_pending[user_id] = time.time()
    bot.send_message(
        chat_id,
        "اعذراً عزيزي ⚠️\n"
        "عليك الاشتراك بقناة البوت لتتمكن من استخدامه 🔰\n\n"
        f"- https://t.me/{CHANNEL_USERNAME}\n\n"
        "‼️ اشترك ثم ارسل /start",
        reply_markup=_gate_keyboard(),
    )


def _gate_blocks(message):
    """True when the sender must subscribe first (gate message already sent)."""
    user = getattr(message, "from_user", None)
    if _gate_allowed(user.id if user else None):
        return False
    _send_gate(message.chat.id, user.id if user else None)
    return True


@bot.callback_query_handler(func=lambda call: call.data == "gate_verify")
def _on_gate_verify(call):
    _gate_cache.pop(call.from_user.id, None)
    if _gate_allowed(call.from_user.id):
        _gate_pending.pop(call.from_user.id, None)
        _x_track_user(call.from_user.id)
        _x_ref_credit_check(call.from_user.id)
        try:
            bot.answer_callback_query(call.id, "تم التفعيل ✅")
        except Exception:
            pass
        bot.send_message(
            call.message.chat.id,
            "تمام، اشتراكك اتفعّل ✅\nابعت أي لينك فيديو أو صور من أي موقع، وأنا أحمّلهولك وابعتهولك هنا.",
        )
    else:
        try:
            bot.answer_callback_query(
                call.id, "لسه مش مشترك في القناة. اشترك الأول ودوس تاني.", show_alert=True
            )
        except Exception:
            pass


@bot.chat_member_handler()
def _on_chat_member(update):
    # Instant unlock: fires the moment a user joins/leaves the channel
    # (requires the bot to be a channel admin + chat_member updates).
    try:
        chat = update.chat
        if (chat.username or "").lower() != CHANNEL_USERNAME.lower():
            return
        user_id = update.new_chat_member.user.id
        status = update.new_chat_member.status
        _gate_cache.pop(user_id, None)
        if status in ("member", "administrator", "creator"):
            _x_track_user(user_id)
            _x_ref_credit_check(user_id)
            # Welcome only users THIS bot gated (both bots watch the same
            # channel; without this, joining would trigger both welcomes).
            pending_at = _gate_pending.pop(user_id, None)
            if pending_at is not None and time.time() - pending_at < _GATE_PENDING_TTL:
                bot.send_message(
                    user_id,
                    "أهلاً بيك! اشتراكك في القناة اتفعّل ✅\nابعت أي لينك فيديو أو صور من أي موقع، وأنا أحمّلهولك وابعتهولك هنا.",
                )
    except Exception:
        pass


@app.get("/selftest/channel")
def selftest_channel():
    # Reports whether the force-join gate can read channel membership
    # (True once the bot is an admin in the channel).
    try:
        member = bot.get_chat_member(f"@{CHANNEL_USERNAME}", int(ADMIN_CHAT_ID))
        return {
            "ok": True,
            "channel": CHANNEL_USERNAME,
            "admin_status": member.status,
            "gate_broken": _gate_broken,
        }, 200
    except Exception as e:
        return {
            "ok": False,
            "channel": CHANNEL_USERNAME,
            "error": str(e)[:300],
            "gate_broken": True,
        }, 200


@bot.message_handler(commands=["start", "help"])
def send_welcome(message):
    # Inline deep-link payload (additive, 2026-12-04): /start dl_<token>
    # downloads the URL stored for that inline token.
    _parts = (message.text or "").split()
    if len(_parts) > 1 and _parts[1].startswith("dl_"):
        _inline_start_download(message, _parts[1][3:])
        return
    if len(_parts) > 1 and _parts[1].startswith("ref"):
        _x_ref_register(message.from_user.id, _parts[1][3:])
    if len(_parts) > 1:
        _x_source_record(message.from_user.id, _parts[1])
    if _gate_blocks(message):
        return
    _x_track_user(message.from_user.id)
    _x_ref_credit_check(message.from_user.id)
    _send_howto_video(message.chat.id)
    bot.reply_to(
        message,
        _X_MENU_TEXT,
        reply_markup=_x_main_menu_kb(),
    )


_HOWTO_VIDEO_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "how-to-use.mp4")


def _send_howto_video(chat_id):
    # Designed explainer video (نور, 2026-12-04): shown at the start
    # for everyone entering the bot. The mp4 sits next to main.py on
    # the server (uploaded once via the panel file manager).
    try:
        with open(_HOWTO_VIDEO_PATH, "rb"):
            pass
        _x_send_media_file(
            chat_id, "video", _HOWTO_VIDEO_PATH,
            caption="🎬 كيف تستخدم البوت؟\nHow to use the bot")
    except Exception as e:
        print(f"[howto] video send failed: {e}", flush=True)


@bot.message_handler(commands=["howto"])
def _howto_command(message):
    if _gate_blocks(message):
        return
    _send_howto_video(message.chat.id)


# Supported-sites block (نور, 2026-12-05): categorized like the
# competitor's menu — video / social / music / files — shared by the
# welcome, features and menu texts so they can never drift apart.
_X_SITES_BLOCK = (
    "🎬 الفيديو: YouTube · Dailymotion · OK.ru · Streamable · Twitch\n"
    "📱 التواصل الاجتماعي: Instagram · TikTok · Facebook · X · Snapchat · "
    "Threads · Pinterest · Kwai · Likee · 9GAG · Bluesky · Imgur · VK\n"
    "🎵 الموسيقى: SoundCloud · Bandcamp\n"
    "☁️ الملفات والتخزين: روابط مباشرة · Dropbox · Google Drive · "
    "MediaFire · MEGA · OneDrive · Pixeldrain\n"
    "وغيرها مئات المواقع، جرّب أي رابط ✨\n"
)


_WELCOME_TEXT = (
    "👋 أهلاً بيك في بوت تحميل الكل\n\n"
    "ابعت أي رابط… وأنا أحمّلهولك فوراً ✨\n\n"
    "━━━━━━━━━━━━\n\n"
    "📥 التحميل — المواقع المدعومة:\n"
    + _X_SITES_BLOCK
    + "مثال: ابعت رابط الريل أو الفيديو\n\n"
    "🔎 البحث بالاسم\n"
    "اكتب اسم الأغنية بس، واختار من النتائج\n\n"
    "⚡ من أي محادثة\n"
    "اكتب: @Dmanager_app + الرابط\nأو + سؤالك، والذكاء الاصطناعي يجاوبك\n\n"
    "✂️ أدوات الفيديو\n"
    "رد على أي فيديو بـ:\n"
    "قص 0:10 0:20 · gif 0:30 0:40 · صوت · ضغط\n\n"
    "📝 التلخيص\n"
    "اكتب: لخص + رابط يوتيوب\n"
        "🔔 متابعة القنوات\n"
    "/follow @اسم_القناة\n"
    "والجديد يوصلك تلقائياً\n\n"
    "👥 في الجروبات\n"
    "ضيف البوت في الجروب أو القناة، وأي رابط يتبعت هيتحمل على طول\n"
    "ورد على أي فويس بـ: ترجم — ويترجمهولك لغة كلامك\n\n"
    "📺 النشر في قناتك\n"
    "/setchannel @قناتك ثم /post + رابط\n"
    "وأنا أنشرهولك بكابشن جاهز\n\n"
    "🎁 ادعُ أصحابك\n"
    "من القائمة: رابطك الشخصي يفتحلك التحميل الجماعي\n\n"
    "🕐 النشر المجدول\n"
    "/schedule + رابط + وقت (مثال: بكره 18:30)\n"
    "والبوت ينشره في قناتك في معاده\n\n"
    "━━━━━━━━━━━━"
)


def _share_keyboard():
    # Additive (2026-12-04): one-tap share so users spread the bot.
    from urllib.parse import quote

    share_url = (
        "https://t.me/share/url?url="
        + quote("https://t.me/Dmanager_app", safe="")
        + "&text="
        + quote("📥 بوت تحميل الكل — حمّل فيديوهات وصور وصوتيات من يوتيوب وإنستجرام وتيك توك بمجرد إرسال الرابط", safe="")
    )
    kb = telebot.types.InlineKeyboardMarkup()
    kb.add(telebot.types.InlineKeyboardButton("📤 شارك البوت مع أصحابك", url=share_url))
    return kb


@bot.message_handler(commands=["health"])
def send_health(message):
    # Admin only: the bot is personal, health data is for نور.
    if ADMIN_CHAT_ID and str(message.chat.id) != str(ADMIN_CHAT_ID):
        return
    uptime_s = time.time() - _BOT_STARTED_AT
    hours, rem = divmod(int(uptime_s), 3600)
    minutes, _secs = divmod(rem, 60)
    lines = [f"🟢 شغال من {hours}س {minutes}د"]
    for key, label in (
        ("youtube", "يوتيوب"),
        ("instagram", "إنستجرام"),
        ("twitter", "تويتر"),
        ("tiktok", "تيك توك"),
        ("facebook", "فيسبوك"),
        ("soundcloud", "ساوند كلاود"),
        ("yt-audio", "صوت يوتيوب"),
        ("yt-video", "فيديو يوتيوب"),
    ):
        rate, avg, fails = _health_stats(key)
        if rate is None:
            continue
        avg_txt = f" ~{avg:.0f}ث" if avg is not None else ""
        lines.append(f"{label}: {rate * 100:.0f}% ناجح{avg_txt}" + (f" ⚠️ {fails} فشل ورا بعض" if fails else ""))
    if _health_fail_streak("yt-audio-only") >= _HEALTH_FAIL_STREAK_ALERT:
        lines.append("الصوت: بياخد الفيديو مباشرة (الصوت المنفصل مش شغال دلوقتي)")
    bot.reply_to(message, "\n".join(lines))


# file_id cache (bonus): after a video/photo is uploaded once,
# Telegram returns a file_id; sending that string again delivers the
# same file instantly with no re-upload. The cache stores only tiny
# text (URL -> kind + file_id, max 200 entries, oldest evicted) in
# /tmp/downloads — the video bytes live on Telegram's servers, never
# on our disk. A cached file_id is bound to THIS bot/token: if the
# token is rotated the entries die (detected as "wrong file
# identifier" and dropped, falling back to a normal upload). Never
# commit this file: it is excluded by .gitignore.
_FILE_ID_CACHE_PATH = os.path.join(DOWNLOAD_DIR, "file_id_cache.json")
_FILE_ID_CACHE_MAX = 200
_file_id_cache = None

# Bump whenever the send path changes the delivered media bytes or
# metadata (faststart, duration/thumbnail, fit-encode, captions).
# Cache keys and entries carry this version, so file_ids minted by
# an older send path are ignored and the URL is downloaded/uploaded
# once through the current path before instant repeats resume.
SEND_VERSION = 3


def _file_id_cache_key(url):
    return f"v{SEND_VERSION}:{url}" if url else None


def _file_id_cache_entry(url, kind=None):
    if not url:
        return None
    entry = _load_file_id_cache().get(_file_id_cache_key(url))
    if not isinstance(entry, dict):
        return None
    if entry.get("v") != SEND_VERSION or not entry.get("file_id") \
            or not entry.get("kind"):
        return None
    if kind is not None and entry.get("kind") != kind:
        return None
    return entry


def _file_id_cache_store(url, kind, file_id, title=""):
    if not url or not kind or not file_id:
        return
    cache = _load_file_id_cache()
    cache[_file_id_cache_key(url)] = {
        "kind": kind,
        "file_id": file_id,
        "v": SEND_VERSION,
        "title": (title or "")[:200],
    }
    _save_file_id_cache()


def _file_id_cache_drop(url):
    if not url:
        return
    cache = _load_file_id_cache()
    cache.pop(_file_id_cache_key(url), None)
    # Also remove the pre-versioning raw key if one survived in an
    # in-memory cache loaded by older code during a rolling restart.
    cache.pop(url, None)
    _save_file_id_cache()


def _load_file_id_cache():
    global _file_id_cache
    if _file_id_cache is None:
        _file_id_cache = {}
        try:
            with open(_FILE_ID_CACHE_PATH, encoding="utf-8") as _f:
                _data = json.load(_f)
            if isinstance(_data, dict):
                _prefix = f"v{SEND_VERSION}:"
                _file_id_cache = {
                    k: v for k, v in _data.items()
                    if isinstance(k, str) and k.startswith(_prefix)
                    and isinstance(v, dict)
                    and v.get("v") == SEND_VERSION
                    and v.get("file_id") and v.get("kind")
                }
        except Exception:
            _file_id_cache = {}
    return _file_id_cache


def _save_file_id_cache():
    try:
        _cache = _load_file_id_cache()
        _prefix = f"v{SEND_VERSION}:"
        for _k in list(_cache):
            _v = _cache.get(_k)
            if not isinstance(_k, str) or not _k.startswith(_prefix) \
                    or not isinstance(_v, dict) \
                    or _v.get("v") != SEND_VERSION:
                _cache.pop(_k, None)
        while len(_cache) > _FILE_ID_CACHE_MAX:
            _cache.pop(next(iter(_cache)))  # evict oldest
        with open(_FILE_ID_CACHE_PATH, "w", encoding="utf-8") as _f:
            json.dump(_cache, _f)
    except Exception:
        pass


def _media_kind(filename):
    low = filename.lower()
    if low.endswith((".mp4", ".mov", ".webm", ".mkv", ".m4v")):
        return "video"
    if low.endswith((".jpg", ".jpeg", ".png", ".webp")):
        return "photo"
    if low.endswith((".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac")):
        return "audio"
    return "document"


def _send_by_file_id(chat_id, kind, file_id, title):
    if kind == "video":
        return bot.send_video(chat_id, file_id, caption=_media_caption(title=title))
    if kind == "photo":
        return bot.send_photo(chat_id, file_id, caption=(title or "")[:200])
    if kind == "audio":
        return bot.send_audio(chat_id, file_id,
                              caption=_media_caption(title=title),
                              title=(title or "")[:200] or None)
    return bot.send_document(chat_id, file_id, caption=(title or "")[:200])



def _x_fit_video(path):
    """Fit an oversize on-disk video under the send cap at the
    SAME resolution (نور: never split, never drop below the
    source resolution). Quality-first (2026-12-05): lossless
    stream-copy remux when the kept streams fit, else CRF-capped
    encode (see _x_fit_enc_args). Returns the new path or None."""
    try:
        meta = _x_probe_video_meta(path)
        dur = float(meta.get("duration") or 0)
        if dur <= 0:
            return None
        cap = _x_send_cap(file_size=os.path.getsize(path))
        # The fitted output coexists with the original during the
        # encode, so it must physically fit in current free space.
        target = min(int(cap * 0.97),
                     max(0, _x_free_disk() - 20 * 1024 * 1024))
        if target < 5 * 1024 * 1024:
            print(f"[fit] cannot fit: free={_x_free_disk() // 1048576}MB "
                  f"cap={cap // 1048576}MB", flush=True)
            return None
        out = path + ".fit.mp4"
        _dl_register_active(out)
        try:
            est = _x_fit_copy_estimate(meta, dur)
            if 0 < est <= target:
                ok, _err = _x_run_ffmpeg(
                    ["-i", path, "-map", "0:v:0", "-map", "0:a?",
                     "-c", "copy", "-map_metadata", "-1",
                     "-map_chapters", "-1", out], timeout=900)
                if ok and os.path.exists(out) \
                        and 0 < os.path.getsize(out) <= cap:
                    _x_mp4_faststart_inplace(out)
                    _x_fit_info_set(out, {"lossless": True,
                                          "v_kbps": 0,
                                          "audio_copied": True,
                                          "preset": "copy"})
                    print(f"[fit] lossless remux "
                          f"{os.path.getsize(path) // 1048576}MB -> "
                          f"{os.path.getsize(out) // 1048576}MB",
                          flush=True)
                    return out
                try:
                    os.remove(out)
                except OSError:
                    pass
            enc, v_kbps, audio_copied = _x_fit_enc_args(
                meta, target, dur)
            print(f"[fit] {os.path.getsize(path) // 1048576}MB -> "
                  f"target {target // 1048576}MB (cap "
                  f"{cap // 1048576}MB) v={v_kbps}k "
                  f"preset={_x_fit_preset(dur)}", flush=True)
            ok, _err = _x_run_ffmpeg(
                ["-i", path, "-map", "0:v:0", "-map", "0:a?"]
                + enc + ["-map_metadata", "-1",
                         "-map_chapters", "-1", out],
                timeout=3600)
        finally:
            _dl_unregister_active(out)
        if ok and os.path.exists(out) and 0 < os.path.getsize(out) <= cap:
            _x_mp4_faststart_inplace(out)
            _x_fit_info_set(out, {"lossless": False,
                                  "v_kbps": v_kbps,
                                  "audio_copied": audio_copied,
                                  "preset": _x_fit_preset(dur)})
            return out
        return None
    except Exception:
        return None




def _x_ensure_mp4(path):
    """Telegram only streams MP4 (H.264+AAC). A WEBM/MKV video (VP9/
    Opus from YouTube) arrives as an unplayable document, so convert
    non-MP4 videos to MP4 before sending: stream-copy remux when the
    codecs already fit, otherwise a same-resolution ultrafast
    re-encode. Returns the MP4 path or None."""
    low = path.lower()
    if low.endswith((".mp4", ".mov", ".m4v")):
        return None
    try:
        _sz = os.path.getsize(path)
    except OSError:
        _sz = 0
    if _sz > 25 * 1024 * 1024:
        print(f"[mp4] ensure start {os.path.basename(path)} "
              f"{_sz // 1048576}MB ext={low.rsplit('.', 1)[-1]}",
              flush=True)
    try:
        ff = _FFMPEG_LOCATION or "ffmpeg"
        probe = subprocess.run([ff, "-i", path], capture_output=True,
                               text=True, timeout=5)
        info = probe.stderr or ""
        v_h264 = "Video: h264" in info
        a_ok = ("Audio: aac" in info) or ("Audio:" not in info)
        out = os.path.splitext(path)[0] + ".mp4"
        if v_h264 and a_ok:
            cmd = [ff, "-y", "-v", "error", "-i", path, "-c", "copy",
                   "-movflags", "+faststart", out]
        else:
            # Bitrate-capped ultrafast encode: target ~1.5x the
            # source bitrate so a 7MB VP9 file does not balloon to
            # 55MB (slower encode + slower upload) at crf 23.
            _dur = 0.0
            _dm = re.search(r"Duration: (\d+):(\d+):(\d+\.\d+)", info)
            if _dm:
                _dur = (int(_dm.group(1)) * 3600 + int(_dm.group(2)) * 60
                        + float(_dm.group(3)))
            _src_kbps = (os.path.getsize(path) * 8 / _dur / 1000
                         if _dur > 0 else 800)
            _tgt = int(min(2500, max(400, _src_kbps * 1.5)))
            cmd = [ff, "-y", "-v", "error", "-i", path,
                   "-c:v", "libx264", "-preset", "ultrafast",
                   "-b:v", f"{_tgt}k", "-maxrate", f"{int(_tgt * 1.2)}k",
                   "-bufsize", f"{_tgt * 2}k",
                   "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "128k",
                   "-movflags", "+faststart", out]
        if _sz > 25 * 1024 * 1024:
            print(f"[mp4] converting copy={v_h264 and a_ok} "
                  f"{_sz // 1048576}MB", flush=True)
        r = subprocess.run(cmd, capture_output=True, text=True,
                           timeout=1200)
        if r.returncode == 0 and os.path.exists(out) and os.path.getsize(out) > 0:
            print(f"[mp4] converted {os.path.basename(path)} -> mp4 "
                  f"(copy={v_h264 and a_ok})", flush=True)
            return out
        print(f"[mp4] convert failed rc={r.returncode}: "
              f"{(r.stderr or '')[-200:]}", flush=True)
    except Exception as exc:
        print(f"[mp4] convert error: {exc}", flush=True)
    return None




def _x_title_filename(path, title):
    """Rename a downloaded file to its clean title so Telegram shows
    a readable name instead of the raw yt-dlp id/hash filename."""
    try:
        base = re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ",
                      _x_clean_title(title) or "").strip()
        base = re.sub(r"\s+", " ", base)[:80].strip()
        if not base:
            return path
        ext = os.path.splitext(path)[1].lower()
        target = os.path.join(os.path.dirname(path), base + ext)
        if os.path.abspath(target) == os.path.abspath(path):
            return path
        n = 1
        while os.path.exists(target):
            target = os.path.join(os.path.dirname(path),
                                  f"{base} ({n}){ext}")
            n += 1
        os.rename(path, target)
        return target
    except Exception:
        return path


# ── MTProto overlapped upload (نور 2026-12-11: "مفيش اي حل؟") ──
# Bot API sends only after the download completes, then spends
# ~2.5s uploading. MTProto saveBigFilePart accepts parts in any
# order, so parts upload WHILE the ranged download runs; when the
# download lands, only the sendMedia call remains. Any failure
# falls back to the normal Bot API send (file stays on disk).
_MT = {"client": None, "loop": None, "ready": False, "tried": False,
       "pool": []}
_MT_LOCK = threading.Lock()
_MT_PART = 512 * 1024


def _x_mt_start():
    with _MT_LOCK:
        if _MT["tried"]:
            return _MT["ready"]
        _MT["tried"] = True
    try:
        import asyncio as _aio
        from telethon import TelegramClient as _TC
        _api_id = int(os.environ.get("TG_API_ID") or 0)
        _api_hash = os.environ.get("TG_API_HASH") or ""
        _token = os.environ.get("BOT_TOKEN") or ""
        if not (_api_id and _api_hash and _token):
            print("[mt] missing env, disabled", flush=True)
            return False
        _loop = _aio.new_event_loop()
        _sess = os.path.join(DOWNLOAD_DIR, "mtbot.session")

        def _run():
            import inspect as _insp
            _aio.set_event_loop(_loop)
            try:
                _client = _TC(_sess, _api_id, _api_hash, loop=_loop)
                _MT["client"] = _client
                # FloodWait-aware start: repeated restarts can
                # make Telegram demand a wait on bot auth;
                # honor it and retry instead of dying.
                for _attempt in range(6):
                    try:
                        _r = _client.start(bot_token=_token)
                        if _insp.isawaitable(_r):
                            _loop.run_until_complete(_r)
                        break
                    except Exception as _fe:
                        _m = re.search(r"wait of (\d+) seconds",
                                       str(_fe))
                        if _m and _attempt < 5:
                            _wait_s = int(_m.group(1)) + 5
                            print(f"[mt] floodwait {_wait_s}s; "
                                  f"retrying start", flush=True)
                            time.sleep(min(_wait_s, 3600))
                            continue
                        raise
                _MT["pool"] = [_client]
                _MT["ready"] = True
                print("[mt] MTProto bot client ready", flush=True)
                # Extra upload connection: cryptg made upload
                # CPU-cheap; pool of 2 total (4 sessions + tdlib
                # pushed RAM to 96% on 512MB and slowed the bot
                # — نور 2026-12-11).
                for _i in range(1, 2):
                    try:
                        _c2 = _TC(os.path.join(
                            DOWNLOAD_DIR, f"mtbot{_i}.session"),
                            _api_id, _api_hash, loop=_loop)
                        _r2 = _c2.start(bot_token=_token)
                        if _insp.isawaitable(_r2):
                            _loop.run_until_complete(_r2)
                        _MT["pool"].append(_c2)
                    except Exception as _e2:
                        print(f"[mt] pool client {_i} failed: {_e2}",
                              flush=True)
                print(f"[mt] upload pool={len(_MT['pool'])}",
                      flush=True)
            except Exception as _e:
                print(f"[mt] start failed: {_e}", flush=True)
                return
            _loop.run_forever()

        _MT["loop"] = _loop
        threading.Thread(target=_run, daemon=True).start()
        for _ in range(100):
            if _MT["ready"]:
                return True
            time.sleep(0.1)
        print("[mt] start timeout", flush=True)
        return False
    except Exception as _e:
        print(f"[mt] disabled: {_e}", flush=True)
        return False


def _x_mt_run(coro, timeout=60):
    import asyncio as _aio
    _fut = _aio.run_coroutine_threadsafe(coro, _MT["loop"])
    return _fut.result(timeout=timeout)


class _MtUploader:
    """Assembles final-layout file bytes fed by (offset, bytes)
    regions into 512KB parts and uploads each part as soon as it
    is complete. Duplicate feeds (span retries) are idempotent."""

    def __init__(self, total, name):
        import random as _rnd
        self.total = total
        self.name = name
        self.file_id = _rnd.getrandbits(63)
        self.nparts = (total + _MT_PART - 1) // _MT_PART
        self._buf = {}
        self._cov = {}
        self._sent = set()
        self._lock = threading.Lock()
        self._futs = []
        self.failed = False
        self.t0 = time.monotonic()

    def _part_size(self, idx):
        if idx == self.nparts - 1:
            return self.total - idx * _MT_PART
        return _MT_PART

    def feed(self, off, data):
        if self.failed or not data:
            return
        try:
            with self._lock:
                pos = off
                end = off + len(data)
                while pos < end:
                    idx = pos // _MT_PART
                    pstart = idx * _MT_PART
                    pend = min(pstart + _MT_PART, self.total)
                    take = min(pend, end) - pos
                    chunk = data[pos - off:pos - off + take]
                    buf = self._buf.setdefault(
                        idx, bytearray(self._part_size(idx)))
                    buf[pos - pstart:pos - pstart + take] = chunk
                    cov = self._cov.setdefault(idx, [])
                    cov.append((pos - pstart, pos - pstart + take))
                    if idx not in self._sent and self._covered(idx):
                        self._sent.add(idx)
                        self._upload(idx, bytes(buf))
                        self._buf.pop(idx, None)
                        self._cov.pop(idx, None)
                    pos += take
        except Exception as _e:
            self.failed = True
            print(f"[mt] feed failed: {_e}", flush=True)

    def _covered(self, idx):
        size = self._part_size(idx)
        cov = sorted(self._cov.get(idx, []))
        reach = 0
        for s, e in cov:
            if s > reach:
                return False
            reach = max(reach, e)
        return reach >= size

    def _upload(self, idx, data):
        from telethon.tl.functions.upload import SaveBigFilePartRequest
        import asyncio as _aio
        _pool = _MT.get("pool") or [_MT["client"]]
        _cl = _pool[idx % len(_pool)]
        coro = _cl(SaveBigFilePartRequest(
            file_id=self.file_id, file_part=idx,
            file_total_parts=self.nparts, bytes=data))
        self._futs.append(
            _aio.run_coroutine_threadsafe(coro, _MT["loop"]))

    def finish(self, timeout=30):
        if self.failed or len(self._sent) != self.nparts:
            print(f"[mt] upload incomplete: parts "
                  f"{len(self._sent)}/{self.nparts} "
                  f"failed={self.failed}", flush=True)
            return None
        try:
            for f in self._futs:
                if not f.result(timeout=timeout):
                    return None
        except Exception as _e:
            print(f"[mt] upload failed: {_e}", flush=True)
            return None
        print(f"[mt] overlapped upload done "
              f"{self.total // 1024}KB parts={self.nparts} "
              f"in {time.monotonic() - self.t0:.1f}s", flush=True)
        return (self.file_id, self.nparts, self.name, self.total)


def _x_mt_send_video(chat_id, mt_file, caption, kb, thumb_path,
                     width, height, duration, mt_thumb=None):
    """Send an already-uploaded big file via MTProto. Returns a
    shim message with a Bot API file_id packed from the sent
    document, or None on failure."""
    from telethon.tl.types import (
        InputFileBig, InputMediaUploadedDocument,
        DocumentAttributeVideo, DocumentAttributeFilename)
    from telethon.utils import pack_bot_file_id
    _fid, _nparts, _name, _size = mt_file
    _thumb = mt_thumb
    if _thumb is None and thumb_path and os.path.exists(thumb_path):
        try:
            _thumb = _x_mt_run(
                _MT["client"].upload_file(thumb_path), timeout=20)
        except Exception:
            _thumb = None
    _attrs = [DocumentAttributeVideo(
        duration=int(duration or 0), w=int(width or 0),
        h=int(height or 0), supports_streaming=True),
        DocumentAttributeFilename(file_name=_name)]
    _media = InputMediaUploadedDocument(
        file=InputFileBig(id=_fid, parts=_nparts, name=_name),
        mime_type="video/mp4", attributes=_attrs,
        thumb=_thumb, force_file=False)
    _buttons = _x_mt_buttons(kb)
    _msg = _x_mt_run(_MT["client"].send_message(
        int(chat_id), caption, file=_media, buttons=_buttons),
        timeout=60)
    _doc = getattr(getattr(_msg, "media", None), "document", None)
    _bot_fid = None
    if _doc is not None:
        try:
            _bot_fid = pack_bot_file_id(_doc)
        except Exception:
            _bot_fid = None

    class _Shim:
        pass

    _shim = _Shim()
    _shim.message_id = _msg.id
    _shim.reply_markup = kb

    class _Vid:
        pass

    _v = _Vid()
    _v.file_id = _bot_fid
    _v.file_size = _size
    _v.width = width
    _v.height = height
    _v.duration = duration
    _shim.video = _v
    return _shim


def _x_mt_buttons(kb):
    """Convert a pyTelegramBotAPI InlineKeyboardMarkup to
    Telethon buttons."""
    try:
        from telethon import Button as _B
        rows = []
        for row in (getattr(kb, "keyboard", None) or []):
            out = []
            for b in row:
                if getattr(b, "callback_data", None):
                    out.append(_B.inline(b.text, b.callback_data))
                elif getattr(b, "url", None):
                    out.append(_B.url(b.text, b.url))
            if out:
                rows.append(out)
        return rows or None
    except Exception:
        return None


def send_file(chat_id, filename, title, url=None, duration=0,
              meta_hint=None):
    kind = _media_kind(filename)
    _big_send = False
    try:
        _big_send = os.path.getsize(filename) > 25 * 1024 * 1024
    except OSError:
        pass
    if _big_send:
        print(f"[send] start {os.path.basename(filename)} "
              f"{os.path.getsize(filename) // 1048576}MB kind={kind}",
              flush=True)
    # Cache hit: same URL, same media type, current SEND_VERSION ->
    # send the stored file_id (no download, no upload). A multi-file
    # post (carousel) is never cached: callers pass url=None for
    # those, so a repeat still sends every file. Entries minted by
    # an older send path are invisible here, so the URL uploads once
    # through the current metadata/faststart path and replaces them.
    _cache_entry = _file_id_cache_entry(url, kind)
    if _cache_entry:
        try:
            msg = _send_by_file_id(chat_id, kind, _cache_entry["file_id"], title)
            print(f"[fileid] cache hit url={url}", flush=True)
            try:
                _x_attach_media_actions(chat_id, msg, kind, None, url)
            except Exception:
                pass
            return
        except Exception as exc:
            if "wrong file identifier" in str(exc).lower():
                print(f"[fileid] stale entry dropped url={url}", flush=True)
                _file_id_cache_drop(url)
            # Any other error: fall through to a normal upload below.
    # MTProto overlapped upload: parts already uploaded during
    # the download — only the send call remains (~0.3s vs ~2.5s).
    _mtf = (meta_hint or {}).get("mt_file")
    if kind == "video" and _mtf and _MT["ready"]:
        try:
            _sz = os.path.getsize(filename)
            if _sz <= _x_send_cap(file_size=_sz):
                _nm = (re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ",
                              _x_clean_title(title) or "").strip()
                       [:80].strip() or "video") + ".mp4"
                _mtf2 = (_mtf[0], _mtf[1], _nm, _mtf[3])
                _kb = _x_media_actions_kb("video")
                _msg = _x_mt_send_video(
                    chat_id, _mtf2, _media_caption(title=title), _kb,
                    (meta_hint or {}).get("thumb_file"),
                    (meta_hint or {}).get("width"),
                    (meta_hint or {}).get("height"),
                    duration or (meta_hint or {}).get("duration"),
                    mt_thumb=(meta_hint or {}).get("mt_thumb"))
                if _msg is not None:
                    print(f"[mt] sent via overlapped upload "
                          f"url={url}", flush=True)
                    if url and _msg.video.file_id:
                        _file_id_cache_store(
                            url, kind, _msg.video.file_id, title)
                    try:
                        _x_attach_media_actions(
                            chat_id, _msg, kind, None, url)
                    except Exception:
                        pass
                    return
        except Exception as _e:
            print(f"[mt] send failed, Bot API fallback: {_e}",
                  flush=True)
    if kind == "video":
        _mp4 = _x_ensure_mp4(filename)
        if _mp4:
            try:
                return send_file(chat_id, _mp4, title, url, duration,
                                 meta_hint=meta_hint)
            finally:
                try:
                    os.remove(_mp4)
                except OSError:
                    pass
    filename = _x_title_filename(filename, title)
    size = os.path.getsize(filename)
    cap = _x_send_cap(file_size=size)
    if _big_send:
        print(f"[send] cap check size={size // 1048576}MB "
              f"cap={cap // 1048576}MB fit={size > cap}",
              flush=True)
    if kind == "video" and size > cap:
        fitted = _x_fit_video(filename)
        if fitted:
            _fi = _x_fit_info_pop(fitted)
            if url:
                if _fi.get("lossless"):
                    _x_fh_note_set(
                        url,
                        f"الفيديو كان {size // 1048576}MB، بعته من "
                        f"غير إعادة ضغط (شلت الزيادات بس) وبقى "
                        f"{os.path.getsize(fitted) // 1048576}MB "
                        f"(الحد الحالي حوالي {_x_cap_mb()}MB).")
                else:
                    _x_fh_note_set(
                        url,
                        f"الفيديو كان {size // 1048576}MB، ضغطته "
                        f"لـ{os.path.getsize(fitted) // 1048576}MB "
                        f"بنفس الأبعاد وبأعلى جودة ممكنة عشان "
                        f"يتبعت (الحد الحالي حوالي "
                        f"{_x_cap_mb()}MB).")
            try:
                msg = _x_send_media_file(chat_id, "video", fitted,
                                         caption=_media_caption(title=title),
                                         duration_hint=duration,
                                         reply_markup=_x_media_actions_kb("video"))
            finally:
                try:
                    os.remove(fitted)
                except OSError:
                    pass
            if url:
                try:
                    _fid = getattr(getattr(msg, "video", None),
                                   "file_id", None)
                    if _fid:
                        _file_id_cache_store(url, kind, _fid, title)
                except Exception:
                    pass
            try:
                _x_attach_media_actions(chat_id, msg, kind, None, url)
            except Exception:
                pass
            return
    if kind == "document" and size > cap and _x_local_active():
        # Documents cannot be fitted; refuse locally instead of
        # burning an upload the server would reject. (Cloud mode keeps
        # the old path: Telegram itself rejects >50MB documents.)
        raise RuntimeError(f"document {size} bytes over send cap {cap}")
    if kind == "video":
        msg = _x_send_media_file(chat_id, "video", filename,
                                 caption=_media_caption(title=title),
                                 duration_hint=duration,
                                 meta_hint=meta_hint,
                                 reply_markup=_x_media_actions_kb("video"))
    elif kind == "audio":
        _akw = {"caption": _media_caption(title=title),
                "reply_markup": _x_media_actions_kb("audio")}
        if title:
            _akw["title"] = title[:200]
        if duration:
            _akw["duration"] = int(duration)
        msg = _x_send_media_file(chat_id, "audio", filename, **_akw)
    elif kind == "photo":
        msg = _x_send_media_file(chat_id, "photo", filename,
                                 caption=(title or "")[:200])
    else:
        msg = _x_send_media_file(chat_id, "document", filename,
                                 caption=(title or "")[:200])
    # Remember this file's file_id (never file_unique_id: it cannot be
    # used to send) so the next identical URL skips the upload.
    if url:
        fid = None
        try:
            media = getattr(msg, kind, None)
            if kind == "photo" and media:
                fid = media[-1].file_id  # largest size
            elif media:
                fid = getattr(media, "file_id", None)
        except Exception:
            fid = None
        if fid:
            _file_id_cache_store(url, kind, fid, title)
    # Additive (نور, 2026-12-04): contextual action buttons under the
    # delivered media. Best-effort; delivery above already succeeded.
    try:
        _x_attach_media_actions(chat_id, msg, kind, filename, url)
    except Exception:
        pass


_MEDIA_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".jpg", ".jpeg", ".png", ".webp", ".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac", ".gif")


def _new_media_files(before):
    # Files that appeared in DOWNLOAD_DIR during this download (a photo
    # post / carousel yields several images, not just the one
    # prepare_filename names). Sorted by size, biggest first.
    out = []
    try:
        for name in os.listdir(DOWNLOAD_DIR):
            if name in before:
                continue
            path = os.path.join(DOWNLOAD_DIR, name)
            if os.path.isfile(path) and name.lower().endswith(_MEDIA_EXTS) \
                    and not name.lower().startswith("thumb"):
                out.append(path)
    except OSError:
        pass
    out.sort(key=lambda p: os.path.getsize(p), reverse=True)
    return out


def _job_media_files(job_dir):
    """Media files inside ONE job's private output dir (audit
    2026-12-05: the shared-dir snapshot diff cross-grabbed files
    between parallel jobs — bulk sends duplicated/wrong files).
    Sorted by size, biggest first."""
    out = []
    try:
        for name in os.listdir(job_dir):
            path = os.path.join(job_dir, name)
            if os.path.isfile(path) and name.lower().endswith(_MEDIA_EXTS) \
                    and not name.lower().startswith("thumb"):
                out.append(path)
    except OSError:
        pass
    out.sort(key=lambda p: os.path.getsize(p), reverse=True)
    return out


def _x_clean_job_dir(job_dir):
    """Wipe one job's private output dir contents (failed-attempt
    cleanup that can never touch another job's files)."""
    try:
        for name in os.listdir(job_dir):
            p = os.path.join(job_dir, name)
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                pass
    except OSError:
        pass
    try:
        _x_janitor_cycle()
    except Exception:
        pass


def _is_cookie_failure(exc):
    msg = str(exc).lower()
    # "The page needs to be reloaded" is YouTube rejecting a stale
    # session without saying "sign in" outright - same remedy: try the
    # next cookie set, and alert the admin if all sets fail this way.
    return (
        "sign in to confirm" in msg
        or "confirm you're not a bot" in msg
        or "the page needs to be reloaded" in msg
    )


def _notify_admin(text):
    if not ADMIN_CHAT_ID:
        return
    try:
        bot.send_message(int(ADMIN_CHAT_ID), text)
    except Exception:
        pass


# ---- Self-healing: health record, adaptive switching, failure alerts ----
# The bot watches its own downloads and remembers what works. A small
# JSON file (next to the file_id cache, same persistence) keeps, per
# operation, the last 20 outcomes (ok/fail, seconds, note). From that:
#  - a strategy that failed 3 times in a row is skipped automatically
#    (e.g. YouTube audio-only formats: if they never match, the bot
#    goes straight to the combined video instead of wasting a download
#    attempt on them every tap);
#  - 3 consecutive failures of one operation alert the admin once an
#    hour with the last error, so a new breakage is noticed without
#    reading the console;
#  - /health reports uptime + per-operation success rate and speed.
# Nothing here changes a working download: it only records outcomes
# and skips strategies the record proves are currently broken.
_HEALTH_PATH = os.path.join(DOWNLOAD_DIR, "bot_health.json")
_HEALTH_MAX_OUTCOMES = 20
_HEALTH_FAIL_STREAK_ALERT = 3
_HEALTH_ALERT_EVERY_S = 3600
_health = None

_SITE_LABELS = {
    "youtube": "اليوتيوب",
    "instagram": "إنستجرام",
    "twitter": "تويتر",
    "tiktok": "تيك توك",
    "facebook": "فيسبوك",
    "soundcloud": "ساوند كلاود",
    "yt-audio": "صوت يوتيوب",
    "yt-video": "فيديو يوتيوب",
    "other": "التحميل",
}


def _site_key(url):
    u = (url or "").lower()
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "instagram.com" in u:
        return "instagram"
    if "twitter.com" in u or "x.com" in u:
        return "twitter"
    if "tiktok.com" in u:
        return "tiktok"
    if "facebook.com" in u or "fb.watch" in u:
        return "facebook"
    if "soundcloud.com" in u:
        return "soundcloud"
    if "dailymotion.com" in u:
        return "dailymotion"
    if "twitch.tv" in u:
        return "twitch"
    if "streamable.com" in u:
        return "streamable"
    if "9gag.com" in u:
        return "9gag"
    if "bsky.app" in u:
        return "bluesky"
    if "imgur.com" in u:
        return "imgur"
    if "vk.com" in u:
        return "vk"
    if "bandcamp.com" in u:
        return "bandcamp"
    if "ok.ru" in u:
        return "okru"
    if "snapchat.com" in u:
        return "snapchat"
    if "threads." in u:
        return "threads"
    if "kwai" in u:
        return "kwai"
    if "likee" in u:
        return "likee"
    if "pinterest." in u or "pin.it" in u:
        return "pinterest"
    if "dropbox.com" in u:
        return "dropbox"
    if "drive.google.com" in u:
        return "gdrive"
    if "onedrive" in u:
        return "onedrive"
    if "mediafire.com" in u:
        return "mediafire"
    if "pixeldrain.com" in u:
        return "pixeldrain"
    if "mega" ".nz" in u:
        return "mega"
    if "dai" ".ly" in u:
        return "dailymotion"
    if "1drv" ".ms" in u:
        return "onedrive"
    if "vkvideo.ru" in u:
        return "vk"
    return "other"


def _health_load():
    global _health
    if _health is None:
        _health = {}
        try:
            with open(_HEALTH_PATH, encoding="utf-8") as _f:
                _data = json.load(_f)
            if isinstance(_data, dict):
                _health = {k: v for k, v in _data.items() if isinstance(v, dict)}
        except Exception:
            _health = {}
    return _health


def _health_save():
    try:
        with open(_HEALTH_PATH, "w", encoding="utf-8") as _f:
            json.dump(_health_load(), _f)
    except Exception:
        pass


def _health_record(key, ok, seconds, note=""):
    """Record one outcome for an operation (e.g. 'youtube', 'yt-audio')."""
    try:
        h = _health_load()
        entry = h.setdefault(key, {"outcomes": [], "fails": 0, "oks": 0, "last_error": "", "last_alert": 0})
        entry["outcomes"].append({"ok": bool(ok), "s": round(float(seconds), 1), "note": _strip_ansi(note)[:80], "t": int(time.time())})
        del entry["outcomes"][:-_HEALTH_MAX_OUTCOMES]
        if ok:
            entry["oks"] = entry.get("oks", 0) + 1
            entry["fails"] = 0
        else:
            entry["fails"] = entry.get("fails", 0) + 1
            if note:
                entry["last_error"] = _strip_ansi(note)[:150]
        _health_save()
    except Exception:
        pass


def _health_fail_streak(key):
    try:
        return int(_health_load().get(key, {}).get("fails", 0))
    except Exception:
        return 0


def _health_stats(key):
    """(success_rate_0_1_or_None, avg_ok_seconds_or_None, fails) for a key."""
    try:
        entry = _health_load().get(key) or {}
        outcomes = entry.get("outcomes") or []
        if not outcomes:
            return None, None, 0
        oks = [o for o in outcomes if o.get("ok")]
        rate = len(oks) / len(outcomes)
        avg = sum(o.get("s", 0) for o in oks) / len(oks) if oks else None
        return rate, avg, int(entry.get("fails", 0))
    except Exception:
        return None, None, 0


def _health_maybe_alert(key, error_text):
    """Alert the admin once an hour when one operation fails repeatedly."""
    try:
        if _health_fail_streak(key) < _HEALTH_FAIL_STREAK_ALERT:
            return
        h = _health_load()
        entry = h.setdefault(key, {"outcomes": [], "fails": 0, "oks": 0, "last_error": "", "last_alert": 0})
        now = time.time()
        if now - float(entry.get("last_alert", 0)) < _HEALTH_ALERT_EVERY_S:
            return
        entry["last_alert"] = now
        _health_save()
        label = _SITE_LABELS.get(key, key)
        _notify_admin(f"⚠️ تنبيه: {label} بيفشل {_HEALTH_FAIL_STREAK_ALERT} مرات ورا بعض.\nآخر خطأ: {_strip_ansi(error_text)[:150]}\nالبوت بيكمل بالبدائل المتاحة.")
    except Exception:
        pass


def _clean_download_dir():
    # Wipe leftover downloads (including per-call subdirs left behind by
    # a crash mid-download, when the finally-cleanup never ran). The
    # file_id cache and the health record are kept: they are tiny text,
    # not downloads. Active downloads (registry) are never touched —
    # with the download lane running up to 8 jobs, a blanket wipe
    # would delete other users' in-flight files.
    for path in glob.glob(os.path.join(DOWNLOAD_DIR, "*")):
        if os.path.abspath(path) in (
            os.path.abspath(_FILE_ID_CACHE_PATH),
            os.path.abspath(_HEALTH_PATH),
        ):
            continue
        if _dl_is_active is not None and _dl_is_active(path):
            continue
        try:
            if os.path.isdir(path):
                shutil.rmtree(path, ignore_errors=True)
            else:
                os.remove(path)
        except OSError:
            pass


def _x_clean_attempt_files(before):
    """Remove only the files one failed attempt created (snapshot
    diff), registry-guarded; then run a janitor pass. Replaces the
    old blanket _clean_download_dir() on the cookie-failover path,
    which could delete concurrent jobs' files."""
    try:
        for name in os.listdir(DOWNLOAD_DIR):
            if name in before:
                continue
            p = os.path.join(DOWNLOAD_DIR, name)
            if _dl_is_active is not None and _dl_is_active(p):
                continue
            try:
                if os.path.isdir(p):
                    shutil.rmtree(p, ignore_errors=True)
                else:
                    os.remove(p)
            except OSError:
                pass
    except OSError:
        pass
    try:
        _x_janitor_cycle()
    except Exception:
        pass


def _tree_size(path):
    total = 0
    try:
        if os.path.isfile(path):
            return os.path.getsize(path)
        for dirpath, _d, filenames in os.walk(path):
            for name in filenames:
                try:
                    total += os.path.getsize(os.path.join(dirpath, name))
                except OSError:
                    pass
    except OSError:
        pass
    return total


_BOTAPI_MEDIA_SUBDIRS = ("videos", "documents", "audio", "photos",
                         "animations", "voice", "video_notes",
                         "stickers", "thumbnails", "profile_photos")

# Absolute safety floor: never delete a server file younger
# than this (an upload/getFile may still be writing it).
_BOTAPI_PRUNE_MIN_AGE_S = 120


def _x_prune_botapi_data(*, min_age_s=900, cap_bytes=150 * 1024 * 1024,
                         botapi_data=None, now=None, pressure=False,
                         target_free_bytes=None):
    """Prune temp copies the local Bot API server leaves behind.

    The server writes multipart uploads / getFile downloads under
    botapi-data/tmp and botapi-data/<token>/<media-subdir>/. Those
    copies are never reclaimed by the bot, so on a 1GB quota they
    silently eat the send headroom (2026-12-05: botapi-data hit
    340MB — the 340MB Pixeldrain video cached by a tool getFile —
    and a 3.4MB IG reel was admission-denied at free=138MB while
    the old prune freed 0MB because media files younger than 1h
    were exempt even in the aggressive pass).

    Rules: tmp files older than min_age_s go; media-subdir files
    older than min_age_s go when the tree exceeds cap_bytes
    (oldest first); under pressure (free space critical) media
    files go LARGEST-first regardless of the cap until
    target_free_bytes is reached. Nothing younger than
    _BOTAPI_PRUNE_MIN_AGE_S is ever touched (in-flight server
    writes), and session/db files (td.binlog, *.db, anything
    outside tmp and the media subdirs) are NEVER touched.
    Deleting a media file the bot hardlinked for a tool is safe
    (the link keeps the inode). Returns bytes freed."""
    data_dir = botapi_data or _BOT_API_DATA_DIR
    now = time.time() if now is None else now
    freed = 0
    tmp_dir = os.path.join(data_dir, "tmp")

    def _files_by_age(root):
        out = []
        try:
            for dirpath, _d, filenames in os.walk(root):
                for name in filenames:
                    p = os.path.join(dirpath, name)
                    try:
                        out.append((os.path.getmtime(p), os.path.getsize(p), p))
                    except OSError:
                        pass
        except OSError:
            pass
        return sorted(out)

    def _media_files():
        out = []
        try:
            for entry in os.listdir(data_dir):
                token_dir = os.path.join(data_dir, entry)
                if not os.path.isdir(token_dir) or entry == "tmp":
                    continue
                for sub in _BOTAPI_MEDIA_SUBDIRS:
                    out += _files_by_age(os.path.join(token_dir, sub))
        except OSError:
            pass
        return out

    def _remove(p, size):
        nonlocal freed
        try:
            os.remove(p)
            freed += size
            return True
        except OSError:
            return False

    def _eligible(mtime):
        return now - mtime > max(min_age_s, _BOTAPI_PRUNE_MIN_AGE_S) \
            or (pressure and now - mtime > _BOTAPI_PRUNE_MIN_AGE_S)

    for mtime, size, p in _files_by_age(tmp_dir):
        if _eligible(mtime):
            _remove(p, size)
    total = _tree_size(data_dir)
    if total > cap_bytes:
        for mtime, size, p in _files_by_age(tmp_dir):
            if total <= cap_bytes:
                break
            if _remove(p, size):
                total -= size
    if total > cap_bytes:
        for mtime, size, p in sorted(_media_files()):
            if total <= cap_bytes:
                break
            if _eligible(mtime) and _remove(p, size):
                total -= size
    if pressure and target_free_bytes:
        # Largest-first until the free-space target is met.
        for mtime, size, p in sorted(_media_files(),
                                     key=lambda t: -t[1]):
            if _x_free_disk() >= target_free_bytes:
                break
            if now - mtime > _BOTAPI_PRUNE_MIN_AGE_S:
                _remove(p, size)
    if freed:
        print(f"[botapi] pruned server temp copies: freed "
              f"{freed // 1048576}MB (botapi-data now "
              f"{_tree_size(data_dir) // 1048576}MB)", flush=True)
    return freed


# Bot-owned temp dir prefixes under /tmp (tempfile.mkdtemp call
# sites). /tmp has its own small effective quota on Botkeep
# (~300MB), separate from the workspace quota — downloads live in
# the workspace now, but these leftovers still need reclaiming.
_X_TMP_PREFIXES = ("selftest-", "ig-selftest-", "ig_retry_", "xtrans_")


def _x_tmp_free_bytes():
    try:
        st = os.statvfs("/tmp")
        return st.f_bavail * st.f_frsize
    except OSError:
        return None


def _x_sweep_tmp_leftovers(now=None, min_age_s=600):
    """Remove stale bot-owned temp dirs under /tmp (registry-guarded).
    Returns freed bytes."""
    now = time.time() if now is None else now
    freed = 0
    try:
        names = os.listdir("/tmp")
    except OSError:
        return 0
    for name in names:
        if not name.startswith(_X_TMP_PREFIXES):
            continue
        p = os.path.join("/tmp", name)
        try:
            if now - os.path.getmtime(p) < min_age_s:
                continue
        except OSError:
            continue
        if _dl_is_active is not None and _dl_is_active(p):
            continue
        size = _tree_size(p)
        shutil.rmtree(p, ignore_errors=True)
        if not os.path.exists(p):
            freed += size
    return freed


def _x_deep_clean(*, home=None, download_dir=None, user_home=None,
                  botapi_data=None, now=None):
    """Startup deep-clean (clean-state rule, round 3). The old wipe
    only cleared the downloads dir; pip cache, *.part files under
    home, stale botapi-data/tmp and __pycache__ regrowth kept eating
    the 1GB quota between restarts. Logs freed MB per category.
    Keepers: file_id cache, health record, fonts, botapi session/db
    files, chunks manifest. Returns {category: freed_bytes}."""
    home = home or _BOT_API_BASE_DIR
    download_dir = download_dir or DOWNLOAD_DIR
    user_home = user_home or os.path.expanduser("~")
    botapi_data = botapi_data or _BOT_API_DATA_DIR
    now = time.time() if now is None else now
    freed = {}

    def _rm_tree(path):
        size = _tree_size(path)
        shutil.rmtree(path, ignore_errors=True)
        return size if not os.path.exists(path) else 0

    def _rm_file(path):
        try:
            size = os.path.getsize(path)
            os.remove(path)
            return size
        except OSError:
            return 0

    # 1) Downloads tree (dirs included), keepers preserved.
    keep = {os.path.abspath(os.path.join(download_dir, "file_id_cache.json")),
            os.path.abspath(os.path.join(download_dir, "bot_health.json")),
            os.path.abspath(os.path.join(download_dir, "pylibs"))}
    cat = 0
    try:
        for name in os.listdir(download_dir):
            p = os.path.join(download_dir, name)
            if os.path.abspath(p) in keep or name.endswith(".ttf"):
                continue
            cat += _rm_tree(p) if os.path.isdir(p) else _rm_file(p)
    except OSError:
        pass
    freed["downloads"] = cat
    # Legacy /tmp/downloads (pre-round-3 location): wipe leftovers so
    # they stop counting against any shared quota.
    cat = 0
    if os.path.abspath(download_dir) != "/tmp/downloads":
        try:
            for name in os.listdir("/tmp/downloads"):
                p = os.path.join("/tmp/downloads", name)
                cat += _rm_tree(p) if os.path.isdir(p) else _rm_file(p)
        except OSError:
            pass
    freed["legacy_tmp"] = cat
    # Bot mkdtemp leftovers under /tmp (own small quota there).
    freed["tmp_leftovers"] = _x_sweep_tmp_leftovers(now=now, min_age_s=0)
    # 2) pip cache (Botkeep reinstalls deps on deploy; the cache is
    # pure quota waste afterwards).
    cat = 0
    for base in {user_home, home}:
        cat += _rm_tree(os.path.join(base, ".cache", "pip"))
    freed["pip_cache"] = cat
    # 3) Partial-download artifacts anywhere under home.
    cat = 0
    for dirpath, _d, filenames in os.walk(home):
        for name in filenames:
            if name.endswith((".part", ".ytdl")) or ".part-Frag" in name:
                p = os.path.join(dirpath, name)
                try:
                    cat += os.path.getsize(p)
                    os.remove(p)
                except OSError:
                    pass
    freed["partials"] = cat
    # 4) __pycache__ regrowth (regenerates on import).
    cat = 0
    for dirpath, dirnames, _f in os.walk(home):
        if "__pycache__" in dirnames:
            cat += _rm_tree(os.path.join(dirpath, "__pycache__"))
            dirnames.remove("__pycache__")
    freed["pycache"] = cat
    # 4b) WitAnime browser payload (disabled 2026-12-07: blocked
    # egress + disk starvation). Remove the whole pylibs browser
    # stack so the 1GB quota serves downloads again.
    cat = 0
    _pyl = os.path.join(DOWNLOAD_DIR, "pylibs")
    for _n in ("pw-browsers", "patchright", "playwright",
               "libs-root", "debs", "tmp", "pip-cache"):
        cat += _rm_tree(os.path.join(_pyl, _n))
    try:
        for _n in os.listdir(_pyl):
            if _n.startswith(("patchright-", "playwright-")):
                cat += _rm_tree(os.path.join(_pyl, _n))
    except OSError:
        pass
    freed["wa_browser"] = cat
    # 5) Local Bot API server temp copies older than 1h.
    freed["botapi_tmp"] = _x_prune_botapi_data(
        min_age_s=3600, botapi_data=botapi_data, now=now)
    parts = ", ".join(f"{k}={v // 1048576}MB"
                      for k, v in freed.items() if v > 0)
    print(f"[disk] startup deep-clean freed "
          f"{sum(freed.values()) // 1048576}MB ({parts or 'nothing'})",
          flush=True)
    return freed


# --- Permanent disk janitor (نور, 2026-12-05: "خلى التنضيف شغال
# ع طول او مايخليهوش يتملي") -------------------------------------
# A background thread runs _x_janitor_cycle every 2 minutes so the
# 1GB quota can never silently fill: stale partials/temp files
# (>10min, outside active downloads), botapi-data/tmp (>30min,
# 150MB cap), pip/http caches when free <250MB, __pycache__ when
# free <200MB, aggressive sweep when free <150MB. Active paths are
# registered by every download (downloader registry) and are never
# touched. Admission control (_x_admit + downloader.admit) runs
# the janitor immediately before any download that might not fit.
_JANITOR_INTERVAL_S = 120
_TEMP_FILE_PATTERNS = (".part", ".ytdl", ".fit.mp4")


def _x_janitor_temp_sweep(download_dir, now, max_age_s):
    freed = 0
    try:
        for dirpath, dirnames, filenames in os.walk(download_dir):
            for name in filenames:
                p = os.path.join(dirpath, name)
                is_temp = (name.endswith(_TEMP_FILE_PATTERNS)
                           or ".part-Frag" in name
                           or (name.startswith("fb_")
                               and ("_v." in name or "_a." in name)))
                if not is_temp or _dl_is_active(p):
                    continue
                try:
                    if now - os.path.getmtime(p) > max_age_s:
                        freed += os.path.getsize(p)
                        os.remove(p)
                except OSError:
                    pass
        for name in os.listdir(download_dir):
            p = os.path.join(download_dir, name)
            if not os.path.isdir(p):
                continue
            if not name.startswith(("race", "dl-", "gdl")):
                continue
            if _dl_is_active(p):
                continue
            try:
                if now - os.path.getmtime(p) > max_age_s:
                    freed += _tree_size(p)
                    shutil.rmtree(p, ignore_errors=True)
            except OSError:
                pass
    except OSError:
        pass
    return freed


def _x_janitor_cycle(*, home=None, download_dir=None, user_home=None,
                     botapi_data=None, quota_bytes=None, now=None):
    """One janitor pass. Returns (freed_bytes, free_after_bytes).
    Watermark logging: [janitor] on every action; top-5 consumers
    when free stays <100MB afterwards."""
    home = home or _BOT_API_BASE_DIR
    download_dir = download_dir or DOWNLOAD_DIR
    user_home = user_home or os.path.expanduser("~")
    botapi_data = botapi_data or _BOT_API_DATA_DIR
    now = time.time() if now is None else now
    freed = 0
    actions = []

    def _free_now():
        if _dl_disk_report is not None:
            return _dl_disk_report(download_dir, home=home,
                                   quota_bytes=quota_bytes,
                                   force=True)["effective_free"]
        return _x_free_disk()

    f = _x_janitor_temp_sweep(download_dir, now, 600)
    if f:
        freed += f
        actions.append(f"temp={f // 1048576}MB")
    # /tmp leftovers: bot mkdtemp dirs (selftest/ig-retry/transcode)
    # live under /tmp's own small quota; reclaim stale ones too.
    f = _x_sweep_tmp_leftovers(now=now, min_age_s=600)
    if f:
        freed += f
        actions.append(f"tmp={f // 1048576}MB")
    f = _x_prune_botapi_data(min_age_s=1800, botapi_data=botapi_data,
                             now=now)
    if f:
        freed += f
        actions.append(f"botapi={f // 1048576}MB")
    free = _free_now()
    if free < 250 * 1024 * 1024:
        # Pressure prune: the server's media cache is the
        # biggest reclaimable chunk (340MB on 2026-12-05) —
        # largest-first until 250MB is free again. Runs
        # before cache/pycache passes (bigger, safer win).
        f = _x_prune_botapi_data(
            min_age_s=_BOTAPI_PRUNE_MIN_AGE_S,
            cap_bytes=50 * 1024 * 1024, botapi_data=botapi_data,
            now=now, pressure=True,
            target_free_bytes=250 * 1024 * 1024)
        if f:
            freed += f
            actions.append(f"botapi-pressure={f // 1048576}MB")
        free = _free_now()
    if free < 250 * 1024 * 1024:
        f = 0
        for base in {user_home, home}:
            for rel in ((".cache", "pip"), (".cache", "yt-dlp"),
                        (".cache", "http-v2")):
                p = os.path.join(base, *rel)
                sz = _tree_size(p)
                shutil.rmtree(p, ignore_errors=True)
                if not os.path.exists(p):
                    f += sz
        if f:
            freed += f
            actions.append(f"caches={f // 1048576}MB")
        free = _free_now()
    if free < 200 * 1024 * 1024:
        f = 0
        for dirpath, dirnames, _files in os.walk(home):
            if "__pycache__" in dirnames:
                p = os.path.join(dirpath, "__pycache__")
                if not _dl_is_active(p):
                    sz = _tree_size(p)
                    shutil.rmtree(p, ignore_errors=True)
                    if not os.path.exists(p):
                        f += sz
                dirnames.remove("__pycache__")
        if f:
            freed += f
            actions.append(f"pycache={f // 1048576}MB")
        free = _free_now()
    if free < 150 * 1024 * 1024:
        f = _x_janitor_temp_sweep(download_dir, now, 0)
        f += _x_prune_botapi_data(
            min_age_s=_BOTAPI_PRUNE_MIN_AGE_S,
            cap_bytes=50 * 1024 * 1024,
            botapi_data=botapi_data, now=now, pressure=True,
            target_free_bytes=250 * 1024 * 1024)
        if f:
            freed += f
            actions.append(f"aggressive={f // 1048576}MB")
        free = _free_now()
    if freed or free < 250 * 1024 * 1024:
        print(f"[janitor] freed={freed // 1048576}MB "
              f"free={free // 1048576}MB "
              f"actions={','.join(actions) or 'none'}", flush=True)
    if free < 100 * 1024 * 1024 and _dl_log_top is not None:
        _dl_log_top("janitor: free still low", n=5,
                    directory=download_dir, home=home,
                    quota_bytes=quota_bytes)
    return freed, free


def _x_janitor_loop():
    while True:
        time.sleep(_JANITOR_INTERVAL_S)
        try:
            _x_janitor_cycle()
        except Exception as exc:
            print(f"[janitor] cycle failed: {exc}", flush=True)


# --- Watchdog (round 3): the server must never stop or crash ---
_WATCHDOG_STATE = {"getme_fails": 0, "ram_hot": False}


def _x_warp_alive():
    import socket
    try:
        with socket.create_connection(("127.0.0.1", 1080), timeout=3):
            return True
    except OSError:
        return False


def _x_ram_relief():
    """Automatic RAM relief (نور 2026-12-11: "خلي الذاكره تقل
    تلقائي"): when RAM crosses 85%, collect garbage, return
    freed arenas to the OS, trim caches; above 92% also drop
    the spare MTProto upload connection. Runs every watchdog
    cycle (60s); actions logged as [ram]."""
    try:
        ram = _x_ram_used_pct()
    except Exception:
        return
    if ram < 85:
        return
    import gc as _gc
    _gc.collect()
    try:
        import ctypes as _ct
        _ct.CDLL("libc.so.6").malloc_trim(0)
    except Exception:
        pass
    _acts = ["gc", "malloc_trim"]
    try:
        with _IG_EXTRACT_CACHE_LOCK:
            _now = time.monotonic()
            _dead = [k for k, v in _IG_EXTRACT_CACHE.items()
                     if _now - v[1] > _IG_EXTRACT_TTL]
            for _k in _dead:
                _IG_EXTRACT_CACHE.pop(_k, None)
            if ram > 92 and len(_IG_EXTRACT_CACHE) > 4:
                _old = sorted(_IG_EXTRACT_CACHE.items(),
                              key=lambda kv: kv[1][1])
                for _k, _v in _old[:len(_old) // 2]:
                    _IG_EXTRACT_CACHE.pop(_k, None)
        _acts.append("extract-cache-trim")
    except Exception:
        pass
    try:
        _x_prune_botapi_data()
        _acts.append("botapi-prune")
    except Exception:
        pass
    if ram > 92:
        try:
            _pool = _MT.get("pool") or []
            if len(_pool) > 1:
                _spare = _pool.pop()
                _x_mt_run(_spare.disconnect(), timeout=10)
                _acts.append("mt-pool-drop")
        except Exception:
            pass
    print(f"[ram] {ram:.0f}% -> relief: {','.join(_acts)}",
          flush=True)


def _x_watchdog_cycle():
    """One watchdog pass (60s): getMe health (local server restart
    on repeated failure), WARP SOCKS5 liveness (rotate on death),
    RAM watermark logging. Every action logged as [watchdog]."""
    # RAM watermark (state changes only, no spam).
    ram = _x_ram_used_pct()
    _x_ram_relief()
    hot = ram > _RAM_HEAVY_PAUSE_PCT
    if hot != _WATCHDOG_STATE["ram_hot"]:
        _WATCHDOG_STATE["ram_hot"] = hot
        print(f"[watchdog] ram={ram:.0f}% "
              f"{'heavy merges paused' if hot else 'heavy merges resumed'}",
              flush=True)
    # WARP liveness.
    if _ensure_warp is not None and not _x_warp_alive():
        print("[watchdog] WARP SOCKS5 not responding; restarting WARP",
              flush=True)
        try:
            if _rotate_warp is not None:
                _rotate_warp()
            else:
                _ensure_warp()
            print(f"[watchdog] WARP restart -> alive={_x_warp_alive()}",
                  flush=True)
        except Exception as exc:
            print(f"[watchdog] WARP restart failed: {exc}", flush=True)
    # getMe health.
    try:
        bot.get_me()
        if _WATCHDOG_STATE["getme_fails"]:
            print("[watchdog] getMe recovered", flush=True)
        _WATCHDOG_STATE["getme_fails"] = 0
    except Exception as exc:
        _WATCHDOG_STATE["getme_fails"] += 1
        print(f"[watchdog] getMe failed "
              f"({_WATCHDOG_STATE['getme_fails']}x): {str(exc)[:100]}",
              flush=True)
        if (_WATCHDOG_STATE["getme_fails"] >= 3 and _BOT_API_LOCAL
                and _bot_api_proc is not None
                and _bot_api_proc.poll() is None):
            # Server process alive but unresponsive: restart it
            # (the supervisor only handles process death).
            print("[watchdog] local Bot API server hung; restarting",
                  flush=True)
            _bot_api_set_ready(False)
            _bot_api_stop_server()
            if _bot_api_start_server():
                _bot_api_set_ready(True)
                _WATCHDOG_STATE["getme_fails"] = 0
                print(_bot_api_mode_line(), flush=True)
            else:
                print("[watchdog] local server restart failed; "
                      "supervisor will keep retrying", flush=True)
    # Pump the download lane: RAM/reservation conditions may have
    # cleared since the last submit (a queued heavy must not wait
    # for the next request to start).
    _mgr = globals().get("_JOBMGR")
    if _mgr is not None:
        try:
            _mgr.pump()
        except Exception as exc:
            print(f"[watchdog] lane pump failed: {exc}", flush=True)


def _x_watchdog_loop():
    while True:
        time.sleep(60)
        try:
            _x_watchdog_cycle()
        except Exception as exc:
            print(f"[watchdog] cycle failed: {exc}", flush=True)


# Tool-output reservations (2026-12-05 IG-vs-compress lesson):
# a running tool encode registers its expected output size +
# path, so admission for DOWNLOADS sees the bytes the tool
# will still write (est - written) instead of admitting into
# space that is about to vanish. Downloads keep priority:
# tools additionally require 120MB of download headroom.
_X_TOOL_RESERVATIONS = {}
_X_TOOL_RES_LOCK = threading.Lock()
_TOOL_HEADROOM_BYTES = 120 * 1024 * 1024


def _x_tool_reserve(token, est_bytes, path=None):
    with _X_TOOL_RES_LOCK:
        _X_TOOL_RESERVATIONS[token] = (int(est_bytes or 0), path)


def _x_tool_release(token):
    if not token:
        return
    with _X_TOOL_RES_LOCK:
        _X_TOOL_RESERVATIONS.pop(token, None)


def _x_tool_remaining(exclude=None):
    total = 0
    with _X_TOOL_RES_LOCK:
        items = list(_X_TOOL_RESERVATIONS.items())
    for token, (est, path) in items:
        if token == exclude:
            continue
        written = 0
        if path:
            try:
                written = os.path.getsize(path)
            except OSError:
                written = 0
        total += max(0, est - written)
    return total


def _x_admit(reserve_bytes, tag="download", wait_s=20,
             tool_token=None):
    """Admission control for main.py download paths (all platforms):
    reserve = the route requirement (round 4: e.g. streaming pair
    + 30MB — no stacked 100/200MB safeties; the janitor's own
    free<250MB trigger stays). Short -> janitor immediately ->
    brief queue (another job may finish and clean) -> deny. A
    small download must never be blocked by another platform's
    leftovers: the janitor runs first. Effective free subtracts
    tool outputs still to be written (tool_token excludes the
    caller's own reservation)."""
    reserve = max(0, int(reserve_bytes or 0))
    need = reserve + _SEND_MARGIN_BYTES

    def _free_eff():
        return _x_free_disk() - _x_tool_remaining(tool_token)

    free = _free_eff()
    if free < need:
        print(f"[admit] {tag}: free={free // 1048576}MB < need="
              f"{need // 1048576}MB; running janitor", flush=True)
        _x_janitor_cycle()
        free = _free_eff()
    waited = 0
    while free < need and waited < wait_s:
        time.sleep(5)
        waited += 5
        free = _free_eff()
    ok = free >= need
    print(f"[disk] fit route={tag} reserve={reserve // 1048576}MB "
          f"need={need // 1048576}MB free={free // 1048576}MB ok={ok}",
          flush=True)
    if not ok and _dl_log_top is not None:
        _dl_log_top(f"admission denied ({tag})", n=5, directory=DOWNLOAD_DIR)
    return ok


# --- Request management (نور: "حط حل يخلي السيرفر يتعامل مع كل
# طلب بذكاء وماتوقفش او يقع ويكون ف حلول للضغط ع السيرفر بدون
# تقليل السرعه") -------------------------------------------------
# 0.5 vCore / 512MB RAM tuning: 3 concurrent downloads; sends via
# the local Bot API server are not semaphore-limited. Fairness:
# 1 active HEAVY download per user (small jobs always pass).
# Identical concurrent links coalesce into ONE download (waiters
# get hardlinks — zero extra disk, zero extra bandwidth). Small
# jobs jump ahead of queued large ones (perceived speed for the
# common <=100MB case). RAM >85% pauses STARTING new heavy work;
# in-flight downloads are never throttled or killed. Excess
# requests queue with a status note instead of failing.
# Three lanes (نور, 2026-12-05: many groups, many users; up to 8
# simultaneous ~50MB downloads at full speed, delete-after-send):
#   download lane  — adaptive concurrency 4 -> 8 while reserved
#                    in-flight bytes <= free - 100MB, RAM <80% and
#                    measured throughput >= 1.5MB/s; scales down
#                    when any bound trips. Admission reserves the
#                    expected size (probe) or 60MB when unknown.
#   processing lane— merges/re-encodes serialized to 2 (0.5 vCore):
#                    downloader.PROCESSING_SEM gates stream merges
#                    and every _x_run_ffmpeg call.
#   send lane      — file:// sends parallel (network-bound), capped
#                    at 8 in flight; each file deleted right after
#                    its confirmed send (caller finally blocks).
# Coalescing is global across chats (same URL in 5 groups = 1
# download, 5 sends); the file_id cache is global too. Fairness:
# 1 heavy slot per requesting user; small jobs first. The
# backpressure note appears only after a >30s queue wait.
_DL_LANE_START = 4
_DL_LANE_MAX = 8
_DL_LANE_MIN = 2
_DL_RESERVE_DEFAULT = 60 * 1024 * 1024
_DL_RESERVE_SAFETY = 100 * 1024 * 1024
_DL_RAM_SCALE_PCT = 80.0
_DL_TPUT_MIN_MBPS = 1.5
_QUEUE_NOTICE_S = 30.0
_HEAVY_BYTES = 100 * 1024 * 1024
_HEAVY_DURATION_S = 600
_RAM_HEAVY_PAUSE_PCT = 85.0
_SEND_SEM = threading.Semaphore(8)
_RAM_CACHE = {"at": 0.0, "pct": 0.0}


def _x_ram_used_pct():
    now = time.monotonic()
    if now - _RAM_CACHE["at"] < 5:
        return _RAM_CACHE["pct"]
    pct = 0.0
    # Container cgroup first: /proc/meminfo on Botkeep shows the
    # HOST's RAM (95% from other tenants), which throttled our
    # lanes for no reason (نور 2026-12-11).
    try:
        _cur = _max = None
        for _cp, _mp in (
                ("/sys/fs/cgroup/memory.current",
                 "/sys/fs/cgroup/memory.max"),
                ("/sys/fs/cgroup/memory/memory.usage_in_bytes",
                 "/sys/fs/cgroup/memory/memory.limit_in_bytes")):
            try:
                with open(_cp) as _f:
                    _cur = int(_f.read().strip())
                # memory.current includes page cache: a 194MB
                # download alone pinned RAM at 100% and triggered
                # relief loops (نور 2026-12-12). Subtract
                # inactive_file (reclaimable cache) like
                # MemAvailable does.
                try:
                    _stat_path = _cp.rsplit("/", 1)[0] + "/memory.stat"
                    with open(_stat_path) as _sf:
                        for _line in _sf:
                            _parts = _line.split()
                            if len(_parts) == 2 and _parts[0] in (
                                    "inactive_file",
                                    "total_inactive_file"):
                                _cur = max(0, _cur - int(_parts[1]))
                                break
                except Exception:
                    pass
                with open(_mp) as _f:
                    _raw = _f.read().strip()
                _max = int(_raw) if _raw.isdigit() else None
                if _cur and _max and _max < (1 << 62):
                    break
                _cur = _max = None
            except Exception:
                _cur = _max = None
        if _cur and _max:
            pct = 100.0 * _cur / _max
        else:
            raise ValueError("no cgroup")
    except Exception:
        try:
            info = {}
            with open("/proc/meminfo") as f:
                for line in f:
                    parts = line.split(":")
                    if len(parts) == 2:
                        info[parts[0]] = int(parts[1].split()[0])
            total = info.get("MemTotal", 0)
            avail = info.get("MemAvailable", 0)
            if total > 0:
                pct = 100.0 * (1 - avail / total)
        except Exception:
            pct = 0.0
    _RAM_CACHE.update({"at": now, "pct": pct})
    return pct


class _JobManager:
    """Download lane: adaptive concurrency with byte reservations.

    Starts at 4 parallel downloads, scales to 8 while RAM <80%,
    measured throughput stays >=1.5MB/s and reservations fit the
    governing free space; scales down when any bound trips. A job
    starts only when reserved_inflight + its reserve fits
    free - 100MB (a lone oversize job may still start when nothing
    else runs — its inner admission picks a fitting route).
    In-flight work is never throttled or killed."""

    def __init__(self, start_limit=_DL_LANE_START, max_limit=_DL_LANE_MAX):
        self._cond = threading.Condition()
        self._limit = start_limit
        self._max_limit = max_limit
        self._running = 0
        self._queue = []
        self._seq = 0
        self._inflight = {}       # key -> job (coalescing, global)
        self._heavy_by_user = {}  # user_id -> active heavy count
        self._tput_ema = None     # measured MB/s across completions
        self._reserved = 0        # bytes reserved by running jobs
        self._last_janitor_at = 0.0
        self.peak_running = 0     # evidence for tests/logs
        self.peak_reserved = 0

    # -- scheduling -------------------------------------------------
    def _reserved_locked(self):
        return self._reserved

    def _adapt_locked(self):
        ram = _x_ram_used_pct()
        tput_ok = (self._tput_ema is None
                   or self._tput_ema >= _DL_TPUT_MIN_MBPS)
        if ram >= _DL_RAM_SCALE_PCT or not tput_ok:
            if self._limit > _DL_LANE_MIN:
                self._limit -= 1
                print(f"[lane] download limit -> {self._limit} "
                      f"(ram={ram:.0f}% tput="
                      f"{self._tput_ema if self._tput_ema is None else round(self._tput_ema, 2)}MB/s)",
                      flush=True)
        elif self._queue and self._running >= self._limit \
                and self._limit < self._max_limit:
            self._limit += 1
            print(f"[lane] download limit -> {self._limit} "
                  f"(ram={ram:.0f}% tput="
                  f"{self._tput_ema if self._tput_ema is None else round(self._tput_ema, 2)}MB/s)",
                  flush=True)

    def _pick_next_locked(self):
        """Next runnable job: small before heavy (shortest-job
        preference), FIFO within a class; per-user heavy limit, the
        RAM watermark (limits heavy parallelism, never starves) and
        the byte-reservation bound gate starts."""
        ram_hot = _x_ram_used_pct() > _RAM_HEAVY_PAUSE_PCT
        heavy_running = sum(self._heavy_by_user.values())
        free = _x_free_disk()
        reserved = self._reserved_locked()
        blocked_by_reserve = False
        for job in sorted(self._queue,
                          key=lambda j: (1 if j["heavy"] else 0, j["seq"])):
            if job["heavy"]:
                if ram_hot and heavy_running >= 1:
                    continue
                if self._heavy_by_user.get(job["user"], 0) >= 1:
                    continue
            if self._running > 0 and \
                    reserved + job["reserve"] > free - _DL_RESERVE_SAFETY:
                blocked_by_reserve = True
                continue
            return job
        if blocked_by_reserve:
            self._maybe_janitor_locked()
        return None

    def _maybe_janitor_locked(self):
        now = time.monotonic()
        if now - self._last_janitor_at < 30:
            return
        self._last_janitor_at = now
        threading.Thread(target=self._janitor_then_pump,
                         daemon=True).start()

    def _janitor_then_pump(self):
        try:
            _x_janitor_cycle()
        except Exception as e:
            print(f"[lane] janitor trigger failed: {e}", flush=True)
        with self._cond:
            self._pump_locked()
            self._cond.notify_all()

    def _pump_locked(self):
        self._adapt_locked()
        while self._running < self._limit:
            job = self._pick_next_locked()
            if job is None:
                return
            self._queue.remove(job)
            job["state"] = "running"
            self._running += 1
            self._reserved += job["reserve"]
            self.peak_running = max(self.peak_running, self._running)
            self.peak_reserved = max(self.peak_reserved,
                                     self._reserved_locked())
            if job["heavy"]:
                self._heavy_by_user[job["user"]] = \
                    self._heavy_by_user.get(job["user"], 0) + 1
            threading.Thread(target=self._run, args=(job,),
                             daemon=True).start()

    def _run(self, job):
        started = time.monotonic()
        try:
            job["result"] = job["fn"]()
        except Exception as exc:
            job["exc"] = exc
        elapsed = time.monotonic() - started
        # Throughput sample for lane adaptation (bytes produced).
        try:
            files = job["result"][0] if isinstance(job["result"], tuple) \
                else job["result"]
            total = sum(os.path.getsize(p) for p in (files or [])
                        if p and os.path.exists(p))
            if total > 1048576 and elapsed > 0.2:
                mbps = total / elapsed / 1048576
                self._tput_ema = mbps if self._tput_ema is None else \
                    0.3 * mbps + 0.7 * self._tput_ema
        except Exception:
            pass
        with self._cond:
            job["state"] = "done"
            self._running -= 1
            self._reserved -= job["reserve"]
            if job["heavy"]:
                n = self._heavy_by_user.get(job["user"], 0) - 1
                if n <= 0:
                    self._heavy_by_user.pop(job["user"], None)
                else:
                    self._heavy_by_user[job["user"]] = n
            self._pump_locked()
            self._cond.notify_all()

    def pump(self):
        with self._cond:
            self._pump_locked()
            self._cond.notify_all()

    # -- public -----------------------------------------------------
    def submit(self, key, user_id, heavy, fn, on_queued=None,
               reserve_bytes=None):
        """Run fn under the lane/fairness rules. Duplicate keys
        coalesce globally: fn runs once; every waiter gets
        hardlinked copies of the produced files (fn must return a
        list of file paths, or a (files, extra) tuple). Returns
        fn's result with waiter-owned file paths. Raises fn's
        exception. reserve_bytes = expected peak (probe size);
        unknown downloads reserve 60MB."""
        with self._cond:
            job = self._inflight.get(key) if key else None
            if job is None:
                self._seq += 1
                job = {"key": key, "user": user_id, "heavy": bool(heavy),
                       "fn": fn, "seq": self._seq, "state": "queued",
                       "result": None, "exc": None, "waiters": 0,
                       "linked": 0,
                       "reserve": int(reserve_bytes
                                      or _DL_RESERVE_DEFAULT)}
                if key:
                    self._inflight[key] = job
                self._queue.append(job)
                self._pump_locked()
            job["waiters"] += 1
            queued_at = time.monotonic()
            notified = False
            while job["state"] != "done":
                self._cond.wait(timeout=2)
                if (not notified and on_queued is not None
                        and job["state"] == "queued"
                        and time.monotonic() - queued_at > _QUEUE_NOTICE_S):
                    notified = True
                    try:
                        on_queued()
                    except Exception:
                        pass
            exc = job["exc"]
            result = job["result"]
            job["linked"] += 1
            last_linker = job["linked"] >= job["waiters"]
            if last_linker and key:
                self._inflight.pop(key, None)
        if exc is not None:
            raise exc
        return self._waiter_result(result, last_linker)

    @staticmethod
    def _waiter_result(result, last_linker):
        """Give the waiter its own hardlinks to the job's files so
        each chat's send+delete cycle is independent. Originals are
        removed by the last linker (links keep the inode alive)."""
        if isinstance(result, tuple):
            files, extra = result
            return _JobManager._link_files(files, last_linker), extra
        return _JobManager._link_files(result, last_linker)

    @staticmethod
    def _link_files(files, last_linker):
        if not files:
            return files
        out = []
        for p in files:
            if not p or not os.path.exists(p):
                out.append(p)
                continue
            base, ext = os.path.splitext(p)
            link = f"{base}.w{secrets.token_hex(3)}{ext}"
            try:
                os.link(p, link)
                out.append(link)
                # Prefetch (meta+thumb) was registered under the
                # original path during the download; clone it to
                # the waiter's hardlink or the send path re-probes
                # and re-extracts serially (Botkeep 2026-12-05:
                # thumb extracted twice, +2.5s serial).
                _clone = globals().get("_x_prefetch_clone_for_link")
                if _clone is not None:
                    _clone(p, link)
            except OSError:
                out.append(p)
        if last_linker:
            for p in files:
                try:
                    os.remove(p)
                except OSError:
                    pass
                _pop = globals().get("_x_prefetch_pop")
                if _pop is not None:
                    _ent = _pop(p)
                    _th = (_ent or {}).get("thumb")
                    if _th:
                        try:
                            os.remove(_th)
                        except OSError:
                            pass
        return out

    def stats(self):
        with self._cond:
            return {"running": self._running, "queued": len(self._queue),
                    "inflight": len(self._inflight)}


_JOBMGR = _JobManager()
# Tools (compress/trim/gif/audio) run in their OWN lane: one at
# a time, never occupying download slots (2026-12-05: a 40-min
# compress shared the download lane + disk with an IG reel).
# Download-related processing (merges, fit-encodes) keeps
# priority through PROCESSING_SEM (2 slots; tools take at most
# 1 via _TOOL_SEM in _x_run_ffmpeg_progress).
_TOOLMGR = _JobManager(start_limit=1, max_limit=1)
_TOOL_SEM = threading.Semaphore(1)


def _x_is_heavy(duration=0, est_bytes=0):
    return bool(est_bytes > _HEAVY_BYTES or duration >= _HEAVY_DURATION_S)


def _is_transient_error(exc):
    msg = str(exc).lower()
    return any(s in msg for s in (
        "timed out", "timeout", "connection", "temporarily",
        "429", "too many requests", "502", "503", "500",
        "not granting access", "try again",
        "eof occurred", "connection reset", "broken pipe",
        "name or service not known", "temporary failure in name",
        "read timed out", "remote end closed", "incomplete read",
        "ssl", "network is unreachable", "connection aborted",
    ))


def _is_login_wall_error(exc):
    """TikTok demands a login from flagged egress IPs even for public
    videos ("TikTok is requiring login for access to this content"),
    and blocks some posts by IP outright ("Your IP address is
    blocked from accessing this post"). Neither is transient:
    retrying the same egress IP will not help, a different route
    (WARP / alternate API host) might."""
    msg = str(exc).lower()
    return any(s in msg for s in (
        "requiring login", "login required", "log in to", "sign in",
        "ip address is blocked", "blocked from accessing",
        # Instagram's anonymous wall: some public posts answer
        # logged-out requests with an empty media payload.
        "empty media response", "check if this post is accessible",
        "please log in", "requires authentication",
        "rate-limit reached", "rate limit reached",
    ))


_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


def _strip_ansi(text):
    """Drop terminal colour codes from error text before it is stored
    or shown (yt-dlp errors carry them, e.g. '[31mERROR: [0m')."""
    return _ANSI_RE.sub("", text or "")


_IMPERSONATE_CHROME = None  # None = unprobed; False = unavailable


def _impersonate_chrome():
    """A Chrome impersonate target that resolves with the installed
    curl_cffi (probed once), or None when impersonation is unusable."""
    global _IMPERSONATE_CHROME
    if _IMPERSONATE_CHROME is None:
        _IMPERSONATE_CHROME = False
        if _ImpersonateTarget is not None:
            try:
                _target = _ImpersonateTarget.from_str("chrome")
                YoutubeDL({"impersonate": _target, "quiet": True, "no_warnings": True})
                _IMPERSONATE_CHROME = _target
            except Exception:
                _IMPERSONATE_CHROME = False
    return _IMPERSONATE_CHROME or None


def _download_with_gallery_dl(url, timeout_s=180):
    """Second download tool (gallery-dl) for sites where yt-dlp fails.
    Works for Facebook, TikTok, Twitter/X and others; does NOT support
    YouTube or Instagram (Instagram needs a login). Returns
    (filename, title) or None. Merges separate video+audio with ffmpeg
    when gallery-dl splits them, and moves the result to DOWNLOAD_DIR."""
    outdir = os.path.join(
        DOWNLOAD_DIR, f"gdl-{secrets.token_hex(4)}")
    if not _x_admit(120 * 1024 * 1024, tag="gallery-dl"):
        return None
    os.makedirs(outdir, exist_ok=True)
    _dl_register_active(outdir)
    _gdl = shutil.which("gallery-dl")
    _base_cmd = ([_gdl] if _gdl else [sys.executable, "-m", "gallery_dl"]) + [
        "--no-check-certificate", "-d", outdir,
    ]
    # TikTok's login wall is IP-based: try the WARP egress first when
    # it is up, then direct. Other sites keep the single direct run.
    _cmds = [_base_cmd + [url]]
    if "tiktok.com" in url or "instagram.com" in url:
        _warp_proxy = _ensure_warp() if _ensure_warp else None
        if _warp_proxy:
            _cmds = [_base_cmd + ["--proxy", _warp_proxy, url], _base_cmd + [url]]
    for _cmd in _cmds:
        try:
            subprocess.run(_cmd, capture_output=True, text=True, timeout=timeout_s)
        except Exception:
            continue
        if any(os.path.isfile(os.path.join(_r, _f))
               for _r, _dirs, _fs in os.walk(outdir) for _f in _fs):
            break
    videos = []
    images = []
    for _root, _dirs, _files in os.walk(outdir):
        for _fn in _files:
            _p = os.path.join(_root, _fn)
            if _fn.lower().endswith((".mp4", ".webm", ".mov", ".mkv")):
                videos.append(_p)
            elif _fn.lower().endswith((".jpg", ".jpeg", ".png", ".webp")):
                images.append(_p)
    if not videos and not images:
        shutil.rmtree(outdir, ignore_errors=True)
        _dl_unregister_active(outdir)
        return None
    if videos:
        video = max(videos, key=os.path.getsize)
    else:
        # Photo post: return the biggest image (the caller sends it as
        # a photo via send_file).
        video = max(images, key=os.path.getsize)
        title = os.path.splitext(os.path.basename(video))[0]
        dest = os.path.join(
            DOWNLOAD_DIR,
            f"gdl-{secrets.token_hex(3)}-{os.path.basename(video)}")
        try:
            os.rename(video, dest)
        except OSError:
            dest = video
        shutil.rmtree(outdir, ignore_errors=True)
        _dl_unregister_active(outdir)
        return dest, title
    base = os.path.splitext(video)[0]
    audio = None
    for _ext in (".m4a", ".mp3", ".opus", ".aac"):
        if os.path.exists(base + _ext):
            audio = base + _ext
            break
    if audio:
        merged = base + "_merged.mp4"
        try:
            subprocess.run(
                ["ffmpeg", "-y", "-i", video, "-i", audio, "-c", "copy", merged],
                capture_output=True, timeout=120, check=True,
            )
            if os.path.exists(merged) and os.path.getsize(merged) > 0:
                video = merged
        except Exception:
            pass
    title = os.path.splitext(os.path.basename(video))[0]
    dest = os.path.join(
        DOWNLOAD_DIR,
        f"gdl-{secrets.token_hex(3)}-{os.path.basename(video)}")
    try:
        os.rename(video, dest)
    except OSError:
        dest = video
    shutil.rmtree(outdir, ignore_errors=True)
    _dl_unregister_active(outdir)
    return dest, title


def _is_no_video_formats_error(exc):
    """Instagram photo posts/carousels: yt-dlp finds the entries but
    they carry no video formats, so extraction raises this. The
    photo fallback (unprocessed extraction) handles them."""
    return "no video formats found" in str(exc).lower()


def _x_ig_probe(url, base_opts):
    """Extract-first IG sizing (2026-12-05: a 3.4MB reel was
    admission-denied by a flat 150MB reserve at free=138MB).
    Returns (est_bytes, info_or_None): est = best <=720p
    video+audio filesize sum (filesize_approx fallback).
    Never raises — unknown stays 0 and the chain proceeds."""
    try:
        opts = dict(base_opts)
        opts["skip_download"] = True
        opts["socket_timeout"] = 15
        opts["retries"] = 1
        opts["extractor_retries"] = 1
        opts.pop("outtmpl", None)
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            return 0, None
        entries = info.get("entries") or [info]
        est = 0
        for entry in entries[:10]:
            if not entry:
                continue
            formats = entry.get("formats") or []
            if not formats:
                est += int(entry.get("filesize")
                           or entry.get("filesize_approx") or 0)
                continue
            vbest = abest = 0
            for f in formats:
                size = int(f.get("filesize")
                           or f.get("filesize_approx") or 0)
                if not size:
                    continue
                if f.get("vcodec") not in (None, "none"):
                    h = f.get("height") or 0
                    if h and h > 720:
                        continue
                    vbest = max(vbest, size)
                elif f.get("acodec") not in (None, "none"):
                    abest = max(abest, size)
            est += vbest + abest
        return est, info
    except Exception as _pe:
        print(f"[instagram] size probe failed: {str(_pe)[:120]}",
              flush=True)
        return 0, None


def _x_ig_fast_route(url, output_dir, proxy=None):
    """Fast Instagram route (نور 2026-12-10: speed must be our
    edge): one api-v1 media-info request (~0.6s) instead of
    yt-dlp's multi-request extraction, then a parallel ranged
    download of the muxed CDN file (no merge step). Raises on
    any miss so the yt-dlp race routes still cover the link."""
    import base64 as _b64
    import requests as _rq
    _m = re.search(r"instagram\.com/(?:reel|p|tv)/([A-Za-z0-9_-]+)",
                   url or "")
    if not _m:
        raise RuntimeError("fast route: no shortcode")
    _code = _m.group(1)
    _mid = int.from_bytes(
        _b64.b64decode(_code + "=" * (-len(_code) % 4),
                       altchars=b"-_"), "big")
    _proxies = {"http": proxy, "https": proxy} if proxy else None
    _r = _rq.get(
        f"https://i.instagram.com/api/v1/media/{_mid}/info/",
        headers={"X-IG-App-ID": "936619743392459",
                 "User-Agent": _X_DESKTOP_UA},
        proxies=_proxies, timeout=6)
    _r.raise_for_status()
    _items = (_r.json() or {}).get("items") or []
    if not _items:
        raise RuntimeError("fast route: no items")
    _it = _items[0]
    _versions = _it.get("video_versions") or []
    if not _versions:
        raise RuntimeError("fast route: no video versions")
    _pick = None
    for _v in sorted(_versions, key=lambda v: v.get("height") or 0,
                     reverse=True):
        if (_v.get("height") or 0) <= 720:
            _pick = _v
            break
    _pick = _pick or _versions[-1]
    _dest = os.path.join(output_dir, f"{_code}.mp4")
    _x_fetch_capped(_pick["url"], _dest, _x_effective_cap(),
                    referer="https://www.instagram.com/")
    if not (os.path.exists(_dest) and os.path.getsize(_dest) > 0):
        raise RuntimeError("fast route: empty download")
    _user = ((_it.get("user") or {}).get("username") or "")
    _cap = ((_it.get("caption") or {}).get("text") or "")
    _title = (_cap.split("\n")[0][:120] if _cap else
              (f"Video by {_user}" if _user else "Instagram"))
    return _dest, {
        "title": _title,
        "duration": _it.get("video_duration") or 0,
        "width": _pick.get("width") or 0,
        "height": _pick.get("height") or 0,
        "ig_via": "api-fast",
    }


_IG_EXTRACT_CACHE = {}
_IG_EXTRACT_CACHE_LOCK = threading.Lock()
_IG_EXTRACT_LOCKS = {}


def _ig_extract_lock(code):
    with _IG_EXTRACT_CACHE_LOCK:
        return _IG_EXTRACT_LOCKS.setdefault(code, threading.Lock())
_IG_TRANSCODE_CACHE = {}
_IG_TRANSCODE_LOCK = threading.Lock()


def _x_ig_transcode_720(src, code):
    """Transcode to h264 at the 720 class once per shortcode;
    racing routes share the result instead of fighting over
    0.5 vCore. 720p = short side ≤720: portrait 540x960 is
    already 720-class and needs codec conversion only."""
    _pm = _x_probe_video_meta(src) or {}
    _w, _h = _pm.get("width") or 0, _pm.get("height") or 0
    if _h > _w:  # portrait
        _vf = "scale=720:-2" if _w > 720 else "scale=iw:ih"
    else:  # landscape
        _vf = "scale=-2:720" if _h > 720 else "scale=iw:ih"
    with _IG_TRANSCODE_LOCK:
        _hit = _IG_TRANSCODE_CACHE.get(code)
        if _hit and os.path.exists(_hit) and os.path.getsize(_hit) > 0:
            return _hit
        _ff = _x_ffmpeg() or "ffmpeg"
        _cdir = os.path.join(os.path.dirname(src), "ig-tcache")
        os.makedirs(_cdir, exist_ok=True)
        _tmpd = os.path.join(_cdir, f"{code}.720.mp4")
        _r = subprocess.run(
            [_ff, "-y", "-i", src, "-vf", _vf,
             "-c:v", "libx264", "-preset", "ultrafast", "-crf", "26",
             "-c:a", "aac", "-movflags", "+faststart", _tmpd],
            capture_output=True, text=True, timeout=45)
        if _r.returncode == 0 and os.path.exists(_tmpd):
            _IG_TRANSCODE_CACHE[code] = _tmpd
            return _tmpd
        return None


def _ig_do_extract(url, proxy, _t0):
    import yt_dlp as _ydl

    def _one(_proxy):
        _opts = {"quiet": True, "no_warnings": True,
                 "socket_timeout": 8, "retries": 0,
                 "extractor_retries": 0, "noplaylist": True,
                 "geo_bypass": True, "nocheckcertificate": True}
        _imp = _impersonate_chrome()
        if _imp:
            _opts["impersonate"] = _imp
        if _proxy:
            _opts["proxy"] = _proxy
        with _ydl.YoutubeDL(_opts) as _y:
            try:
                return _y.extract_info(url, download=False)
            except Exception as _e:
                # Transient DNS stalls (2026-12-11: "Resolving
                # timed out") fail extraction outright; one
                # immediate retry rides over them.
                _s = str(_e).lower()
                if "resolving timed out" in _s or "curl: (28)" in _s \
                        or "name or service not known" in _s:
                    time.sleep(1)
                    return _y.extract_info(url, download=False)
                raise

    # Extraction race (نور 2026-12-11: "ف الاول كان اسرع"):
    # direct extraction throttles unpredictably (1.5–5.6s same
    # reel); WARP egress often answers faster. First success
    # wins; the loser finishes in the background, ignored.
    if not proxy:
        # Direct IG extraction crawls when the egress IP is
        # throttled (2026-12-11: 30s timeouts); force a fresh
        # WARP bring-up instead of accepting direct-only.
        try:
            proxy = _ensure_warp() if _ensure_warp else None
        except Exception:
            proxy = None
        if proxy:
            print("[instagram] warp forced up for extraction",
                  flush=True)
    if not proxy:
        # Bound the single path too (2026-12-11: an unbounded
        # direct extraction took 162.7s through DNS stalls;
        # the ladder retries with rotation on failure).
        _box1 = {}

        def _run1():
            try:
                _box1["info"] = _one(None)
            except Exception as _e:
                _box1["err"] = _e

        _th1 = threading.Thread(target=_run1, daemon=True)
        _th1.start()
        _th1.join(timeout=30)
        if "info" not in _box1:
            raise (_box1.get("err")
                   or RuntimeError("extract timeout 30s"))
        _info = _box1["info"]
        print(f"[instagram] extract-only took "
              f"{time.monotonic() - _t0:.1f}s", flush=True)
        return _info
    _box = {}
    _done = threading.Event()

    def _try(_label, _proxy):
        try:
            _r = _one(_proxy)
            with _IG_EXTRACT_CACHE_LOCK:
                if "info" not in _box:
                    _box["info"] = _r
                    _box["via"] = _label
            _done.set()
        except Exception as _e:
            with _IG_EXTRACT_CACHE_LOCK:
                _box.setdefault("errs", []).append((_label, _e))
            if len(_box.get("errs", [])) >= 2:
                _done.set()

    threading.Thread(target=_try, args=("direct", None),
                     daemon=True).start()
    threading.Thread(target=_try, args=("warp", proxy),
                     daemon=True).start()
    _done.wait(timeout=40)
    if "info" not in _box:
        _errs = _box.get("errs") or []
        raise (_errs[0][1] if _errs
               else RuntimeError("extract race timeout"))
    print(f"[instagram] extract-only took "
          f"{time.monotonic() - _t0:.1f}s via {_box.get('via')}",
          flush=True)
    _x_react_note_duration_url(url, _box["info"].get("duration"))
    return _box["info"]


def _x_ig_extract_route(url, output_dir, proxy=None):
    """Extract-then-ranged route (نور 2026-12-10 speed edge):
    yt-dlp only extracts (its IG extractor passes where the
    raw api-v1 call gets require_login), then OUR ranged
    fetcher downloads video+audio in parallel spans and a
    stream-copy merge finishes — replacing yt-dlp's
    sequential downloader, the measured slow part."""
    _t0 = time.monotonic()
    _cm = re.search(r"instagram\.com/(?:reel|p|tv)/([A-Za-z0-9_-]+)",
                    url or "")
    _ckey = _cm.group(1) if _cm else None
    _info = None
    if _ckey:
        with _IG_EXTRACT_CACHE_LOCK:
            _hit = _IG_EXTRACT_CACHE.get(_ckey)
        if _hit and time.monotonic() - _hit[0] < 1800:
            _info = _hit[1]
            print("[instagram] extract cache hit", flush=True)
    if _info is None and _ckey:
        # Single-flight: racing routes share ONE extraction
        # (two extractors on 0.5 vCore doubled extraction time).
        with _ig_extract_lock(_ckey):
            with _IG_EXTRACT_CACHE_LOCK:
                _hit = _IG_EXTRACT_CACHE.get(_ckey)
            if _hit and time.monotonic() - _hit[0] < 1800:
                _info = _hit[1]
                print("[instagram] extract cache hit (shared)",
                      flush=True)
            else:
                _info = _ig_do_extract(url, proxy, _t0)
                with _IG_EXTRACT_CACHE_LOCK:
                    _IG_EXTRACT_CACHE[_ckey] = (time.monotonic(), _info)
    if _info is None:
        _info = _ig_do_extract(url, proxy, _t0)
    _fmts = [f for f in (_info.get("formats") or [])
             if f.get("url")]
    _thumb_file = os.path.join(output_dir, "thumb.jpg")
    _mt_thumb_box = {}

    def _fetch_thumb():
        try:
            _tu = _info.get("thumbnail")
            if not _tu:
                return
            import requests as _rq3
            _tr = _rq3.get(_tu, timeout=4)
            if _tr.ok and len(_tr.content) > 1000:
                with open(_thumb_file, "wb") as _tf:
                    _tf.write(_tr.content)
                if _MT["ready"]:
                    _mt_thumb_box["h"] = _x_mt_run(
                        _MT["client"].upload_file(_thumb_file),
                        timeout=20)
        except Exception:
            pass

    threading.Thread(target=_fetch_thumb, daemon=True).start()
    print("[instagram] extract formats: "
          f"total={len(_info.get('formats') or [])} "
          f"with_url={len(_fmts)} sample="
          + str([(f.get("format_id"), f.get("vcodec"),
                  f.get("acodec"), f.get("height"),
                  bool(f.get("url")))
                 for f in (_info.get("formats") or [])[:6]]),
          flush=True)
    def _is_vid(f):
        return (f.get("vcodec") or "none") != "none" or (
            f.get("height") and (f.get("acodec") or "none") == "none")
    # Muxed progressive formats (vcodec/acodec both None) are
    # IG's direct mp4s — best fast path when present.
    _muxed = [f for f in _fmts
              if (f.get("vcodec") is None and f.get("acodec") is None)
              or ((f.get("vcodec") or "none") != "none"
                  and (f.get("acodec") or "none") != "none"
                  and (f.get("height") or 0) <= 720)]
    _code = _info.get("id") or "ig"
    _dest = os.path.join(output_dir, f"{_code}.mp4")
    _cap = _x_effective_cap()
    _mt_file = None
    if _muxed:
        # Prefer the largest muxed already in the 720 class
        # (short side ≤720): picking the biggest format forced
        # a 45s transcode on 0.5 vCore (نور 2026-12-11:
        # download done at 23.9s, route total 88.3s).
        def _short(f):
            _w = f.get("width") or 0
            _h = f.get("height") or 0
            return min(_w, _h) if (_w and _h) else 0

        _in_class = [f for f in _muxed if 0 < _short(f) <= 720]
        _pick = max(_in_class or _muxed, key=lambda f: (
            f.get("height") or 0,
            f.get("filesize") or f.get("filesize_approx") or 0))
        # MTProto overlapped upload: parts upload during the
        # download; discarded if a transcode changes the file.
        _uploader = None
        _size_hint = int(_pick.get("filesize")
                         or _pick.get("filesize_approx") or 0)
        if _x_mt_start():
            try:
                if not _size_hint:
                    import requests as _rq4
                    _hr = _rq4.get(
                        _pick["url"], timeout=6, stream=True,
                        headers={"Referer": "https://www.instagram.com/",
                                 "User-Agent": _X_DESKTOP_UA,
                                 "Range": "bytes=0-0"})
                    _cr = _hr.headers.get("Content-Range") or ""
                    _hr.close()
                    if "/" in _cr:
                        _size_hint = int(_cr.rsplit("/", 1)[1])
                    else:
                        _size_hint = int(
                            _hr.headers.get("Content-Length") or 0)
                print(f"[mt] size hint={_size_hint}", flush=True)
                if 0 < _size_hint <= 64 * 1024 * 1024:
                    _uploader = _MtUploader(
                        _size_hint, f"{_code}.mp4")
            except Exception as _e:
                print(f"[mt] uploader setup failed: {_e}", flush=True)
                _uploader = None
        _eg = [("direct", _x_fetch_session(8))]
        _wp = None
        try:
            _wp = _x_warp_proxy()
        except Exception:
            _wp = None
        if _wp:
            # Dual egress (نور 2026-12-11 "كله بطيئ"): direct
            # egress crawled (190s for 7MB); spans split across
            # direct+WARP so one slow egress cannot stall all.
            _eg.append(("warp", _x_fetch_session(8, _wp)))
        _x_fetch_capped(_pick["url"], _dest, _cap,
                        referer="https://www.instagram.com/",
                        total_hint=_size_hint, range_ok=True,
                        egress_sessions=_eg,
                        span_cb=(_uploader.feed if _uploader else None))
        print(f"[instagram] extract muxed downloaded "
              f"{time.monotonic() - _t0:.1f}s", flush=True)
        if _uploader:
            _mt_file = _uploader.finish()
        _w, _h = _pick.get("width") or 0, _pick.get("height") or 0
        if not _h:
            _pm = _x_probe_video_meta(_dest) or {}
            _w = _pm.get("width") or _w
            _h = _pm.get("height") or _h
        if _w and _h and min(_w, _h) > 720:
            _tc = _x_ig_transcode_720(_dest, _code)
            print(f"[instagram] transcode720 "
                  f"{'ok' if _tc else 'failed'} at "
                  f"{time.monotonic() - _t0:.1f}s", flush=True)
            if _tc:
                shutil.copyfile(_tc, _dest)
                _h = 720
                _mt_file = None
    else:
        _vids = [f for f in _fmts
                 if _is_vid(f)
                 and (f.get("height") or 0) <= 1080]
        _auds = [f for f in _fmts
                 if (f.get("vcodec") or "none") == "none"
                 and (f.get("acodec") or "none") != "none"]
        if not _vids:
            # No direct-URL formats (dash-manifest-only info):
            # fall back to yt-dlp's own download with the info
            # already extracted — same reliability as the
            # classic route, extraction paid once.
            print("[instagram] extract route: no direct formats, "
                  "ydl download fallback", flush=True)
            import yt_dlp as _ydl2
            _o2 = {"quiet": True, "no_warnings": True,
                   "socket_timeout": 8, "retries": 1,
                   "fragment_retries": 1, "noplaylist": True,
                   "geo_bypass": True, "nocheckcertificate": True,
                   "format": "bv*[height<=720]+ba/b[height<=720]/b",
                   "outtmpl": os.path.join(output_dir,
                                           "%(id)s.%(ext)s"),
                   "merge_output_format": "mp4",
                   "concurrent_fragment_downloads": 8}
            if proxy:
                _o2["proxy"] = proxy
            _ff = _x_ffmpeg()
            if _ff:
                _o2["ffmpeg_location"] = _ff
            with _ydl2.YoutubeDL(_o2) as _y2:
                _y2.process_ie_result(_info, download=True)
            print(f"[instagram] extract fallback download done "
                  f"{time.monotonic() - _t0:.1f}s", flush=True)
            _cand = [os.path.join(output_dir, f)
                     for f in os.listdir(output_dir)
                     if f.lower().endswith((".mp4", ".mkv", ".webm"))]
            if not _cand:
                raise RuntimeError("extract route: fallback no file")
            _dest2 = max(_cand, key=os.path.getsize)
            print(f"[instagram] extract route total "
                  f"{time.monotonic() - _t0:.1f}s", flush=True)
            return _dest2, {
                "title": _info.get("title") or "Instagram",
                "duration": _info.get("duration") or 0,
                "width": _info.get("width") or 0,
                "height": _info.get("height") or 0,
                "thumbnail": _info.get("thumbnail") or "",
                "ig_via": "extract-fallback",
            }
        _v = max(_vids, key=lambda f: f.get("height") or 0)
        _vp = os.path.join(output_dir, f"{_code}.v.mp4")
        _ap = os.path.join(output_dir, f"{_code}.a.m4a")
        _errs = {}

        def _dl(_u, _d, _k):
            try:
                os.makedirs(os.path.dirname(_d), exist_ok=True)
                _x_fetch_capped(_u, _d, _cap,
                                referer="https://www.instagram.com/")
            except FileNotFoundError:
                # Race winner cleanup wiped this loser's dir —
                # not a real failure.
                _errs[_k] = RuntimeError("race already won")
            except Exception as _e:
                _errs[_k] = _e

        _ts = [threading.Thread(target=_dl, args=(_v["url"], _vp, "v"),
                                daemon=True)]
        if _auds:
            _a = max(_auds, key=lambda f: f.get("abr") or 0)
            _ts.append(threading.Thread(
                target=_dl, args=(_a["url"], _ap, "a"), daemon=True))
        for _t in _ts:
            _t.start()
        for _t in _ts:
            _t.join()
        print(f"[instagram] extract dash downloaded "
              f"{time.monotonic() - _t0:.1f}s errs={list(_errs)}",
              flush=True)
        if _errs:
            raise RuntimeError(f"extract route download: {_errs}")
        if _auds and os.path.exists(_ap):
            _ff = _x_ffmpeg() or "ffmpeg"
            _r = subprocess.run(
                [_ff, "-y", "-i", _vp, "-i", _ap, "-c", "copy",
                 "-movflags", "+faststart", _dest],
                capture_output=True, text=True, timeout=60)
            if _r.returncode != 0 or not os.path.exists(_dest):
                _r2 = subprocess.run(
                    [_ff, "-y", "-i", _vp, "-i", _ap, "-c", "copy",
                     _dest],
                    capture_output=True, text=True, timeout=60)
                if _r2.returncode != 0 or not os.path.exists(_dest):
                    raise RuntimeError(
                        "extract route merge failed: "
                        + ((_r2.stderr or _r.stderr or "")[-200:]))
            for _p in (_vp, _ap):
                try:
                    os.remove(_p)
                except OSError:
                    pass
        else:
            os.replace(_vp, _dest)
        _vc = (_v.get("vcodec") or "").lower()
        if _vc.startswith("vp") or (
                (_v.get("width") or 0) and (_v.get("height") or 0)
                and min(_v["width"], _v["height"]) > 720):
            # VP9 / above-720-class source: one ultrafast pass
            # to h264 (نور's quality rule), shared across routes.
            _tc = _x_ig_transcode_720(_dest, _code)
            if _tc:
                shutil.copyfile(_tc, _dest)
        _w, _h = _v.get("width") or 0, _v.get("height") or 0
    if not (os.path.exists(_dest) and os.path.getsize(_dest) > 0):
        raise RuntimeError("extract route: empty download")
    print(f"[instagram] extract route total "
          f"{time.monotonic() - _t0:.1f}s", flush=True)
    return _dest, {
        "title": _info.get("title") or "Instagram",
        "duration": _info.get("duration") or 0,
        "width": _w, "height": _h, "ig_via": "extract-ranged",
        "thumbnail": _info.get("thumbnail") or "",
        "thumb_file": _thumb_file if os.path.exists(_thumb_file) else "",
        "mt_file": _mt_file,
        "mt_thumb": _mt_thumb_box.get("h"),
    }


def _x_ig_embed_route(url, output_dir, proxy=None):
    """Embed-page route: ONE request to the captioned embed
    page; when the egress passes (WARP does for yt-dlp), the
    page embeds the muxed video_url. ~1s extraction vs
    yt-dlp's multi-request extractor. Raises on miss."""
    import requests as _rq
    _m = re.search(r"instagram\.com/(?:reel|p|tv)/([A-Za-z0-9_-]+)",
                   url or "")
    if not _m:
        raise RuntimeError("embed route: no shortcode")
    _code = _m.group(1)
    _proxies = {"http": proxy, "https": proxy} if proxy else None
    _t0 = time.monotonic()
    _html = ""
    for _kind in ("reel", "p"):
        _r = _rq.get(
            f"https://www.instagram.com/{_kind}/{_code}/embed/captioned/",
            headers={"User-Agent": _X_DESKTOP_UA,
                     "Accept-Language": "en-US,en;q=0.9"},
            proxies=_proxies, timeout=6)
        if _r.ok and len(_r.text or "") > 5000:
            _html = _r.text
            break
        _html = _r.text or ""
    print(f"[instagram] embed fetch took "
          f"{time.monotonic() - _t0:.1f}s len={len(_html)} "
          f"video_url={'video_url' in _html} "
          f"mp4={_html.count('.mp4')} "
          f"scontent={_html.count('scontent')} "
          f"dash={'dash_manifest' in _html} "
          f"playable={'playable_url' in _html}", flush=True)
    _vm = re.search(r'"video_url"\s*:\s*"([^"]+)"', _html) or \
        re.search(r'video_url\\":\\"([^"]+)', _html) or \
        re.search(r'"playable_url(?:_quality_hd)?"\s*:\s*"([^"]+)"',
                  _html) or \
        re.search(r'property="og:video(?::secure_url)?"\s+'
                  r'content="([^"]+)"', _html)
    _vurl = None
    if _vm:
        _vurl = _vm.group(1).replace("\\/", "/") \
            .replace("\\u0026", "&").replace("&amp;", "&")
    if not _vurl:
        # Harvest CDN mp4 URLs from the page JSON (escaped or
        # plain); prefer scontent/fbcdn hosts.
        _cands = re.findall(
            r'https:(?:\\/|/){2}[^"\s<>]+?\.mp4[^"\s<>]*', _html)
        _cands = [c.replace("\\/", "/").replace("\\u0026", "&")
                  .replace("&amp;", "&") for c in _cands]
        _cands = [c for c in _cands
                  if "scontent" in c or "fbcdn" in c] or _cands
        if _cands:
            _vurl = max(_cands, key=len)
    if not _vurl:
        # Dash manifest embedded in page JSON: parse BaseURLs.
        _dm = re.search(r'"dash_manifest"\s*:\s*"((?:[^"\\]|\\.)*)"',
                        _html)
        if _dm:
            try:
                import html as _htmllib
                _xml = _dm.group(1).encode().decode("unicode_escape")
                _xml = _htmllib.unescape(_xml)
                _bases = re.findall(r"<BaseURL>([^<]+)</BaseURL>",
                                    _xml)
                _bases = [_htmllib.unescape(b) for b in _bases]
                _vb = [b for b in _bases if ".mp4" in b]
                _ab = [b for b in _bases if ".m4a" in b]
                if _vb:
                    _dest = os.path.join(output_dir, f"{_code}.mp4")
                    _vp2 = os.path.join(output_dir, f"{_code}.v.mp4")
                    _x_fetch_capped(
                        _vb[0], _vp2, _x_effective_cap(),
                        referer="https://www.instagram.com/")
                    if _ab:
                        _ap2 = os.path.join(output_dir,
                                            f"{_code}.a.m4a")
                        _x_fetch_capped(
                            _ab[0], _ap2, _x_effective_cap(),
                            referer="https://www.instagram.com/")
                        _ff = _x_ffmpeg() or "ffmpeg"
                        _r = subprocess.run(
                            [_ff, "-y", "-i", _vp2, "-i", _ap2,
                             "-c", "copy", _dest],
                            capture_output=True, text=True,
                            timeout=60)
                        if _r.returncode != 0 or not os.path.exists(_dest):
                            raise RuntimeError("embed dash merge failed")
                    else:
                        os.replace(_vp2, _dest)
                    _um = re.search(r'"username"\s*:\s*"([^"]+)"',
                                    _html)
                    return _dest, {
                        "title": (f"Video by {_um.group(1)}"
                                  if _um else "Instagram"),
                        "duration": 0, "width": 0, "height": 0,
                        "thumbnail": "", "ig_via": "embed-dash",
                    }
            except Exception as _de:
                print(f"[instagram] embed dash failed: {_de}",
                      flush=True)
    if not _vurl:
        raise RuntimeError("embed route: no video_url in page")
    _dest = os.path.join(output_dir, f"{_code}.mp4")
    _x_fetch_capped(_vurl, _dest, _x_effective_cap(),
                    referer="https://www.instagram.com/")
    if not (os.path.exists(_dest) and os.path.getsize(_dest) > 0):
        raise RuntimeError("embed route: empty download")
    _um = re.search(r'"username"\s*:\s*"([^"]+)"', _html)
    _tm = re.search(r'"thumbnail_src"\s*:\s*"([^"]+)"', _html)
    return _dest, {
        "title": f"Video by {_um.group(1)}" if _um else "Instagram",
        "duration": 0, "width": 0, "height": 0,
        "thumbnail": (_tm.group(1).replace("\\/", "/")
                      if _tm else ""),
        "ig_via": "embed",
    }


def _download_instagram_chain(url, base_opts, output_dir,
                              pre_info=None):
    """Instagram route chain (2026-12-03), mirroring the TikTok one:
    WARP egress -> direct -> WARP+impersonate -> direct+impersonate.
    A login-wall / empty-media error advances to the next route; a
    "No video formats found" error (photo post/carousel) switches to
    the photo fallback; the resolver is the last resort. Returns
    (filename, info) like _ytdlp_run. Files land in output_dir so
    the caller's _new_media_files picks up every carousel file."""
    _base = dict(base_opts)
    _base.pop("proxy", None)
    _base.pop("impersonate", None)
    _base["outtmpl"] = os.path.join(output_dir, "%(id)s.%(ext)s")
    _warp_proxy = _ensure_warp() if _ensure_warp else None
    _imp = _impersonate_chrome()
    _routes = []
    # Lean race (نور 2026-12-10: fastest possible): six
    # concurrent yt-dlp extractors on a 0.5-vCore box contend
    # for CPU and slow the winner. Three routes: extract-ranged
    # on both egresses + one classic yt-dlp route as cover.
    # The api-v1 routes are dropped (require_login from
    # datacenter egress, measured).
    if _warp_proxy:
        _routes.append(("extract-warp",
                        {"extract": True, "proxy": _warp_proxy}))
    _routes.append(("extract-direct", {"extract": True}))
    # Embed routes removed 2026-12-10: the embed page from
    # datacenter egress carries zero media URLs (measured:
    # mp4=0 scontent=0 dash=False).
    # Classic yt-dlp full-download route only as cover when
    # WARP is down; otherwise extract-ranged covers its
    # egress without the CPU cost of a third extractor.
    if not _warp_proxy:
        _routes.append(("direct", {}))
    # Impersonate variants stay out of the first race (CPU
    # contention); the rotation stage below still tries them.
    last_exc = None
    _route_errors = []
    _tried_photos = False
    # Parallel route race (نور 2026-12-09: videos arrive late —
    # the sequential chain burned 10-30s per stalled route
    # before reaching the one that works). All base routes run
    # at once, each in its own subdir; first success wins and
    # its files move up. Losers finish into their subdirs and
    # are ignored (job cleanup wipes them).
    _race_results = {}
    _race_lock = threading.Lock()
    _race_done = threading.Event()

    def _race_route(_label, _cfg):
        _rdir = os.path.join(output_dir, f"race-{_label}")
        try:
            os.makedirs(_rdir, exist_ok=True)
            if _cfg.get("api") or _cfg.get("extract") or _cfg.get("embed"):
                _fn = (_x_ig_fast_route if _cfg.get("api") else
                       _x_ig_embed_route if _cfg.get("embed") else
                       _x_ig_extract_route)
                _fn, _inf = _fn(url, _rdir, proxy=_cfg.get("proxy"))
                with _race_lock:
                    _race_results[_label] = (_fn, _inf, None)
                return
            _opts = dict(_base)
            _opts.update(_cfg)
            _opts["outtmpl"] = os.path.join(_rdir, "%(id)s.%(ext)s")
            _opts.setdefault("socket_timeout", 10)
            _opts["retries"] = 1
            _opts["fragment_retries"] = 1
            _opts["extractor_retries"] = 0
            _opts["_attempts"] = 1
            _fn, _inf = _ytdlp_run(url, _opts, _rdir)
            with _race_lock:
                _race_results[_label] = (_fn, _inf, None)
        except Exception as _e:
            print(f"[instagram] race route {_label} failed: "
                  f"{str(_e)[:140]}", flush=True)
            with _race_lock:
                _race_results[_label] = (None, None, _e)
        finally:
            with _race_lock:
                if any(_v[2] is None for _v in _race_results.values()):
                    _race_done.set()
                elif len(_race_results) >= len(_routes):
                    _race_done.set()

    _threads = []
    _race_t0 = time.monotonic()
    for _label, _cfg in _routes:
        _t = threading.Thread(target=_race_route, args=(_label, _cfg),
                              daemon=True)
        _t.start()
        _threads.append(_t)
        # Stagger: the second extract route starts 4s later so
        # two VP9 transcodes don't fight over 0.5 vCore; it
        # still covers a warp-egress failure.
        if _cfg.get("extract") and _cfg.get("proxy"):
            time.sleep(4)
    _race_done.wait(timeout=30)
    print(f"[instagram] race stage took "
          f"{time.monotonic() - _race_t0:.1f}s", flush=True)
    _winner = None
    if last_exc is None:
        last_exc = RuntimeError("instagram race: no route finished")
    with _race_lock:
        for _label, _cfg in _routes:
            _fn, _inf, _e = _race_results.get(_label, (None, None, None))
            if _e is None and _fn:
                _winner = (_label, _fn, _inf)
                break
            if _e is None and not _fn:
                _e = RuntimeError("route timed out")
            if _e is not None:
                _route_errors.append(f"{_label}: {str(_e)[:160]}")
                last_exc = _e
    if _winner is not None:
        _label, _fn, _inf = _winner
        _rdir = os.path.join(output_dir, f"race-{_label}")
        _moved = None
        for _p in glob.glob(os.path.join(_rdir, "*")):
            if not os.path.isfile(_p):
                continue
            _dst = os.path.join(output_dir, os.path.basename(_p))
            try:
                os.replace(_p, _dst)
            except OSError:
                shutil.move(_p, _dst)
            if os.path.abspath(_p) == os.path.abspath(_fn):
                _moved = _dst
            if isinstance(_inf, dict) and _inf.get("thumb_file") and \
                    os.path.abspath(_p) == os.path.abspath(
                        _inf["thumb_file"]):
                _inf["thumb_file"] = _dst
        print(f"[instagram] downloaded via route {_label} (race)",
              flush=True)
        if isinstance(_inf, dict):
            _inf.setdefault("ig_via", _label)
        return _moved or _fn, _inf
    # No race winner: a photo post/carousel shows up as a
    # no-video-formats error — try the photo fallback once.
    if any(_is_no_video_formats_error(_v[2])
           for _v in list(_race_results.values()) if _v[2] is not None):
        print("[instagram] photo post, trying photo fallback", flush=True)
        if _ig_photos is not None and not _tried_photos:
            _tried_photos = True
            try:
                _files, _info = _ig_photos(url, output_dir)
                if _files:
                    return _files[0], _info
            except Exception as _pe:
                print(f"[instagram] photo fallback failed: {_pe}",
                      flush=True)
                _route_errors.append(f"photos: {str(_pe)[:120]}")
    # WARP egress rotation: Instagram's empty-media wall is
    # egress-IP based, and a fresh WARP identity usually means a
    # fresh egress IP. Rotate up to 3 times, retrying the WARP
    # routes after each rotation (egress lottery: some IPs pass).
    if _rotate_warp is not None and _route_errors:
        # Rotation setup measured 70.4s live (2026-12-09) — cap
        # in-chain rotations by elapsed budget; the delayed
        # ladder rotates again per attempt anyway.
        for _rotation in range(1, 3):
            # Setup alone measured 70.4s — only rotate in-chain
            # when the race failed almost immediately; otherwise
            # the ladder's per-attempt rotation covers it.
            if time.monotonic() - _race_t0 > 12:
                print("[instagram] skipping rotations: chain "
                      "budget spent", flush=True)
                break
            _rot_t0 = time.monotonic()
            try:
                _new_proxy = _rotate_warp()
            except Exception as e:
                _new_proxy = None
                print(f"[instagram] WARP rotation failed: {e}", flush=True)
            print(f"[instagram] rotation {_rotation} setup took "
                  f"{time.monotonic() - _rot_t0:.1f}s", flush=True)
            if not _new_proxy:
                break
            _retry_routes = [(f"warp-rotated{_rotation}",
                              {"proxy": _new_proxy})]
            if _imp:
                _retry_routes.append(
                    (f"warp-rotated{_rotation}+impersonate",
                     {"proxy": _new_proxy, "impersonate": _imp}))
            _rotated_ok = False
            for _label, _cfg in _retry_routes:
                _opts = dict(_base)
                _opts.update(_cfg)
                _opts.setdefault("socket_timeout", 10)
                _opts["retries"] = 1
                _opts["fragment_retries"] = 1
                _opts["extractor_retries"] = 0
                _opts["_attempts"] = 1
                try:
                    _filename, _info = _ytdlp_run(url, _opts, output_dir)
                    print(f"[instagram] downloaded via route {_label}", flush=True)
                    if isinstance(_info, dict):
                        _info.setdefault("ig_via", _label)
                    return _filename, _info
                except Exception as e:
                    last_exc = e
                    _route_errors.append(f"{_label}: {str(e)[:160]}")
                    print(f"[instagram] route {_label} failed: {e}", flush=True)
            if _rotated_ok:
                break
    # Stage 2 (نور 2026-12-10 speed): gallery-dl and the
    # resolver run IN PARALLEL under one 8s cap — sequential
    # stages stacked 10+10s onto every walled reel. First
    # success wins; late results ignored, ladder retries.
    _s2_t0 = time.monotonic()
    _s2_box = {}

    def _s2_gallery():
        try:
            _s2_box["g"] = _download_with_gallery_dl(url, timeout_s=7)
        except Exception as _ge:
            _s2_box["ge"] = _ge

    def _s2_resolver():
        if _ig_resolver is None:
            return
        try:
            _s2_box["r"] = _ig_resolver(url, output_dir)
        except Exception as _re2:
            _s2_box["re"] = _re2

    _s2_threads = [threading.Thread(target=_s2_gallery, daemon=True),
                   threading.Thread(target=_s2_resolver, daemon=True)]
    for _t in _s2_threads:
        _t.start()
    for _t in _s2_threads:
        _t.join(timeout=max(0.1, 8 - (time.monotonic() - _s2_t0)))
    print(f"[instagram] stage2 (gallery+resolver) took "
          f"{time.monotonic() - _s2_t0:.1f}s", flush=True)
    _gdl = _s2_box.get("g")
    if _gdl:
        _gfile, _gtitle = _gdl
        print("[instagram] downloaded via gallery-dl route", flush=True)
        return _gfile, {"title": _gtitle or "Instagram",
                        "ig_via": "gallery-dl"}
    if _s2_box.get("ge") is not None:
        _route_errors.append(f"gallery-dl: {str(_s2_box['ge'])[:120]}")
    _res = _s2_box.get("r")
    if _res:
        _files, _info = _res
        if _files:
            print("[instagram] downloaded via resolver route", flush=True)
            return _files[0], _info
    if _s2_box.get("re") is not None:
        last_exc = RuntimeError(
            "instagram chain failed | routes: " + "; ".join(_route_errors)
            + f" | resolver: {_s2_box['re']}")
    raise last_exc


# --- Instagram resilience (additive, 2026-12-04) ----------------------
# Instagram rate-limits anonymous extraction from datacenter IPs, and
# firing the whole chain back-to-back deepens the block. Two guards:
# (1) spacing — chain starts are kept >=10s apart process-wide;
# (2) one delayed retry 12 minutes after a blocker failure, delivered
# to the user if it succeeds (the block is intermittent: the same
# link often passes later). The chain itself is untouched.
_IG_CHAIN_LOCK = threading.Lock()
_IG_LAST_CHAIN_START = [0.0]
_IG_LAST_BLOCKER_AT = [0.0]
_IG_RETRY_PENDING = set()
_IG_RETRY_NOTICES = {}
# (chat_id, url) -> monotonic ts of a successful delivery.
# نور 2026-12-09: a "retrying" notice lingered under a video
# the main handler had already delivered — the handler's
# success path never cleaned notices, and a ladder scheduled
# by an earlier failed attempt could still be pending. Every
# successful IG delivery now marks delivered + deletes
# notices; the ladder checks the mark before each attempt
# and exits silently instead of sending a duplicate.
_IG_DELIVERED = {}


def _x_ig_key(chat_id, url):
    """Canonical (chat, shortcode) key for IG delivery state.
    URL spellings differ across paths (trailing slash, query,
    /reel/ vs /p/); keying by shortcode makes the delivered
    mark, notices and ladder agree (نور 2026-12-10: notice
    survived under a delivered video)."""
    _m = re.search(r"instagram\.com/(?:reel|p|tv)/([A-Za-z0-9_-]+)",
                   url or "")
    return (chat_id, _m.group(1) if _m else (url or ""))


def _x_ig_mark_delivered(chat_id, url):
    _IG_DELIVERED[_x_ig_key(chat_id, url)] = time.monotonic()
    _x_ig_delete_notices(chat_id, url)
    # Second sweep: a fail path racing this delivery may post
    # its notice a moment later; sweep again shortly after.
    def _sweep():
        time.sleep(4)
        _x_ig_delete_notices(chat_id, url)
    threading.Thread(target=_sweep, daemon=True).start()


def _x_ig_recently_delivered(chat_id, url, window=900):
    _ts = _IG_DELIVERED.get(_x_ig_key(chat_id, url))
    return _ts is not None and time.monotonic() - _ts < window
# First retry is near-immediate (نور 2026-12-07: the video
# arrived late — the old 15s first sleep was most of the wait;
# transient IG flakes usually pass on the very next attempt).
_IG_RETRY_DELAYS_S = (0, 15, 30, 60, 120, 240)


def _x_ig_delete_notices(chat_id, url):
    for _mid in _IG_RETRY_NOTICES.pop(_x_ig_key(chat_id, url), []):
        for _try in (1, 2):
            try:
                bot.delete_message(chat_id, _mid)
                break
            except Exception as _de:
                print(f"[instagram] notice delete failed "
                      f"try={_try} mid={_mid}: {str(_de)[:80]}",
                      flush=True)
                if _try == 1:
                    time.sleep(1.5)


def _x_ig_chain_spaced(url, base_opts, output_dir, pre_info=None):
    # F8 (2026-12-05): 10s spacing only within 5 min after a
    # blocker error; healthy chains space 2s (back-to-back IG
    # requests used to wait up to 10s for nothing). Tightened
    # to 5s post-blocker 2026-12-07 (نور: video arrives late;
    # retries rotate WARP, so the IP changes anyway).
    with _IG_CHAIN_LOCK:
        _spacing = (5.0 if time.monotonic() - _IG_LAST_BLOCKER_AT[0] < 300
                    else 2.0)
        _wait = _spacing - (time.monotonic() - _IG_LAST_CHAIN_START[0])
        if _wait > 0:
            time.sleep(min(_wait, 30.0))
        _IG_LAST_CHAIN_START[0] = time.monotonic()
    try:
        return _download_instagram_chain(url, base_opts, output_dir,
                                         pre_info=pre_info)
    except Exception:
        # Any chain failure tightens spacing for the next chain
        # (rate-limit caution applies to flakes too).
        _IG_LAST_BLOCKER_AT[0] = time.monotonic()
        raise


def _x_ig_is_blocker_error(exc):
    _s = str(exc).lower()
    return any(_k in _s for _k in (
        "instagram chain failed", "empty media", "login",
        "rate limit", "429", "please wait", "checkpoint"))


def _x_ig_delayed_retry(chat_id, url, message_id=None):
    _key = _x_ig_key(chat_id, url)
    try:
        for _idx, _delay in enumerate(_IG_RETRY_DELAYS_S):
            time.sleep(_delay)
            if _x_ig_recently_delivered(chat_id, url):
                # The main handler (or a duplicate request)
                # already delivered this link — clean the
                # notices and stop; never send a duplicate.
                _x_ig_delete_notices(chat_id, url)
                if message_id:
                    _x_react_verdict(chat_id, message_id, "⚡")
                return
            # First attempt runs immediately WITHOUT rotation
            # (rotation setup measured ~70s; the race already
            # tried two egresses). Rotate from attempt 2 on.
            if _idx > 0:
                try:
                    if _rotate_warp is not None:
                        _rotate_warp()
                except Exception:
                    pass
            _sent = _x_ig_retry_once(chat_id, url)
            if _sent:
                _x_ig_mark_delivered(chat_id, url)
                if message_id:
                    _x_react_verdict(chat_id, message_id, "⚡")
                return
        raise RuntimeError("all retry attempts failed")
    except Exception as _re:
        print(f"[instagram] delayed retry failed: {url} -> {_re}", flush=True)
        _x_ig_delete_notices(chat_id, url)
        if message_id:
            _x_react_verdict(chat_id, message_id, "👎")
        try:
            bot.send_message(
                chat_id,
                "لسه معرفتش أحمل الرابط ده — إنستجرام حاجبه من غير "
                "تسجيل دخول. جرب رابط تاني.")
        except Exception:
            pass
    finally:
        _IG_RETRY_PENDING.discard(_key)


def _x_ig_retry_once(chat_id, url):
        _tmpdir = tempfile.mkdtemp(prefix="ig_retry_")
        try:
            _opts = {
                "format": _FORMAT_720,
                "quiet": True, "noplaylist": True,
                "geo_bypass": True, "nocheckcertificate": True,
            }
            if _FFMPEG_LOCATION:
                _opts["ffmpeg_location"] = _FFMPEG_LOCATION
            _filename, _info = _x_ig_chain_spaced(url, _opts, _tmpdir)
            _files = [os.path.join(_tmpdir, _f)
                      for _f in sorted(os.listdir(_tmpdir))
                      if not _f.endswith(".part")]
            if not _files and _filename:
                _files = [_filename]
            _sent = 0
            for _p in _files[:10]:
                try:
                    # send_file fit-encodes oversize itself; the
                    # old >cap skip made the ladder repeat a
                    # download it could never deliver.
                    send_file(chat_id, _p, (_info or {}).get("title", ""),
                              url if len(_files) == 1 else None,
                              duration=(_info or {}).get("duration") or 0)
                    _sent += 1
                except Exception:
                    continue
            if _sent:
                # No extra "وصل ✅" message (نور 2026-12-10:
                # organize messages — the delivered file is
                # the confirmation).
                _health_record("instagram", True, 0.0)
                return True
            return False
        except Exception as _oe:
            print(f"[instagram] retry attempt failed: {_oe}", flush=True)
            return False
        finally:
            shutil.rmtree(_tmpdir, ignore_errors=True)


def _x_ig_schedule_retry(chat_id, url, notice_id=None, message_id=None):
    """Queue the 2/15/30/60/120/240s WARP-rotating ladder.
    Returns True when a ladder is (now) in flight for this
    chat+url — an already-pending ladder counts: the old
    False made a duplicate request dead-end with a final
    failure while retries were still running. notice_id is
    the "retrying" message to delete when the ladder resolves
    (success or final failure), so no stale notice lingers
    under the delivered media (نور, 2026-12-07)."""
    _key = _x_ig_key(chat_id, url)
    if notice_id:
        _IG_RETRY_NOTICES.setdefault(_key, []).append(notice_id)
    if _key in _IG_RETRY_PENDING:
        return True
    _IG_RETRY_PENDING.add(_key)
    threading.Thread(target=_x_ig_delayed_retry,
                     args=(chat_id, url, message_id), daemon=True).start()
    return True


def _x_ig_fail_or_retry(message, url, disk=False):
    """Instagram failures ALWAYS run the full retry ladder
    before any final failure message (نور, 2026-12-05: reel
    Ddo6QgMNsTE dead-ended in ~1min on a transient flake).
    Replies that retries are running; the ladder itself sends
    the final message only after every attempt fails. Disk
    failures say the real reason (the ladder retries after
    the janitor's cleanup)."""
    if _x_ig_recently_delivered(message.chat.id, url):
        # Already delivered for this chat — a stale failure
        # from a duplicate/coalesced attempt must not post a
        # "retrying" notice under the delivered media.
        return True
    if disk:
        _nm = bot.reply_to(
            message,
            "مساحة السيرفر ممتلئة مؤقتًا ⏳ بنضّف دلوقتي وبعيد "
            "المحاولة تلقائيًا، وببعتلك الملف أول ما ينجح.")
    else:
        _nm = bot.reply_to(
            message,
            "إنستجرام حاجب المحاولة دلوقتي ⏳ بعيد المحاولة "
            "وببعتلك الملف أول ما ينجح.")
    _x_react_pending(message)
    _x_ig_schedule_retry(message.chat.id, url,
                         notice_id=getattr(_nm, "message_id", None),
                         message_id=getattr(message, "message_id", None))
    # Race guard: delivery may have landed while this notice
    # was being posted — remove it immediately in that case.
    if _x_ig_recently_delivered(message.chat.id, url):
        _x_ig_delete_notices(message.chat.id, url)
    return True


def _x_is_disk_full_error(exc):
    s = str(exc).lower()
    return ("disk full" in s or "admission denied" in s
            or _is_enospc_text(exc))


_X_DISK_RETRY_PENDING = set()


def _x_disk_retry_later(message, url):
    """One automatic re-run after cleanup for disk-full
    failures (non-IG): janitor first (pressure prune frees
    the server media cache), then the full handler again.
    Returns False when a retry is already pending/done."""
    _key = (message.chat.id, url)
    if _key in _X_DISK_RETRY_PENDING:
        return False
    _X_DISK_RETRY_PENDING.add(_key)

    def _run():
        try:
            time.sleep(45)
            _x_janitor_cycle()
            download_handler(message)
        except Exception as _e:
            print(f"[disk-retry] failed: {url} -> {_e}", flush=True)
            try:
                bot.reply_to(
                    message,
                    "مساحة السيرفر لسه ممتلئة مؤقتًا. جرب بعد "
                    "شوية.")
            except Exception:
                pass
        finally:
            _X_DISK_RETRY_PENDING.discard(_key)

    threading.Thread(target=_run, daemon=True).start()
    return True


def _x_twitch_probe(url, base_opts):
    """Metadata-only Twitch probe: {is_live, duration, est_bytes}.
    est = best ≤720p pair (or progressive) tbr×duration. Never
    raises — unknown stays 0 and the normal download proceeds."""
    out = {"is_live": False, "duration": 0, "est_bytes": 0}
    try:
        opts = dict(base_opts)
        opts["skip_download"] = True
        opts["socket_timeout"] = 15
        opts["retries"] = 1
        with YoutubeDL(opts) as ydl:
            info = ydl.extract_info(url, download=False)
        if not info:
            return out
        out["is_live"] = bool(info.get("is_live"))
        dur = int(info.get("duration") or 0)
        out["duration"] = dur
        if dur:
            best = 0
            for f in info.get("formats") or []:
                h = f.get("height") or 0
                if h and h > 720:
                    continue
                tbr = f.get("tbr") or 0
                if tbr:
                    best = max(best, int(tbr * 1000 / 8 * dur))
            out["est_bytes"] = best
    except Exception as _te:
        print(f"[twitch] probe failed: {str(_te)[:120]}", flush=True)
    return out


def _x_host_opts(url, ydl_opts):
    """Per-host yt-dlp tweaks from live verification (2026-12-05):
    9GAG needs the Googlebot UA (Cloudflare 403 otherwise) and
    prefers its mp4 rendition; VK extraction is slow (19-24s);
    Vimeo's web client demands login, the player URL works."""
    _u = url.lower()
    if "9gag.com" in _u:
        ydl_opts["http_headers"] = {
            **(ydl_opts.get("http_headers") or {}),
            "User-Agent": _X_GOOGLEBOT_UA}
        ydl_opts["format"] = "b[ext=mp4]/b"
    elif "vk.com" in _u or "vkvideo.ru" in _u:
        ydl_opts["socket_timeout"] = 45
        ydl_opts["retries"] = 3
    elif "dailymotion.com" in _u or "dai.ly" in _u:
        ydl_opts["socket_timeout"] = 30
    elif "ok.ru" in _u:
        # OK.ru CDN stalls mid-download under load (نور's 21:07
        # failure); longer socket patience + fragment retries.
        ydl_opts["socket_timeout"] = 30
        ydl_opts["retries"] = 3
        ydl_opts["fragment_retries"] = 5
    return ydl_opts


def _x_vimeo_player_url(url):
    _m = re.search(r"vimeo\.com/(\d+)", url)
    if _m and "player.vimeo.com" not in url:
        return f"https://player.vimeo.com/video/{_m.group(1)}"
    return url


def _x_fmt_est_bytes(fmt, duration):
    """Estimated bytes for one yt-dlp format dict (0 = unknown)."""
    for k in ("filesize", "filesize_approx"):
        if fmt.get(k):
            return int(fmt[k])
    tbr = fmt.get("tbr") or ((fmt.get("vbr") or 0)
                             + (fmt.get("abr") or 0))
    if tbr and duration:
        return int(tbr * 1000 * duration / 8)
    return 0


def _x_ytdlp_select(url, ydl_opts):
    """Extract once and run yt-dlp's own format selection without
    downloading. Returns (info, selected_formats, pair_bytes,
    duration). selected_formats: the requested_formats list (or
    [info] for single-format results). Raises on extraction
    failure; pair_bytes 0 = size unknown."""
    import copy as _copy
    _o = dict(ydl_opts)
    _o["skip_download"] = True
    with YoutubeDL(_o) as ydl:
        info = ydl.extract_info(url, download=False)
        sel = ydl.process_ie_result(_copy.deepcopy(info),
                                    download=False)
    if sel.get("_type") == "playlist" and sel.get("entries"):
        sel = sel["entries"][0]
        info = sel
    fmts = sel.get("requested_formats") or [sel]
    duration = float(sel.get("duration") or info.get("duration") or 0)
    pair = sum(_x_fmt_est_bytes(f, duration) for f in fmts)
    if any(not _x_fmt_est_bytes(f, duration) for f in fmts):
        pair = 0  # any unknown size -> treat pair as unknown
    return info, fmts, pair, duration


def _x_ytdlp_pipe_oversize(url, info, fmts, duration, ydl_opts,
                           output_dir=None):
    """Oversize yt-dlp video: pipe-merge copy when the merged
    output fits the cap, else ranged pipe fit-encode. Peak disk
    = output (+ small audio), never the full pair. Returns
    (filename, info)."""
    vid = None
    aud = None
    for f in fmts:
        if (f.get("vcodec") or "none") != "none":
            vid = f
        elif (f.get("acodec") or "none") != "none":
            aud = f
    if vid is None:
        vid = fmts[0]
    vid_bytes = _x_fmt_est_bytes(vid, duration)
    aud_bytes = _x_fmt_est_bytes(aud, duration) if aud else 0
    pair = vid_bytes + aud_bytes
    cap = _x_effective_cap()
    free = _x_free_disk()
    out_name = f"{info.get('id') or int(time.time())}.mp4"
    dest = os.path.join(output_dir or DOWNLOAD_DIR, out_name)
    title = (info.get("title") or "")[:80]
    proto = (vid.get("protocol") or "").lower()
    is_hls = proto.startswith("m3u8") or (vid.get("url") or "") \
        .split("?")[0].endswith(".m3u8")
    # Copy-merge fits when the output (≈ pair) is under the cap
    # but yt-dlp's own merge peak (pair + output) is not.
    copy_ok = bool(pair) and pair <= cap
    # _x_admit adds its own 30MB margin: reserves here are the
    # true peaks (copy: output≈pair + audio file; fit: output
    # ≤cap + audio file when ranged-downloaded).
    _aud_file = aud_bytes if 0 < aud_bytes <= 96 * 1024 * 1024 else 0
    if copy_ok:
        peak = pair + _aud_file
        if not _x_admit(peak, tag="ytdlp:oversize", wait_s=120):
            # Copy peak doesn't fit: fit-encode peaks lower
            # (output only) — degrade quality slightly instead
            # of failing the user.
            print(f"[oversize] copy peak {peak // 1048576}MB "
                  f"doesn't fit; fit-encoding instead",
                  flush=True)
            copy_ok = False
    if not copy_ok:
        peak = cap + _aud_file
        if not _x_admit(peak, tag="ytdlp:oversize", wait_s=120):
            raise RuntimeError(
                "USERMSG: السيرفر مضغوط دلوقتي، جرب بعد دقيقة.")
    print(f"[oversize] yt-dlp pair={pair // 1048576}MB "
          f"cap={cap // 1048576}MB free={free // 1048576}MB "
          f"copy={copy_ok} hls={is_hls} url={url}", flush=True)
    if is_hls:
        _hdrs = dict(vid.get("http_headers") or {})
        _x_pipe_fit_encode(None, pair, dest,
                           duration_hint=duration,
                           hls_url=vid.get("url"),
                           hls_headers=_hdrs or None,
                           copy=copy_ok, tag="yt-oversize-hls")
    else:
        _hdrs = dict(vid.get("http_headers") or {})
        _proxy = ydl_opts.get("proxy")
        _sess = None
        if _proxy:
            import requests as _rq
            _sess = _rq.Session()
            _sess.proxies = {"http": _proxy, "https": _proxy}
        vsrc = _x_http_range_source(vid.get("url"), vid_bytes,
                                    session=_sess, headers=_hdrs,
                                    tag="yt-oversize",
                                    prefetch_ahead=3)
        asrc = None
        if aud is not None:
            _ahdrs = dict(aud.get("http_headers") or {})
            asrc = _x_http_range_source(aud.get("url"), aud_bytes,
                                        session=_sess,
                                        headers=_ahdrs,
                                        tag="yt-oversize-audio")
        _x_pipe_fit_encode(vsrc, vid_bytes, dest,
                           duration_hint=duration,
                           audio_source=asrc, audio_total=aud_bytes,
                           copy=copy_ok, tag="yt-oversize")
    out_size = os.path.getsize(dest)
    if not copy_ok:
        _fi = _x_fit_info_pop(dest)
        if _fi.get("lossless"):
            _x_fh_note_set(
                url,
                f"الفيديو كان حوالي {pair // 1048576}MB، بعته من "
                f"غير إعادة ضغط (شلت الزيادات بس) وبقى "
                f"{out_size // 1048576}MB (الحد الحالي حوالي "
                f"{_x_cap_mb()}MB).")
        else:
            _x_fh_note_set(
                url,
                f"الفيديو كان حوالي {pair // 1048576}MB، ضغطته "
                f"لـ{out_size // 1048576}MB بنفس الأبعاد وبأعلى "
                f"جودة ممكنة عشان يتبعت (الحد الحالي حوالي "
                f"{_x_cap_mb()}MB).")
    info = dict(info)
    info["title"] = title or info.get("title", "")
    return dest, info


def _x_ytdlp_smart(url, ydl_opts, pre_info=None, output_dir=None):
    """Extract-first download for non-YouTube yt-dlp platforms:
    know the pair size before any byte moves, reserve the TRUE
    peak (OK.ru 21:07 root cause: flat 120MB reserve + merge
    peak 266MB collided with concurrent jobs), and route
    oversize pairs to pipe-merge/fit-encode. Falls back to the
    plain _ytdlp_run whenever extraction or sizing fails."""
    info = None
    for _attempt in (0, 1, 2):
        _opts = ydl_opts
        if _attempt == 2:
            # Fresh WARP endpoint before giving up (Botkeep
            # 21:07: "Unable to extract player" — extractor
            # flakes are egress-shaped; a rotated endpoint is a
            # genuinely different route).
            _np = None
            if _rotate_warp is not None:
                try:
                    _np = _rotate_warp()
                except Exception:
                    _np = None
            if _np:
                _opts = dict(ydl_opts)
                _opts["proxy"] = _np
                print("[download] extract retry via fresh "
                      "WARP endpoint", flush=True)
        try:
            info, fmts, pair, duration = _x_ytdlp_select(
                url, _opts)
            break
        except Exception as e:
            # OK.ru extraction flakes intermittently ("Unable to
            # extract player"); retry, then rotate WARP.
            print(f"[download] extract-first attempt "
                  f"{_attempt + 1} failed ({str(e)[:80]})",
                  flush=True)
            if _attempt == 0:
                time.sleep(3)
    if info is None:
        print("[download] extract-first failed; plain run",
              flush=True)
        return _ytdlp_run(url, ydl_opts, output_dir=output_dir,
                          pre_info=pre_info)
    free = _x_free_disk()
    cap = _x_effective_cap()
    if pair:
        aud_bytes = 0
        for f in fmts:
            if (f.get("vcodec") or "none") == "none" and \
                    (f.get("acodec") or "none") != "none":
                aud_bytes = _x_fmt_est_bytes(f, duration)
        merge_peak = pair + pair if len(fmts) > 1 else pair
        pipe_peak = pair + aud_bytes
        if pair > cap:
            return _x_ytdlp_pipe_oversize(url, info, fmts,
                                          duration, ydl_opts,
                                          output_dir=output_dir)
        if merge_peak > free and pipe_peak <= free \
                and len(fmts) > 1:
            return _x_ytdlp_pipe_oversize(url, info, fmts,
                                          duration, ydl_opts,
                                          output_dir=output_dir)
        if not _x_admit(merge_peak, tag="ytdlp", wait_s=120):
            # Disk squeeze: pipe routes peak lower; try them
            # before failing the user.
            if len(fmts) > 1:
                return _x_ytdlp_pipe_oversize(url, info, fmts,
                                              duration, ydl_opts,
                                              output_dir=output_dir)
            raise RuntimeError(
                "USERMSG: السيرفر مضغوط دلوقتي، جرب بعد دقيقة.")
    # Single-format direct-HTTP media (OK.ru MP4 etc.): yt-dlp
    # downloads it as ONE stream, and throttled CDNs crawl
    # (نور 2026-12-07: 194.7MB OK.ru video took ~12 min while
    # the parallel ranged fetcher does the same bytes in ~1
    # min). Route big single files through the ranged fetcher
    # (parallel spans, direct+WARP egress, download-time
    # faststart); any failure falls back to plain yt-dlp.
    if len(fmts) == 1 and pair and pair > 20 * 1024 * 1024:
        _f0 = fmts[0]
        _murl = _f0.get("url") or ""
        _proto = (_f0.get("protocol") or "").lower()
        if _murl.startswith(("http://", "https://")) and \
                _proto in ("http", "https", ""):
            _ext = (_f0.get("ext") or "mp4").lower()
            _dest = os.path.join(
                output_dir or DOWNLOAD_DIR,
                f"{info.get('id') or 'video'}.{_ext}")
            try:
                _t0 = time.monotonic()
                _got = _x_fetch_capped(
                    _murl, _dest, pair, total_hint=pair,
                    headers=_f0.get("http_headers") or None,
                    referer=url)
                if _got and os.path.exists(_dest) and \
                        os.path.getsize(_dest) > 0:
                    print(f"[download] ranged single-file "
                          f"{_got // (1024 * 1024)}MB in "
                          f"{time.monotonic() - _t0:.1f}s: {url}",
                          flush=True)
                    return _dest, info
            except Exception as _re:
                print(f"[download] ranged single-file failed "
                      f"({str(_re)[:100]}); yt-dlp fallback",
                      flush=True)
                try:
                    os.remove(_dest)
                except OSError:
                    pass
    return _ytdlp_run(url, ydl_opts, output_dir=output_dir,
                      pre_info=info)



def _download_with_ytdlp(url, cookiefile, pre_info=None,
                         output_dir=None):
    """Download with yt-dlp using one cookie file (or None).
    Returns (filename, info). Raises on failure.
    Retries transient errors (timeouts, rate limits, 5xx) up to 4 times,
    because Instagram/TikTok often fail once and succeed on retry."""
    # Admission control (all platforms): never start a download the
    # disk cannot hold; the janitor frees other platforms' leftovers
    # first so a small reel is never blocked by a stuck-full disk.
    # Instagram admission is size-aware (probe below, in the IG
    # branch): a 3.4MB reel must not be denied by a flat reserve.
    _is_ig = "instagram.com" in url
    if not _is_ig and not _x_admit(120 * 1024 * 1024, tag="ytdlp"):
        raise RuntimeError("disk full: admission denied (janitor could "
                           "not free enough space)")
    outtmpl = os.path.join(output_dir or DOWNLOAD_DIR,
                           "%(id)s.%(ext)s")
    ydl_opts = {
        "format": _FORMAT_720,
        "outtmpl": outtmpl,
        "quiet": True,
        "noplaylist": True,
        "playlistend": 1,
        "geo_bypass": True,
        "nocheckcertificate": True,
        "socket_timeout": 20,
        "retries": 2,
        "extractor_retries": 1,
        "format_sort": ["res:720"],
        "fragment_retries": 3,
        "concurrent_fragment_downloads": 8,
        **({"cookiefile": cookiefile} if cookiefile else {}),
        # YouTube blocks datacenter IPs with "Sign in to confirm you're not a bot".
        # Forcing android/ios alone makes it worse with current yt-dlp (needs PO token).
        # tv + web_embedded + android_vr is the most reliable combo in 2026.
        "extractor_args": {
            "youtube": {
                "player_client": ["tv", "web_embedded", "android_vr", "tv_downgraded", "web"],
                "player_skip": ["webpage"],
            }
        },
    }
    # Separate bv+ba streams need ffmpeg to merge: point yt-dlp at the
    # imageio-ffmpeg binary (None when the package is missing, in which
    # case yt-dlp uses a system ffmpeg on PATH).
    if _FFMPEG_LOCATION:
        ydl_opts["ffmpeg_location"] = _FFMPEG_LOCATION
    # WARP egress (if up) for YouTube and Instagram: YouTube's
    # datacenter-IP block and Instagram's US-IP geo-block both come
    # from the host's egress IP. TikTok is handled separately below:
    # its login wall is IP-based too, so TikTok tries WARP first and
    # falls back through other routes. Facebook/SoundCloud are fine
    # direct. Resolved once per download call, not per retry attempt.
    if "youtube.com" in url or "youtu.be" in url or "instagram.com" in url:
        _warp_proxy = _ensure_warp() if _ensure_warp else None
        if _warp_proxy:
            print(f"[download] using WARP proxy: {_warp_proxy}", flush=True)
            ydl_opts["proxy"] = _warp_proxy
    if "instagram.com" in url:
        # Instagram gets the route chain (WARP/direct/impersonate,
        # photo fallback, resolver) instead of the single route.
        # Size-aware admission: probe the real size first and
        # reserve actual need + margin (a 3.4MB reel proceeds at
        # free=138MB; the flat 150MB reserve denied it on
        # 2026-12-05). The probe extraction seeds the chain's
        # first route, so sizing costs no extra extraction.
        _est, _pre = _x_ig_probe(url, ydl_opts)
        if _est > 0:
            _reserve = int(min(max(_est * 1.15 + 10 * 1024 * 1024,
                                   15 * 1024 * 1024),
                               250 * 1024 * 1024))
        else:
            _reserve = 60 * 1024 * 1024
        print(f"[instagram] size probe est={_est // 1048576}MB "
              f"reserve={_reserve // 1048576}MB", flush=True)
        if not _x_admit(_reserve, tag="instagram", wait_s=60):
            raise RuntimeError(
                "disk full: admission denied (janitor could not "
                "free enough space)")
        return _x_ig_chain_spaced(url, ydl_opts,
                                  output_dir or DOWNLOAD_DIR,
                                  pre_info=_pre)
    # Speed pass (2026-12-05): reuse the card probe's extraction.
    # process_ie_result downloads from the already-resolved formats
    # — no second player-response fetch. Only for YouTube (the
    # probe's client set matches these opts); any failure falls
    # through to the normal extraction below.
    if pre_info is not None and ("youtube.com" in url or "youtu.be" in url):
        _pf0 = time.monotonic()
        try:
            _res = _ytdlp_run(url, ydl_opts, output_dir=output_dir,
                              pre_info=pre_info)
            print(f"[download] pre-info fast path took "
                  f"{time.monotonic() - _pf0:.1f}s url={url}", flush=True)
            return _res
        except Exception as _pf_e:
            print(f"[download] pre-info fast path failed "
                  f"({str(_pf_e)[:100]}); normal extraction", flush=True)
    if "tiktok.com" not in url:
        # Twitch guard (expansion 2026-12-05; oversize v2): live
        # streams never end -> refuse. Oversize VODs are no
        # longer refused: the smart path pipe fit-encodes them
        # (نور: oversize gets compressed). Only marathon VODs
        # (>4h — hours of encode on 0.5 vCore) still refuse.
        if "twitch.tv" in url:
            _tw = _x_twitch_probe(url, ydl_opts)
            if _tw.get("is_live"):
                raise RuntimeError(
                    "USERMSG: ده بث مباشر شغال دلوقتي — ابعت رابط "
                    "كليب أو VOD بعد ما يخلص.")
            _dur = int(_tw.get("duration") or 0)
            if _dur > 4 * 3600:
                raise RuntimeError(
                    f"USERMSG: الفيديو ده طويل جداً "
                    f"({_dur // 3600} ساعات) — ابعت كليب منه.")
        url = _x_vimeo_player_url(url)
        ydl_opts = _x_host_opts(url, ydl_opts)
        try:
            return _x_ytdlp_smart(url, ydl_opts, pre_info=pre_info,
                                  output_dir=output_dir)
        except Exception as _e:
            if str(_e).startswith("USERMSG:"):
                raise
            _es = str(_e).lower()
            # OK.ru->Coub style embeds: unknown-height formats are
            # excluded by the 720 filter; retry unfiltered once.
            if "requested format is not available" in _es:
                _o2 = dict(ydl_opts)
                _o2["format"] = "bv*+ba/b"
                return _ytdlp_run(url, _o2, output_dir=output_dir)
            # Alternate-route retry (OK.ru 21:07 lesson: a route
            # that fails under load/IP shaping often succeeds via
            # browser impersonation with unfiltered formats).
            _retry_hosts = ("ok.ru", "dailymotion", "twitch",
                            "vk.com", "vkvideo")
            if any(h in url for h in _retry_hosts):
                _o3 = dict(ydl_opts)
                _o3["format"] = "bv*+ba/b"
                _imp = _impersonate_chrome()
                if _imp:
                    _o3["impersonate"] = _imp
                if _rotate_warp is not None:
                    try:
                        _np = _rotate_warp()
                    except Exception:
                        _np = None
                    if _np:
                        _o3["proxy"] = _np
                print(f"[download] alternate-route retry: {url}",
                      flush=True)
                return _ytdlp_run(url, _o3, output_dir=output_dir)
            raise
    # TikTok login wall: TikTok demands a login from flagged egress
    # IPs even for public videos. Try several routes in turn: WARP
    # egress, direct egress, then each again with an alternate TikTok
    # API hostname and browser impersonation. A login-wall error
    # moves to the next route; any other error keeps the old
    # behaviour (transient retries inside _ytdlp_run, then raise).
    _warp_proxy = _ensure_warp() if _ensure_warp else None
    _imp = _impersonate_chrome()
    _configs = []
    if _warp_proxy:
        _configs.append({"proxy": _warp_proxy})
    _configs.append({})
    for _host in ("api22-normal-c-alisg.tiktokv.com",
                  "api16-normal-c-useast2a.tiktokv.com",
                  "api31-normal-useast1a.tiktokv.com"):
        _alt = {"extractor_args": {**ydl_opts.get("extractor_args", {}),
                                   "tiktok": {"api_hostname": [_host]}}}
        if _imp:
            _alt["impersonate"] = _imp
        if _warp_proxy:
            _configs.append({"proxy": _warp_proxy, **_alt})
        _configs.append(dict(_alt))
    last_exc = None
    # Speed race (نور, 2026-12-06: "صلحة يوصل لعدة ثواني"):
    # the tikwm resolver usually answers in 2-5s while the
    # yt-dlp route race can burn tens of seconds on walled
    # routes. Run the resolver in parallel and take whichever
    # finishes first; the loser is abandoned.
    _res_holder = {}

    def _tk_resolver_run():
        try:
            _tmp = os.path.join(output_dir or DOWNLOAD_DIR,
                                f"tkres_{secrets.token_hex(3)}")
            _files, _info = _tiktok_resolver(url, _tmp)
            if _files:
                _res_holder["files"] = _files
                _res_holder["info"] = _info
        except Exception as _re:
            _res_holder["error"] = _re

    _res_thread = None
    if _tiktok_resolver is not None:
        _res_thread = threading.Thread(target=_tk_resolver_run,
                                       daemon=True)
        _res_thread.start()
    # F9 (2026-12-05): race EXTRACTION across routes, download
    # once via the winner. On Botkeep the first routes are
    # login-walled and used to burn 30-60s of sequential failures
    # before the working route even started.
    _tk_winner = None
    try:
        from concurrent.futures import ThreadPoolExecutor as _TPE4, as_completed as _asc4

        def _tk_extract(_pair):
            _i, _cfg = _pair
            _o = dict(ydl_opts)
            _o.update(_cfg)
            _o["skip_download"] = True
            _o["socket_timeout"] = 15
            _o["extractor_retries"] = 1
            with YoutubeDL(_o) as _y:
                return _y.extract_info(url, download=False)

        _ex4 = _TPE4(max_workers=len(_configs))
        _f4 = {_ex4.submit(_tk_extract, _p): _p
               for _p in enumerate(_configs)}
        try:
            for _fut in _asc4(_f4, timeout=45):
                try:
                    _info = _fut.result()
                except Exception:
                    continue
                if _info and (_info.get("formats") or _info.get("url")):
                    _tk_winner = (_f4[_fut], _info)
                    break
        finally:
            _ex4.shutdown(wait=False, cancel_futures=True)
    except Exception:
        _tk_winner = None
    # Resolver finished first (or while extraction raced): use it.
    if _res_thread is not None:
        _res_thread.join(timeout=20)
        if _res_holder.get("files"):
            print("[tiktok] downloaded via resolver (speed race)",
                  flush=True)
            return _res_holder["files"][0], _res_holder["info"]
    if _tk_winner is not None:
        (_wi, _wcfg), _winfo = _tk_winner
        _wopts = dict(ydl_opts)
        _wopts.update(_wcfg)
        try:
            _result = _ytdlp_run(url, _wopts, output_dir=output_dir,
                                 pre_info=_winfo)
            print(f"[tiktok] extract-race winner route {_wi + 1}",
                  flush=True)
            return _result
        except Exception as _we:
            print(f"[tiktok] extract-race winner failed "
                  f"({str(_we)[:100]}); sequential routes", flush=True)
    for _i, _cfg in enumerate(_configs):
        _opts = dict(ydl_opts)
        _opts.update(_cfg)
        try:
            _result = _ytdlp_run(url, _opts, output_dir=output_dir)
            print(f"[tiktok] downloaded via route {_i + 1}/{len(_configs)}", flush=True)
            return _result
        except Exception as e:
            last_exc = e
            if _is_login_wall_error(e) or "impersonat" in str(e).lower():
                print(f"[tiktok] route {_i + 1} failed, trying next route: {e}", flush=True)
                continue
            raise
    # Last resort: the tikwm resolver (resolves from its own side,
    # so the egress-IP wall does not apply).
    if _tiktok_resolver is not None:
        try:
            _files, _info = _tiktok_resolver(
                url, output_dir or DOWNLOAD_DIR)
            if _files:
                print("[tiktok] downloaded via resolver route", flush=True)
                return _files[0], _info
        except Exception as e:
            print(f"[tiktok] resolver route failed: {e}", flush=True)
    raise last_exc


def _ytdlp_run(url, ydl_opts, output_dir=None, pre_info=None):
    """One yt-dlp download with the transient-error retry loop
    (4 attempts, 5s/10s/20s backoff). Returns (filename, info).
    output_dir only scopes the fallback file lookup (the Instagram
    selftest downloads into a temp dir); default is DOWNLOAD_DIR.
    pre_info: a full info dict from an earlier extract_info(
    download=False) — process_ie_result reuses it instead of
    re-extracting (speed pass 2026-12-05: the card probe and the
    download used to extract the same video twice)."""
    if output_dir is None:
        output_dir = DOWNLOAD_DIR
    # Per-job temp dir (round 3): the download writes into its own
    # subdir, registered active; results move to output_dir on
    # success and the subdir is wiped in finally on every path — a
    # failed download never leaves partials in the shared root, and
    # cleanup can never touch another job's files.
    _jobdir = os.path.join(
        output_dir,
        f"job-{int(time.time() * 1000) % 100000000}-{secrets.token_hex(3)}")
    os.makedirs(_jobdir, exist_ok=True)
    _dl_register_active(_jobdir)
    _opts = dict(ydl_opts)
    # Speed defaults (نور 2026-12-10: faster sends/downloads on
    # every platform): parallel HLS/DASH fragments + 10MB HTTP
    # chunks wherever the caller did not choose otherwise.
    _opts.setdefault("concurrent_fragment_downloads", 8)
    _opts.setdefault("http_chunk_size", 10485760)
    # Race callers (Instagram parallel routes) pass _attempts=1:
    # one fast try per route, the race/rotation/ladder layers
    # above provide the retries — 4 internal attempts per route
    # made a fully-walled chain take ~2 minutes to fail.
    _attempts = int(_opts.pop("_attempts", 4) or 4)
    _tmpl = str(_opts.get("outtmpl") or "")
    if _tmpl.startswith(output_dir):
        _opts["outtmpl"] = _jobdir + _tmpl[len(output_dir):]
    else:
        _opts["outtmpl"] = os.path.join(_jobdir, "%(id)s.%(ext)s")
    last_exc = None
    try:
        for attempt in range(_attempts):
            try:
                with YoutubeDL(_opts) as ydl:
                    if pre_info is not None:
                        import copy as _copy
                        info = ydl.process_ie_result(
                            _copy.deepcopy(pre_info), download=True)
                    else:
                        info = ydl.extract_info(url, download=True)
                    filename = ydl.prepare_filename(info)
                if not os.path.exists(filename):
                    matches = glob.glob(os.path.join(_jobdir, "*"))
                    filename = max(matches, key=os.path.getctime) if matches else None
                if not filename:
                    raise RuntimeError("no file was produced")
                # Move every produced file (carousels included) to
                # output_dir; the returned name points there.
                moved_main = None
                for _p in glob.glob(os.path.join(_jobdir, "*")):
                    if not os.path.isfile(_p):
                        continue
                    _dst = os.path.join(output_dir, os.path.basename(_p))
                    try:
                        os.replace(_p, _dst)
                    except OSError:
                        shutil.move(_p, _dst)
                    if os.path.abspath(_p) == os.path.abspath(filename):
                        moved_main = _dst
                return moved_main or os.path.join(
                    output_dir, os.path.basename(filename)), info
            except Exception as e:
                last_exc = e
                if _is_enospc_text(e):
                    # Disk squeeze (concurrent jobs, e.g. a tool
                    # encode growing its output): janitor, then
                    # retry — space frees as sends delete files.
                    # Never final-fail on the first squeeze
                    # (2026-12-05 IG reel vs concurrent compress).
                    _freed, _free_after = _x_janitor_cycle()
                    if attempt < _attempts - 1:
                        print(f"[download] ENOSPC, janitor freed "
                              f"{_freed // 1048576}MB "
                              f"(free={_free_after // 1048576}MB); "
                              f"retrying",
                              flush=True)
                        time.sleep(5)
                        continue
                if attempt < _attempts - 1 and _is_transient_error(e):
                    time.sleep(2 * (2 ** attempt))
                    continue
                raise
        raise last_exc
    finally:
        shutil.rmtree(_jobdir, ignore_errors=True)
        _dl_unregister_active(_jobdir)


def _is_admin(chat_id):
    # Cookie management (/cookies, /addcookie) is admin-only. The admin is
    # the same ADMIN_CHAT_ID used for failure alerts.
    return bool(ADMIN_CHAT_ID) and str(chat_id) == str(ADMIN_CHAT_ID)


MAX_DL_FILES = 5
# NOTE: no MAX_SEND_BYTES constant anymore — the send cap is dynamic
# (_x_send_cap below) and governed solely by _x_local_active().
_CLOUD_SEND_BYTES = 50 * 1024 * 1024
_LOCAL_MAX_BYTES = 2000 * 1024 * 1024
_DISK_SAFETY_BYTES = 200 * 1024 * 1024
_SEND_MARGIN_BYTES = 30 * 1024 * 1024


def _x_free_disk():
    """Truthful free bytes for the download dir: min(statvfs,
    quota - walked home usage) via downloader's accounting.
    statvfs alone lied (host FS 54GB vs 1GB quota vs /tmp 100MB)."""
    if _dl_disk_free is not None:
        try:
            return _dl_disk_free(DOWNLOAD_DIR)
        except Exception:
            pass
    try:
        return shutil.disk_usage(DOWNLOAD_DIR).free
    except Exception:
        return 0


def _x_send_cap(multipart=False, file_size=0):
    """Send-size cap. Cloud mode: Telegram's 50MB. Local mode:
    a file:// send needs NO temp copy — the local Bot API server
    reads the file in place and the file is deleted after sending
    — so the cap is free + file_size − 30MB margin (round 4;
    the old −200MB safety double-counted with admission and
    would have compressed a 296MB file at 452MB free). Admission
    control already protects concurrency, so no extra safety is
    stacked here. Multipart sends make the local server write a
    temp copy, so their cap keeps the 200MB safety: the copy
    must fit in current free space. Critically low disk falls
    back to 50MB so behavior matches the cloud era."""
    if not _x_local_active():
        return _CLOUD_SEND_BYTES
    free = _x_free_disk()
    if multipart:
        cap = min(_LOCAL_MAX_BYTES, max(0, free - _DISK_SAFETY_BYTES))
    else:
        cap = min(_LOCAL_MAX_BYTES,
                  max(0, free + int(file_size or 0) - _SEND_MARGIN_BYTES))
    return max(cap, _CLOUD_SEND_BYTES)


def _x_getfile_limit():
    """Largest user file we may fetch via getFile. Cloud: 20MB (Bot API
    limit). Local: no protocol limit, bounded by free disk − 30MB
    margin (the fetched copy's peak is the file itself)."""
    if not _x_local_active():
        return 20 * 1024 * 1024
    return max(20 * 1024 * 1024, _x_free_disk() - _SEND_MARGIN_BYTES)


def _x_fetch_tg_file_to(file_path, dest):
    """Write a Telegram file to dest. In --local mode getFile returns
    an absolute disk path: stream-copy it (never load big files into
    RAM). Cloud mode downloads bytes as before."""
    if file_path and os.path.isabs(file_path) and os.path.exists(file_path):
        # Same filesystem (downloads now live in the home tree):
        # hardlink instead of copying — instant and zero extra disk.
        # Callers only read/delete dest, never modify it in place.
        _dl_register_active(dest)
        try:
            try:
                os.link(file_path, dest)
                return dest
            except OSError:
                pass
            # Copy path needs real space: admission first.
            if not _x_admit(os.path.getsize(file_path), tag="getfile-copy"):
                raise RuntimeError("disk full: admission denied for "
                                   "getFile copy")
            shutil.copyfile(file_path, dest)
            return dest
        finally:
            _dl_unregister_active(dest)
    data = bot.download_file(file_path)
    with open(dest, "wb") as f:
        f.write(data)
    return dest


def _x_fetch_tg_file_bytes(file_path):
    """Bytes variant for small files (cookies doc)."""
    if file_path and os.path.isabs(file_path) and os.path.exists(file_path):
        with open(file_path, "rb") as f:
            return f.read()
    return bot.download_file(file_path)


def _x_ffprobe():
    ff = _x_ffmpeg()
    if ff and os.sep in ff:
        cand = os.path.join(os.path.dirname(ff), "ffprobe")
        if os.path.exists(cand):
            return cand
    return shutil.which("ffprobe")


_X_META_CACHE = {}
_X_META_CACHE_LOCK = threading.Lock()


def _x_probe_video_meta(path):
    """Video metadata for sends: duration/width/height/codecs/
    bitrates. ffprobe when present (measured 0.65s on the 357MB
    Pixeldrain sample), else one ffmpeg -i banner parse (Botkeep
    ships ffmpeg only). Cached per (path, size, mtime) so probe +
    thumbnail + fit share one run. Never raises; unknown fields
    stay 0/''. Root cause of نور's 0:00/black-box delivery
    (2026-12-05): sends never passed duration/width/height, and
    the local Bot API server did not infer them for this MP4
    (broken QT chapter-track reference) — explicit meta on every
    video send is the fix."""
    meta = {"duration": 0.0, "width": 0, "height": 0,
            "vcodec": "", "acodec": "", "vbitrate_kbps": 0,
            "abitrate_kbps": 0, "bitrate_kbps": 0, "probe_s": 0.0}
    try:
        st = os.stat(path)
        key = (os.path.abspath(path), st.st_size, int(st.st_mtime))
    except OSError:
        return meta
    with _X_META_CACHE_LOCK:
        hit = _X_META_CACHE.get(key)
        if hit:
            return dict(hit)
    t0 = time.monotonic()
    fp = _x_ffprobe()
    if fp:
        try:
            proc = subprocess.run(
                [fp, "-v", "error", "-show_entries",
                 "format=duration,bit_rate:stream=codec_type,"
                 "codec_name,width,height,duration,bit_rate",
                 "-of", "json", path],
                capture_output=True, text=True, timeout=5)
            data = json.loads(proc.stdout or "{}")
            fmt = data.get("format") or {}
            meta["duration"] = float(fmt.get("duration") or 0)
            meta["bitrate_kbps"] = int(
                int(fmt.get("bit_rate") or 0) / 1000)
            for s in data.get("streams") or []:
                if s.get("codec_type") == "video" \
                        and not meta["vcodec"]:
                    meta["vcodec"] = s.get("codec_name") or ""
                    meta["width"] = int(s.get("width") or 0)
                    meta["height"] = int(s.get("height") or 0)
                    meta["vbitrate_kbps"] = int(
                        int(s.get("bit_rate") or 0) / 1000)
                    if not meta["duration"]:
                        meta["duration"] = float(
                            s.get("duration") or 0)
                elif s.get("codec_type") == "audio" \
                        and not meta["acodec"]:
                    meta["acodec"] = s.get("codec_name") or ""
                    meta["abitrate_kbps"] = int(
                        int(s.get("bit_rate") or 0) / 1000)
        except Exception:
            pass
    # Bounded probe (نور 2026-12-12: 24.5s meta probe on a 3MB
    # Short under CPU thrash): ffprobe gets 5s, the ffmpeg banner
    # fallback only the remaining budget of a 6s hard cap. Missing
    # meta is acceptable; a stalled send is not.
    if (not meta["duration"] or not meta["width"]) and \
            time.monotonic() - t0 < 5:
        try:
            proc = subprocess.run(
                [_x_ffmpeg(), "-i", path], capture_output=True,
                text=True, errors="replace",
                timeout=max(1, 6 - (time.monotonic() - t0)))
            err = proc.stderr or ""
            m = re.search(
                r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
            if m and not meta["duration"]:
                meta["duration"] = (int(m.group(1)) * 3600
                                    + int(m.group(2)) * 60
                                    + float(m.group(3)))
            mv = re.search(
                r"Stream #\d+:\d+.*?: Video: (\w+).*?(\d{2,5})x(\d{2,5})",
                err)
            if mv:
                meta["vcodec"] = meta["vcodec"] or mv.group(1)
                meta["width"] = meta["width"] or int(mv.group(2))
                meta["height"] = meta["height"] or int(mv.group(3))
                mb = re.search(r"Video:.*?(\d+) kb/s", err)
                if mb and not meta["vbitrate_kbps"]:
                    meta["vbitrate_kbps"] = int(mb.group(1))
            ma = re.search(
                r"Stream #\d+:\d+.*?: Audio: (\w+).*?(\d+) kb/s", err)
            if ma:
                meta["acodec"] = meta["acodec"] or ma.group(1)
                meta["abitrate_kbps"] = meta["abitrate_kbps"] \
                    or int(ma.group(2))
            m2 = re.search(r"bitrate:\s*(\d+)\s*kb/s", err)
            if m2 and not meta["bitrate_kbps"]:
                meta["bitrate_kbps"] = int(m2.group(1))
        except Exception:
            pass
    meta["probe_s"] = round(time.monotonic() - t0, 2)
    with _X_META_CACHE_LOCK:
        if len(_X_META_CACHE) > 64:
            _X_META_CACHE.clear()
        _X_META_CACHE[key] = dict(meta)
    return meta


def _x_mp4_box_order(path):
    """(moov_pos, mdat_pos, moov_size) from top-level boxes, or
    None. Cheap: reads box headers only."""
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            total = f.tell()
            pos = 0
            moov = mdat = None
            moov_size = 0
            while pos + 8 <= total:
                f.seek(pos)
                hdr = f.read(16)
                if len(hdr) < 8:
                    break
                size = int.from_bytes(hdr[0:4], "big")
                typ = hdr[4:8]
                hdr_len = 8
                if size == 1:
                    size = int.from_bytes(hdr[8:16], "big")
                    hdr_len = 16
                elif size == 0:
                    size = total - pos
                if size < hdr_len:
                    break
                if typ == b"moov":
                    moov, moov_size = pos, size
                elif typ == b"mdat":
                    mdat = pos
                if moov is not None and mdat is not None:
                    break
                pos += size
            return moov, mdat, moov_size
    except OSError:
        return None


def _x_mp4_shift_offsets(moov, shift, insert_at):
    """Add `shift` to every stco/co64 entry >= insert_at inside a
    moov bytearray (chunk offsets move with mdat). Raises
    ValueError on 32-bit overflow."""
    containers = {b"moov", b"trak", b"mdia", b"minf", b"stbl",
                  b"edts", b"dinf", b"mvex", b"udta"}

    def walk(start, end):
        pos = start
        while pos + 8 <= end:
            size = int.from_bytes(moov[pos:pos + 4], "big")
            typ = bytes(moov[pos + 4:pos + 8])
            hdr = 8
            if size == 1:
                size = int.from_bytes(moov[pos + 8:pos + 16], "big")
                hdr = 16
            elif size == 0:
                size = end - pos
            if size < hdr or pos + size > end:
                return
            body = pos + hdr
            if typ in containers:
                walk(body, pos + size)
            elif typ == b"stco":
                count = int.from_bytes(moov[body + 4:body + 8], "big")
                for i in range(count):
                    off = body + 8 + i * 4
                    val = int.from_bytes(moov[off:off + 4], "big")
                    if val >= insert_at:
                        val += shift
                        if val > 0xFFFFFFFF:
                            raise ValueError("stco overflow")
                        moov[off:off + 4] = val.to_bytes(4, "big")
            elif typ == b"co64":
                count = int.from_bytes(moov[body + 4:body + 8], "big")
                for i in range(count):
                    off = body + 8 + i * 8
                    val = int.from_bytes(moov[off:off + 8], "big")
                    if val >= insert_at:
                        moov[off:off + 8] = (val + shift).to_bytes(
                            8, "big")
            pos += size

    walk(0, len(moov))


def _x_mp4_layout_plan(fetch_range, total):
    """Download-time faststart plan (speed pass 2026-12-05):
    when the source MP4 has moov after mdat, fetch moov up
    front and write the download ALREADY faststarted — span
    bytes for [mdat, moov) land shifted by the moov size and
    the shifted moov is written at mdat's position. The final
    bytes are identical to the in-place faststart result, but
    the serial full-file shift after the download disappears,
    and the .part file is probeable (meta+thumbnail) as soon
    as the head spans land. fetch_range(s, e) -> bytes for the
    inclusive range. Returns (insert_at, moov_end, moov_bytes)
    or None when the layout does not apply / cannot be proven
    from the box walk (caller falls back to plain offsets +
    in-place faststart)."""
    try:
        total = int(total)
        if total < 8 * 1024 * 1024:
            return None
        head = fetch_range(0, min(total, 1024 * 1024) - 1)
        pos = 0
        mdat_pos = None
        mdat_size = None
        while pos + 8 <= len(head):
            size = int.from_bytes(head[pos:pos + 4], "big")
            typ = head[pos + 4:pos + 8]
            hdr = 8
            if size == 1:
                if pos + 16 > len(head):
                    return None
                size = int.from_bytes(head[pos + 8:pos + 16], "big")
                hdr = 16
            elif size == 0:
                return None
            if size < hdr:
                return None
            if typ == b"moov":
                return None  # moov already before mdat
            if typ == b"mdat":
                mdat_pos, mdat_size = pos, size
                break
            pos += size
        if mdat_pos is None:
            return None
        moov_pos = mdat_pos + mdat_size
        if moov_pos + 8 > total:
            return None
        mh = fetch_range(moov_pos, min(total, moov_pos + 16) - 1)
        if len(mh) < 8 or mh[4:8] != b"moov":
            return None
        msize = int.from_bytes(mh[0:4], "big")
        if msize == 1:
            if len(mh) < 16:
                return None
            msize = int.from_bytes(mh[8:16], "big")
        elif msize == 0:
            msize = total - moov_pos
        if msize < 8 or moov_pos + msize > total \
                or msize > 96 * 1024 * 1024:
            return None
        moov = bytearray(fetch_range(moov_pos, moov_pos + msize - 1))
        if len(moov) != msize:
            return None
        _x_mp4_shift_offsets(moov, msize, mdat_pos)
        return (mdat_pos, moov_pos + msize, bytes(moov))
    except Exception:
        return None


def _x_mp4_faststart_inplace(path):
    """Move moov before mdat IN PLACE (qt-faststart algorithm):
    zero extra disk — Botkeep free (~479MB) cannot hold a second
    357MB copy for an ffmpeg remux. Chunk offsets are shifted by
    the moov size. Returns True when faststart afterwards."""
    t0 = time.monotonic()
    try:
        info = _x_mp4_box_order(path)
        if not info:
            return False
        moov_pos, mdat_pos, moov_size = info
        if moov_pos is None or mdat_pos is None:
            return False
        if moov_pos < mdat_pos:
            return True
        if moov_size > 96 * 1024 * 1024:
            return False  # RAM guard on the 512MB host
        insert_at = mdat_pos
        shift = moov_size
        with open(path, "r+b") as f:
            f.seek(moov_pos)
            moov = bytearray(f.read(moov_size))
            if len(moov) != moov_size:
                return False
            _x_mp4_shift_offsets(moov, shift, insert_at)
            # Shift [insert_at, moov_pos) right by `shift`,
            # backwards in 8MB blocks (destination overwrites the
            # old moov location only; trailing boxes untouched).
            pos = moov_pos
            while pos > insert_at:
                n = min(8 * 1024 * 1024, pos - insert_at)
                pos -= n
                f.seek(pos)
                data = f.read(n)
                f.seek(pos + shift)
                f.write(data)
            f.seek(insert_at)
            f.write(moov)
        print(f"[faststart] {os.path.basename(path)} moov moved "
              f"({moov_size // 1024}KB) in "
              f"{time.monotonic() - t0:.1f}s", flush=True)
        return True
    except Exception as e:
        print(f"[faststart] failed: {str(e)[:100]}", flush=True)
        return False


def _x_ensure_streamable(path, meta):
    """Make a video file streamable for Telegram: MP4/MOV/M4V get
    in-place faststart (ffmpeg copy-remux fallback when disk
    allows); MKV with MP4-compatible codecs is copy-remuxed to
    MP4 when disk allows. Returns (send_path, extra_cleanup)."""
    low = path.lower()
    extra = []
    try:
        if low.endswith((".mp4", ".mov", ".m4v")):
            # Small files stream fine without faststart (client
            # fetches the head fast); the in-place moov shift
            # rewrites the whole file and costs real seconds
            # (نور 2026-12-11: early bot sent in moments).
            _sz = os.path.getsize(path)
            if _sz < 25 * 1024 * 1024:
                return path, extra
            if _sz > 64 * 1024 * 1024:
                # نور 2026-12-12: a 194MB OK.ru file vanished
                # for 5+ min after download — the in-place shift
                # rewrites every byte through the page cache
                # (RAM hit 100%) on slow disk, and a failed
                # shift fell into a 600s ffmpeg remux. The
                # file:// local send uploads the whole file to
                # Telegram first anyway; moov position only
                # affects progressive start. Never pay a
                # full-file rewrite above 64MB.
                print(f"[faststart] skip {_sz // 1048576}MB "
                      f"{os.path.basename(path)} (large file, "
                      f"send as-is)", flush=True)
                return path, extra
            print(f"[faststart] shifting {_sz // 1048576}MB "
                  f"{os.path.basename(path)}", flush=True)
            if _x_mp4_faststart_inplace(path):
                return path, extra
            size = _sz
            if _x_free_disk() >= size + 30 * 1024 * 1024:
                out = path + ".fs.mp4"
                _dl_register_active(out)
                try:
                    ok, _err = _x_run_ffmpeg(
                        ["-i", path, "-map", "0:v:0", "-map", "0:a?",
                         "-c", "copy", "-movflags", "+faststart",
                         out], timeout=600)
                finally:
                    _dl_unregister_active(out)
                if ok and os.path.exists(out) \
                        and os.path.getsize(out) > 0:
                    extra.append(out)
                    print(f"[faststart] remux fallback ok "
                          f"{os.path.basename(path)}", flush=True)
                    return out, extra
            return path, extra
        if low.endswith(".mkv"):
            vc = (meta or {}).get("vcodec") or ""
            ac = (meta or {}).get("acodec") or ""
            size = os.path.getsize(path)
            if vc in ("h264", "hevc", "mpeg4") \
                    and ac in ("aac", "mp3", "ac3", "eac3", "") \
                    and _x_free_disk() >= size + 30 * 1024 * 1024:
                out = os.path.splitext(path)[0] + ".mp4"
                print(f"[faststart] mkv->mp4 remux start "
                      f"{size // 1048576}MB "
                      f"{os.path.basename(path)}", flush=True)
                _dl_register_active(out)
                try:
                    ok, _err = _x_run_ffmpeg(
                        ["-i", path, "-map", "0:v:0", "-map", "0:a?",
                         "-c", "copy", out], timeout=600)
                finally:
                    _dl_unregister_active(out)
                if ok and os.path.exists(out) \
                        and os.path.getsize(out) > 0:
                    if os.path.getsize(out) <= 64 * 1024 * 1024:
                        _x_mp4_faststart_inplace(out)
                    extra.append(out)
                    print(f"[faststart] mkv->mp4 remux ok "
                          f"{os.path.basename(path)}", flush=True)
                    return out, extra
            return path, extra
    except Exception as e:
        print(f"[faststart] ensure failed: {str(e)[:100]}",
              flush=True)
    return path, extra


_X_PREFETCH_META = {}
_X_PREFETCH_LOCK = threading.Lock()


def _x_prefetch_register(path, meta=None, thumb=None):
    """Stash probe/thumbnail work done during a download so the
    send path reuses it instead of re-probing after the tail."""
    try:
        key = os.path.abspath(path)
    except Exception:
        return
    with _X_PREFETCH_LOCK:
        _X_PREFETCH_META[key] = {"meta": meta, "thumb": thumb}


def _x_prefetch_pop(path):
    try:
        key = os.path.abspath(path)
    except Exception:
        return {}
    with _X_PREFETCH_LOCK:
        return _X_PREFETCH_META.pop(key, {}) or {}


def _x_prefetch_clone_for_link(orig, link):
    """Copy a prefetch registration to a job-manager hardlink
    (each waiter sends its own link path; the registration was
    made under the download's original dest). The thumbnail
    file is copied per waiter (send path deletes it)."""
    try:
        with _X_PREFETCH_LOCK:
            ent = _X_PREFETCH_META.get(os.path.abspath(orig))
        if not ent:
            return
        thumb = ent.get("thumb")
        new_thumb = None
        if thumb and os.path.exists(thumb):
            new_thumb = link + ".thumb.jpg"
            try:
                shutil.copyfile(thumb, new_thumb)
            except OSError:
                new_thumb = thumb
        _x_prefetch_register(link, meta=ent.get("meta"),
                             thumb=new_thumb)
    except Exception:
        pass


def _x_thumb_luma(path):
    """Mean luma (0-255) of a JPEG via ffmpeg signalstats, or None."""
    try:
        r = subprocess.run(
            [_x_ffmpeg(), "-i", path, "-vf",
             "signalstats,metadata=print:key=lavfi.signalstats.YAVG",
             "-f", "null", "-"],
            capture_output=True, text=True, timeout=10)
        import re as _re
        hits = _re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)",
                           r.stderr or "")
        return float(hits[-1]) if hits else None
    except Exception:
        return None


def _x_video_thumbnail(path, duration_hint=0, meta=None, dest=None):
    """Grab a JPEG thumbnail for a video (نور: videos arrived with
    a black box until played — Telegram falls back to the first
    frame, often black/fade-in). One ffmpeg run grabs the frame
    AND reports its luma (signalstats in the same filter chain).
    Near-black frames trigger brighter re-grabs at later seeks
    (logo-on-black intros need the 10%/25% seeks). Telegram caps
    thumbnails at 320px/<200KB JPEG: oversize results are
    re-encoded smaller. Failure-safe: returns None and the send
    proceeds. dest: explicit output path (download-time prefetch
    writes next to the .part file)."""
    _t0 = time.monotonic()
    try:
        dur = float(duration_hint or 0) \
            or float((meta or {}).get("duration") or 0) \
            or _x_probe_duration(path) or 0
        if dur > 4:
            seek = 1.0
        elif dur > 0:
            seek = max(0.1, dur * 0.25)
        else:
            seek = 0.5
        thumb = dest or (path + ".thumb.jpg")

        def _grab(at, dest, width=320, q=3):
            _dl_register_active(dest)
            try:
                sem = globals().get("_dl_processing_sem")
                cmd = [_x_ffmpeg(), "-y", "-ss", str(at), "-i", path,
                       "-frames:v", "1",
                       "-vf", f"scale='min({width},iw)':-2,signalstats,"
                              "metadata=print:key=lavfi.signalstats.YAVG",
                       "-q:v", str(q), dest]
                if sem is not None:
                    with sem:
                        proc = subprocess.run(cmd, capture_output=True,
                                              text=True, timeout=15)
                else:
                    proc = subprocess.run(cmd, capture_output=True,
                                          text=True, timeout=15)
                ok = (proc.returncode == 0 and os.path.exists(dest)
                      and os.path.getsize(dest) > 0)
                luma = None
                hits = re.findall(r"lavfi\.signalstats\.YAVG=([\d.]+)",
                                  proc.stderr or "")
                if hits:
                    luma = float(hits[-1])
                return ok, luma
            except Exception:
                return False, None
            finally:
                _dl_unregister_active(dest)

        ok, luma = _grab(seek, thumb)
        if not ok:
            try:
                os.remove(thumb)
            except OSError:
                pass
            print(f"[thumb] failed path={os.path.basename(path)} "
                  f"took={time.monotonic() - _t0:.2f}s", flush=True)
            return None
        if luma is not None and luma < 16 and dur > 2.5:
            # Logo-on-black intros stay dark for seconds: walk
            # later seeks until a real frame appears.
            for at2 in (max(2.0, min(4.0, dur * 0.4)),
                        min(30.0, dur * 0.1),
                        min(120.0, dur * 0.25)):
                if at2 <= seek:
                    continue
                alt = thumb + ".alt.jpg"
                ok2, luma2 = _grab(at2, alt)
                if ok2 and luma2 is not None and luma2 > luma:
                    os.replace(alt, thumb)
                    luma = luma2
                    seek = at2
                    if luma >= 16:
                        break
                else:
                    try:
                        os.remove(alt)
                    except OSError:
                        pass
        # Telegram rejects thumbnails >=200KB: shrink if needed.
        if os.path.getsize(thumb) > 190 * 1024:
            small = thumb + ".small.jpg"
            ok3, _l3 = _grab(seek, small, width=240, q=7)
            if ok3 and os.path.getsize(small) < os.path.getsize(thumb):
                os.replace(small, thumb)
            else:
                try:
                    os.remove(small)
                except OSError:
                    pass
        print(f"[thumb] ok size={os.path.getsize(thumb) // 1024}KB "
              f"luma={luma} took={time.monotonic() - _t0:.2f}s", flush=True)
        return thumb
    except Exception as _te:
        print(f"[thumb] error: {str(_te)[:100]}", flush=True)
        return None


_VIDEO_EXTS = (".mp4", ".mov", ".webm", ".mkv", ".m4v")


def _x_send_media_file(chat_id, kind, path, caption=None, **kw):
    """Send a media file from disk. Local mode + >50MB: file:// URI so
    the local server reads it in place (no temp copy, no re-encode —
    نور's speed priority); multipart fallback if the URI send fails.
    Cloud mode and small files: plain multipart upload as before.
    Videos always carry explicit duration/width/height, a real-frame
    thumbnail and supports_streaming (نور 2026-12-05: the Pixeldrain
    sample arrived as 0:00 with a black box and would not stream —
    the local server did not infer metadata for that MP4). MP4s are
    faststarted in place first so playback can start while the
    client downloads. Metadata/thumbnail work prefetched during the
    download (file-host path) is reused. Send lane: at most 8 sends
    in flight; callers delete `path` after this returns."""
    senders = {"video": bot.send_video, "photo": bot.send_photo,
               "document": bot.send_document, "audio": bot.send_audio,
               "animation": bot.send_animation}
    fn = senders[kind]
    _dur_hint = kw.pop("duration_hint", 0)
    _meta_hint = kw.pop("meta_hint", None) or {}
    thumb_path = None
    thumb_f = None
    send_path = path
    extra_cleanup = []
    _t_prep0 = time.monotonic()
    _big = False
    try:
        _big = os.path.getsize(path) > 25 * 1024 * 1024
    except OSError:
        pass
    if _big:
        # Stage visibility for large files (نور 2026-12-12:
        # 194MB OK.ru file silent for 5+ min post-download).
        print(f"[prep] start {os.path.basename(path)} "
              f"{os.path.getsize(path) // 1048576}MB kind={kind}",
              flush=True)
    is_video_file = kind in ("video", "animation") or (
        kind == "document" and path.lower().endswith(_VIDEO_EXTS))
    if is_video_file:
        _pre = _x_prefetch_pop(path)
        _mh = _meta_hint
        if _pre.get("meta"):
            meta = _pre["meta"]
        elif _mh.get("width") and _mh.get("height") and (
                _mh.get("duration") or _dur_hint):
            # Extractor already knows duration/dimensions —
            # skip the ffprobe entirely (نور 2026-12-10 speed).
            meta = {"duration": float(_mh.get("duration")
                                      or _dur_hint or 0),
                    "width": int(_mh["width"]),
                    "height": int(_mh["height"]),
                    "probe_s": 0}
        else:
            meta = _x_probe_video_meta(path)
        if kind in ("video", "animation"):
            if _big:
                print(f"[prep] meta done "
                      f"{time.monotonic() - _t_prep0:.1f}s, "
                      f"streamable check", flush=True)
            send_path, extra_cleanup = _x_ensure_streamable(
                path, meta)
            if _big:
                print(f"[prep] streamable done "
                      f"{time.monotonic() - _t_prep0:.1f}s",
                      flush=True)
            if send_path != path:
                meta = _x_probe_video_meta(send_path)
            dur = int(round(float(_dur_hint or 0)
                            or meta.get("duration") or 0))
            if dur > 0:
                kw.setdefault("duration", dur)
            if meta.get("width"):
                kw.setdefault("width", int(meta["width"]))
            if meta.get("height"):
                kw.setdefault("height", int(meta["height"]))
            if kind == "video":
                kw.setdefault("supports_streaming", True)
        thumb_path = _pre.get("thumb")
        if thumb_path and not (os.path.exists(thumb_path)
                               and os.path.getsize(thumb_path) > 0):
            thumb_path = None
        if not thumb_path and _meta_hint.get("thumb_file"):
            _tfp = _meta_hint["thumb_file"]
            if os.path.exists(_tfp) and os.path.getsize(_tfp) > 0:
                thumb_path = _tfp
        if not thumb_path and _meta_hint.get("thumb_url"):
            # CDN preview image (~0.2s) beats ffmpeg frame
            # extraction (~1s) — نور 2026-12-10 speed.
            try:
                import requests as _rq2
                _tr = _rq2.get(_meta_hint["thumb_url"], timeout=3)
                if _tr.ok and len(_tr.content) > 1000:
                    _tp = send_path + ".thumb.jpg"
                    with open(_tp, "wb") as _tf:
                        _tf.write(_tr.content)
                    thumb_path = _tp
                    extra_cleanup.append(_tp)
            except Exception:
                thumb_path = None
        if not thumb_path:
            # ffmpeg frame extraction (~0.5-1s) only when meta
            # is incomplete; with duration+dims Telegram builds
            # its own preview (نور 2026-12-11 speed).
            if not (meta.get("duration") and meta.get("width")
                    and meta.get("height")):
                thumb_path = _x_video_thumbnail(
                    send_path, duration_hint=_dur_hint, meta=meta)
        if thumb_path:
            try:
                thumb_f = open(thumb_path, "rb")
                kw["thumbnail"] = thumb_f
            except OSError:
                thumb_f = None
        print(f"[meta] {os.path.basename(send_path)} "
              f"dur={meta.get('duration', 0):.0f}s "
              f"{meta.get('width', 0)}x{meta.get('height', 0)} "
              f"thumb={'ok' if thumb_f else 'none'} "
              f"probe={meta.get('probe_s', 0)}s", flush=True)
    # Send timing split (نور 2026-12-05 speed pass): prep
    # (probe/faststart/thumb — prefetched work makes this ~0),
    # send-lane wait, and the upload itself, so the console
    # shows exactly where a large file's seconds go.
    _prep_s = time.monotonic() - _t_prep0
    _size_b = 0
    try:
        _size_b = os.path.getsize(send_path)
    except OSError:
        pass

    def _log_send(route, upload_s, sem_wait_s):
        _mbps = (_size_b / 1048576 / upload_s) if upload_s > 0 else 0
        print(f"[send] {os.path.basename(send_path)} "
              f"{_size_b // 1048576}MB prep={_prep_s:.2f}s "
              f"sem_wait={sem_wait_s:.2f}s upload={upload_s:.1f}s "
              f"({_mbps:.1f}MB/s) route={route}", flush=True)

    try:
        _t_sem0 = time.monotonic()
        with _SEND_SEM:
            _sem_wait = time.monotonic() - _t_sem0
            if _x_local_active() and kind != "photo" and os.path.getsize(send_path) > 1048576:
                import urllib.parse
                uri = "file://" + urllib.parse.quote(os.path.abspath(send_path))
                try:
                    _t_up0 = time.monotonic()
                    msg = fn(chat_id, uri, caption=caption, **kw)
                    _log_send("file://", time.monotonic() - _t_up0,
                              _sem_wait)
                    # Prune off the delivery path: the file is
                    # already accepted; don't delay the ⚡.
                    threading.Thread(target=_x_prune_botapi_data,
                                     daemon=True).start()
                    return msg
                except Exception as exc:
                    print(f"[botapi] file:// send failed ({str(exc)[:100]}); multipart fallback",
                          flush=True)
                    if thumb_f is not None:
                        try:
                            thumb_f.seek(0)
                        except Exception:
                            pass
            _t_up0 = time.monotonic()
            with open(send_path, "rb") as f:
                msg = fn(chat_id, f, caption=caption, **kw)
            _log_send("multipart", time.monotonic() - _t_up0,
                      _sem_wait)
        if _x_local_active():
            # Multipart sends leave a temp copy inside the local server;
            # reclaim it now instead of letting botapi-data grow.
            threading.Thread(target=_x_prune_botapi_data,
                             daemon=True).start()
        return msg
    finally:
        if thumb_f is not None:
            try:
                thumb_f.close()
            except Exception:
                pass
        if thumb_path:
            try:
                os.remove(thumb_path)
            except OSError:
                pass
        for _extra in extra_cleanup:
            try:
                os.remove(_extra)
            except OSError:
                pass


def _dl_progress_editor(chat_id, message_id):
    # Throttled progress display: update at most every 10% or 5 seconds,
    # so Telegram isn't spammed with edits.
    state = {"percent": -10, "at": 0.0}

    def update(done, total):
        percent = int(done * 100 / total) if total else 0
        now = time.monotonic()
        if percent < state["percent"] + 10 and now - state["at"] < 5:
            return
        state["percent"] = percent
        state["at"] = now
        try:
            bot.edit_message_text(f"جارٍ التحميل... {percent}%", chat_id, message_id)
        except Exception:
            pass

    return update


def _x_clean_title(title):
    t = (title or "").strip()
    if "|" in t:
        t = t.rsplit("|", 1)[-1].strip()
    for junk in (" - Short Video Community", " on Threads", " on Likee"):
        t = t.replace(junk, "")
    t = t.strip()
    if len(t) > 80:
        t = t[:80].rsplit(" ", 1)[0].strip()
    return t


def _deliver_dl_files(message, files, url=None, title=None, limit=None):
    # Send downloaded files (videos as video, the rest as documents),
    # biggest first, at most MAX_DL_FILES (archive extraction may
    # raise it to 10); oversize videos are re-encoded at the same
    # resolution by send_file. Returns how many were sent. Deletes
    # every file afterwards so the server disk never fills up. The
    # file_id cache only applies when exactly one file was produced
    # (a carousel keeps every file). Oversize-v2 notes (compressed/
    # extracted/skipped) are delivered after the files.
    sent = 0
    existing = [p for p in files if p and os.path.exists(p)]
    existing.sort(key=lambda p: os.path.getsize(p), reverse=True)
    cache_url = url if len(existing) == 1 else None
    _limit = MAX_DL_FILES if limit is None else limit
    _t_deliver0 = time.monotonic()
    try:
        for path in existing[:_limit]:
            _t_send0 = time.monotonic()
            try:
                send_file(message.chat.id, path, _x_clean_title(title) or os.path.splitext(os.path.basename(path))[0], cache_url)
                sent += 1
                print(f"[timing] deliver {os.path.basename(path)} "
                      f"({os.path.getsize(path) // 1048576}MB) send="
                      f"{time.monotonic() - _t_send0:.1f}s",
                      flush=True)
            except Exception:
                bot.reply_to(message, f"تعذر إرسال {os.path.basename(path)} (الحد الحالي حوالي {_x_cap_mb()}MB)")
        print(f"[timing] deliver total sent={sent} in "
              f"{time.monotonic() - _t_deliver0:.1f}s url={url}",
              flush=True)
        if len(existing) > _limit:
            bot.reply_to(message, f"اتبعت أول {_limit} ملفات من {len(existing)}.")
        _note = _x_fh_note_pop(url)
        if _note:
            try:
                bot.reply_to(message, _note)
            except Exception:
                pass
    finally:
        for path in existing:
            try:
                os.remove(path)
            except OSError:
                pass
    if sent:
        _x_react_delivered(message)
    return sent


@bot.message_handler(commands=["dl", "dlc"])
def handle_dl(message):
    _x_react_begin(message)
    try:
        _handle_dl_inner(message)
    finally:
        _x_react_end(message)


def _handle_dl_inner(message):
    if _gate_blocks(message):
        return
    if not _UNIVERSAL_DL:
        bot.reply_to(message, "التحميل المتقدم مش متاح دلوقتي.")
        return
    text = message.text or ""
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "الاستخدام: /dl <رابط>")
        return
    url = parts[1].strip()
    with_cookies = parts[0].lower().endswith("dlc")
    if with_cookies and not _is_admin(message.chat.id):
        # Cookie fallback is admin-only (audit 2026-12-05: any
        # user could trigger نور's vault cookies via /dlc).
        with_cookies = False
        bot.reply_to(message, "وضع الكوكيز مش متاح، هحمل عادي.")
    # Same normalisations as the main handler.
    if "music.youtube.com" in url:
        url = url.replace("music.youtube.com", "www.youtube.com", 1)
    backend = classify_url(url) if classify_url else "media"
    if backend == "torrent" and not _torrent_enabled():
        bot.reply_to(message, "التورنت متوقف على السيرفر ده حالياً.")
        return
    is_instagram = "instagram.com" in url
    is_youtube = "youtube.com" in url or "youtu.be" in url
    notice = bot.reply_to(message, "جارٍ التحميل... ⏳")
    # A private output dir per call, so a failed /dl never leaves files
    # behind and never touches another download in progress.
    dl_dir = os.path.join(DOWNLOAD_DIR, f"dl-{message.chat.id}-{int(time.time())}")
    os.makedirs(dl_dir, exist_ok=True)
    _dl_register_active(dl_dir)
    if not _x_admit(120 * 1024 * 1024, tag="dl"):
        _dl_unregister_active(dl_dir)
        shutil.rmtree(dl_dir, ignore_errors=True)
        if is_instagram:
            _x_ig_schedule_retry(message.chat.id, url,
                                 notice_id=notice.message_id)
            bot.edit_message_text(
                "مساحة السيرفر ممتلئة مؤقتًا ⏳ بنضّف دلوقتي "
                "وبعيد المحاولة تلقائيًا، وببعتلك الملف أول "
                "ما ينجح.",
                message.chat.id, notice.message_id)
        elif _x_disk_retry_later(message, url):
            bot.edit_message_text(
                "مساحة السيرفر ممتلئة مؤقتًا ⏳ بنضّف دلوقتي "
                "وبعيد المحاولة تلقائيًا، وببعتلك الملف أول "
                "ما ينجح.",
                message.chat.id, notice.message_id)
        else:
            bot.edit_message_text(
                "مساحة السيرفر ممتلئة مؤقتًا. جرب بعد شوية.",
                message.chat.id, notice.message_id)
        return
    try:
        files = None
        # Retry transient errors once (not for torrents: restarting a
        # torrent download from scratch is not a retry).
        attempts = 1 if backend == "torrent" else 2
        for _a in range(attempts):
            try:
                def _produce_dl():
                    _r = download_any(
                        url,
                        vault=_vault,
                        output_dir=dl_dir,
                        allow_cookie_fallback=with_cookies,
                        progress=_dl_progress_editor(
                            message.chat.id, notice.message_id),
                    )
                    return _r.files, _r
                def _queued_note():
                    try:
                        bot.edit_message_text(
                            "فيه ضغط دلوقتي، دورك قريب ⏳",
                            message.chat.id, notice.message_id)
                    except Exception:
                        pass
                files, _result = _JOBMGR.submit(
                    f"dl:{url}:{backend}", message.from_user.id, False,
                    _produce_dl, on_queued=_queued_note)
                break
            except Exception as e:
                if _a < attempts - 1 and _is_transient_error(e):
                    time.sleep(5)
                    continue
                raise
        if not files:
            raise RuntimeError("no files were downloaded")
        sent = _deliver_dl_files(message, files, url)
        if sent:
            if is_instagram:
                _x_ig_mark_delivered(message.chat.id, url)
            bot.edit_message_text(f"تم ✅ ({backend})", message.chat.id, notice.message_id)
        elif is_instagram:
            _x_ig_schedule_retry(message.chat.id, url,
                                 notice_id=notice.message_id)
            bot.edit_message_text(
                "إنستجرام حاجب المحاولة دلوقتي ⏳ بعيد المحاولة "
                "وببعتلك الملف أول ما ينجح.",
                message.chat.id, notice.message_id)
        else:
            bot.edit_message_text("معرفتش أحمل الفيديو ده، جرب لينك تاني.", message.chat.id, notice.message_id)
    except Exception as e:
        print(f"[dl] failed: {url} -> {e}", flush=True)
        # Second tool for media, same as the main handler.
        if backend == "media" and not is_instagram:
            gdl = _download_with_gallery_dl(url)
            if gdl:
                filename, title = gdl
                try:
                    if os.path.getsize(filename) > _x_send_cap() and not _x_local_active():
                        bot.reply_to(message, "الفيديو كبير أكتر من 50 ميجا، والتيليجرام مش هيقبله.")
                        return
                    send_file(message.chat.id, filename, title, url)
                    _x_react_delivered(message)
                    bot.edit_message_text("تم ✅", message.chat.id, notice.message_id)
                    return
                except Exception:
                    pass
                finally:
                    try:
                        os.remove(filename)
                    except OSError:
                        pass
        if is_youtube and _is_cookie_failure(e):
            _notify_admin("⚠️ تنبيه: تحميل اليوتيوب فشل على FadeHost (يوتيوب حاجب آي بي السيرفر).")
        if is_instagram:
            _x_ig_schedule_retry(message.chat.id, url,
                                 notice_id=notice.message_id)
            bot.edit_message_text(
                "إنستجرام حاجب المحاولة دلوقتي ⏳ بعيد المحاولة "
                "وببعتلك الملف أول ما ينجح.",
                message.chat.id, notice.message_id)
        elif _x_is_disk_full_error(e) and \
                _x_disk_retry_later(message, url):
            bot.edit_message_text(
                "مساحة السيرفر ممتلئة مؤقتًا ⏳ بنضّف دلوقتي "
                "وبعيد المحاولة تلقائيًا، وببعتلك الملف أول "
                "ما ينجح.",
                message.chat.id, notice.message_id)
        elif _x_is_disk_full_error(e):
            bot.edit_message_text(
                "مساحة السيرفر ممتلئة مؤقتًا. جرب بعد شوية.",
                message.chat.id, notice.message_id)
        else:
            bot.edit_message_text("معرفتش أحمل الفيديو ده، جرب لينك تاني.", message.chat.id, notice.message_id)
    finally:
        shutil.rmtree(dl_dir, ignore_errors=True)
        _dl_unregister_active(dl_dir)


@bot.message_handler(commands=["cookies"])
def list_cookies(message):
    if not _is_admin(message.chat.id) or not _UNIVERSAL_DL or _vault is None:
        return
    rows = _vault.summary()
    if not rows:
        bot.reply_to(message, "لا توجد كوكيز مخزنة")
        return
    lines = []
    for row in rows:
        state = "معطل" if row["disabled"] else "فعال"
        lines.append(f"{row['name']} - {state} - فشل={row['failures']}")
    bot.reply_to(message, "\n".join(lines))


@bot.message_handler(commands=["addcookie"])
def ask_cookie_file(message):
    if not _is_admin(message.chat.id) or not _UNIVERSAL_DL or _vault is None:
        return
    parts = message.text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "الاستخدام: /addcookie <name> ثم أرسل ملف cookies.txt")
        return
    name = parts[1].strip()
    prompt = bot.reply_to(message, f"أرسل ملف cookies.txt للحساب: {name}")
    bot.register_next_step_handler(prompt, lambda msg: _save_cookie_file(msg, name))


def _save_cookie_file(message, name):
    if message.document is None:
        bot.reply_to(message, "لم أستلم ملفاً")
        return
    try:
        raw = _x_fetch_tg_file_bytes(message.document.file_path).decode("utf-8")
        _vault.add(name, raw, replace=True)
        bot.reply_to(message, f"تم حفظ الكوكيز باسم {name} ✅")
    except Exception as exc:
        print(f"[addcookie] failed: {exc}", flush=True)
        bot.reply_to(message, "فشل الحفظ: تأكد إن الملف cookies.txt صحيح.")


@bot.message_handler(commands=["yt"])
def handle_yt(message):
    # Cookie-free YouTube download (yt-dlp with visionos/android_vr
    # clients, separate bv+ba streams merged with ffmpeg). Open to
    # everyone, like /dl.
    if _gate_blocks(message):
        return
    if not _YT_COOKIEFREE:
        bot.reply_to(message, "التحميل بدون كوكيز مش متاح دلوقتي.")
        return
    text = message.text or ""
    parts = text.split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "الاستخدام: /yt <رابط يوتيوب>")
        return
    url = parts[1].strip()
    if "music.youtube.com" in url:
        url = url.replace("music.youtube.com", "www.youtube.com", 1)
    if "youtube.com" not in url and "youtu.be" not in url:
        bot.reply_to(message, "الأمر ده لليوتيوب بس. ابعت لينك يوتيوب.")
        return
    notice = bot.reply_to(message, "جارٍ تحميل يوتيوب بدون كوكيز... ⏳")
    yt_dir = os.path.join(DOWNLOAD_DIR, f"dl-yt-{message.chat.id}-{int(time.time())}")
    os.makedirs(yt_dir, exist_ok=True)
    _dl_register_active(yt_dir)
    try:
        def _queued_note():
            try:
                bot.edit_message_text(
                    "فيه ضغط دلوقتي، دورك قريب ⏳",
                    message.chat.id, notice.message_id)
            except Exception:
                pass
        files, _t = _yt_download_chosen(
            url, "v", user_id=message.from_user.id,
            on_queued=_queued_note)
        # Move waiter files into yt_dir scope for uniform cleanup:
        # _deliver_dl_files deletes them after sending either way.
        sent = _deliver_dl_files(message, files, url)
        if sent:
            bot.edit_message_text("تم ✅ (بدون كوكيز)", message.chat.id, notice.message_id)
        else:
            bot.edit_message_text("معرفتش أحمل الفيديو ده، جرب لينك تاني.", message.chat.id, notice.message_id)
    except Exception as e:
        print(f"[yt] failed: {url} -> {e}", flush=True)
        bot.edit_message_text("معرفتش أحمل الفيديو ده، جرب لينك تاني.", message.chat.id, notice.message_id)
    finally:
        shutil.rmtree(yt_dir, ignore_errors=True)
        _dl_unregister_active(yt_dir)


# ---- YouTube format-choice card (ADDITIVE, 2026-11-30) ----
# YouTube links only: show title / artist / duration / thumbnail with
# format buttons (video / audio M4A / voice note) instead of downloading
# immediately. Everything else keeps the old direct-download flow, and
# if any step here fails the handler falls through to that old flow.
# The video button reuses the exact old download path (cookiefree, then
# _download_with_ytdlp, then send_file); audio/voice are new.
_YT_PENDING = {}  # token -> {"url": ..., "info": {...}}
# Speed (2026-12-05): full info dicts from the card probe, reused by
# the download so a ≤60s video is extracted ONCE, not twice (probe
# then download re-extracted the same player response). TTL 180s.
_YT_INFO_CACHE = {}  # url -> (monotonic_ts, full_info)


def _yt_info_cached(url):
    hit = _YT_INFO_CACHE.get(url)
    if hit and time.monotonic() - hit[0] < 180:
        return hit[1]
    return None

def _fmt_duration(seconds):
    try:
        seconds = int(seconds)
    except (TypeError, ValueError):
        return "—"
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"

def _yt_trim_info(info):
    artist = ""
    if isinstance(info.get("artists"), list) and info["artists"]:
        artist = ", ".join(a for a in info["artists"] if a)
    artist = artist or info.get("artist") or info.get("uploader") or info.get("channel") or ""
    return {
        "title": info.get("title") or "YouTube",
        "artist": artist,
        # Guards (Quran detector) read uploader/channel too —
        # keep them explicit instead of only folded into artist.
        "uploader": info.get("uploader") or info.get("channel") or "",
        "channel": info.get("channel") or info.get("uploader") or "",
        "duration": info.get("duration"),
        "width": info.get("width"),
        "height": info.get("height"),
        "thumbnail": info.get("thumbnail"),
        "categories": info.get("categories") or [],
        # Music metadata yt-dlp extracts from the player response /
        # description ("Provided to YouTube by ..."): a second song signal
        # for videos whose category is missing.
        "artists": info.get("artists") or [],
        "album": info.get("album"),
        "track": info.get("track"),
    }


def _yt_est_pair_bytes(info):
    """Estimated bytes of the ≤720p video+audio pair from a full
    yt-dlp info dict (filesize, else tbr×duration). 0 = unknown."""
    try:
        dur = float(info.get("duration") or 0)
        best_v = 0
        best_a = 0
        for f in info.get("formats") or []:
            size = f.get("filesize") or f.get("filesize_approx") or 0
            if not size and dur:
                tbr = f.get("tbr") or f.get("vbr") or f.get("abr") or 0
                size = int(tbr * 1000 / 8 * dur) if tbr else 0
            if not size:
                continue
            if f.get("vcodec") not in (None, "none"):
                h = f.get("height") or 0
                if h and h <= 720:
                    best_v = max(best_v, size)
            elif f.get("acodec") not in (None, "none"):
                best_a = max(best_a, size)
        return best_v + best_a
    except Exception:
        return 0


def _yt_info(url):
    """Metadata only (no download): title / artist / duration / thumbnail.
    The watch page is NOT fetched (player_skip webpage): fetching it made
    the check very slow and the genre still came back empty. The tv
    client is tried first (it is proven to work from this host and its
    player response carries the microformat category), android_vr is the
    fallback. One slow page fetch is gone, so the check is fast again."""
    _cached = _yt_info_cached(url)
    if _cached is not None:
        return _yt_trim_info(_cached)
    _t0 = time.monotonic()
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noplaylist": True,
        "socket_timeout": 8,
        "retries": 0,
        "extractor_retries": 1,
        "nocheckcertificate": True,
        "extractor_args": {
            "youtube": {
                "player_client": ["tv", "android_vr"],
                "player_skip": ["webpage"],
                "fetch_pot": ["never"],
            }
        },
    }
    if _FFMPEG_LOCATION:
        opts["ffmpeg_location"] = _FFMPEG_LOCATION
    _warp_proxy = _ensure_warp() if _ensure_warp else None
    if _warp_proxy:
        opts["proxy"] = _warp_proxy
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(url, download=False)
    print(f"[yt-card] info took {time.monotonic() - _t0:.1f}s "
          f"duration={info.get('duration') if info else None} "
          f"categories={info.get('categories') if info else None} "
          f"artists={info.get('artists') if info else None} "
          f"album={info.get('album') if info else None} "
          f"track={info.get('track') if info else None} url={url}", flush=True)
    if not info:
        return None
    _YT_INFO_CACHE[url] = (time.monotonic(), info)
    if len(_YT_INFO_CACHE) > 20:
        _YT_INFO_CACHE.pop(next(iter(_YT_INFO_CACHE)))
    return _yt_trim_info(info)

def _yt_card_caption(info, stage):
    # stage: 0 = choose format, 1 = downloading, 2 = sending, 3 = done
    # Card design: title + artist • duration, and a single status line
    # while working (no 3-line checklist). The bot username header is
    # added above by the send wrapper.
    lines = [_media_caption(info["title"], info["artist"], info["duration"])]
    if stage == 1:
        lines.append("")
        lines.append("⬇️ جاري التحميل...")
    elif stage == 2:
        lines.append("")
        lines.append("📤 جاري الإرسال...")
    elif stage == 3:
        lines.append("")
        lines.append("تم ✅")
    return "\n".join(lines)

def _yt_keyboard(token):
    kb = telebot.types.InlineKeyboardMarkup(row_width=3)
    kb.add(
        telebot.types.InlineKeyboardButton("📹 فيديو · Video", callback_data=f"ytf:v:{token}"),
        telebot.types.InlineKeyboardButton("🎧 صوتي · Audio", callback_data=f"ytf:a:{token}"),
        telebot.types.InlineKeyboardButton("🎙 بصمة · Voice", callback_data=f"ytf:s:{token}"),
    )
    return kb

def _show_youtube_card(message, url, is_music_host=False, notice=None):
    """Show the format-choice card for music/songs only. True if shown,
    False to fall through to the old direct-download flow.
    The card replaces the status message (notice) when shown."""
    # Speed (2026-12-05): Shorts skip the card probe ENTIRELY — the
    # info fetch used to run first and only then check /shorts/, so
    # every Short paid a full extraction before downloading started.
    if "/shorts/" in url:
        return False
    try:
        info = _yt_info(url)
        if not info:
            return False
        # What marks a song: YouTube does not tell the bot which videos
        # are songs — the category is empty from these clients and the
        # music metadata is missing for channel uploads. The reliable
        # separator is duration: a song is minutes long, a Shorts is
        # 60 seconds or less. So the card shows for any YouTube video
        # longer than a minute (that is every song), plus any video with
        # music signals, plus any music.youtube.com link.
        duration = info.get("duration") or 0
        _is_song = (
            is_music_host
            or "Music" in (info.get("categories") or [])
            or bool(info.get("artists"))
            or bool(info.get("album"))
            or bool(info.get("track"))
            or duration > 60
        )
        if not _is_song:
            return False
        token = secrets.token_hex(4)
        if len(_YT_PENDING) >= 100:
            _YT_PENDING.pop(next(iter(_YT_PENDING)))
        _YT_PENDING[token] = {"url": url, "info": info}
        caption = _yt_card_caption(info, 0)
        kb = _yt_keyboard(token)
        try:
            if info["thumbnail"]:
                bot.send_photo(message.chat.id, info["thumbnail"], caption=caption, reply_markup=kb)
            else:
                raise ValueError("no thumbnail")
        except Exception:
            bot.send_message(message.chat.id, caption, reply_markup=kb)
        if notice is not None:
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
        return True
    except Exception as e:
        print(f"[yt-card] failed, falling back to direct download: {e}", flush=True)
        return False

def _yt_edit_card(chat_id, message_id, info, stage, kb=None):
    markup = kb if kb is not None else telebot.types.InlineKeyboardMarkup()
    try:
        bot.edit_message_caption(_yt_card_caption(info, stage), chat_id, message_id, reply_markup=markup)
    except Exception:
        try:
            bot.edit_message_text(_yt_card_caption(info, stage), chat_id, message_id, reply_markup=markup)
        except Exception:
            pass

def _yt_card_error(chat_id, message_id, info):
    text = "❌ معرفتش أحمل الفيديو ده، جرب لينك تاني."
    try:
        bot.edit_message_caption(text, chat_id, message_id)
    except Exception:
        try:
            bot.edit_message_text(text, chat_id, message_id)
        except Exception:
            try:
                bot.send_message(chat_id, text)
            except Exception:
                pass


# Fallback routes, live-verified 2026-12-05 against CcvpJ6gC220:
# - Invidious API (yt.chocolatemoo53.com): WORKS — adaptive formats
#   incl. 720p (itag247 webm 203MB + itag251 opus 83MB); stream URLs
#   download both direct and via the instance's local proxy.
# - Invidious latest_version: nerdvpn now serves a gandalf bot-check
#   HTML page (HTTP 200, text/html) — kept as a later route with
#   explicit HTML rejection; nadeko 500, darkness 500,
#   reallyaweso.me 502, artemislena dead, tiekoetter 403/400.
# - Piped: every public instance probed failed (403/410/500/dead).
# - Cobalt: meowing.de + cobalt.tools now require JWT
#   (error.api.auth.jwt.missing); other instances dead/timeout.
#   Kept as a cheap last route in case auth requirements change.
# Invidious instances raced per request (fastest 200 wins; circuit
# breakers skip dead ones). Verified 2026-12-05: only
# yt.chocolatemoo53.com serves the API anonymously (others 401/403
# from this egress); the pool stays for egress variance.
_X_INVIDIOUS_API = ("yt.chocolatemoo53.com", "inv.nadeko.net",
                    "invidious.tiekoetter.com")
_X_INVIDIOUS_LATEST = ("invidious.nerdvpn.de",)
_X_COBALT = ("cobalt-api.meowing.de", "api.cobalt.tools")
# Speed first (نور): the fallback route-start deadline is short;
# a streaming merge that is actively progressing may run past it
# (stall/hard caps inside _ffmpeg_stream_merge govern). Total
# failure budget across cookiefree + fallback stays <=180s.
_X_FALLBACK_BUDGET_S = 120
# Merge strategy order, set from measured local speeds (round-3
# live test, CcvpJ6gC220 272MB pair, 2026-12-05): streaming merge
# on direct googlevideo URLs crawled at 0.04-0.07MB/s (aborted at
# 45s by the throughput floor); parallel ranges via instance proxy
# ran 5.4MB/s. True = parallel-range download+merge first when the
# disk allows its 2x peak; streaming merge (peak = output)
# otherwise, with proxy retry on slow routes.
_X_RANGES_FIRST = True


def _is_enospc_text(exc):
    if isinstance(exc, OSError) and getattr(exc, "errno", None) == 28:
        return True
    s = str(exc).lower()
    return "no space left" in s or "enospc" in s or "critically low" in s


def _x_stream_download(url, dest, headers, *, max_bytes, deadline, tag,
                       allow_slow=False):
    """Stream url to dest (never whole-file in RAM). When the server
    honors Range requests, downloads 8MB ranges with 8 parallel
    connections (single connections are often throttled; parallel
    ranges are the speed lever). Aborts past max_bytes or deadline,
    or when the route projects >90s after a 20s grace period (the
    caller then retries via the instance proxy; allow_slow=True on
    that last-resort retry disables the projection abort so a slow
    but working route can still finish); deletes partials on
    failure. Returns bytes or 0."""
    import requests as _rq
    part = dest + ".part"
    t0 = time.monotonic()
    _dl_register_active(dest)
    _dl_register_active(part)

    def _fail(msg):
        print(f"[ytfall] {tag}: {msg}", flush=True)
        try:
            os.remove(part)
        except OSError:
            pass
        return 0

    try:
        # Probe: content type + range support + total size.
        with _rq.get(url, headers={**headers, "Range": "bytes=0-0"},
                     timeout=(15, 30), stream=True, allow_redirects=True) as r:
            ct = (r.headers.get("content-type") or "")[:40]
            if r.status_code not in (200, 206):
                return _fail(f"http {r.status_code} ct={ct}")
            if "text/html" in ct:
                return _fail(f"bot-check HTML page (http {r.status_code}), not media")
            total = 0
            cr = r.headers.get("content-range") or ""
            m = re.search(r"/(\d+)$", cr)
            if m:
                total = int(m.group(1))
            elif r.headers.get("content-length"):
                total = int(r.headers["content-length"])
            ranged = r.status_code == 206 and total > 0
            final_url = r.url
        if total and total > max_bytes:
            return _fail(f"size {total // (1024 * 1024)}MB exceeds disk-safe "
                         f"max {max_bytes // (1024 * 1024)}MB")
        if ranged and total > 8 * 1024 * 1024:
            # Parallel ranged download into a preallocated file.
            # 8 connections: single googlevideo connections throttle
            # hard (measured 0.04-0.8MB/s direct vs 5.4MB/s via
            # instance proxy, 2026-12-05); parallelism + the
            # projection abort below keep us on the fast route.
            from concurrent.futures import ThreadPoolExecutor as _TPE
            chunk = 8 * 1024 * 1024
            ranges = [(s, min(s + chunk - 1, total - 1))
                      for s in range(0, total, chunk)]
            with open(part, "wb") as f:
                f.truncate(total)
            done = [0]
            lock = threading.Lock()
            _abort = threading.Event()

            def _one(rng):
                s, e = rng
                # One retry per range: a single flaky range must not
                # sink a 200MB download (googlevideo range quirks).
                for _attempt in (1, 2):
                    if _abort.is_set():
                        raise IOError("route aborted (too slow)")
                    if time.monotonic() > deadline:
                        raise IOError("route deadline")
                    got = 0
                    try:
                        with _rq.get(final_url,
                                     headers={**headers, "Range": f"bytes={s}-{e}"},
                                     timeout=(15, 60), stream=True) as rr:
                            if rr.status_code not in (200, 206):
                                raise IOError(f"http {rr.status_code}")
                            # Write incrementally (no whole-range RAM
                            # buffer: Botkeep RAM is 512MB).
                            with lock:
                                f = open(part, "r+b")
                            try:
                                f.seek(s)
                                for c in rr.iter_content(chunk_size=256 * 1024):
                                    if not c:
                                        continue
                                    f.write(c)
                                    got += len(c)
                            finally:
                                f.close()
                        if got != e - s + 1:
                            raise IOError(f"range {s}-{e} got {got}B")
                        break
                    except Exception:
                        if _attempt == 2:
                            raise
                        time.sleep(1)
                with lock:
                    done[0] += got
                    # Throughput projection abort (speed bar: 272MB
                    # in <=180s end-to-end): if this route projects
                    # >75s for the stream after a 15s grace period,
                    # bail so the caller retries via the instance
                    # proxy instead of riding a throttled route.
                    _el = time.monotonic() - t0
                    if not allow_slow and _el > 20 and done[0] > 0 \
                            and done[0] < total:
                        _proj = total / (done[0] / _el)
                        if _proj > 90:
                            _abort.set()
                            raise IOError(
                                f"too slow: projected {_proj:.0f}s "
                                f"({done[0] / _el / 1048576:.2f}MB/s)")

            with _TPE(max_workers=8) as ex:
                list(ex.map(_one, ranges))
            if done[0] != total:
                return _fail(f"incomplete: {done[0]}/{total}B")
        else:
            done = 0
            with _rq.get(final_url, headers=headers, timeout=(15, 60),
                         stream=True, allow_redirects=True) as r:
                if r.status_code not in (200, 206):
                    return _fail(f"http {r.status_code}")
                with open(part, "wb") as f:
                    for c in r.iter_content(chunk_size=1024 * 1024):
                        if not c:
                            continue
                        done += len(c)
                        if done > max_bytes:
                            return _fail("exceeds disk-safe max, aborting")
                        if time.monotonic() > deadline:
                            return _fail(f"route deadline hit at "
                                         f"{done // (1024 * 1024)}MB")
                        f.write(c)
            total = done
        os.replace(part, dest)
        dt = max(time.monotonic() - t0, 0.1)
        print(f"[ytfall] {tag}: ok {total // (1024 * 1024)}MB in {dt:.0f}s "
              f"({total / dt / 1048576:.1f}MB/s)", flush=True)
        return total
    except Exception as e:
        if _is_enospc_text(e) and _dl_recover_enospc is not None:
            _dl_recover_enospc(os.path.dirname(dest) or DOWNLOAD_DIR)
        return _fail(f"failed {type(e).__name__}: {str(e)[:140]}")
    finally:
        _dl_unregister_active(dest)
        _dl_unregister_active(part)


def _x_invidious_proxy_url(instance, media_url):
    """Rewrite a googlevideo URL through the instance's local proxy
    (used when the direct URL 403s from this egress)."""
    from urllib.parse import urlparse, parse_qs, urlencode
    p = urlparse(media_url)
    qs = parse_qs(p.query)
    qs["host"] = [p.hostname]
    return f"https://{instance}/videoplayback?" + urlencode(qs, doseq=True)


def _x_fallback_invidious_api(vid, expect_dur, deadline):
    """Route 1: Invidious API adaptive formats (720p-capable).
    Merge by STREAMING (ffmpeg reads the URLs, writes only the
    output — peak = output size, not the 2x download-then-merge
    peak). Pair selection uses the streaming requirement
    (pair + 30MB <= free; round 4 — no stacked 200MB safety);
    download-then-merge with parallel ranges is the alternative
    when free space allows its 2x peak (2x pair + 30MB). Sizes
    fall back to bitrate x duration when clen is absent, and an
    unsized pair runs guarded (mid-download free-space abort).
    ENOSPC triggers recovery + one retry before any verdict."""
    import requests as _rq
    _ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}
    out = os.path.join(DOWNLOAD_DIR, f"fb_{vid}.mp4")
    # Instance race (speed bar): probe all breaker-allowed instances
    # in parallel, fastest successful API response first. Round 4:
    # 15s timeout + one retry (chocolatemoo53 ReadTimeout from
    # Botkeep egress killed the whole fallback in 12.3s), and a
    # WARP-egress retry — a different source IP often passes
    # instance bot-checks that block the direct egress.
    def _probe_once(host, proxies=None):
        r = _rq.get(f"https://{host}/api/v1/videos/{vid}",
                    headers=_ua, timeout=15, proxies=proxies)
        if r.status_code == 200:
            return r.json()
        raise RuntimeError(f"http {r.status_code}")

    def _probe_instance(host):
        _t = time.monotonic()
        _err = ""
        for _attempt, _proxies in (
                (1, None), (2, None),
                (3, {"http": "socks5h://127.0.0.1:1080",
                     "https": "socks5h://127.0.0.1:1080"})):
            try:
                data = _probe_once(host, _proxies)
                if _attempt > 1:
                    print(f"[ytfall] inv-api {host}: probe ok on "
                          f"attempt {_attempt}"
                          f"{' via WARP' if _proxies else ''} "
                          f"({time.monotonic() - _t:.1f}s)", flush=True)
                return (time.monotonic() - _t, host, data)
            except Exception as e:
                _err = f"{type(e).__name__}: {str(e)[:80]}"
                if _proxies and "socks" in _err.lower():
                    break  # WARP down / no PySocks: stop retrying
        print(f"[ytfall] inv-api {host}: probe failed {_err} "
              f"({time.monotonic() - _t:.1f}s)", flush=True)
        return None

    _hosts = [h for h in _X_INVIDIOUS_API
              if _dl_breaker_allow(f"inv-api:{h}")]
    _probed = []
    if _hosts:
        from concurrent.futures import ThreadPoolExecutor as _TPE
        with _TPE(max_workers=len(_hosts)) as _ex:
            for _res in _ex.map(_probe_instance, _hosts):
                if _res is not None:
                    _probed.append(_res)
    _probed.sort(key=lambda x: x[0])
    if _probed:
        print("[ytfall] inv-api race: " + ", ".join(
            f"{h}={t:.1f}s" for t, h, _d in _probed), flush=True)
    for _probe_s, host, data in _probed:
        if time.monotonic() > deadline:
            break
        _t_route = time.monotonic()
        fmts = data.get("adaptiveFormats") or []

        def _fmt_height(f):
            # Companion adaptiveFormats carry no "height" key; the
            # height lives in qualityLabel ("720p") / size ("1280x720").
            try:
                if f.get("height"):
                    return int(f["height"])
                q = str(f.get("qualityLabel") or "")
                m = re.match(r"(\d+)p", q)
                if m:
                    return int(m.group(1))
                s = str(f.get("size") or "")
                m = re.search(r"x(\d+)$", s)
                return int(m.group(1)) if m else 0
            except Exception:
                return 0

        videos = [f for f in fmts if str(f.get("type", "")).startswith("video")
                  and 0 < _fmt_height(f) <= 720 and f.get("url")]
        audios = [f for f in fmts if str(f.get("type", "")).startswith("audio")
                  and f.get("url")]
        if not videos or not audios:
            print(f"[ytfall] inv-api {host}: no adaptive formats", flush=True)
            continue
        # Prefer highest height <=720, then smallest size (webm/vp9
        # pairs are far smaller than mp4/avc at 720p). Sizes fall
        # back to bitrate x duration when clen is absent (round 4).
        _dur_s = int(data.get("lengthSeconds") or expect_dur or 0)

        def _fmt_len(f):
            clen = int(f.get("clen") or 0)
            if clen:
                return clen
            try:
                br = float(f.get("bitrate") or 0)
            except (TypeError, ValueError):
                br = 0
            return int(br * _dur_s / 8 * 1.05) if br and _dur_s else 0

        videos.sort(key=lambda f: (-_fmt_height(f),
                                   _fmt_len(f) or 10**15))
        # Prefer medium-quality audio; smallest only as fallback.
        audios.sort(key=lambda f: (0 if "MEDIUM" in str(f.get("audioQuality") or "")
                                   else 1,
                                   _fmt_len(f) or 10**15))
        free = _x_free_disk()
        chosen = None

        def _pick_pair_fit(free_now):
            """Streaming requirement: pair + 30MB <= free (peak =
            output only). Returns (v, a, pair_bytes) or None."""
            for v in videos:
                vlen = _fmt_len(v)
                for a in audios:
                    alen = _fmt_len(a)
                    if vlen and alen:
                        pair = vlen + alen
                        need = pair + _SEND_MARGIN_BYTES
                        ok = need <= free_now
                        print(f"[disk] fit route=stream pair="
                              f"{pair // 1048576}MB need={need // 1048576}MB "
                              f"free={free_now // 1048576}MB ok={ok}",
                              flush=True)
                        if ok:
                            return v, a, pair
            return None

        _fit = _pick_pair_fit(free)
        if _fit:
            chosen = (_fit[0], _fit[1])
        if not chosen:
            # Never declare "no pair fits" on a possibly-stale free
            # number: janitor + ENOSPC recovery first, re-measure,
            # retry pair selection.
            _x_janitor_cycle()
            if _dl_recover_enospc is not None:
                free = _dl_recover_enospc(DOWNLOAD_DIR)
            else:
                free = _x_free_disk()
            _fit = _pick_pair_fit(free)
            if _fit:
                chosen = (_fit[0], _fit[1])
            if not chosen:
                # Unsized last resort — ONLY when no format carries
                # a size/bitrate at all (a sized pair that failed
                # the fit is known-oversize, not unknown): highest-
                # height pair, guarded streaming attempt (mid-
                # download free-space abort + retry once below).
                _any_sized = any(_fmt_len(f) for f in videos + audios)
                if not _any_sized and free >= 60 * 1024 * 1024:
                    chosen = (videos[0], audios[0])
                    print(f"[disk] fit route=stream pair=unknown "
                          f"need=guarded free={free // 1048576}MB "
                          f"ok=True", flush=True)
                else:
                    smallest = min(_fmt_len(v) or 10**15 for v in videos) + \
                        min(_fmt_len(a) or 10**15 for a in audios)
                    print(f"[ytfall] inv-api {host}: no pair fits free="
                          f"{free // (1024 * 1024)}MB smallest_pair="
                          f"{smallest // (1024 * 1024)}MB", flush=True)
                    continue
        v, a = chosen
        pair_bytes = _fmt_len(v) + _fmt_len(a)
        print(f"[ytfall] inv-api {host}: itag{v.get('itag')} "
              f"{v.get('qualityLabel')} {_fmt_len(v) // (1024 * 1024)}MB + "
              f"itag{a.get('itag')} {_fmt_len(a) // (1024 * 1024)}MB "
              f"free={free // (1024 * 1024)}MB", flush=True)
        maxb = max(0, free - _SEND_MARGIN_BYTES)
        merged = False
        # Strategy order (speed first, disk-guarded): streaming
        # merge peaks at output size (need pair+30MB); parallel-
        # range download+merge peaks at 2x pair (need 2x pair+30MB)
        # and runs only when free allows it. _X_RANGES_FIRST is
        # set from measured local speeds.
        _ranges_ok = free >= 2 * pair_bytes + _SEND_MARGIN_BYTES
        print(f"[disk] fit route=ranges pair={pair_bytes // 1048576}MB "
              f"need={(2 * pair_bytes + _SEND_MARGIN_BYTES) // 1048576}MB "
              f"free={free // 1048576}MB ok={_ranges_ok}", flush=True)
        _need_pipe = _dl_needed_pipe(pair_bytes, _fmt_len(a))
        _pipe_ok = free >= _need_pipe
        print(f"[disk] fit route=pipe pair={pair_bytes // 1048576}MB "
              f"need={_need_pipe // 1048576}MB "
              f"free={free // 1048576}MB ok={_pipe_ok}", flush=True)
        # Order: ranges (proven fastest) -> pipe-ranges (ranges
        # speed at audio+output peak) -> plain stream (single
        # connection, throttled, disk-tight only).
        _strategies = []
        if _X_RANGES_FIRST and _ranges_ok:
            _strategies.append("ranges")
        if _pipe_ok:
            _strategies.append("pipe")
        _strategies.append("stream")
        if not _X_RANGES_FIRST and _ranges_ok:
            _strategies.append("ranges")
        _enospc_retried = [False]
        for _strat in _strategies:
            if _strat == "ranges" and not _ranges_ok:
                continue
            if time.monotonic() > deadline and not merged:
                break
            _t_s = time.monotonic()
            try:
                if _strat == "pipe":
                    if _dl_pipe_merge is None:
                        raise RuntimeError("pipe merge unavailable")
                    _dl_pipe_merge(
                        v["url"], a["url"], out,
                        audio_proxy_url=_x_invidious_proxy_url(host, a["url"]),
                        video_proxy_url=_x_invidious_proxy_url(host, v["url"]),
                        tag=f"inv-api {host} pipe",
                        max_bytes=maxb, directory=DOWNLOAD_DIR,
                        user_agent=_ua["User-Agent"])
                    print(f"[timing] inv-api {host}: pipe-merge "
                          f"total={time.monotonic() - _t_s:.1f}s "
                          f"size={os.path.getsize(out) // (1024 * 1024)}MB",
                          flush=True)
                elif _strat == "stream":
                    if _dl_stream_merge is None:
                        raise RuntimeError("stream merge unavailable")
                    _dl_stream_merge(
                        [v["url"], a["url"]], out, tag=f"inv-api {host} stream",
                        max_bytes=maxb, directory=DOWNLOAD_DIR,
                        user_agent=_ua["User-Agent"])
                else:
                    vpath = os.path.join(DOWNLOAD_DIR, f"fb_{vid}_v.{v.get('container') or 'mp4'}")
                    apath = os.path.join(DOWNLOAD_DIR, f"fb_{vid}_a.{a.get('container') or 'm4a'}")
                    got_v = _x_stream_download(v["url"], vpath, _ua, max_bytes=maxb,
                                               deadline=deadline, tag=f"inv-api {host} video")
                    if not got_v:
                        got_v = _x_stream_download(
                            _x_invidious_proxy_url(host, v["url"]), vpath, _ua,
                            max_bytes=maxb, deadline=deadline, tag=f"inv-api {host} video-proxy", allow_slow=True)
                    got_a = 0
                    if got_v:
                        got_a = _x_stream_download(a["url"], apath, _ua, max_bytes=maxb,
                                                   deadline=deadline, tag=f"inv-api {host} audio")
                        if not got_a:
                            got_a = _x_stream_download(
                                _x_invidious_proxy_url(host, a["url"]), apath, _ua,
                                max_bytes=maxb, deadline=deadline, tag=f"inv-api {host} audio-proxy", allow_slow=True)
                    if not (got_v and got_a):
                        for p in (vpath, apath):
                            try:
                                os.remove(p)
                            except OSError:
                                pass
                        raise RuntimeError("range download incomplete")
                    _dl_s = time.monotonic() - _t_s
                    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
                    try:
                        _t_m = time.monotonic()
                        proc = subprocess.run(
                            [ffmpeg, "-y", "-i", vpath, "-i", apath, "-c", "copy",
                             "-movflags", "+faststart", out],
                            capture_output=True, text=True, errors="replace", timeout=300)
                        if proc.returncode != 0 or not os.path.exists(out):
                            raise RuntimeError(
                                f"merge rc={proc.returncode} {(proc.stderr or '')[-160:]}")
                        print(f"[timing] inv-api {host}: download={_dl_s:.1f}s "
                              f"merge={time.monotonic() - _t_m:.1f}s "
                              f"size={os.path.getsize(out) // (1024 * 1024)}MB",
                              flush=True)
                    finally:
                        for p in (vpath, apath):
                            try:
                                os.remove(p)
                            except OSError:
                                pass
                merged = True
                print(f"[ytfall] inv-api {host}: strategy={_strat} ok "
                      f"elapsed={time.monotonic() - _t_s:.1f}s", flush=True)
                break
            except Exception as e:
                print(f"[ytfall] inv-api {host}: strategy={_strat} "
                      f"elapsed={time.monotonic() - _t_s:.1f}s failed: "
                      f"{str(e)[:160]}", flush=True)
                if _is_enospc_text(e) and _dl_recover_enospc is not None:
                    free = _dl_recover_enospc(DOWNLOAD_DIR)
                    maxb = max(0, free - _SEND_MARGIN_BYTES)
                    _ranges_ok = free >= 2 * pair_bytes + _SEND_MARGIN_BYTES
                    # Mid-download free-space abort: janitor ran in
                    # recovery — retry the stream merge ONCE before
                    # the proxy variant (round 4).
                    if _strat in ("stream", "pipe") and not _enospc_retried[0]:
                        _enospc_retried[0] = True
                        try:
                            _dl_stream_merge(
                                [v["url"], a["url"]], out,
                                tag=f"inv-api {host} stream-retry",
                                max_bytes=maxb, directory=DOWNLOAD_DIR,
                                user_agent=_ua["User-Agent"])
                            merged = True
                            print(f"[ytfall] inv-api {host}: "
                                  f"strategy=stream-retry ok",
                                  flush=True)
                            break
                        except Exception as e3:
                            print(f"[ytfall] inv-api {host}: "
                                  f"stream-retry failed: "
                                  f"{str(e3)[:140]}", flush=True)
                # Streaming via direct URLs failed: one retry via
                # the instance local proxy before giving up.
                if _strat == "stream":
                    try:
                        _dl_stream_merge(
                            [_x_invidious_proxy_url(host, v["url"]),
                             _x_invidious_proxy_url(host, a["url"])],
                            out, tag=f"inv-api {host} stream-proxy",
                            max_bytes=maxb, directory=DOWNLOAD_DIR,
                            user_agent=_ua["User-Agent"])
                        merged = True
                        print(f"[ytfall] inv-api {host}: strategy=stream-proxy ok",
                              flush=True)
                        break
                    except Exception as e2:
                        print(f"[ytfall] inv-api {host}: stream-proxy failed: "
                              f"{str(e2)[:140]}", flush=True)
        if not merged:
            _dl_breaker_fail(f"inv-api:{host}")
            print(f"[ytfall] inv-api {host}: route failed "
                  f"elapsed={time.monotonic() - _t_route:.1f}s", flush=True)
            continue
        dur = _x_probe_duration(out)
        if expect_dur and dur < expect_dur * 0.8:
            print(f"[ytfall] inv-api {host}: duration {dur:.0f}s < 80% of "
                  f"{expect_dur:.0f}s, rejecting", flush=True)
            try:
                os.remove(out)
            except OSError:
                pass
            continue
        print(f"[ytfall] inv-api {host}: DONE {os.path.getsize(out) // (1024 * 1024)}MB "
              f"dur={dur:.0f}s route_elapsed={time.monotonic() - _t_route:.1f}s",
              flush=True)
        _dl_breaker_success(f"inv-api:{host}")
        return out
    return None


def _x_yt_fallback_download(vid, expect_dur=0, budget_s=None):
    """Last-resort YouTube download when yt-dlp is bot-checked.
    Ranked routes (live-verified 2026-12-05): 1) Invidious API
    adaptive <=720p (streaming merge), 2) Invidious latest_version
    itag22 (360p, last-resort quality), 3) Cobalt. Round 3, speed
    first: ONE round, short route-start deadline (default 120s;
    the caller passes the remaining slice of the 180s total failure
    budget), per-route elapsed logged. A progressing streaming
    merge may finish past the deadline (stall/hard caps apply)."""
    import requests as _rq
    _ua = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                         "AppleWebKit/537.36 Chrome/131.0 Safari/537.36"}
    out = os.path.join(DOWNLOAD_DIR, f"fb_{vid}.mp4")
    budget = _X_FALLBACK_BUDGET_S if budget_s is None else max(20, budget_s)
    deadline = time.monotonic() + budget
    _t0 = time.monotonic()
    print(f"[ytfall] start vid={vid} expect_dur={expect_dur} "
          f"free={_x_free_disk() // (1024 * 1024)}MB budget={budget:.0f}s",
          flush=True)
    got = _x_fallback_invidious_api(vid, expect_dur, deadline)
    if got:
        return got
    if time.monotonic() <= deadline:
        maxb = max(0, _x_free_disk() - 20 * 1024 * 1024)
        for host in _X_INVIDIOUS_LATEST:
            if not _dl_breaker_allow(f"inv-latest:{host}"):
                print(f"[ytfall] inv-latest {host}: circuit-open, skipping",
                      flush=True)
                continue
            _t_r = time.monotonic()
            got = _x_stream_download(
                f"https://{host}/latest_version?id={vid}&itag=22&local=true",
                out, _ua, max_bytes=maxb, deadline=deadline,
                tag=f"inv-latest {host} itag22(360p)", allow_slow=True)
            print(f"[ytfall] route=inv-latest {host} "
                  f"elapsed={time.monotonic() - _t_r:.1f}s "
                  f"ok={bool(got)}", flush=True)
            if not got:
                _dl_breaker_fail(f"inv-latest:{host}")
            if got:
                dur = _x_probe_duration(out)
                if expect_dur and dur < expect_dur * 0.8:
                    print(f"[ytfall] inv-latest {host}: duration {dur:.0f}s < 80% "
                          f"of {expect_dur:.0f}s, rejecting", flush=True)
                    try:
                        os.remove(out)
                    except OSError:
                        pass
                    continue
                print(f"[ytfall] inv-latest {host}: DONE (360p last resort)", flush=True)
                _dl_breaker_success(f"inv-latest:{host}")
                return out
        for host in _X_COBALT:
            if time.monotonic() > deadline:
                break
            if not _dl_breaker_allow(f"cobalt:{host}"):
                print(f"[ytfall] cobalt {host}: circuit-open, skipping",
                      flush=True)
                continue
            _t_r = time.monotonic()
            try:
                r = _rq.post(f"https://{host}/",
                             json={"url": f"https://youtu.be/{vid}",
                                   "videoQuality": "720"},
                             headers={**_ua, "Accept": "application/json",
                                      "Content-Type": "application/json"},
                             timeout=15)
                data = r.json()
                link = data.get("url")
                if not link:
                    _dl_breaker_fail(f"cobalt:{host}")
                    err = str((data.get("error") or {}).get("code") or data)[:120]
                    print(f"[ytfall] cobalt {host}: no url ({err}) "
                          f"elapsed={time.monotonic() - _t_r:.1f}s", flush=True)
                    continue
                got = _x_stream_download(link, out, _ua, max_bytes=maxb,
                                         deadline=deadline, tag=f"cobalt {host}", allow_slow=True)
                if got:
                    dur = _x_probe_duration(out)
                    if expect_dur and dur < expect_dur * 0.8:
                        print(f"[ytfall] cobalt {host}: duration {dur:.0f}s < 80% "
                              f"of {expect_dur:.0f}s, rejecting", flush=True)
                        try:
                            os.remove(out)
                        except OSError:
                            pass
                        continue
                    print(f"[ytfall] cobalt {host}: DONE", flush=True)
                    _dl_breaker_success(f"cobalt:{host}")
                    return out
            except Exception as e:
                print(f"[ytfall] cobalt {host}: failed {type(e).__name__}: "
                      f"{str(e)[:120]} elapsed={time.monotonic() - _t_r:.1f}s",
                      flush=True)
    print(f"[ytfall] all routes failed vid={vid} "
          f"elapsed={time.monotonic() - _t0:.1f}s "
          f"free={_x_free_disk() // (1024 * 1024)}MB", flush=True)
    return None


def _yt_download_chosen(url, kind, user_id=0, info=None, on_queued=None):
    """Download a YouTube URL in the chosen format, through the job
    manager (concurrency/fairness/coalescing). Returns (files,
    title); files are waiter-owned hardlinks the caller deletes
    after sending, as before."""
    _vm = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url or "")
    _vid = _vm.group(1) if _vm else (url or "")
    _dur = (info or {}).get("duration") or 0
    if not _dur:
        try:
            _dur = (_yt_info(url) or {}).get("duration") or 0
        except Exception:
            _dur = 0
    _heavy = _x_is_heavy(duration=_dur,
                         est_bytes=int(_dur * 400 * 1024) if _dur else 0)
    # Lane reserve = route requirement estimate. dur*400KB/s
    # overestimates long vp9 videos ~9x (2.7GB for the 6593s
    # acceptance video); cap it at a realistic streaming peak so
    # concurrency accounting stays truthful (round 4).
    _reserve = min(int(_dur * 400 * 1024), 400 * 1024 * 1024) if _dur else None
    return _JOBMGR.submit(
        f"yt:{_vid}:{kind}", user_id, _heavy,
        lambda: _yt_download_chosen_inner(url, kind),
        on_queued=on_queued,
        reserve_bytes=_reserve)


def _yt_download_chosen_inner(url, kind):
    """Download a YouTube URL in the chosen format. Returns (files, title).
    v = video (the old bv+ba path), a/s = audio-only M4A."""
    if kind == "v":
        _t_all = time.monotonic()
        _cf_error = None
        if _YT_COOKIEFREE:
            _v0 = time.monotonic()
            try:
                files = download_youtube_cookiefree(url, output_dir=DOWNLOAD_DIR, pre_info=_yt_info_cached(url))
                if files:
                    print(f"[yt-card] video attempt took {time.monotonic() - _v0:.1f}s", flush=True)
                    return files, os.path.splitext(os.path.basename(files[0]))[0]
            except Exception as e:
                _cf_error = e
                globals()["_X_SUBS_LAST_ERROR"] = f"yt-card: {str(e)[:300]}"
                print(f"[yt-card] cookiefree video failed after {time.monotonic() - _v0:.1f}s: {e}", flush=True)
        # Speed first (round 3): _download_with_ytdlp retries similar
        # clients to the ones cookiefree just exhausted — for large
        # videos and bot-check/ENOSPC failures it only burns the
        # budget (239.9s retest). Skip it and go straight to the
        # Invidious streaming-merge fallback with the remaining
        # slice of the 180s total failure budget.
        _exp = 0
        try:
            _exp = (_yt_info(url) or {}).get("duration") or 0
        except Exception:
            pass
        _cf_s = str(_cf_error or "").lower()
        _skip_ytdlp = (
            _exp >= 1200
            or "sign in to confirm" in _cf_s
            or "403" in _cf_s
            or "no space left" in _cf_s
            or "failing fast" in _cf_s
            or "probe extraction failed" in _cf_s
            or "no streamable pair" in _cf_s
            or time.monotonic() - _t_all > 90
        )
        filename = None
        _info = {}
        if not _skip_ytdlp:
            try:
                filename, _info = _download_with_ytdlp(url, None)
            except Exception:
                filename = None
        else:
            print(f"[yt-card] skipping ytdlp retry (duration={_exp}s, "
                  f"elapsed={time.monotonic() - _t_all:.1f}s); "
                  f"straight to fallback", flush=True)
        if not filename:
            _vm = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url or "")
            _remaining = 180 - (time.monotonic() - _t_all)
            filename = (_x_yt_fallback_download(_vm.group(1), _exp,
                                                budget_s=_remaining)
                        if _vm else None)
            _info = {}
            if not filename:
                raise RuntimeError(f"all YouTube routes failed: {_cf_error}")
        return [filename], (_info or {}).get("title") or os.path.splitext(os.path.basename(filename))[0]
    # Audio (a) and voice (s): one download, not two. The audio-only
    # request used to be tried first (ba[ext=m4a]/ba) and the video
    # fallback second — but the logs proved the audio-only formats
    # simply do not exist for these clients (3 attempts, 2 videos:
    # "Requested format is not available" every time, 9.6s wasted),
    # while the video download works on the first client set (7.5s)
    # and its AAC audio copies out in 0.3s. So the format now falls
    # back to the combined video INSIDE the same download
    # (ba[ext=m4a]/ba/b[height<=720]/b): audio-only when it exists
    # (the fast path), otherwise the <=720p video, from which
    # _yt_to_m4a extracts the audio. The old video fallback below
    # stays as the safety net if this download fails outright.
    # Self-healing: if the health record shows the audio-only format
    # failed to match 3 times in a row, skip it and take the combined
    # video directly — the record, not a guess, decides.
    if _health_fail_streak("yt-audio-only") >= _HEALTH_FAIL_STREAK_ALERT:
        _audio_format = _FORMAT_720_PROG
    else:
        _audio_format = "ba[ext=m4a]/ba/" + _FORMAT_720_PROG
    audio = None
    _a0 = time.monotonic()
    try:
        files = download_youtube_cookiefree(url, output_dir=DOWNLOAD_DIR, format_id=_audio_format, max_attempts=2, pre_info=_yt_info_cached(url))
        if files and os.path.exists(files[0]):
            audio = files[0]
            _audio_only = _is_audio_only_file(audio)
            _health_record("yt-audio-only", _audio_only, time.monotonic() - _a0,
                           "audio-only" if _audio_only else "combined")
            print(f"[yt-card] audio attempt took {time.monotonic() - _a0:.1f}s", flush=True)
    except Exception as e:
        if _audio_format.startswith("ba"):
            _health_record("yt-audio-only", False, time.monotonic() - _a0, str(e)[:80])
        print(f"[yt-card] cookiefree audio failed after {time.monotonic() - _a0:.1f}s: {e}", flush=True)
    if audio is None:
        video = None
        if _YT_COOKIEFREE:
            _v0 = time.monotonic()
            try:
                files = download_youtube_cookiefree(url, output_dir=DOWNLOAD_DIR, pre_info=_yt_info_cached(url))
                if files and os.path.exists(files[0]):
                    video = files[0]
                    print(f"[yt-card] video fallback took {time.monotonic() - _v0:.1f}s", flush=True)
            except Exception as e:
                print(f"[yt-card] cookiefree video-for-audio failed after {time.monotonic() - _v0:.1f}s: {e}", flush=True)
        if video is None:
            video, _info = _download_with_ytdlp(url, None)
        if not video or not os.path.exists(video):
            raise RuntimeError("audio fallback produced no file")
        audio = video
    audio = _yt_to_m4a(audio)
    return [audio], os.path.splitext(os.path.basename(audio))[0]

def _has_video_stream(path):
    """True if the file has a video stream (ffmpeg -i probe). Never raises."""
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    try:
        proc = subprocess.run([ffmpeg, "-i", path],
                              capture_output=True, text=True, errors="replace", timeout=15)
        return "Video:" in (proc.stderr or "")
    except Exception:
        return False


def _is_audio_only_file(path):
    """True if a downloaded file is audio-only (no video stream). Used by
    the health record to tell whether the audio-only format actually
    matched, or the download fell back to the combined video."""
    low = path.lower()
    if low.endswith((".m4a", ".opus", ".mp3", ".ogg", ".flac", ".wav")):
        return True
    if low.endswith((".mp4", ".mkv", ".mov")):
        return False
    return not _has_video_stream(path)  # .webm and anything else: probe


def _yt_audio_codec(audio_path):
    """Audio codec of a media file ('aac', 'opus', ...), or None.
    Probes with `ffmpeg -i` (no ffprobe needed) and reads the first
    'Audio:' stream line. Never raises."""
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    try:
        proc = subprocess.run([ffmpeg, "-i", audio_path],
                              capture_output=True, text=True, errors="replace", timeout=15)
        for line in (proc.stderr or "").splitlines():
            if "Audio:" in line:
                low = line.lower()
                for codec in ("aac", "opus", "mp3", "vorbis", "flac"):
                    if codec in low:
                        return codec
                return "other"
    except Exception:
        pass
    return None


def _yt_to_m4a(audio_path):
    """Normalize an audio (or video) file to M4A (AAC) so Telegram
    send_audio always gets a supported format. YouTube audio is often
    Opus/.webm, which send_audio rejects. Already-M4A passes through.
    When the audio stream is already AAC (the usual case for an mp4
    download), it is COPIED into the .m4a container instead of being
    re-encoded — the re-encode took 27s for a 4-minute song on this
    0.25-vCPU host, the copy takes under a second. Opus (and anything
    else, or a failed copy) is re-encoded to AAC as before. The source
    file is removed after a successful conversion."""
    if audio_path.lower().endswith(".m4a"):
        return audio_path
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    out = os.path.splitext(audio_path)[0] + ".m4a"
    codec = _yt_audio_codec(audio_path)
    _m0 = time.monotonic()
    if codec == "aac":
        try:
            subprocess.run([ffmpeg, "-y", "-i", audio_path, "-vn", "-c:a", "copy", out],
                           capture_output=True, timeout=120, check=True)
            if os.path.exists(out) and os.path.getsize(out) > 0:
                print(f"[yt-card] m4a copy took {time.monotonic() - _m0:.1f}s codec=aac", flush=True)
                try:
                    os.remove(audio_path)
                except OSError:
                    pass
                return out
        except Exception as e:
            print(f"[yt-card] m4a copy failed, re-encoding: {e}", flush=True)
    subprocess.run([ffmpeg, "-y", "-i", audio_path, "-vn", "-c:a", "aac", "-b:a", "128k", out],
                   capture_output=True, timeout=120, check=True)
    if not os.path.exists(out) or os.path.getsize(out) == 0:
        raise RuntimeError("m4a conversion produced nothing")
    print(f"[yt-card] m4a re-encode took {time.monotonic() - _m0:.1f}s codec={codec}", flush=True)
    try:
        os.remove(audio_path)
    except OSError:
        pass
    return out


def _yt_to_voice(audio_path):
    """Convert an audio file to Opus .ogg for a Telegram voice message."""
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    out = os.path.splitext(audio_path)[0] + ".ogg"
    subprocess.run([ffmpeg, "-y", "-i", audio_path, "-vn", "-c:a", "libopus", "-b:a", "128k", out],
                   capture_output=True, timeout=120, check=True)
    if not os.path.exists(out) or os.path.getsize(out) == 0:
        raise RuntimeError("opus conversion produced nothing")
    return out

@bot.callback_query_handler(func=lambda call: call.data.startswith("ytf:"))
def _on_youtube_format(call):
    if not _gate_allowed(call.from_user.id):
        try:
            bot.answer_callback_query(call.id)
        except Exception:
            pass
        _send_gate(call.message.chat.id, call.from_user.id)
        return
    try:
        _, kind, token = call.data.split(":", 2)
    except ValueError:
        return
    if kind not in ("v", "a", "s"):
        # Validate before popping (audit 2026-12-05: an invalid
        # kind burned the pending token).
        try:
            bot.answer_callback_query(call.id, "انتهت صلاحية الاختيار، ابعت اللينك تاني.")
        except Exception:
            pass
        return
    pending = _YT_PENDING.pop(token, None)
    if not pending:
        try:
            bot.answer_callback_query(call.id, "انتهت صلاحية الاختيار، ابعت اللينك تاني.")
        except Exception:
            pass
        return
    url, info = pending["url"], pending["info"]
    chat_id, message_id = call.message.chat.id, call.message.message_id
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass
    _t0 = time.monotonic()
    # Speed pass (2026-12-05): edit the card in place (1 round-trip)
    # instead of delete + send a fresh status message (2 round-trips
    # on the critical path before the download even starts). The
    # card keeps its title/thumbnail and gains the status line.
    _yt_edit_card(chat_id, message_id, info, 1)
    files, voice_path = [], None
    try:
        def _queued_note():
            try:
                bot.edit_message_caption(
                    "فيه ضغط دلوقتي، دورك قريب ⏳", chat_id, message_id)
            except Exception:
                try:
                    bot.edit_message_text(
                        "فيه ضغط دلوقتي، دورك قريب ⏳", chat_id, message_id)
                except Exception:
                    pass
        files, _title = _yt_download_chosen(
            url, kind, user_id=call.from_user.id, info=info,
            on_queued=_queued_note)
        _t_dl = time.monotonic()
        if not files or not os.path.exists(files[0]):
            raise RuntimeError("no file produced")
        if kind == "s":
            try:
                voice_path = _yt_to_voice(files[0])
            except Exception as e:
                print(f"[yt-card] voice conversion failed, sending audio instead: {e}", flush=True)
                kind = "a"
        # "Sending" status edit off the critical path (speed pass):
        # fire-and-forget so the upload starts immediately.
        threading.Thread(
            target=_yt_edit_card, args=(chat_id, message_id, info, 2),
            daemon=True).start()
        if kind == "v":
            send_file(chat_id, files[0], info["title"], url, duration=info.get("duration") or 0)
        elif kind == "a":
            kwargs = {"caption": _media_caption(info["title"], info["artist"], info["duration"])}
            if info["title"]:
                kwargs["title"] = info["title"][:200]
            if info["artist"]:
                kwargs["performer"] = info["artist"][:200]
            if info["duration"]:
                kwargs["duration"] = int(info["duration"])
            with open(files[0], "rb") as f:
                _sent = bot.send_audio(chat_id, f, **kwargs)
            try:
                _x_attach_media_actions(chat_id, _sent, "audio")
            except Exception:
                pass
        else:
            kwargs = {"caption": _media_caption(info["title"], info["artist"], info["duration"])}
            if info["duration"]:
                kwargs["duration"] = int(info["duration"])
            with open(voice_path, "rb") as f:
                _sent = bot.send_voice(chat_id, f, **kwargs)
            try:
                _x_attach_media_actions(chat_id, _sent, "voice")
            except Exception:
                pass
        print(f"[timing] yt-choice {kind}: download={_t_dl - _t0:.1f}s "
              f"send={time.monotonic() - _t_dl:.1f}s "
              f"total={time.monotonic() - _t0:.1f}s "
              f"size={os.path.getsize(files[0]) // (1024 * 1024)}MB url={url}",
              flush=True)
        _health_record("yt-audio" if kind in ("a", "s") else "yt-video", True, time.monotonic() - _t0)
        # The file itself is the confirmation: delete the format card so
        # only the file remains in the chat.
        try:
            bot.delete_message(chat_id, message_id)
        except Exception:
            pass
    except Exception as e:
        print(f"[yt-card] download failed: {url} -> {e}", flush=True)
        _yt_key = "yt-audio" if kind in ("a", "s") else "yt-video"
        _health_record(_yt_key, False, time.monotonic() - _t0, str(e)[:80])
        _health_maybe_alert(_yt_key, str(e))
        # Photo cards reject edit_message_text (audit
        # 2026-12-05: failure was silent, card stuck on
        # "جاري التحميل"); _yt_card_error falls back
        # caption -> text -> fresh message.
        _yt_card_error(chat_id, message_id, info)
    finally:
        for _p in list(files) + ([voice_path] if voice_path else []):
            if _p and os.path.exists(_p):
                try:
                    os.remove(_p)
                except OSError:
                    pass

_TWITTER_PHOTO_RE = re.compile(r"pbs\.twimg\.com/media/([A-Za-z0-9_-]+)")
_TWEET_ID_RE = re.compile(r"(?:twitter\.com|x\.com)/(?:[^/?#]+/)?status(?:es)?/(\d+)")


def _download_twitter_photos(url, output_dir):
    """Download the photos attached to a Twitter/X post at ORIGINAL
    quality (name=orig), alongside the video.

    yt-dlp's Twitter extractor returns only the video: it filters the
    tweet's media to type != 'photo', so a mixed-media post (video +
    wallpapers) loses the photos entirely, and a photo-only post fails
    with "no video". The tweet page HTML (and, as a fallback, the
    public syndication API) still lists every attached photo on
    pbs.twimg.com — fetch those at original resolution. Never raises:
    any failure just means the photos are skipped and the video still
    sends exactly as before. Returns the downloaded paths (maybe []).
    """
    m = _TWEET_ID_RE.search(url or "")
    if not m:
        return []
    twid = m.group(1)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
    }
    try:
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    except Exception:
        pass
    _t0 = time.monotonic()

    def _get_text(u):
        # Plain request first; retry without cert verification only if
        # the host's TLS chain fails (same posture as yt-dlp's
        # nocheckcertificate in this bot).
        for _verify in (True, False):
            try:
                r = requests.get(u, headers=headers, timeout=20, verify=_verify)
                return r.text if r.status_code == 200 else ""
            except requests.exceptions.SSLError:
                continue
            except Exception:
                return ""
        return ""

    def _fetch(u, path):
        for _verify in (True, False):
            try:
                with requests.get(u, headers=headers, timeout=30, stream=True, verify=_verify) as r:
                    if r.status_code != 200:
                        return False
                    with open(path, "wb") as f:
                        for chunk in r.iter_content(64 * 1024):
                            if chunk:
                                f.write(chunk)
                return os.path.getsize(path) >= 10 * 1024
            except requests.exceptions.SSLError:
                continue
            except Exception:
                return False
        return False

    media_ids = []
    # 1) Tweet page HTML: the attached photos are in the meta tags
    # (og:image / twitter:image) and the preload links.
    for mid in _TWITTER_PHOTO_RE.findall(_get_text(f"https://x.com/i/status/{twid}")):
        if mid not in media_ids:
            media_ids.append(mid)
    # 2) Fallback: the public syndication API lists the tweet's photos
    # as JSON (no auth). Used only when the page gave nothing.
    if not media_ids:
        try:
            data = json.loads(_get_text(f"https://cdn.syndication.twimg.com/tweet?id={twid}") or "{}")
            for photo in (data or {}).get("photos") or []:
                pm = _TWITTER_PHOTO_RE.search((photo or {}).get("url") or "")
                if pm and pm.group(1) not in media_ids:
                    media_ids.append(pm.group(1))
        except Exception:
            pass
    # Twitter allows at most 4 photos per post.
    media_ids = media_ids[:4]
    downloaded = []
    for i, mid in enumerate(media_ids, 1):
        # name=orig = the original upload resolution (verified:
        # 1536x1920 / 352KB vs 544x680 / 72KB for name=small).
        path = os.path.join(output_dir, f"{twid}_photo{i}.jpg")
        if _fetch(f"https://pbs.twimg.com/media/{mid}?format=jpg&name=orig", path):
            downloaded.append(path)
    if downloaded:
        print(f"[twitter] photos: {len(downloaded)}/{len(media_ids)} at orig quality took {time.monotonic() - _t0:.1f}s url={url}", flush=True)
    return downloaded


# --- Expansion features (additive, 2026-12-04) ---------------------------
# Search-by-name, video tools, group mode, YouTube watchlist, and
# summarize/translate. Everything here is new code with _x_ prefixed
# names; existing handlers and helpers are reused, never modified.
# Registered BEFORE download_handler so telebot matches these first.

_X_WATCHLIST_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "watchlist.json"
)
_X_WATCH_LOCK = threading.Lock()
_X_GROUP_HINTED = set()
_X_DL_WORDS = {"تحميل", "حمّل", "حمل"}
_X_TOOL_WORDS = ("قص", "gif", "جيف", "صوت", "mp3", "ضغط")


def _x_fake_message(chat, from_user, text, message_id):
    from types import SimpleNamespace

    return SimpleNamespace(
        text=text,
        chat=chat,
        from_user=from_user,
        message_id=message_id,
        content_type="text",
        reply_to_message=None,
    )


def _x_ffmpeg():
    if _FFMPEG_LOCATION:
        return _FFMPEG_LOCATION
    try:
        import imageio_ffmpeg

        return imageio_ffmpeg.get_x_ffmpeg()
    except Exception:
        return shutil.which("ffmpeg") or "ffmpeg"


def _x_run_ffmpeg(args, timeout=300):
    """Run ffmpeg inside the processing lane (max 2 concurrent
    ffmpeg jobs on the 0.5-vCore host; stream-copy merges in
    downloader share the same semaphore)."""
    cmd = [_x_ffmpeg(), "-y"] + args
    sem = globals().get("_dl_processing_sem")
    if sem is not None:
        with sem:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  timeout=timeout)
    else:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=timeout)
    return proc.returncode == 0, (proc.stderr or "")[-500:]


def _x_parse_ffmpeg_progress(lines):
    """Parse ffmpeg -progress key=value lines into a dict.
    Returns {out_time_s, fps, speed, done} from the LAST complete
    progress block (lines may contain several blocks)."""
    out = {"out_time_s": 0.0, "fps": 0.0, "speed": 0.0,
           "done": False}
    cur = {}
    for line in lines:
        if "=" not in line:
            continue
        k, v = line.strip().split("=", 1)
        cur[k] = v
        if k == "progress":
            try:
                out["out_time_s"] = int(
                    cur.get("out_time_ms") or 0) / 1000000.0
            except (TypeError, ValueError):
                pass
            try:
                out["fps"] = float(cur.get("fps") or 0)
            except (TypeError, ValueError):
                pass
            try:
                out["speed"] = float(
                    (cur.get("speed") or "0").rstrip("x"))
            except (TypeError, ValueError):
                pass
            out["done"] = v == "end"
            cur = {}
    return out


def _x_run_ffmpeg_progress(args, duration, on_progress=None,
                           timeout=7200, stall_s=240, tool=False):
    """ffmpeg with live progress (نور 2026-12-05: a bare
    "جار المعالجة" for minutes is unacceptable; and the old
    300s default timeout killed his 90-minute compress at
    ~6 minutes). Parses -progress pipe:1; on_progress(pct,
    eta_s, speed) fires as blocks arrive (callers throttle
    message edits). timeout must scale with duration (callers
    pass duration-based values); a stall (no progress block
    for stall_s) kills with a clear TimeoutError. tool=True
    (user tools) takes the single tool slot first, so a tool
    encode never holds both processing slots — download
    merges/fit-encodes always keep a slot. Returns
    (ok, err_tail, stats)."""
    cmd = [_x_ffmpeg(), "-y", "-nostdin", "-loglevel", "error",
           "-progress", "pipe:1"] + args
    sem = globals().get("_dl_processing_sem")
    err_path = None
    stats = {"fps": 0.0, "speed": 0.0, "out_time_s": 0.0}
    t0 = time.monotonic()
    _tool_sem = globals().get("_TOOL_SEM") if tool else None
    if _tool_sem is not None:
        _tool_sem.acquire()
    if sem is not None:
        sem.acquire()
    try:
        import tempfile as _tf
        _ef = _tf.NamedTemporaryFile(
            prefix="ffprog_", suffix=".log", delete=False)
        err_path = _ef.name
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                stderr=_ef, text=True)
        block = []
        _last_block = time.monotonic()
        _stalled = False
        import queue as _queue
        _q = _queue.Queue()

        def _reader():
            try:
                for _line in proc.stdout:
                    _q.put(_line)
            except Exception:
                pass
            _q.put(None)

        threading.Thread(target=_reader, daemon=True).start()
        try:
            while True:
                try:
                    line = _q.get(timeout=5)
                except _queue.Empty:
                    if time.monotonic() - _last_block > stall_s:
                        _stalled = True
                        proc.kill()
                        break
                    if time.monotonic() - t0 > timeout:
                        proc.kill()
                        break
                    continue
                if line is None:
                    break
                block.append(line)
                if line.startswith("progress="):
                    _last_block = time.monotonic()
                    st = _x_parse_ffmpeg_progress(block)
                    block = []
                    stats.update(st)
                    if on_progress and duration > 0:
                        pct = min(99, int(
                            st["out_time_s"] * 100 / duration))
                        eta = None
                        if st["speed"] > 0.05:
                            eta = max(0.0, (duration
                                            - st["out_time_s"])
                                      / st["speed"])
                        try:
                            on_progress(pct, eta, st["speed"])
                        except Exception:
                            pass
                if time.monotonic() - t0 > timeout:
                    proc.kill()
                    break
            proc.wait(timeout=30)
            if _stalled:
                raise TimeoutError(
                    f"ffmpeg stalled {stall_s}s without progress")
            if time.monotonic() - t0 > timeout:
                raise TimeoutError(
                    f"ffmpeg exceeded timeout {timeout}s")
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
            raise
        finally:
            _ef.close()
        err_tail = ""
        try:
            with open(err_path, "rb") as f:
                err_tail = f.read()[-500:].decode(
                    "utf-8", errors="replace")
        except Exception:
            pass
        stats["elapsed_s"] = round(time.monotonic() - t0, 1)
        return proc.returncode == 0, err_tail, stats
    finally:
        if sem is not None:
            sem.release()
        if _tool_sem is not None:
            _tool_sem.release()
        if err_path:
            try:
                os.remove(err_path)
            except OSError:
                pass


def _x_progress_editor(chat_id, message_id, label):
    """Throttled status edits (at most every 10s): live % + ETA
    so long processing never looks stuck."""
    state = {"at": 0.0, "pct": -1, "t0": None}

    def _fmt_eta(eta):
        if eta is None:
            return ""
        eta = int(eta)
        if eta >= 3600:
            return f" · باقي حوالي {eta // 3600}س {(eta % 3600) // 60}د"
        if eta >= 60:
            return f" · باقي حوالي {eta // 60}د {eta % 60}ث"
        return f" · باقي حوالي {eta}ث"

    def update(pct, eta, speed):
        now = time.monotonic()
        if state["t0"] is None:
            state["t0"] = now
        # Smoothed ETA from elapsed time and progress so far
        # (نور, 2026-12-06: the fps-based ETA jumped 2:48 ->
        # 4:59): average rate over the whole run is stable.
        if pct and pct >= 3:
            elapsed = now - state["t0"]
            eta = elapsed * (100 - pct) / pct
        if pct == state["pct"] and now - state["at"] < 10:
            return
        if now - state["at"] < 10 and state["pct"] >= 0:
            return
        state["at"] = now
        state["pct"] = pct
        try:
            bot.edit_message_text(
                f"{label} {pct}%{_fmt_eta(eta)} ⏳",
                chat_id, message_id)
        except Exception:
            pass

    return update


def _x_parse_time(token):
    token = (token or "").strip()
    if not token:
        return None
    try:
        if ":" in token:
            parts = [int(p) for p in token.split(":")]
            secs = 0
            for p in parts:
                secs = secs * 60 + p
            return float(secs)
        return float(token)
    except (ValueError, TypeError):
        return None


def _x_fmt_duration(seconds):
    try:
        return _fmt_duration(seconds)
    except Exception:
        try:
            s = int(seconds or 0)
            return f"{s // 60}:{s % 60:02d}"
        except Exception:
            return ""


# --- 1) Search by name ---------------------------------------------------

def _x_search_youtube(query, limit=5):
    opts = _x_ydl_opts({"extract_flat": True, "skip_download": True})
    if _FFMPEG_LOCATION:
        opts["ffmpeg_location"] = _FFMPEG_LOCATION
    with YoutubeDL(opts) as ydl:
        info = ydl.extract_info(f"ytsearch{limit + 5}:{query}", download=False)
    out = []
    for entry in (info or {}).get("entries") or []:
        if entry and entry.get("id"):
            out.append(
                {
                    "id": entry["id"],
                    "title": (entry.get("title") or "بدون عنوان")[:80],
                    "duration": entry.get("duration"),
                    "channel": entry.get("channel") or entry.get("uploader") or "",
                    "views": entry.get("view_count"),
                }
            )
    # Accuracy re-rank (نور, 2026-12-04: search put an unrelated
    # video first): exact query-token matches in title/channel win,
    # YouTube's own order breaks ties.
    def _score(r):
        hay = re.sub(r"[^0-9a-z\u0600-\u06ff ]+", " ", (r["title"] + " " + r["channel"]).lower())
        toks = [t for t in re.sub(r"[^0-9a-z\u0600-\u06ff ]+", " ", query.lower()).split() if len(t) > 2]
        return sum(1 for t in toks if t in hay)
    out = sorted(out, key=_score, reverse=True)
    return out[:limit]


def _x_enc_vid(video_id):
    # Telegram tappable commands allow only letters/digits/underscore;
    # YouTube IDs may contain '-' (e.g. bs67-boYnmQ) which truncates
    # the command entity. Encode: '_' -> '__', '-' -> '_m'.
    return video_id.replace("_", "__").replace("-", "_m")


def _x_dec_vid(s):
    out = []
    i = 0
    while i < len(s):
        if s[i] == "_" and i + 1 < len(s) and s[i + 1] in ("_", "m"):
            out.append("_" if s[i + 1] == "_" else "-")
            i += 2
        else:
            out.append(s[i])
            i += 1
    return "".join(out)


def _x_format_search_results(results, query=""):
    # نور's chosen layout (2026-12-04, competitor-style): a rich text
    # list where every video carries its own tappable short command
    # (/k_<id>) — tapping it selects that video for download.
    lines = [f"• نتائج البحث عن ({query}) 🎈", ""]
    for r in results:
        lines.append(f"🎬 {_clean_title(r['title'])}")
        if r.get("channel"):
            lines.append(f"👤 {r['channel']}")
        meta = []
        dur = _x_fmt_duration(r.get("duration"))
        if dur:
            meta.append(f"🕐 {dur}")
        if r.get("views"):
            meta.append(f"👁 {r['views']:,} views")
        if meta:
            lines.append(" - ".join(meta))
        lines.append(f"🔗 /k_{_x_enc_vid(r['id'])}")
        lines.append("")
    lines.append("اضغط على رابط الفيديو اللي عايز تحمله 👆")
    return "\n".join(lines)


def _x_is_search_text(message):
    if getattr(message.chat, "type", "") != "private":
        return False
    # Messages sent via a bot (inline results) are not user searches:
    # our own inline-AI placeholder was once treated as a failed search.
    if getattr(message, "via_bot", None) is not None:
        return False
    if getattr(message, "reply_to_message", None) is not None:
        return False
    text = (message.text or "").strip()
    if len(text) < 2 or text.startswith("/"):
        return False
    if URL_RE.search(text):
        return False
    if text.startswith(("لخص", "/لخص")) or text == "مزايا":
        return False
    # Bare translate commands are not song searches (audit
    # 2026-12-05: "ترجم" alone searched YouTube).
    if text.startswith(("ترجم", "ترجمة")) \
            or text.lower().startswith(("translate", "traduce", "traduis")):
        return False
    if getattr(message.from_user, "is_bot", False):
        return False
    return True


@bot.message_handler(func=_x_is_search_text)
def _x_search_handler(message):
    if _gate_blocks(message):
        return
    query = (message.text or "").strip()
    try:
        results = _x_search_youtube(query)
    except Exception as e:
        print(f"[search] failed q={query!r}: {e}", flush=True)
        results = []
    if not results:
        bot.reply_to(message, "ملقيتش نتائج. جرب كلمات تانية أو ابعت لينك.")
        return
    bot.reply_to(message, _x_format_search_results(results, query))


_X_SEARCH_PENDING = {}


def _x_search_pick(chat_id, user_id, video_id):
    if not _gate_allowed(user_id):
        _send_gate(chat_id, user_id)
        return
    url = f"https://www.youtube.com/watch?v={video_id}"
    info = None
    try:
        info = _yt_info(url)
    except Exception:
        info = None
    if not info:
        info = {"title": video_id, "artist": "", "duration": None}
    _X_SEARCH_PENDING[(chat_id, video_id)] = (url, info)
    # Cap the pending map (audit 2026-12-05: it grew unbounded).
    while len(_X_SEARCH_PENDING) > 100:
        _X_SEARCH_PENDING.pop(next(iter(_X_SEARCH_PENDING)), None)
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(
        telebot.types.InlineKeyboardButton("📹 فيديو · Video", callback_data=f"srchf:v:{video_id}"),
        telebot.types.InlineKeyboardButton("🎧 صوتي · Audio", callback_data=f"srchf:a:{video_id}"),
        telebot.types.InlineKeyboardButton("🎙 بصمة · Voice", callback_data=f"srchf:s:{video_id}"),
    )
    title_line = f"🎬 {_clean_title(info.get('title')) or video_id}"
    dur = _x_fmt_duration(info.get("duration"))
    if dur:
        title_line += f" · 🕐 {dur}"
    bot.send_message(chat_id, title_line + "\nاختار الصيغة:", reply_markup=kb)


@bot.message_handler(func=lambda m: (m.text or "").strip().startswith("/k_"))
def _x_search_pick_command(message):
    # Search is private-only; group picks would let any member
    # consume another member's pending choice (audit 2026-12-05).
    if getattr(message.chat, "type", "") != "private":
        return
    _parts = (message.text or "").strip()[3:].split()
    if not _parts:
        return
    raw = _parts[0]
    if not re.fullmatch(r"[A-Za-z0-9_-]{6,24}", raw or ""):
        return
    # Encoded links never contain '-'; a raw '-' means an old-style link.
    video_id = raw if "-" in raw else _x_dec_vid(raw)
    _x_search_pick(message.chat.id, message.from_user.id, video_id)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("srchf:"))
def _x_search_format(call):
    try:
        _, kind, video_id = (call.data or "").split(":", 2)
    except ValueError:
        return
    chat_id = call.message.chat.id
    # Gate BEFORE consuming the pending pick (audit 2026-12-05:
    # popping first burned the choice for users who subscribed
    # right after; ytf: already orders it this way).
    if not _gate_allowed(call.from_user.id):
        try:
            bot.answer_callback_query(call.id)
        except Exception:
            pass
        _send_gate(chat_id, call.from_user.id)
        return
    pending = _X_SEARCH_PENDING.pop((chat_id, video_id), None)
    try:
        bot.answer_callback_query(call.id, "جارٍ التحميل ⏳")
    except Exception:
        pass
    # The format card disappears once a format is chosen.
    try:
        bot.delete_message(chat_id, call.message.message_id)
    except Exception:
        pass
    if not pending or kind not in ("v", "a", "s"):
        bot.send_message(chat_id, "انتهت صلاحية الاختيار، ابعت اسم الأغنية تاني.")
        return
    url, info = pending
    notice = bot.send_message(chat_id, "بحمل الفيديو... استنى شوية ⏳")
    files, voice_path = [], None
    _t0 = time.monotonic()
    try:
        def _queued_note():
            try:
                bot.edit_message_text(
                    "فيه ضغط دلوقتي، دورك قريب ⏳", chat_id,
                    notice.message_id)
            except Exception:
                pass
        files, _title = _yt_download_chosen(
            url, kind, user_id=call.from_user.id, info=info,
            on_queued=_queued_note)
        _t_dl = time.monotonic()
        if not files or not os.path.exists(files[0]):
            raise RuntimeError("no file produced")
        if kind == "s":
            try:
                voice_path = _yt_to_voice(files[0])
            except Exception as e:
                print(f"[search] voice conversion failed, sending audio: {e}", flush=True)
                kind = "a"
        if kind == "v":
            send_file(chat_id, files[0], info.get("title"), url)
        elif kind == "a":
            kwargs = {"caption": _media_caption(info.get("title"), info.get("artist"), info.get("duration"))}
            if info.get("title"):
                kwargs["title"] = info["title"][:200]
            if info.get("artist"):
                kwargs["performer"] = info["artist"][:200]
            if info.get("duration"):
                kwargs["duration"] = int(info["duration"])
            with open(files[0], "rb") as f:
                _sent = bot.send_audio(chat_id, f, **kwargs)
            try:
                _x_attach_media_actions(chat_id, _sent, "audio")
            except Exception:
                pass
        else:
            _vkw = {"caption": _media_caption(info.get("title"), info.get("artist"), info.get("duration"))}
            if info.get("duration"):
                _vkw["duration"] = int(info["duration"])
            with open(voice_path, "rb") as f:
                _sent = bot.send_voice(chat_id, f, **_vkw)
            try:
                _x_attach_media_actions(chat_id, _sent, "voice")
            except Exception:
                pass
        print(f"[timing] search-choice {kind}: download={_t_dl - _t0:.1f}s "
              f"send={time.monotonic() - _t_dl:.1f}s "
              f"total={time.monotonic() - _t0:.1f}s "
              f"size={os.path.getsize(files[0]) // (1024 * 1024)}MB url={url}",
              flush=True)
    except Exception as e:
        print(f"[search] download failed url={url}: {e}", flush=True)
        bot.send_message(chat_id, "معرفتش أحمل الفيديو. جرب تاني.")
    finally:
        try:
            bot.delete_message(chat_id, notice.message_id)
        except Exception:
            pass
        for _p in list(files) + ([voice_path] if voice_path else []):
            try:
                if _p and os.path.exists(_p):
                    os.remove(_p)
            except OSError:
                pass


# --- 2) Video tools (reply to a video with a tool word) ------------------

def _x_replied_media(message):
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return None, None
    for attr, ext in (("video", ".mp4"), ("animation", ".mp4"), ("document", ".mp4")):
        media = getattr(reply, attr, None)
        if media is not None and getattr(media, "file_id", None):
            name = getattr(media, "file_name", "") or ""
            if "." in name:
                ext = "." + name.rsplit(".", 1)[-1].lower()
            return media.file_id, ext
    return None, None


def _x_is_tool_request(message):
    text = (message.text or "").strip().lower()
    if not text:
        return False
    first = text.split()[0]
    if first not in _X_TOOL_WORDS:
        return False
    file_id, _ = _x_replied_media(message)
    return file_id is not None


_X_GIF_PENDING = {}


def _x_make_gif(chat_id, file_id, ext, start, length=10.0, user_id=0,
                notice_id=None):
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)

    def _produce_gif():
        stamp = f"{int(time.time())}_{secrets.token_hex(3)}"
        src = os.path.join(DOWNLOAD_DIR, f"x_gifsrc_{stamp}{ext}")
        out = os.path.join(DOWNLOAD_DIR, f"x_gif_{stamp}.gif")
        _dl_register_active(src)
        _dl_register_active(out)
        try:
            file_info = bot.get_file(file_id)
            # GIF output is small; reserve it visibly so
            # download admission accounts for it, with the
            # same download headroom as other tools.
            _res_token = secrets.token_hex(4)
            if not _x_admit(25 * 1024 * 1024 + _TOOL_HEADROOM_BYTES,
                            tag="gif-tool", wait_s=120,
                            tool_token=_res_token):
                raise RuntimeError(
                    "USERMSG: مساحة السيرفر مليانة دلوقتي. "
                    "جرب بعد دقيقة.")
            _x_tool_reserve(_res_token, 25 * 1024 * 1024, out)
            _x_fetch_tg_file_to(file_info.file_path, src)
            _cb = (_x_progress_editor(chat_id, notice_id,
                                      "🎞️ بعمل الـ GIF...")
                   if notice_id else None)
            ok, _err, _st = _x_run_ffmpeg_progress(
                [
                    "-ss", str(start), "-t", str(length), "-i", src,
                    "-filter_complex",
                    "[0:v]fps=12,scale=480:-1:flags=lanczos,split[a][b];"
                    "[a]palettegen[p];[b][p]paletteuse",
                    "-loop", "0", out,
                ],
                length, on_progress=_cb, tool=True)
            if not ok or not os.path.exists(out) or os.path.getsize(out) == 0:
                raise RuntimeError("gif failed")
            return [out]
        finally:
            _x_tool_release(locals().get("_res_token"))
            try:
                if os.path.exists(src):
                    os.remove(src)
            except OSError:
                pass
            _dl_unregister_active(src)
            _dl_unregister_active(out)

    files = _TOOLMGR.submit(f"gif:{file_id}:{start}:{length}",
                            user_id, True, _produce_gif,
                            reserve_bytes=25 * 1024 * 1024)
    out = files[0]
    try:
        _x_send_media_file(chat_id, "animation", out,
                           caption=_media_caption(title="🎞️ GIF"))
    finally:
        try:
            if os.path.exists(out):
                os.remove(out)
        except OSError:
            pass


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("gifp:"))
def _x_gif_position(call):
    try:
        _, pos, token = (call.data or "").split(":", 2)
    except ValueError:
        return
    pending = _X_GIF_PENDING.pop(token, None)
    try:
        bot.answer_callback_query(call.id, "جارٍ المعالجة ⏳")
    except Exception:
        pass
    try:
        bot.delete_message(call.message.chat.id, call.message.message_id)
    except Exception:
        pass
    if not pending:
        bot.send_message(call.message.chat.id, "انتهت صلاحية الاختيار، رد بـ gif تاني.")
        return
    file_id, ext, duration = pending
    dur = float(duration or 0)
    if pos == "m" and dur > 10:
        start = max(dur / 2 - 5, 0)
    elif pos == "e" and dur > 10:
        start = max(dur - 10, 0)
    else:
        start = 0.0
    notice = bot.send_message(call.message.chat.id, "جارٍ المعالجة ⏳")
    try:
        _x_make_gif(call.message.chat.id, file_id, ext, start,
                    notice_id=notice.message_id)
    except Exception as e:
        print(f"[tools] gif position failed: {e}", flush=True)
        bot.send_message(call.message.chat.id, _x_tool_error_text(e))
    finally:
        try:
            bot.delete_message(call.message.chat.id, notice.message_id)
        except Exception:
            pass


def _x_tool_error_text(e):
    """User-facing reason for a tool failure (نور: failure
    messages must state the real reason, not a bare retry)."""
    s = str(e)
    if s.startswith("USERMSG:"):
        return s[len("USERMSG:"):].strip()
    low = s.lower()
    if "stalled" in low:
        return ("المعالجة وقفت في النص (الملف ممكن يكون تالف "
                "في جزء منه). جرب تاني أو ابعت الرابط.")
    if "timeout" in low or "timed out" in low:
        return ("المعالجة خدت وقت أطول من اللازم ووقفتها. "
                "الفيديوهات الطويلة بتاخد وقت على السيرفر — "
                "جرب تاني.")
    if "no space" in low or "enospc" in low or "disk full" in low:
        return ("مساحة السيرفر مليانة دلوقتي. جرب بعد دقيقة "
                "لما التنضيف يخلص.")
    if "getfile" in low or "file is too big" in low:
        return ("تيليجرام مش سامحلي أنزّل الملف ده للمعالجة. "
                "ابعتلي رابط الفيديو وأعالجه من المصدر.")
    return "معرفتش أنفذ العملية. جرب تاني."


@bot.message_handler(func=_x_is_tool_request)
def _x_tool_handler(message):
    text = (message.text or "").strip()
    parts = text.split()
    tool = parts[0].lower()
    file_id, ext = _x_replied_media(message)
    # GIF without a written time: offer one-tap positions instead of
    # making the user type timestamps (نور, 2026-12-04).
    if tool in ("gif", "جيف") and len(parts) < 2:
        reply = getattr(message, "reply_to_message", None)
        duration = None
        for _attr in ("video", "animation", "document"):
            _media = getattr(reply, _attr, None)
            if _media is not None and getattr(_media, "duration", None):
                duration = _media.duration
                break
        token = secrets.token_hex(4)
        _X_GIF_PENDING[token] = (file_id, ext, duration)
        kb = telebot.types.InlineKeyboardMarkup()
        kb.row(
            telebot.types.InlineKeyboardButton("▶️ أول 10 ثواني · Start", callback_data=f"gifp:s:{token}"),
            telebot.types.InlineKeyboardButton("⏺️ من النص · Middle", callback_data=f"gifp:m:{token}"),
            telebot.types.InlineKeyboardButton("⏭️ آخر 10 ثواني · End", callback_data=f"gifp:e:{token}"),
        )
        bot.reply_to(
            message,
            "🎞️ عايز اللقطة منين؟\nأو اكتب الوقت بنفسك كده: gif 0:30 0:40",
            reply_markup=kb,
        )
        return
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    stamp = f"{int(time.time())}_{secrets.token_hex(3)}"
    src = os.path.join(DOWNLOAD_DIR, f"x_tool_{stamp}{ext}")
    out = None
    _dl_register_active(src)
    try:
        notice = bot.reply_to(message, "جارٍ المعالجة ⏳")
        # getFile refuses files over 20 MB on the cloud API (local mode
        # has no such limit; _x_getfile_limit bounds by free disk).
        # Say so plainly instead of failing with a generic error.
        reply = getattr(message, "reply_to_message", None)
        _size = None
        for _attr in ("video", "animation", "document"):
            _media = getattr(reply, _attr, None)
            if _media is not None and getattr(_media, "file_size", None):
                _size = _media.file_size
                break
        if _size and _size > _x_getfile_limit():
            bot.reply_to(
                message,
                "الفيديو ده كبير أوي على مساحة السيرفر للمعالجة. "
                "ابعتلي رابط الفيديو وأنا أعالجهولك من المصدر."
                if _x_local_active() else
                "الفيديو ده أكبر من 20 ميجا، وتيليجرام مش بيسمحلي أنزّله تاني للمعالجة. "
                "ابعتلي رابط الفيديو وأنا أعالجهولك من المصدر.",
            )
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
            return
        # Parse/validate times before queueing (bad input never
        # occupies a download slot).
        start = end = g_start = g_end = None
        g_len = 10.0
        if tool == "قص":
            start = _x_parse_time(parts[1]) if len(parts) > 1 else 0.0
            end = _x_parse_time(parts[2]) if len(parts) > 2 else None
            if start is None or (len(parts) > 2 and end is None):
                bot.reply_to(message, "اكتب الوقت كده: قص 0:10 0:25")
                return
        elif tool in ("gif", "جيف"):
            g_start = _x_parse_time(parts[1]) if len(parts) > 1 else 0.0
            g_end = _x_parse_time(parts[2]) if len(parts) > 2 else None
            if g_start is None:
                g_start = 0.0
            if g_end is not None and g_end > g_start:
                g_len = min(g_end - g_start, 15.0)

        _res_holder = {}

        def _produce_tool():
            _stamp = f"{int(time.time())}_{secrets.token_hex(3)}"
            _src = os.path.join(DOWNLOAD_DIR, f"x_tool_{_stamp}{ext}")
            _out = None
            _dl_register_active(_src)
            try:
                file_info = bot.get_file(file_id)
                # Local Bot API: getFile returns a disk path and
                # _x_fetch_tg_file_to hardlinks it (no 340MB copy,
                # no re-download when the server still holds it).
                _x_fetch_tg_file_to(file_info.file_path, _src)
                _meta = _x_probe_video_meta(_src)
                _dur = float(_meta.get("duration") or 0)
                _src_size = os.path.getsize(_src)
                _cap = _x_send_cap(file_size=_src_size)
                # Reserve output space before encoding (340MB in
                # via hardlink = 0 extra disk; the OUTPUT is the
                # peak). Tools yield to downloads: admission
                # requires the output PLUS 120MB of download
                # headroom and waits up to 5min for space, and
                # the reservation stays visible to download
                # admission while the encode writes (2026-12-05
                # IG reel starved by a concurrent compress).
                if tool == "قص":
                    _seg_est = (end - start) if end is not None \
                        else max(_dur - start, 1)
                    _est_out = int(_src_size * _seg_est
                                   / max(_dur, 1)) + 10 * 1024 * 1024
                    _out = os.path.join(DOWNLOAD_DIR,
                                        f"x_trim_{_stamp}.mp4")
                elif tool in ("gif", "جيف"):
                    _est_out = 25 * 1024 * 1024
                    _out = os.path.join(DOWNLOAD_DIR,
                                        f"x_gif_{_stamp}.gif")
                elif tool in ("صوت", "mp3"):
                    _est_out = int(_dur * 24 * 1024) + 5 * 1024 * 1024
                    _ac0 = _meta.get("acodec") or ""
                    if tool == "صوت" and _ac0 in ("aac", "mp3", "opus"):
                        _aext0 = {"aac": ".m4a", "mp3": ".mp3",
                                  "opus": ".ogg"}[_ac0]
                        _out = os.path.join(
                            DOWNLOAD_DIR, f"x_audio_{_stamp}{_aext0}")
                    else:
                        _out = os.path.join(DOWNLOAD_DIR,
                                            f"x_audio_{_stamp}.mp3")
                else:  # ضغط
                    # Estimate the FITTED output (encoder target
                    # = min(0.9x src, 0.97x cap)), not the source
                    # size: reserving src+headroom refused jobs
                    # that physically fit (audit C, 2026-12-06:
                    # need 490.7 > 475 free, actual peak 298.1).
                    _est_out = int(min(_src_size * 0.9,
                                       _cap * 0.97) * 1.03)
                    _out = os.path.join(DOWNLOAD_DIR,
                                        f"x_small_{_stamp}.mp4")
                _dl_register_active(_out)
                _res_token = secrets.token_hex(4)
                if not _x_admit(_est_out + _TOOL_HEADROOM_BYTES,
                                tag=f"tool:{tool}", wait_s=300,
                                tool_token=_res_token):
                    raise RuntimeError(
                        "USERMSG: مساحة السيرفر مليانة دلوقتي "
                        "ومش قادرة أجهز مكان للنتيجة. جرب بعد "
                        "دقيقة.")
                _x_tool_reserve(_res_token, _est_out, _out)
                _res_holder["token"] = _res_token
                if tool == "قص":
                    _out = os.path.join(DOWNLOAD_DIR, f"x_trim_{_stamp}.mp4")
                    _dl_register_active(_out)
                    args = ["-ss", str(start), "-i", _src]
                    if end is not None:
                        args += ["-to", str(max(end - start, 0.1))]
                    # Stream-copy first (keyframe cut, seconds);
                    # re-encode only when copy fails.
                    ok, _err = _x_run_ffmpeg(args + ["-c", "copy", _out])
                    if not ok:
                        _seg = (end - start) if end is not None \
                            else max(_dur - start, 1)
                        ok, _err, _st = _x_run_ffmpeg_progress(
                            args + ["-c:v", "libx264",
                                    "-preset", "veryfast",
                                    "-crf", "23", "-c:a", "aac",
                                    _out],
                            _seg,
                            on_progress=_x_progress_editor(
                                message.chat.id, notice.message_id,
                                "✂️ بقص الفيديو..."),
                            timeout=int(_seg * 6) + 900, tool=True)
                    if not ok:
                        raise RuntimeError("trim failed")
                    _x_mp4_faststart_inplace(_out)
                    return [_out], (_media_caption(title="✂️ الجزء المقصوص"),
                                    "video")
                if tool in ("gif", "جيف"):
                    _out = os.path.join(DOWNLOAD_DIR, f"x_gif_{_stamp}.gif")
                    _dl_register_active(_out)
                    ok, _err, _st = _x_run_ffmpeg_progress(
                        [
                            "-ss", str(g_start), "-t", str(g_len), "-i", _src,
                            "-filter_complex",
                            "[0:v]fps=12,scale=480:-1:flags=lanczos,split[a][b];"
                            "[a]palettegen[p];[b][p]paletteuse",
                            "-loop", "0", _out,
                        ],
                        g_len,
                        on_progress=_x_progress_editor(
                            message.chat.id, notice.message_id,
                            "🎞️ بعمل الـ GIF..."), tool=True)
                    if not ok:
                        raise RuntimeError("gif failed")
                    return [_out], (_media_caption(title="🎞️ GIF"),
                                    "animation")
                if tool in ("صوت", "mp3"):
                    _ac = _meta.get("acodec") or ""
                    # Stream-copy when the codec already matches a
                    # sendable audio format (instant, lossless);
                    # explicit "mp3" always transcodes to MP3.
                    if tool == "صوت" and _ac in ("aac", "mp3", "opus"):
                        _aext = {"aac": ".m4a", "mp3": ".mp3",
                                 "opus": ".ogg"}[_ac]
                        _out = os.path.join(
                            DOWNLOAD_DIR, f"x_audio_{_stamp}{_aext}")
                        _dl_register_active(_out)
                        ok, _err = _x_run_ffmpeg(
                            ["-i", _src, "-vn", "-c:a", "copy", _out])
                    else:
                        _out = os.path.join(DOWNLOAD_DIR, f"x_audio_{_stamp}.mp3")
                        _dl_register_active(_out)
                        ok, _err, _st = _x_run_ffmpeg_progress(
                            ["-i", _src, "-vn", "-c:a", "libmp3lame",
                             "-q:a", "2", _out],
                            _dur,
                            on_progress=_x_progress_editor(
                                message.chat.id, notice.message_id,
                                "🎵 بستخرج الصوت..."),
                            timeout=int(_dur * 3) + 600, tool=True)
                    if not ok:
                        raise RuntimeError("audio failed")
                    return [_out], (_media_caption(title="🎵 الصوت"),
                                    "audio")
                # ضغط — fast settings by duration (0.5 vCore host):
                # ultrafast for long videos; maxrate fitted to
                # min(0.85x source, send-cap target) so the output
                # always shrinks AND is always sendable; AAC audio
                # copied. Live % + ETA; timeout scales with
                # duration (the old 300s default killed نور's
                # 90-minute compress at ~6 minutes).
                _out = os.path.join(DOWNLOAD_DIR, f"x_small_{_stamp}.mp4")
                _dl_register_active(_out)
                # Speed + real shrink at the same dimensions
                # (نور, 2026-12-06: 23MB -> 20MB in 183s was
                # "هبل"; same quality, no dimension cut).
                # superfast keeps near-ultrafast speed with
                # better quality per bit; the fitted target is
                # 55% of source so the shrink is meaningful.
                _preset = "ultrafast"
                _cargs = ["-i", _src]
                # Scale by HEIGHT only when above 720 (a no-op
                # scale filter still burns CPU every frame).
                if int(_meta.get("height") or 0) > 720:
                    _cargs += ["-vf", "scale=-2:720"]
                _cargs += ["-c:v", "libx264", "-crf", "29",
                           "-preset", _preset, "-threads", "2",
                           "-x264-params", "ref=1:bframes=0"]
                _src_v = int(_meta.get("vbitrate_kbps") or 0)
                _a_kbps = int(_meta.get("abitrate_kbps") or 0) \
                    if (_meta.get("acodec") or "") == "aac" else 96
                _target = min(int(_src_size * 0.55),
                              int(_cap * 0.97))
                if _dur > 0:
                    _v_fit = int(_target * 8 / _dur / 1000) - _a_kbps
                    _cap_v = max(150, _v_fit)
                    if _src_v > 0:
                        _cap_v = min(_cap_v,
                                     max(150, int(_src_v * 0.85)))
                    _cargs += ["-maxrate", f"{_cap_v}k",
                               "-bufsize", f"{_cap_v * 2}k"]
                if (_meta.get("acodec") or "") == "aac":
                    _cargs += ["-c:a", "copy"]
                else:
                    _cargs += ["-c:a", "aac", "-b:a", "96k"]
                _cargs += [_out]
                # Copy fast-path: when the fitted target is
                # within 2% of the source size, a stream-copy
                # remux is instant and lossless — re-encoding
                # would only burn minutes for ~nothing.
                _copy_ok = False
                if _target >= _src_size * 0.98:
                    _copy_ok, _cerr = _x_run_ffmpeg(
                        ["-i", _src, "-c", "copy", _out])
                    if _copy_ok and os.path.exists(_out) \
                            and 0 < os.path.getsize(_out) <= _cap:
                        print("[tools] compress via stream-copy "
                              "(target ~= source size)", flush=True)
                        _x_mp4_faststart_inplace(_out)
                        return [_out], (_media_caption(
                            title="🗜️ نسخة مضغوطة"), "video")
                ok, _err, _st = _x_run_ffmpeg_progress(
                    _cargs, _dur,
                    on_progress=_x_progress_editor(
                        message.chat.id, notice.message_id,
                        "🗜️ بضغط الفيديو..."),
                    timeout=min(10800, int(_dur * 3) + 600),
                    tool=True)
                print(f"[tools] compress dur={_dur:.0f}s "
                      f"preset={_preset} fps={_st.get('fps')} "
                      f"speed={_st.get('speed')}x "
                      f"elapsed={_st.get('elapsed_s')}s "
                      f"{os.path.getsize(_src) // 1048576}MB -> "
                      f"{os.path.getsize(_out) // 1048576 if os.path.exists(_out) else 0}MB",
                      flush=True)
                if not ok:
                    raise RuntimeError("compress failed")
                _x_mp4_faststart_inplace(_out)
                return [_out], (_media_caption(title="🗜️ نسخة مضغوطة"),
                                "video")
            finally:
                _x_tool_release(_res_holder.get("token"))
                try:
                    if os.path.exists(_src):
                        os.remove(_src)
                except OSError:
                    pass
                _dl_unregister_active(_src)
                if _out:
                    _dl_unregister_active(_out)

        def _queued_note():
            try:
                bot.edit_message_text(
                    "فيه ضغط دلوقتي، دورك قريب ⏳",
                    message.chat.id, notice.message_id)
            except Exception:
                pass
        # Tools run in the tool lane (1 at a time), never in
        # download slots; reserve = expected output so lane
        # accounting stays truthful.
        if tool in ("gif", "جيف"):
            _lane_reserve = 25 * 1024 * 1024
        elif tool in ("صوت", "mp3"):
            _lane_reserve = 40 * 1024 * 1024
        else:
            _lane_reserve = int(_size or 60 * 1024 * 1024)
        _files, (caption, send_kind) = _TOOLMGR.submit(
            f"tool:{file_id}:{tool}:{' '.join(parts[1:])}",
            message.from_user.id, True, _produce_tool,
            on_queued=_queued_note, reserve_bytes=_lane_reserve)
        out = _files[0] if _files else None
        if not out or not os.path.exists(out) or os.path.getsize(out) == 0:
            raise RuntimeError("empty output")
        _out_size = os.path.getsize(out)
        # file_size matters: the output already occupies disk,
        # so the cap must add it back (audit C: without it the
        # gate refused a 298MB result against a 194MB cap
        # after a full encode, though file:// send needs no
        # copy and _x_send_media_file computes it correctly).
        _cap_now = _x_send_cap(file_size=_out_size)
        if _out_size > _cap_now:
            bot.reply_to(message, f"النتيجة أكبر من {_cap_now // (1024 * 1024)} ميجا، مش هتتبعت.")
            return
        _x_send_media_file(message.chat.id, send_kind, out, caption=caption)
        try:
            bot.delete_message(message.chat.id, notice.message_id)
        except Exception:
            pass
    except Exception as e:
        print(f"[tools] failed tool={tool}: {e}", flush=True)
        try:
            bot.reply_to(message, _x_tool_error_text(e))
        except Exception:
            pass
    finally:
        if out and os.path.exists(out):
            try:
                os.remove(out)
            except OSError:
                pass
        _dl_unregister_active(src)

# --- 3) Group mode ---------------------------------------------------------

def _x_has_dl_word(text):
    tokens = re.split(r"\s+", (text or "").strip())
    return any(t in _X_DL_WORDS for t in tokens)


def _x_is_group_message(message):
    if getattr(message, "via_bot", None) is not None:
        return False
    user = getattr(message, "from_user", None)
    if user is not None and getattr(user, "is_bot", False):
        return False
    return getattr(message.chat, "type", "") in (
        "group", "supergroup", "channel")


# Hosts the bot can download from (expansion 2026-12-05: video /
# social / music / file-host platforms + their shorteners).
# Group/channel auto-download triggers only on these, so random
# non-media links in a chat never produce error spam. (Private
# chats additionally try the generic yt-dlp fallback for any
# other link.)
_X_SUPPORTED_HOSTS = (
    "youtube.com", "youtu.be", "instagram.com", "tiktok.com",
    "facebook.com", "fb.watch", "fb.com", "x.com", "twitter.com",
    "soundcloud.com", "pinterest.", "pin.it", "threads.net",
    "threads.com", "kwai.com", "kw.ai", "likee.video",
    "snapchat.com",
    # video
    "dailymotion.com", "dai" ".ly", "ok.ru", "streamable.com",
    "twitch.tv", "vimeo.com",
    # social
    "9gag.com", "bsky.app", "imgur.com", "vk.com", "vkvideo.ru",
    # music
    "bandcamp.com",
    # files / storage
    "dropbox.com", "drive.google.com", "mediafire.com",
    "mega" ".nz", "onedrive.live.com", "1drv" ".ms",
    "pixeldrain.com",
    # anime (نور, 2026-12-06)
    "witanime.site",
)


def _x_clean_url(url):
    return (url or "").rstrip(")]}>.,;:!?'\"؟،")


# Bare-domain links (نور 2026-12-10: link acceptance): people
# paste "youtube.com/watch?v=..." or "vm.tiktok.com/..." with
# no scheme. Match known supported hosts without https:// and
# normalize; unknown bare domains stay untouched so ordinary
# words with dots never trigger downloads.
_BARE_URL_RE = re.compile(
    r"(?<!\S)(?:www\.|m\.|vm\.|vt\.|music\.)?"
    r"(?:youtube\.com|youtu\.be|instagram\.com|tiktok\.com|"
    r"facebook\.com|fb\.watch|x\.com|twitter\.com|"
    r"soundcloud\.com|pinterest\.[a-z.]+|pin\.it|threads\.(?:net|com)|"
    r"kwai\.com|likee\.video|snapchat\.com|dailymotion\.com|dai\.ly|"
    r"ok\.ru|streamable\.com|twitch\.tv|vimeo\.com|9gag\.com|"
    r"bsky\.app|imgur\.com|vk\.com|bandcamp\.com|dropbox\.com|"
    r"drive\.google\.com|mediafire\.com|mega\.nz|pixeldrain\.com)"
    r"(?:/\S*)?", re.IGNORECASE)


def _x_extract_urls(text):
    """All URLs in text: full https:// links plus bare-domain
    links to supported hosts (normalized to https://)."""
    found = []
    seen = set()
    for m in URL_RE.finditer(text or ""):
        u = _x_clean_url(m.group(0))
        if u and u not in seen:
            seen.add(u)
            found.append(u)
    for m in _BARE_URL_RE.finditer(text or ""):
        u = "https://" + _x_clean_url(m.group(0))
        if u not in seen and not any(u in f for f in found):
            seen.add(u)
            found.append(u)
    return found


def _x_first_supported_url(text):
    """First supported-platform URL in text, or None."""
    for url in _x_extract_urls(text):
        host = url.split("://", 1)[-1].split("/", 1)[0].lower()
        if any(h in host for h in _X_SUPPORTED_HOSTS):
            return url
    return None


@bot.message_handler(
    func=_x_is_group_message,
    content_types=["text", "photo", "video", "document", "animation"])
@bot.channel_post_handler(
    func=_x_is_group_message,
    content_types=["text", "photo", "video", "document", "animation"])
def _x_group_handler(message):
    """Group/channel auto-download (نور, 2026-12-05): ANY message
    containing a supported link downloads immediately — even with
    extra text around the link, no "do you want to download?"
    prompt. Reply-تحميل remains as an additional path. Guards:
    via_bot and bot senders are filtered by _x_is_group_message;
    the bot's own channel posts carry its username in the caption
    and are skipped here. Coalescing + file_id cache in the normal
    download flow make reposted links instant."""
    text = message.text or message.caption or ""
    if "@Dmanager_app" in text:
        return  # our own post/caption — never react to ourselves
    user = getattr(message, "from_user", None)
    if user is None:
        # Anonymous channel post: act under the chat id so the
        # normal flow (gate/tracking/job manager) works unchanged.
        from types import SimpleNamespace
        user = SimpleNamespace(id=message.chat.id, is_bot=False,
                               first_name="channel")
    reply = getattr(message, "reply_to_message", None)
    # (c) Reply "تحميل" to a message containing a link -> download it.
    if reply is not None and _x_has_dl_word(text):
        url = _x_first_supported_url(
            reply.text or getattr(reply, "caption", "") or "")
        if url:
            fake = _x_fake_message(
                message.chat, user, url, reply.message_id)
            download_handler(fake)
            return
    # Any supported link in the message -> download now.
    url = _x_first_supported_url(text)
    if not url:
        return
    fake = _x_fake_message(message.chat, user, url, message.message_id)
    download_handler(fake)


# --- 4) YouTube watchlist --------------------------------------------------

def _x_watch_load():
    try:
        with open(_X_WATCHLIST_PATH, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            data.setdefault("users", {})
            data.setdefault("seen", {})
            data.setdefault("titles", {})
            data.setdefault("useen", {})
            data.setdefault("handles", {})
            return data
    except Exception:
        pass
    return {"users": {}, "seen": {}, "titles": {},
            "useen": {}, "handles": {}}


def _x_watch_save(data):
    try:
        with open(_X_WATCHLIST_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
    except Exception as e:
        print(f"[watch] save failed: {e}", flush=True)


_X_WARP_CACHE = {"proxy": None, "ts": 0.0}


def _x_warp_proxy():
    # ensure_warp() re-verifies the tunnel on every call; cache the
    # proxy for 3 minutes so search/captions/resolve stay fast.
    # Negative results cache for 60s too — a dead tunnel must not
    # make every fetch pay ensure_warp's endpoint retries.
    now = time.monotonic()
    if _X_WARP_CACHE["proxy"] and now - _X_WARP_CACHE["ts"] < 180:
        return _X_WARP_CACHE["proxy"]
    if not _X_WARP_CACHE["proxy"] and _X_WARP_CACHE["ts"] \
            and now - _X_WARP_CACHE["ts"] < 60:
        return None
    proxy = None
    try:
        proxy = _ensure_warp() if _ensure_warp else None
    except Exception:
        proxy = None
    _X_WARP_CACHE["proxy"] = proxy
    _X_WARP_CACHE["ts"] = now
    return proxy


def _x_ydl_opts(extra=None):
    # yt-dlp options that work from the Botkeep egress IP: WARP proxy +
    # Chrome impersonation (same routes the download paths use), with
    # hard timeouts so a walled request fails fast instead of hanging.
    opts = {
        "quiet": True,
        "no_warnings": True,
        "socket_timeout": 20,
        "retries": 1,
        "extractor_retries": 1,
    }
    proxy = _x_warp_proxy()
    if proxy:
        opts["proxy"] = proxy
    try:
        target = _impersonate_chrome()
        if target:
            opts["impersonate"] = target
    except Exception:
        pass
    if extra:
        opts.update(extra)
    return opts


def _x_resolve_channel(raw):
    raw = (raw or "").strip()
    if not raw:
        return None, None
    m = re.search(r"(UC[\w-]{22})", raw)
    if m:
        return m.group(1), None
    url = raw
    if url.startswith("@"):
        url = f"https://www.youtube.com/{url}"
    elif not url.startswith("http"):
        url = f"https://www.youtube.com/@{url}"
    # Fast path: the channel page HTML carries the channelId. Try the
    # direct route first (fast), then WARP.
    for _use_proxy in (False, True):
        try:
            proxies = None
            if _use_proxy:
                try:
                    proxy = _ensure_warp() if _ensure_warp else None
                    if proxy:
                        proxies = {"http": proxy, "https": proxy}
                except Exception:
                    pass
            r = requests.get(
                url, timeout=12, proxies=proxies,
                headers={"User-Agent": "Mozilla/5.0", "Accept-Language": "en"},
            )
            if r.status_code == 200:
                m2 = re.search(r'"(?:channelId|externalId)":"(UC[\w-]{22})"', r.text)
                if m2:
                    t2 = re.search(r'<meta property="og:title" content="([^"]+)"', r.text)
                    return m2.group(1), (t2.group(1) if t2 else None)
        except Exception as e:
            print(f"[watch] html resolve failed {raw!r} proxy={_use_proxy}: {e}", flush=True)
    try:
        with YoutubeDL(_x_ydl_opts({"extract_flat": True, "skip_download": True})) as ydl:
            info = ydl.extract_info(url, download=False)
        cid = (info or {}).get("channel_id") or (info or {}).get("id")
        title = (info or {}).get("channel") or (info or {}).get("title")
        if cid and str(cid).startswith("UC"):
            return cid, title
    except Exception as e:
        print(f"[watch] resolve failed {raw!r}: {e}", flush=True)
    return None, None


def _x_parse_rss(xml_text):
    import xml.etree.ElementTree as ET

    ns = {
        "atom": "http://www.w3.org/2005/Atom",
        "yt": "http://www.youtube.com/xml/schemas/2015",
    }
    entries = []
    title = None
    try:
        root = ET.fromstring(xml_text)
    except Exception:
        return title, entries
    t = root.find("atom:title", ns)
    if t is not None:
        title = t.text
    for e in root.findall("atom:entry", ns):
        vid = e.find("yt:videoId", ns)
        ttl = e.find("atom:title", ns)
        if vid is not None and vid.text:
            entries.append(
                {"id": vid.text, "title": (ttl.text if ttl is not None else "") or ""}
            )
    return title, entries


def _x_fetch_rss(channel_id):
    try:
        r = requests.get(
            f"https://www.youtube.com/feeds/videos.xml?channel_id={channel_id}",
            timeout=20,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        if r.status_code != 200:
            return None, []
        return _x_parse_rss(r.text)
    except Exception as e:
        print(f"[watch] rss failed {channel_id}: {e}", flush=True)
        return None, []


@bot.message_handler(commands=["follow"])
def _x_follow(message):
    if _gate_blocks(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "الاستخدام: /follow <رابط القناة أو @المعرف>")
        return
    notice = bot.reply_to(message, "جارٍ البحث عن القناة ⏳")
    cid, title = _x_resolve_channel(parts[1])
    try:
        bot.delete_message(message.chat.id, notice.message_id)
    except Exception:
        pass
    if not cid:
        bot.reply_to(message, "معرفتش أوصل للقناة. اتأكد من الرابط أو المعرف.")
        return
    uid = str(message.from_user.id)
    with _X_WATCH_LOCK:
        data = _x_watch_load()
        mine = data["users"].setdefault(uid, [])
        if cid in mine:
            bot.reply_to(message, "أنت متابع القناة دي أصلاً ✅")
            return
        if len(mine) >= 10:
            bot.reply_to(message, "وصلت لحد 10 قنوات. الغي متابعة واحدة الأول بـ /unfollow")
            return
        mine.append(cid)
        feed_title, entries = _x_fetch_rss(cid)
        title = title or feed_title
        if title:
            data["titles"][cid] = title
        # Cache handle -> cid so /unfollow works during a
        # resolve outage (audit 2026-12-05).
        _hm = re.search(r"@([\w.\-]+)", parts[1])
        if _hm:
            data.setdefault("handles", {})[_hm.group(1).lower()] = cid
        # First follow: mark the current backlog as seen for
        # THIS user (no downloads). Per-user seen (audit
        # 2026-12-05: global seen-before-delivery lost videos).
        useen = data.setdefault("useen", {}).setdefault(uid, {})
        useen[cid] = [e["id"] for e in entries][-200:]
        seen = data["seen"].setdefault(cid, [])
        for e in entries:
            if e["id"] not in seen:
                seen.append(e["id"])
        _x_watch_save(data)
    bot.reply_to(
        message,
        f"✅ بتابع دلوقتي: {title or cid}\nأي فيديو جديد هحملهولك هنا تلقائياً.",
    )


@bot.message_handler(commands=["unfollow"])
def _x_unfollow(message):
    if _gate_blocks(message):
        return
    parts = (message.text or "").split(maxsplit=1)
    if len(parts) < 2:
        bot.reply_to(message, "الاستخدام: /unfollow <رابط القناة أو @المعرف>")
        return
    uid = str(message.from_user.id)
    raw = parts[1].strip()
    with _X_WATCH_LOCK:
        data = _x_watch_load()
        mine = data["users"].get(uid, [])
        cid = None
        # Offline matches first (audit 2026-12-05: a resolve
        # outage made followed channels report "not followed"):
        # direct UC id, cached handle, stored title.
        _ucm = re.search(r"(UC[\w-]{22})", raw)
        if _ucm and _ucm.group(1) in mine:
            cid = _ucm.group(1)
        if not cid:
            _hm = re.search(r"@([\w.\-]+)", raw) or re.match(
                r"([\w.\-]+)$", raw)
            if _hm:
                _hc = (data.get("handles") or {}).get(
                    _hm.group(1).lower())
                if _hc and _hc in mine:
                    cid = _hc
        if not cid:
            for _c in mine:
                if (data.get("titles") or {}).get(_c, "").strip().lower() \
                        == raw.strip().lower():
                    cid = _c
                    break
        if not cid:
            # Legacy follows (pre handle-cache) have no cached
            # handle: match @handle against stored titles,
            # normalized; a unique prefix match (>=4 chars)
            # counts, ambiguity does not.
            _hm2 = re.search(r"@([\w.\-]+)", raw)
            if _hm2:
                _h = re.sub(r"[^a-z0-9]", "", _hm2.group(1).lower())
                _matches = []
                for _c in mine:
                    _t = re.sub(r"[^a-z0-9]", "",
                                (data.get("titles") or {}).get(_c, "").lower())
                    if _t and (_t == _h
                               or (len(_h) >= 4 and _t.startswith(_h))):
                        _matches.append(_c)
                if len(_matches) == 1:
                    cid = _matches[0]
    if not cid:
        cid, _title = _x_resolve_channel(raw)
    with _X_WATCH_LOCK:
        data = _x_watch_load()
        mine = data["users"].get(uid, [])
        if cid and cid in mine:
            mine.remove(cid)
            _x_watch_save(data)
            bot.reply_to(message, "تمام، لغيت المتابعة ✅")
        else:
            bot.reply_to(message, "القناة دي مش في متابعاتك.")


@bot.message_handler(commands=["myfollows"])
def _x_myfollows(message):
    if _gate_blocks(message):
        return
    uid = str(message.from_user.id)
    with _X_WATCH_LOCK:
        data = _x_watch_load()
        mine = list(data["users"].get(uid, []))
        titles = dict(data.get("titles", {}))
    if not mine:
        bot.reply_to(message, "مش متابع أي قناة. ابدأ بـ /follow <رابط القناة>")
        return
    lines = ["📺 قنواتك المتابَعة:"]
    for i, cid in enumerate(mine, 1):
        lines.append(f"{i}. {titles.get(cid) or cid}")
    bot.reply_to(message, "\n".join(lines))


def _x_watch_cycle():
    with _X_WATCH_LOCK:
        data = _x_watch_load()
        users = {u: list(cs) for u, cs in data["users"].items()}
    channels = set()
    for cs in users.values():
        channels.update(cs)
    for cid in channels:
        _title, entries = _x_fetch_rss(cid)
        if not entries:
            continue
        subscribers = [u for u, cs in users.items() if cid in cs]
        for uid in subscribers:
            # Gate-denied subscribers are skipped WITHOUT
            # marking seen (audit 2026-12-05: seen-before-
            # delivery permanently lost videos for blocked or
            # gated users). No gate spam from the watcher.
            try:
                if not _gate_allowed(int(uid)):
                    continue
            except Exception:
                continue
            with _X_WATCH_LOCK:
                data = _x_watch_load()
                useen = data.setdefault("useen", {}).setdefault(uid, {})
                if cid not in useen:
                    useen[cid] = list(
                        (data.get("seen") or {}).get(cid, []))
                    _x_watch_save(data)
                seen_set = set(useen[cid])
                unseen = [e for e in entries
                          if e["id"] not in seen_set]
                # Oldest unseen first, max 3 per cycle (audit:
                # newest-first bursts starved older videos off
                # the RSS window).
                # Oldest-first, up to 10 per cycle (audit
                # F13: a 3-cap newest-first starved bursts;
                # the lane architecture queues downloads, so
                # delivering the burst is safe).
                batch = list(reversed(unseen))[:10]
            for entry in batch:
                url = f"https://www.youtube.com/watch?v={entry['id']}"
                delivered = False
                try:
                    notice = bot.send_message(
                        int(uid), f"📺 فيديو جديد: {entry['title'][:80]}"
                    )
                    fake = _x_fake_message(
                        notice.chat, notice.from_user or _x_watch_user(uid),
                        url, notice.message_id,
                    )
                    # download_handler gates on from_user; use a stub with id.
                    fake.from_user = _x_watch_user(uid)
                    download_handler(fake)
                    delivered = True
                except Exception as e:
                    print(f"[watch] deliver failed uid={uid}: {e}", flush=True)
                if delivered:
                    with _X_WATCH_LOCK:
                        data = _x_watch_load()
                        lst = data.setdefault("useen", {}) \
                            .setdefault(uid, {}).setdefault(cid, [])
                        if entry["id"] not in lst:
                            lst.append(entry["id"])
                        data["useen"][uid][cid] = lst[-200:]
                        _x_watch_save(data)


def _x_watch_user(uid):
    from types import SimpleNamespace

    return SimpleNamespace(id=int(uid), is_bot=False, first_name="", username=None)


def _x_watch_loop():
    time.sleep(60)
    while True:
        try:
            _x_watch_cycle()
        except Exception as e:
            print(f"[watch] cycle failed: {e}", flush=True)
        time.sleep(1800)


threading.Thread(target=_x_watch_loop, daemon=True).start()


# --- 5) Summarize / translate ----------------------------------------------

_X_STOPWORDS = {
    "في", "من", "إلى", "على", "أن", "إن", "ما", "لا", "هو", "هي", "كان",
    "the", "a", "an", "and", "or", "to", "of", "in", "is", "it", "i", "you",
    "that", "this", "for", "on", "are", "with", "as", "at", "be", "have",
}


def _x_summarize(text, max_sentences=5):
    sentences = [
        s.strip() for s in re.split(r"(?<=[.!؟?])\s+|\n+", text or "") if len(s.strip()) > 15
    ]
    if not sentences:
        return ""
    if len(sentences) <= max_sentences:
        return " ".join(sentences)
    freq = {}
    for s in sentences:
        for w in re.findall(r"[\w\u0600-\u06FF]+", s.lower()):
            if w not in _X_STOPWORDS and len(w) > 2:
                freq[w] = freq.get(w, 0) + 1
    scored = []
    for idx, s in enumerate(sentences):
        words = [w for w in re.findall(r"[\w\u0600-\u06FF]+", s.lower()) if w in freq]
        score = sum(freq[w] for w in words) / max(len(words), 1) ** 0.5 if words else 0
        scored.append((score, idx, s))
    top = sorted(scored, reverse=True)[:max_sentences]
    top.sort(key=lambda x: x[1])
    return " ".join(s for _sc, _i, s in top)


def _x_is_arabic(text):
    if not text:
        return False
    ar = len(re.findall(r"[\u0600-\u06FF]", text))
    letters = len(re.findall(r"[A-Za-z\u0600-\u06FF]", text))
    return letters > 0 and ar / letters > 0.3


def _x_translate_ar(text):
    """Translate to Arabic: gtx direct -> gtx via WARP ->
    Gemini (audit 2026-12-05: a gtx 429 HTML page crashed
    r.json() and silently degraded summaries to English)."""
    out = []
    chunks = [text[i:i + 1400] for i in range(0, len(text), 1400)]
    for chunk in chunks:
        got = None
        for _use_warp in (False, True):
            try:
                proxies = None
                if _use_warp:
                    _proxy = _x_warp_proxy()
                    if not _proxy:
                        continue
                    proxies = {"http": _proxy, "https": _proxy}
                r = requests.get(
                    "https://translate.googleapis.com/translate_a/single",
                    params={"client": "gtx", "sl": "auto", "tl": "ar", "dt": "t", "q": chunk},
                    proxies=proxies, timeout=20,
                )
                if r.status_code != 200:
                    print(f"[summary] gtx http {r.status_code} "
                          f"warp={_use_warp}", flush=True)
                    continue
                data = r.json()
                got = "".join(seg[0] for seg in data[0] if seg and seg[0])
                if got:
                    break
            except Exception as e:
                print(f"[summary] gtx failed warp={_use_warp}: {e}",
                      flush=True)
                continue
        if not got:
            got = _x_gemini_call([{"text":
                "ترجم النص التالي إلى العربية ترجمة دقيقة، "
                "ولا تضف أي شرح أو مقدمة:\n\n" + chunk}])
        if not got:
            return None
        out.append(got)
    return "".join(out)


def _x_fetch_captions(url):
    # Read the subtitle track URLs from the video info and fetch the
    # json3 directly: yt-dlp's own subtitle download raises on a 429
    # for one language and loses every other language with it. Several
    # egress routes are tried because timedtext rate-limits per IP and
    # some player clients return no caption tracks at all.
    diag = {"steps": []}
    global _X_LAST_CAPTION_DIAG
    _X_LAST_CAPTION_DIAG = diag

    def _info_for(opts, label):
        try:
            with YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
            subs = {}
            subs.update((info or {}).get("automatic_captions") or {})
            subs.update((info or {}).get("subtitles") or {})
            diag["steps"].append(
                {"route": label, "info": bool(info), "langs": sorted(subs)[:12]}
            )
            return info
        except Exception as e:
            diag["steps"].append({"route": label, "error": str(e)[:200]})
            print(f"[summary] info failed ({label}): {e}", flush=True)
            return None

    def _sub_url(info):
        if not info:
            return None
        subs = {}
        subs.update(info.get("automatic_captions") or {})
        subs.update(info.get("subtitles") or {})
        if not subs:
            return None
        lang = next(
            (l for l in ("ar", "en", "en-orig") if l in subs),
            next(iter(subs), None),
        )
        if not lang:
            return None
        for ext in ("json3", "srv3", "vtt"):
            fmt = next((f for f in subs[lang] if f.get("ext") == ext), None)
            if fmt and fmt.get("url"):
                return fmt["url"], ext
        return None

    def _fetch(sub_url, use_proxy):
        proxies = None
        if use_proxy:
            try:
                proxy = _ensure_warp() if _ensure_warp else None
                if proxy:
                    proxies = {"http": proxy, "https": proxy}
            except Exception:
                pass
        return requests.get(
            sub_url, timeout=30, proxies=proxies,
            headers={"User-Agent": "Mozilla/5.0"},
        )

    try:
        found = _sub_url(_info_for(_x_ydl_opts({"skip_download": True}), "warp+imp"))
        if not found:
            # The web player client is the one that carries caption
            # tracks; other clients often return none.
            web_opts = _x_ydl_opts({
                "skip_download": True,
                "extractor_args": {"youtube": {"player_client": ["web", "tv"]}},
            })
            found = _sub_url(_info_for(web_opts, "web-client"))
        if not found:
            plain = {"quiet": True, "no_warnings": True, "skip_download": True,
                     "socket_timeout": 20, "retries": 1,
                     "extractor_args": {"youtube": {"player_client": ["web"]}}}
            found = _sub_url(_info_for(plain, "direct-web"))
        if not found:
            diag["result"] = "no_tracks"
            print("[summary] no caption tracks in info", flush=True)
            return None
        sub_url, ext = found
        diag["ext"] = ext
        diag["sub_host"] = sub_url.split("/")[2] if "://" in sub_url else "?"
        diag["sub_has_tlang"] = "tlang=" in sub_url
        r = _fetch(sub_url, True)
        diag["fetch1"] = r.status_code
        if r.status_code == 429 and _rotate_warp:
            try:
                _rotate_warp()
                r = _fetch(sub_url, True)
                diag["fetch2"] = r.status_code
            except Exception:
                pass
        if r.status_code != 200:
            r = _fetch(sub_url, False)
            diag["fetch3"] = r.status_code
        if r.status_code != 200:
            diag["result"] = f"http_{r.status_code}"
            print(f"[summary] captions http {r.status_code}", flush=True)
            return None
        if ext == "json3":
            data = r.json()
            parts = []
            for event in data.get("events") or []:
                for seg in event.get("segs") or []:
                    if seg.get("utf8"):
                        parts.append(seg["utf8"])
            text = re.sub(r"\s+", " ", "".join(parts)).strip()
        elif ext == "srv3":
            text = re.sub(r"<[^>]+>", " ", r.text)
            text = re.sub(r"\s+", " ", text).strip()
        else:  # vtt
            lines = [
                ln for ln in r.text.splitlines()
                if ln and "-->" not in ln and not ln.strip().isdigit()
                and not ln.startswith(("WEBVTT", "Kind:", "Language:"))
            ]
            text = re.sub(r"<[^>]+>", "", " ".join(lines))
            text = re.sub(r"\s+", " ", text).strip()
        diag["result"] = "ok"
        diag["text_len"] = len(text or "")
        return text or None
    except Exception as e:
        diag["result"] = f"exception: {str(e)[:200]}"
        print(f"[summary] captions failed: {e}", flush=True)
        return None


_X_LAST_CAPTION_DIAG = {}


@app.route("/selftest/gemini")
def _selftest_gemini():
    has_key = bool(os.environ.get("GEMINI_API_KEY", "").strip())
    out = _x_gemini_summarize("https://www.youtube.com/watch?v=dQw4w9WgXcQ") if has_key else None
    return jsonify({"key_present": has_key, "ok": bool(out), "sample": (out or "")[:300], "error": _X_GEMINI_LAST_ERROR})


@app.route("/selftest/captions")
def _selftest_captions():
    url = request.args.get("url") or "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    text = _x_fetch_captions(url)
    return jsonify({"ok": bool(text), "diag": _X_LAST_CAPTION_DIAG})


def _x_filehost_probe(url):
    """Selftest proof for a file host: resolve + fetch <=1MB
    (proves the route without downloading a 670MB sample)."""
    kind = _x_filehost_kind(url) or "direct"
    if kind == "pixeldrain":
        _targets = _x_resolve_pixeldrain(url)
        _direct, _name, _size = _targets[0]
        _fid = _x_pixeldrain_file_id(_direct)
        _route = ""
        _ok = False
        for _label, _form, _sess in _x_pixeldrain_candidates(
                _fid, url):
            try:
                _x_pixeldrain_probe(
                    _fid, _form, _sess, url,
                    probe_bytes=1024 * 1024)
                _route = _label
                _ok = True
                break
            except Exception:
                continue
        if not _ok:
            # Multi-file zip form is the last rung before captcha.
            try:
                _got = _x_pixeldrain_zip_stream(
                    _fid, lambda _b: None, size_hint=_size,
                    name_hint=_name, referer=url)
                _ok = _got == _size
                _route = "zip-form"
            except Exception:
                _ok = False
        return {"ok": _ok, "route": _route,
                "name": _name, "size_mb": round(_size / 1048576, 1)}
    if kind == "mega":
        _targets = _x_resolve_mega(url)
        _direct, _name, _size, _sess = _targets[0]
        _r2 = requests.get(_direct, headers={"Range": "bytes=0-1048575"},
                           timeout=30)
        return {"ok": _r2.status_code in (200, 206),
                "name": _name, "size_mb": round(_size / 1048576, 1)}
    _files, _title = _x_filehost_media(url)
    return {"ok": bool(_files), "files": len(_files),
            "title": (_title or "")[:60]}


def _x_zip_list_probe(url):
    """Selftest proof for ranged ZIP extraction: resolve the
    Pixeldrain sample (639MB zip) and parse its central
    directory via Range reads only — proves the oversize-ZIP
    route from this egress without extracting anything."""
    _targets = _x_resolve_pixeldrain(url)
    _direct, _name, _size = _targets[0]
    total = int(_size or 0)
    src = _x_pixeldrain_range_source(
        _x_pixeldrain_file_id(_direct), total, referer=url)
    entries = _x_zip_parse_cd(src, total)
    real = [e for e in entries if not e["name"].endswith("/")]
    return {"ok": bool(real), "entries": len(real),
            "size_mb": round(total / 1048576, 1),
            "first": [e["name"][:40] for e in real[:3]]}


@app.route("/selftest/witanime")
def _selftest_witanime():
    # Probe (2026-12-06): can Botkeep egress read witanime.site
    # pages (Cloudflare challenges datacenter IPs)? Tries direct
    # and WARP with a browser UA + referer chain; reports status,
    # episode-link count and gate hashes found. Read-only.
    import requests as _rq
    _ua = ("Mozilla/5.0 (Linux; Android 14; SM-S918B) "
           "AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/120.0.0.0 Mobile Safari/537.36")
    _targets = {
        "anime": "https://witanime.site/anime/black-clover-2nd-season",
        "watch": "https://witanime.site/watch/black-clover-2nd-season/1",
    }
    out = {}
    _warp = None
    try:
        _warp = _ensure_warp() if _ensure_warp else None
    except Exception:
        _warp = None
    for _name, _u in _targets.items():
        for _route, _px in (("direct", None), ("warp", _warp)):
            if _route == "warp" and not _px:
                continue
            _key = f"{_name}_{_route}"
            try:
                _t0 = time.monotonic()
                _r = _rq.get(_u, headers={
                    "User-Agent": _ua,
                    "Referer": "https://witanime.site/",
                    "Accept-Language": "ar,en;q=0.8",
                }, proxies=({"http": _px, "https": _px}
                            if _px else None), timeout=25)
                _html = _r.text or ""
                out[_key] = {
                    "status": _r.status_code,
                    "secs": round(time.monotonic() - _t0, 1),
                    "bytes": len(_html),
                    "cf_challenge": "Just a moment" in _html[:2000],
                    "episodes": len(set(re.findall(
                        r"/watch/black-clover-2nd-season/(\d+)",
                        _html))),
                    "stream_gates": len(set(re.findall(
                        r"stream-gate/([a-f0-9]{64})", _html))),
                    "download_gates": len(set(re.findall(
                        r"download-gate/([a-f0-9]{64})", _html))),
                }
                if _key == "watch_direct" and _r.status_code == 200:
                    # Gate discovery: how does the page obtain its
                    # stream/download gates? Report script sources,
                    # fetch/API hints and data-* server markers.
                    _snaps = re.findall(
                        r'wire:snapshot="([^"]{0,200})"', _html)
                    _hexes = sorted(set(re.findall(
                        r'\b[a-f0-9]{64}\b', _html)))
                    # Decode Livewire snapshots (HTML-escaped JSON)
                    # and report their structure: component names,
                    # data keys, and any URL/gate-like values.
                    import html as _htmllib
                    _snap_info = []
                    for _raw in re.findall(
                            r'wire:snapshot="([^"]+)"', _html):
                        try:
                            _sj = json.loads(
                                _htmllib.unescape(_raw))
                        except Exception:
                            continue
                        _data = _sj.get("data") or {}
                        _memo = _sj.get("memo") or {}
                        _vals = []

                        def _walk(_o, _depth=0):
                            if _depth > 6 or len(_vals) > 40:
                                return
                            if isinstance(_o, dict):
                                for _k, _v in _o.items():
                                    _walk(_v, _depth + 1)
                            elif isinstance(_o, list):
                                for _v in _o[:20]:
                                    _walk(_v, _depth + 1)
                            elif isinstance(_o, str) and (
                                    "gate" in _o or "http" in _o
                                    or re.fullmatch(
                                        r"[a-f0-9]{64}", _o)):
                                _vals.append(_o[:160])

                        _walk(_data)
                        _snap_info.append({
                            "name": _memo.get("name"),
                            "keys": sorted(_data.keys())[:30],
                            "hits": _vals[:20],
                        })
                    out["watch_hints"] = {
                        "scripts": re.findall(
                            r'<script[^>]+src="([^"]+)"',
                            _html)[:20],
                        "api_hints": sorted(set(re.findall(
                            r'["\']((?:/api|/watch|/ajax)[^"\']{0,80})["\']',
                            _html)))[:30],
                        "server_words": sorted(set(re.findall(
                            r'(?i)(mega|mediafire|gofile|workupload|'
                            r'mp4upload|yonaplay|hgcloud|videa|'
                            r'4shared|wtsrv)', _html)))[:20],
                        "data_attrs": sorted(set(re.findall(
                            r'data-([a-z\-]{2,30})=', _html)))[:30],
                        "gate_word": _html.lower().count("gate"),
                        "fetch_word": _html.count("fetch("),
                        "wire_clicks": sorted(set(re.findall(
                            r'wire:click="([^"]{0,80})"',
                            _html)))[:30],
                        "snapshots": len(_snaps),
                        "snapshot_heads": [
                            s[:120] for s in _snaps[:3]],
                        "hex64_count": len(_hexes),
                        "csrf": bool(re.search(
                            r'name="_token"|csrf-token', _html)),
                        "livewire_update": (
                            "/livewire" in _html),
                        "snap_info": _snap_info[:6],
                        "gate_snips": [
                            _html[max(0, _m.start() - 200):
                                  _m.start() + 200]
                            for _m in list(re.finditer(
                                r"(?i)gate", _html))[:3]],
                        "xdata": re.findall(
                            r'x-data="([^"]{0,120})"', _html)[:10],
                        "json_scripts": [
                            _s[:200] for _s in re.findall(
                                r'<script type="application/json"'
                                r'[^>]*>([^<]{0,400})', _html)][:5],
                        "wire_attrs": sorted(set(re.findall(
                            r'wire:([a-z\-]{2,30})', _html)))[:30],
                        "buttons": [
                            re.sub(r"\s+", " ", _b)[:300]
                            for _b in re.findall(
                                r"<button[^>]{0,400}>", _html)][:25],
                        "data_vals": sorted(set(re.findall(
                            r'data-[a-z\-]+="([^"]{8,90})"',
                            _html)))[:40],
                        "token_snips": [
                            re.sub(r"\s+", " ",
                                   _html[max(0, _m.start() - 250):
                                         _m.start() + 250])[:500]
                            for _m in list(re.finditer(
                                r"token", _html))[:6]],
                        "servers_snips": [
                            re.sub(r"\s+", " ",
                                   _html[max(0, _m.start() - 250):
                                         _m.start() + 600])[:850]
                            for _m in list(re.finditer(
                                r"servers|Servers", _html))[:4]],
                        "alpine_defs": re.findall(
                            r'Alpine\.data\(["\']([^"\']+)',
                            _html)[:10],
                        "turnstile": ("turnstile" in _html.lower()),
                        "player_xdata": [
                            re.sub(r"\s+", " ", _x)[:1500]
                            for _x in re.findall(
                                r'x-data="([^"]{200,4000})"',
                                _html)][:2],
                    }
                    # Fetch the app JS bundle for endpoint hints.
                    try:
                        _js = _rq.get(
                            "https://witanime.site/build/assets/"
                            "app-DcaD86AR.js", headers={
                                "User-Agent": _ua,
                                "Referer": _u,
                            }, timeout=25)
                        _jt = _js.text or ""
                        out["app_js"] = {
                            "status": _js.status_code,
                            "bytes": len(_jt),
                            "endpoints": sorted(set(re.findall(
                                r'["\'](/[\w\-/]{3,80})["\']',
                                _jt)))[:60],
                            "gate_snips": [
                                _jt[max(0, _m.start() - 150):
                                    _m.start() + 150]
                                for _m in list(re.finditer(
                                    r"(?i)stream-gate|download-gate",
                                    _jt))[:3]],
                            "source_ctx": [
                                _jt[max(0, _m.start() - 400):
                                    _m.start() + 1200]
                                for _m in list(re.finditer(
                                    r"stream-source",
                                    _jt))[:2]],
                            "load_ctx": [
                                _jt[max(0, _m.start() - 300):
                                    _m.start() + 900]
                                for _m in list(re.finditer(
                                    r"sourcesLoaded|loadSources|"
                                    r"fetchSources|turnstile",
                                    _jt))[:4]],
                            "sources_url_ctx": [
                                _jt[max(0, _m.start() - 500):
                                    _m.start() + 1500]
                                for _m in list(re.finditer(
                                    r"sourcesUrl",
                                    _jt))[:3]],
                        }
                    except Exception as _je:
                        out["app_js"] = {"error": str(_je)[:120]}
            except Exception as _e:
                out[_key] = {"ok": False, "error": str(_e)[:150]}
    return jsonify(out)






@app.route("/selftest/witanime4")
def _selftest_witanime4():
    import glob as _glob
    out = {}
    try:
        out["whoami"] = subprocess.run(["id"], capture_output=True,
                                       text=True, timeout=10).stdout.strip()
    except Exception as e:
        out["whoami"] = str(e)[:100]
    bins = _glob.glob(os.path.join(DOWNLOAD_DIR, "pylibs", "pw-browsers",
                                   "*", "*", "chrome-headless-shell"))
    out["bin"] = bins[:1]
    if bins:
        try:
            r = subprocess.run(["ldd", bins[0]], capture_output=True,
                               text=True, timeout=30)
            out["ldd_missing"] = [l.strip() for l in
                                  (r.stdout or "").splitlines()
                                  if "not found" in l]
            r2 = subprocess.run([bins[0], "--version"],
                                capture_output=True, text=True, timeout=30)
            out["version_rc"] = r2.returncode
            out["version_out"] = ((r2.stdout or "") +
                                  (r2.stderr or ""))[:500]
        except Exception as e:
            out["ldd_err"] = str(e)[:200]
    try:
        r3 = subprocess.run(["apt-get", "--version"], capture_output=True,
                            text=True, timeout=15)
        out["apt_rc"] = r3.returncode
    except Exception as e:
        out["apt_err"] = str(e)[:100]
    try:
        _du = subprocess.run(["du", "-sh", os.path.join(DOWNLOAD_DIR,
                                                        "pylibs")],
                             capture_output=True, text=True, timeout=60)
        out["pylibs_du"] = (_du.stdout or "").strip()
    except Exception:
        pass
    return jsonify(out)


_WA3_RESULT = {}


@app.route("/selftest/witanime3")
def _selftest_witanime3():
    slug = request.args.get("slug", "black-clover-2nd-season")
    ep = request.args.get("ep", "1")
    if request.args.get("async"):
        def _run():
            try:
                h, q, d = _wa_browser_resolve(slug, ep)
                _WA3_RESULT["r"] = {"host": h, "quality": q,
                                    "debug": d, "done": True}
            except Exception as e:
                _WA3_RESULT["r"] = {"error": str(e)[:300],
                                    "done": True}
        _WA3_RESULT["r"] = {"done": False}
        threading.Thread(target=_run, daemon=True).start()
        return jsonify({"started": True})
    host, quality, dbg = _wa_browser_resolve(slug, ep)
    return jsonify({"host": host, "quality": quality, "debug": dbg})


@app.route("/selftest/witanime3result")
def _selftest_witanime3result():
    return jsonify(_WA3_RESULT.get("r", {"done": False}))


@app.route("/selftest/witanime2")
def _selftest_witanime2():
    # Probe v8 (2026-12-06): exercise the sources flow end-to-end
    # read-only: session GET watch page -> GET sources JSON ->
    # POST download-source for the HD token (no file download).
    # Reports structure only (keys, server names, response kinds).
    import requests as _rq
    _ua = ("Mozilla/5.0 (Linux; Android 14; SM-S918B) "
           "AppleWebKit/537.36 (KHTML, like Gecko) "
           "Chrome/120.0.0.0 Mobile Safari/537.36")
    _slug = request.args.get("slug", "black-clover-2nd-season")
    _ep = request.args.get("ep", "1")
    _base = "https://witanime.site"
    _watch = f"{_base}/watch/{_slug}/{_ep}"
    out = {}
    try:
        _host, _q = _wa_resolve_episode(_slug, _ep)
        out["resolver_host"] = (_host or "")[:160]
        out["resolver_quality"] = _q
        _cnt, _ttl = _wa_episode_count(_slug)
        out["episode_count"] = _cnt
        out["anime_title"] = _ttl
    except Exception as _we:
        out["resolver_error"] = f"{type(_we).__name__}: {_we}"[:200]
    try:
        _ws = _wa_session()
        _wr = _ws.get(_watch, headers={
            "Referer": f"{_base}/anime/{_slug}"}, timeout=25)
        _wh = _wr.text or ""
        out["mega_in_html"] = _wh.lower().count("mega")
        out["sources_in_html"] = _wh.count("sources")
        _snaps = re.findall(r'wire:snapshot="([^"]+)"', _wh)
        out["snapshots"] = len(_snaps)
        if _snaps:
            import html as _htmllib
            _snap = _htmllib.unescape(_snaps[0])
            out["snap_len"] = len(_snap)
            out["snap_mega"] = _snap.lower().count("mega")
            out["snap_head"] = _snap[:400]
            try:
                _sj = json.loads(_snap)
                _data = (_sj.get("data") or {})
                out["snap_data_keys"] = sorted(_data.keys())[:30]
                out["snap_memo"] = str(
                    (_sj.get("memo") or {}).get("name", ""))[:80]
            except Exception as _se:
                out["snap_parse"] = str(_se)[:120]
    except Exception as _we2:
        out["snap_error"] = f"{type(_we2).__name__}: {_we2}"[:200]
    _s = _rq.Session()
    _s.headers.update({"User-Agent": _ua,
                       "Accept-Language": "ar,en;q=0.8"})

    def _curlcffi_sources(_w, _tok, _uagent, _proxy=None):
        # Browser TLS impersonation: the sources route 404s for
        # plain requests clients (bot-detection middleware).
        from curl_cffi import requests as _crq
        _kw = {"impersonate": "chrome"}
        if _proxy:
            _kw["proxy"] = _proxy
        _cs = _crq.Session(**_kw)
        _gr = _cs.get(_w, headers={"User-Agent": _uagent,
                                    "Referer": _base + "/"},
                       timeout=25)
        _cm = re.search(r'name="csrf-token" content="([^"]+)"',
                        _gr.text or "")
        _ctok = _cm.group(1) if _cm else _tok
        return _cs.post(f"{_w}/sources", headers={
            "Accept": "application/json",
            "X-CSRF-TOKEN": _ctok,
            "Referer": _w,
        }, timeout=25)

    def _cc_variant(_w, _uagent, _mode):
        from curl_cffi import requests as _crq
        from urllib.parse import unquote as _uq
        _imp = {"android": "chrome_android",
                "safari": "safari"}.get(_mode, "chrome")
        _cs = _crq.Session(impersonate=_imp)
        if _mode == "chain":
            _cs.get(_base + "/", headers={
                "User-Agent": _uagent}, timeout=25)
            _cs.get(f"{_base}/anime/{_slug}", headers={
                "User-Agent": _uagent,
                "Referer": _base + "/"}, timeout=25)
        _gh = {"User-Agent": _uagent, "Referer": _base + "/"}
        if _mode == "navigate":
            _gh.update({
                "X-Livewire-Navigate": "true",
                "Accept": "text/html, application/xhtml+xml",
            })
        if _mode == "chain":
            _gh["Referer"] = f"{_base}/anime/{_slug}"
        _gr = _cs.get(_w, headers=_gh, timeout=25)
        if _mode == "warm":
            # Mimic a real browser: fetch page assets before the
            # sources POST (session warm-up / bot-guard signals).
            _assets = re.findall(
                r'(?:src|href)="(https://witanime\.site/[^"]+'
                r'\.(?:js|css)(?:\?[^"]*)?)"', _gr.text or "")
            for _au in _assets[:6]:
                try:
                    _cs.get(_au, headers={
                        "User-Agent": _uagent,
                        "Referer": _w}, timeout=20)
                except Exception:
                    pass
            time.sleep(1.5)
            _gr = _cs.get(_w, headers=_gh, timeout=25)
        _cm = re.search(r'name="csrf-token" content="([^"]+)"',
                        _gr.text or "")
        _ctok = _cm.group(1) if _cm else ""
        _ph = {"Accept": "application/json", "Referer": _w,
               "X-CSRF-TOKEN": _ctok}
        if _mode == "xhr":
            _ph.update({
                "X-Requested-With": "XMLHttpRequest",
                "Origin": _base,
                "Sec-Fetch-Dest": "empty",
                "Sec-Fetch-Mode": "cors",
                "Sec-Fetch-Site": "same-origin",
            })
        if _mode == "animeref":
            _ph["Referer"] = f"{_base}/anime/{_slug}"
        if _mode == "xsrf":
            _xs = _cs.cookies.get("XSRF-TOKEN", "")
            _ph["X-XSRF-TOKEN"] = _uq(_xs or "")
        if _mode == "jsonbody":
            return _cs.post(f"{_w}/sources", headers=_ph,
                            json={}, timeout=25)
        return _cs.post(f"{_w}/sources", headers=_ph, timeout=25)

    def _warp_rotate_sources(_w, _uagent):
        # Direct egress is IP-blocked on /sources (404) and the
        # current WARP exit is CF-challenged (403): rotate WARP
        # exits until one passes, then POST sources through it.
        from curl_cffi import requests as _crq
        _last = None
        for _i in range(4):
            if _i and _rotate_warp is not None:
                _rotate_warp()
            _cs = _crq.Session(
                impersonate="chrome",
                proxy="socks5://127.0.0.1:1080")
            try:
                _gr = _cs.get(_w, headers={
                    "User-Agent": _uagent,
                    "Referer": _base + "/"}, timeout=25)
            except Exception:
                continue
            if _gr.status_code != 200:
                continue
            _cm = re.search(
                r'name="csrf-token" content="([^"]+)"',
                _gr.text or "")
            _last = _cs.post(f"{_w}/sources", headers={
                "Accept": "application/json",
                "X-CSRF-TOKEN": _cm.group(1) if _cm else "",
                "Referer": _w}, timeout=25)
            if _last.status_code == 200:
                return _last
        if _last is None:
            raise RuntimeError("no warp exit passed CF")
        return _last
    try:
        _r = _s.get(_watch, headers={"Referer": _base + "/"},
                    timeout=25)
        out["watch_status"] = _r.status_code
        _m = re.search(r'name="csrf-token" content="([^"]+)"',
                       _r.text or "")
        _csrf = _m.group(1) if _m else ""
        out["csrf_found"] = bool(_csrf)
        _attempts = [
            ("POST exact", lambda: _s.post(
                f"{_watch}/sources", headers={
                    "Accept": "application/json",
                    "X-CSRF-TOKEN": _csrf,
                }, timeout=25)),
            ("POST browserish", lambda: _s.post(
                f"{_watch}/sources", headers={
                    "Accept": "application/json",
                    "X-CSRF-TOKEN": _csrf,
                    "X-Requested-With": "XMLHttpRequest",
                    "Referer": _watch,
                    "Origin": _base,
                    "Sec-Fetch-Dest": "empty",
                    "Sec-Fetch-Mode": "cors",
                    "Sec-Fetch-Site": "same-origin",
                }, timeout=25)),
            ("POST hajime", lambda: _s.post(
                f"{_base}/watch/hajime-no-ippo/1/sources",
                headers={
                    "Accept": "application/json",
                    "X-CSRF-TOKEN": _csrf,
                    "Referer": f"{_base}/watch/hajime-no-ippo/1",
                }, timeout=25)),
            ("POST curlcffi", lambda: _curlcffi_sources(
                _watch, _csrf, _ua)),
            ("POST curlcffi warp", lambda: _curlcffi_sources(
                _watch, _csrf, _ua,
                _proxy="socks5://127.0.0.1:1080")),
            ("POST cc jsonbody", lambda: _cc_variant(
                _watch, _ua, "jsonbody")),
            ("POST cc xsrf", lambda: _cc_variant(
                _watch, _ua, "xsrf")),
            ("POST cc navigate", lambda: _cc_variant(
                _watch, _ua, "navigate")),
            ("POST cc chain", lambda: _cc_variant(
                _watch, _ua, "chain")),
            ("POST cc android", lambda: _cc_variant(
                _watch, _ua, "android")),
            ("POST cc safari", lambda: _cc_variant(
                _watch, _ua, "safari")),
            ("POST cc xhr", lambda: _cc_variant(
                _watch, _ua, "xhr")),
            ("POST cc animeref", lambda: _cc_variant(
                _watch, _ua, "animeref")),
            ("POST cc warm", lambda: _cc_variant(
                _watch, _ua, "warm")),
            ("POST warp rotate", lambda: _warp_rotate_sources(
                _watch, _ua)),
            ("POST json", lambda: _s.post(
                f"{_watch}/sources", headers={
                    "Referer": _watch,
                    "X-Requested-With": "XMLHttpRequest",
                    "Accept": "application/json",
                    "X-CSRF-TOKEN": _csrf,
                }, json={}, timeout=25)),
            ("POST slash", lambda: _s.post(
                f"{_watch}/sources/", headers={
                    "Referer": _watch,
                    "Accept": "application/json",
                    "X-CSRF-TOKEN": _csrf,
                }, json={}, timeout=25)),
            ("GET livewire", lambda: _s.get(
                f"{_watch}/sources", headers={
                    "Referer": _watch,
                    "Accept": "application/json",
                    "X-Livewire": "true",
                }, timeout=25)),
            ("POST form", lambda: _s.post(
                f"{_watch}/sources", headers={
                    "Referer": _watch,
                    "Accept": "application/json",
                    "X-CSRF-TOKEN": _csrf,
                }, data={"_token": _csrf}, timeout=25)),
        ]
        _r2 = None
        out["attempts"] = {}
        for _an, _fn in _attempts:
            try:
                _rr = _fn()
            except Exception as _ae:
                out["attempts"][_an] = f"err:{_ae}"[:60]
                continue
            out["attempts"][_an] = _rr.status_code
            if _an == "POST exact":
                out["exact_head"] = (_rr.text or "")[:300]
                out["exact_ct"] = _rr.headers.get(
                    "Content-Type", "")
                out["cookies"] = sorted(
                    _s.cookies.get_dict().keys())
                out["exact_headers"] = {
                    k: v[:80] for k, v in
                    _rr.headers.items()
                    if k.lower() in (
                        "x-powered-by", "server", "via",
                        "cf-cache-status", "set-cookie")}
            if _rr.status_code == 200:
                _r2 = _rr
                out["winning_attempt"] = _an
                break
        if _r2 is None:
            _r2 = _rr
        out["sources_status"] = _r2.status_code
        try:
            _j = _r2.json()
        except Exception:
            _j = None
            out["sources_head"] = (_r2.text or "")[:300]
        if isinstance(_j, dict):
            out["sources_keys"] = sorted(_j.keys())[:20]

            def _summ(_o, _depth=0):
                if _depth > 4:
                    return "..."
                if isinstance(_o, dict):
                    return {k: _summ(v, _depth + 1)
                            for k, v in list(_o.items())[:12]}
                if isinstance(_o, list):
                    return [_summ(v, _depth + 1)
                            for v in _o[:4]]
                if isinstance(_o, str) and len(_o) > 80:
                    return _o[:80] + f"...({len(_o)})"
                return _o

            out["sources_shape"] = _summ(_j)
            # Find an HD download token and POST download-source.
            _tokens = []

            def _find(_o, _path=""):
                if isinstance(_o, dict):
                    _tok = _o.get("token")
                    if isinstance(_tok, str) and _tok:
                        _tokens.append((_path, _o))
                    for _k, _v in _o.items():
                        _find(_v, f"{_path}/{_k}")
                elif isinstance(_o, list):
                    for _i, _v in enumerate(_o):
                        _find(_v, f"{_path}[{_i}]")

            _find(_j)
            out["tokens_found"] = len(_tokens)
            out["token_paths"] = [p for p, _ in _tokens[:12]]
            if _tokens:
                _tok = _tokens[0][1]["token"]
                from curl_cffi import requests as _crq2
                _cs2 = _crq2.Session(impersonate="chrome")
                _gr2 = _cs2.get(_watch, headers={
                    "User-Agent": _ua,
                    "Referer": _base + "/"}, timeout=25)
                _cm2 = re.search(
                    r'name="csrf-token" content="([^"]+)"',
                    _gr2.text or "")
                _r3 = _cs2.post(
                    f"{_base}/watch/download-source/{_tok}",
                    headers={"Referer": _watch,
                             "X-CSRF-TOKEN": (
                                 _cm2.group(1) if _cm2 else _csrf),
                             "Accept": "application/json"},
                    timeout=25, allow_redirects=False)
                out["dl_source_status"] = _r3.status_code
                out["dl_source_location"] = (
                    _r3.headers.get("Location", "")[:200])
                out["dl_source_head"] = (_r3.text or "")[:400]
    except Exception as _e:
        out["error"] = str(_e)[:200]
    return jsonify(out)


@app.route("/selftest/platforms")
def _selftest_platforms():
    # Server-egress proof for the custom platform resolvers + the
    # expansion platforms (2026-12-05): runs each end-to-end
    # (fetch + parse + download) on stable public sample links,
    # then deletes the files. "route" notes whether WARP egress
    # was involved where the code path chooses it.
    def _ytdlp_probe(u):
        fn, info = _download_with_ytdlp(u, None)
        return ([fn] if fn else []), (info or {}).get("title", "")

    samples = {
        "threads": ("https://www.threads.com/@thescienceguyx/post/DaIbyRjiEcU", _x_threads_media),
        "kwai": ("https://www.kwai.com/video/5200963256547042993", _x_kwai_media),
        "likee": ("https://l.likee.video/v/6k9C2z", _x_likee_media),
        "snapchat": ("https://www.snapchat.com/spotlight/W7_EDlXWTBiXAEEniNoMPwAAYa2FobHF3b3J3AZ7urGsxAZ7urGsdAAAAAQ", _x_snapchat_media),
        # --- expansion 2026-12-05 (sample URLs filled from live
        # verification; see EXPAND_PROGRESS.md) ---
        "dailymotion": ("https://www.dailymotion.com/video/x2gn20", _ytdlp_probe),
        "okru": ("https://ok.ru/video/264113489238", _ytdlp_probe),
        "streamable": ("https://streamable.com/dnd1", _ytdlp_probe),
        "twitch_clip": ("https://clips.twitch.tv/FunnyCovertPidgeonPeanutButterJellyTime-AKWQDt6_qsKNN6_4", _ytdlp_probe),
        "9gag": ("https://9gag.com/gag/a4nKDRp", _ytdlp_probe),
        "bluesky": ("https://bsky.app/profile/bsky.app/post/3n2opitysuc2j", _ytdlp_probe),
        "imgur": ("https://imgur.com/A61SaA1", _ytdlp_probe),
        "vk": ("https://vk.com/video-22822305_456241862", _ytdlp_probe),
        "bandcamp": ("https://youtube-dl.bandcamp.com/track/youtube-dl-test-song", _ytdlp_probe),
        "dropbox": ("https://www.dropbox.com/s/nelirfsxnmcfbfh/yt-dlp-test.mp4", _x_filehost_media),
        "gdrive": ("https://drive.google.com/file/d/0B9P1L--7Wd2vU3VUVlFnbTgtS2c/view", _x_filehost_media),
        "mediafire": ("https://www.mediafire.com/file/9nkvib7q2disvxf/sample.mp4/file", _x_filehost_media),
        "pixeldrain": ("https://pixeldrain.com/u/DcoxXMox", _x_filehost_probe),
        "zip_ranged": ("https://pixeldrain.com/u/DcoxXMox", _x_zip_list_probe),
        "onedrive": ("https://1drv.ms/u/s!Aiw77soXua44hb4CEu6eSveUl0xUoA", _x_filehost_media),
        "mega": ("https://mega.nz/file/9nsS1SYA#0hPQxENix11Xvy0Z6eTWvBoJaoQcdHAjTY8qjS8WuXs", _x_filehost_probe),
        "direct": ("https://test-videos.co.uk/vids/bigbuckbunny/mp4/h264/720/Big_Buck_Bunny_720_10s_1MB.mp4", _x_filehost_media),
    }
    def _run_probe(name, u, fn):
        _pt0 = time.monotonic()
        try:
            _res = fn(u)
            if isinstance(_res, dict):  # <=1MB probe proof
                return name, {**_res,
                              "secs": round(time.monotonic() - _pt0, 1)}
            files, title = _res
            sizes = []
            for f in files:
                try:
                    sizes.append(os.path.getsize(f))
                except OSError:
                    pass
                try:
                    os.remove(f)
                except OSError:
                    pass
            return name, {"ok": bool(files), "files": len(files),
                          "sizes": sizes, "title": (title or "")[:60],
                          "secs": round(time.monotonic() - _pt0, 1)}
        except Exception as e:
            return name, {"ok": False, "error": str(e)[:200],
                          "secs": round(time.monotonic() - _pt0, 1)}

    # Probes run concurrently under one overall deadline so the
    # endpoint always returns JSON within ~3 minutes: sequentially
    # (and later with a blocking executor shutdown), one hung
    # resolver pushed the whole response past every client/proxy
    # timeout and the endpoint returned nothing (2026-12-07).
    # Results are cached 5 minutes so repeat calls are instant.
    _cache = globals().setdefault("_PLAT_CACHE", {})
    _now = time.time()
    if _cache.get("out") and _now - _cache.get("at", 0) < 300:
        return jsonify({**_cache["out"], "_cached": True})

    def _thumb_probe():
        try:
            _base = os.path.join(
                os.path.dirname(os.path.abspath(__file__)),
                "how-to-use.mp4")
            _tt0 = time.monotonic()
            _thumb = _x_video_thumbnail(_base, duration_hint=10)
            _r = {"ok": bool(_thumb),
                  "size": os.path.getsize(_thumb) if _thumb else 0,
                  "secs": round(time.monotonic() - _tt0, 2)}
            if _thumb:
                os.remove(_thumb)
            return "thumbnail", _r
        except Exception as e:
            return "thumbnail", {"ok": False, "error": str(e)[:200]}

    def _meta_probe():
        try:
            _mtmp = os.path.join(DOWNLOAD_DIR, "selftest_meta.mp4")
            _dl_register_active(_mtmp)
            try:
                subprocess.run(
                    [_x_ffmpeg(), "-y", "-f", "lavfi", "-i",
                     "testsrc2=size=640x360:rate=15:duration=3",
                     "-f", "lavfi", "-i", "sine=frequency=440:duration=3",
                     "-c:v", "libx264", "-preset", "ultrafast",
                     "-c:a", "aac", "-shortest", _mtmp],
                    capture_output=True, timeout=60)
                _meta = _x_probe_video_meta(_mtmp)
                _before = _x_mp4_box_order(_mtmp)
                _fs = _x_mp4_faststart_inplace(_mtmp)
                _after = _x_mp4_box_order(_mtmp)
                _meta2 = _x_probe_video_meta(_mtmp)
                return "video_meta", {
                    "ok": bool(_meta.get("duration", 0) > 2
                               and _meta.get("width") == 640
                               and _fs
                               and _after and _after[0] is not None
                               and _after[1] is not None
                               and _after[0] < _after[1]
                               and _meta2.get("duration", 0) > 2),
                    "duration": round(_meta.get("duration", 0), 1),
                    "width": _meta.get("width"),
                    "height": _meta.get("height"),
                    "faststart": bool(_fs),
                    "probe_s": _meta.get("probe_s")}
            finally:
                try:
                    os.remove(_mtmp)
                except OSError:
                    pass
                _dl_unregister_active(_mtmp)
        except Exception as e:
            return "video_meta", {"ok": False, "error": str(e)[:200]}

    def _botapi_probe():
        try:
            _real_mb = _tree_size(_BOT_API_DATA_DIR) // 1048576
            _fake = os.path.join(DOWNLOAD_DIR, "selftest_botapi")
            _tok = os.path.join(_fake, "123456")
            os.makedirs(os.path.join(_fake, "tmp"), exist_ok=True)
            os.makedirs(os.path.join(_tok, "videos"), exist_ok=True)
            _tnow = time.time()

            def _mk(p, mb, age_s):
                with open(p, "wb") as f:
                    f.write(b"x" * (mb * 1024 * 1024))
                os.utime(p, (_tnow - age_s, _tnow - age_s))

            _mk(os.path.join(_fake, "tmp", "old.tmp"), 3, 7200)
            _mk(os.path.join(_tok, "videos", "old.mp4"), 5, 7200)
            _mk(os.path.join(_tok, "videos", "fresh.mp4"), 2, 10)
            _mk(os.path.join(_tok, "td.binlog"), 1, 7200)
            _freed = _x_prune_botapi_data(
                min_age_s=_BOTAPI_PRUNE_MIN_AGE_S,
                cap_bytes=1024 * 1024, botapi_data=_fake, now=_tnow,
                pressure=True, target_free_bytes=10 ** 12)
            _ok = (
                _freed >= 8 * 1024 * 1024
                and not os.path.exists(
                    os.path.join(_fake, "tmp", "old.tmp"))
                and not os.path.exists(
                    os.path.join(_tok, "videos", "old.mp4"))
                and os.path.exists(
                    os.path.join(_tok, "videos", "fresh.mp4"))
                and os.path.exists(os.path.join(_tok, "td.binlog")))
            _r = {"ok": bool(_ok), "real_mb": _real_mb,
                  "freed_mb": _freed // 1048576}
            shutil.rmtree(_fake, ignore_errors=True)
            return "botapi_prune", _r
        except Exception as e:
            return "botapi_prune", {"ok": False, "error": str(e)[:200]}

    out = {}
    _todo = []
    for name, (u, fn) in samples.items():
        if u.startswith("__SAMPLE_"):
            out[name] = {"ok": False, "error": "no sample configured"}
        else:
            _todo.append((name, u, fn))
    from concurrent.futures import (
        ThreadPoolExecutor as _TPE, wait as _fwait)
    # Single-flight (2026-12-08): overlapping probe runs stack
    # deadline-abandoned zombie downloads until every probe
    # starves (0/24 while the bot itself was healthy). One run
    # at a time; a concurrent caller waits, then serves the
    # fresh cache. Workers 8->4: eight concurrent yt-dlp
    # downloads thrash the 512MB container.
    _lock = globals().setdefault("_PLAT_LOCK", threading.Lock())
    if not _lock.acquire(timeout=175):
        if _cache.get("out"):
            return jsonify({**_cache["out"], "_cached": True,
                            "_running": True})
        return jsonify({"ok": False,
                        "error": "probe run in progress"}), 503
    try:
        if _cache.get("out") and \
                time.time() - _cache.get("at", 0) < 300:
            return jsonify({**_cache["out"], "_cached": True})
        # Heavy probes first (2026-12-08): with a shared 170s
        # deadline, slow probes submitted last starve in the
        # queue behind 100s+ downloads and report false timeouts.
        _heavy = ("okru", "dailymotion", "pixeldrain",
                  "zip_ranged", "mega", "twitch_clip", "vk")
        _todo.sort(key=lambda t: 0 if t[0] in _heavy else 1)
        _ex = _TPE(max_workers=6)
        _futs = {_ex.submit(_run_probe, n, u, f): n
                 for n, u, f in _todo}
        _futs[_ex.submit(_thumb_probe)] = "thumbnail"
        _futs[_ex.submit(_meta_probe)] = "video_meta"
        _futs[_ex.submit(_botapi_probe)] = "botapi_prune"
        _done, _pending = _fwait(_futs, timeout=170)
        for _fut in _done:
            try:
                _rn, _rv = _fut.result()
                out[_rn] = _rv
            except Exception as e:
                out[_futs[_fut]] = {"ok": False,
                                    "error": str(e)[:200]}
        for _fut in _pending:
            out[_futs[_fut]] = {
                "ok": False,
                "error": "probe timeout (170s deadline)"}
        _ex.shutdown(wait=False, cancel_futures=True)
        # Never cache a fully starved run: it would mask recovery
        # for 5 minutes and misreport every platform as down.
        if any(isinstance(v, dict) and v.get("ok")
               for v in out.values()):
            _cache["out"] = out
            _cache["at"] = time.time()
        return jsonify(out)
    finally:
        _lock.release()


@app.route("/selftest/subs")
def _selftest_subs():
    # Server-side proof for subtitle burning: synth a 3s clip, burn an
    # Arabic SRT with the runtime font, report the result.
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    base = os.path.join(DOWNLOAD_DIR, "selftest_subs.mp4")
    out = {"font": bool(_x_subs_font()),
           "last_error": globals().get("_X_SUBS_LAST_ERROR", "")}
    try:
        subprocess.run([ffmpeg, "-y", "-f", "lavfi", "-i", "color=c=black:s=640x360:d=3",
                        "-f", "lavfi", "-i", "sine=frequency=440:d=3",
                        "-c:v", "libx264", "-c:a", "aac", "-shortest", base],
                       capture_output=True, timeout=120)
        srt = _x_cues_to_srt([(0.2, 2.8, "اختبار الترجمة العربية")])
        burned = _x_burn_subs(base, srt)
        out["burn_ok"] = bool(burned)
        if burned:
            out["bytes"] = os.path.getsize(burned)
            os.remove(burned)
    except Exception as e:
        out["error"] = str(e)[:200]
    finally:
        try:
            os.remove(base)
        except OSError:
            pass
    return jsonify(out)


@app.route("/selftest/identify")
def _selftest_identify():
    # Exercises the identify clip pipeline end-to-end on a synth tone:
    # ffmpeg clip extraction (libopus) + one Gemini audio call.
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    base = os.path.join(DOWNLOAD_DIR, "selftest_id.mp3")
    clip = os.path.join(DOWNLOAD_DIR, "selftest_id.ogg")
    out = {"last_error": globals().get("_X_ID_LAST_ERROR", ""),
           "last_scan": globals().get("_X_ID_LAST_SCAN", [])}
    try:
        subprocess.run([ffmpeg, "-y", "-f", "lavfi", "-i", "sine=frequency=440:d=6",
                        "-c:a", "libmp3lame", base], capture_output=True, timeout=60)
        proc = subprocess.run([ffmpeg, "-y", "-ss", "0", "-t", "45", "-i", base, "-vn",
                               "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "48k", clip],
                              capture_output=True, timeout=120)
        out["clip_rc"] = proc.returncode
        out["clip_err"] = (proc.stderr or b"").decode("utf-8", "replace")[-300:]
        if proc.returncode == 0 and os.path.exists(clip):
            import base64 as _b64
            with open(clip, "rb") as f:
                b64 = _b64.b64encode(f.read()).decode()
            res = _x_gemini_call([{"text": "ما هذا الصوت؟ رد بكلمة واحدة."},
                                  {"inline_data": {"mime_type": "audio/ogg", "data": b64}}], timeout=60)
            out["gemini_audio_ok"] = bool(res)
            out["gemini_sample"] = (res or "")[:80]
    except Exception as e:
        out["error"] = str(e)[:200]
    finally:
        for p in (base, clip):
            try:
                os.remove(p)
            except OSError:
                pass
    return jsonify(out)


@app.route("/selftest/shazam")
def _selftest_shazam():
    # Server-side proof: download a known song clip and fingerprint it.
    out = {}
    files = []
    try:
        results = _x_search_youtube("Wael Jassar Ghariba El Nas", limit=3)
        if not results:
            return jsonify({"ok": False, "error": "search_empty"})
        url = f"https://www.youtube.com/watch?v={results[0]['id']}"
        files, _t = _yt_download_chosen(url, "a")
        got = _x_shazam_recognize(files[0])
        out["ok"] = bool(got)
        if got:
            out["title"], out["artist"] = got[0], got[1]
    except Exception as e:
        out["ok"] = False
        out["error"] = str(e)[:200]
    finally:
        for p in files:
            try:
                os.remove(p)
            except OSError:
                pass
    return jsonify(out)


def _x_is_summary_request(message):
    text = (message.text or "").strip()
    if text.startswith(("لخص", "/لخص", "/summary")):
        return True
    return False


def _x_gemini_call(parts, timeout=120, models=None):
    """One Gemini generateContent call; returns text or None."""
    global _X_GEMINI_LAST_ERROR
    key = os.environ.get("GEMINI_API_KEY", "").strip()
    if not key:
        _X_GEMINI_LAST_ERROR = "no_key"
        return None
    try:
        import requests as _rq
        r = None
        # Fall through models on transient statuses too (2026-12-04:
        # gemini-3.5-flash-lite returned 503 "high demand" and the old
        # 404-only fallback returned None, killing subs/identify).
        for _pass in range(2):
            for model in (models or ("gemini-3.5-flash-lite", "gemini-3.5-flash", "gemini-flash-latest")):
                r = _rq.post(
                    "https://generativelanguage.googleapis.com/v1beta/models/"
                    f"{model}:generateContent",
                    headers={"x-goog-api-key": key, "Content-Type": "application/json"},
                    json={"contents": [{"parts": parts}]},
                    timeout=timeout,
                )
                if r.status_code == 200:
                    break
                if r.status_code not in (404, 429, 500, 502, 503):
                    break
            if r is not None and r.status_code == 200:
                break
            if r is not None and r.status_code in (429, 500, 502, 503) and _pass == 0:
                time.sleep(5)
                continue
            break
        if r.status_code != 200:
            _X_GEMINI_LAST_ERROR = f"http_{r.status_code}: {r.text[:300]}"
            print(f"[gemini] http {r.status_code}: {r.text[:200]}", flush=True)
            return None
        data = r.json()
        out = []
        for cand in data.get("candidates", []):
            for part in cand.get("content", {}).get("parts", []):
                if part.get("text"):
                    out.append(part["text"])
        return "\n".join(out).strip() or None
    except Exception as e:
        _X_GEMINI_LAST_ERROR = f"exception: {str(e)[:200]}"
        print(f"[gemini] failed: {e}", flush=True)
        return None


_X_GEMINI_LAST_ERROR = ""


def _x_gemini_summarize(url):
    """Summarise from the real caption transcript when available
    (grounded in what was actually said); Gemini video-watch is
    the fallback (نور, 2026-12-04: data must be 100% right)."""
    try:
        cues, _lang = _x_subs_from_captions(url)
    except Exception:
        cues = None
    if cues:
        transcript = " ".join(c[2] for c in cues)[:12000]
        if len(transcript) >= 200:
            out = _x_gemini_call([{"text":
                "لخّص النص التالي (تفريغ كلام فيديو) بالعربية البسيطة في نقاط واضحة، "
                "واذكر أهم ما قيل فيه. اعتمد على النص فقط ولا تضف أي معلومة غير موجودة فيه:\n\n"
                + transcript}])
            if out:
                return out
    return _x_gemini_call([
        {"file_data": {"file_uri": url}},
        {"text": "لخّص هذا الفيديو بالعربية البسيطة في نقاط واضحة، "
                 "واذكر أهم ما قيل فيه. لا تضف أي معلومة غير موجودة في الفيديو."},
    ])


def _x_gemini_is_quran_video(url):
    """Gemini classify for the summary Quran guard: True =
    recitation, False = not, None = classify unavailable
    (caller fails closed)."""
    out = _x_gemini_call([
        {"file_data": {"file_uri": url}},
        {"text": "هل هذا الفيديو تلاوة من القرآن الكريم؟ أجب بكلمة واحدة فقط: نعم أو لا"},
    ], timeout=60)
    if not out:
        return None
    if "نعم" in out:
        return True
    if "لا" in out:
        return False
    return None


@bot.message_handler(func=_x_is_summary_request)
def _x_summary_handler(message):
    if _gate_blocks(message):
        return
    text = message.text or ""
    m = URL_RE.search(text)
    if not m:
        reply = getattr(message, "reply_to_message", None)
        if reply is not None:
            m = URL_RE.search(reply.text or "") or URL_RE.search(
                getattr(reply, "caption", "") or "")
    if not m:
        bot.reply_to(message, "ابعت رابط يوتيوب مع كلمة: لخص")
        return
    url = m.group(0)
    if "youtube.com" not in url and "youtu.be" not in url:
        bot.reply_to(message, "التلخيص متاح لفيديوهات يوتيوب بس.")
        return
    notice = bot.reply_to(message, "جارٍ التلخيص ⏳")
    try:
        # Quran guard: summarizing a recitation paraphrases the
        # Quran's meaning — same zero-error rule, refuse. Guard
        # text covers every metadata field (audit 2026-12-05:
        # title+uploader missed artist-only recitations because
        # _yt_trim_info folds uploader into artist), then a
        # Gemini classify runs; classify unavailable fails
        # closed onto the captions transcript guard.
        _info = _yt_info(url) or {}
        _gparts = [str(_info.get(k) or "") for k in
                   ("title", "artist", "uploader", "channel",
                    "album", "track")]
        _gparts += [str(a) for a in (_info.get("artists") or [])]
        _gparts += [str(c) for c in (_info.get("categories") or [])]
        if _x_is_quran_text(" ".join(_gparts)):
            bot.reply_to(message, "القرآن ما بلخصوش ولا بترجمه، عشان ما يحصلش أي خطأ في النص أو معناه.")
            return
        _cls = _x_gemini_is_quran_video(url)
        if _cls is True:
            bot.reply_to(message, "القرآن ما بلخصوش ولا بترجمه، عشان ما يحصلش أي خطأ في النص أو معناه.")
            return
        if _cls is None:
            _cues, _lang = _x_subs_from_captions(url)
            _tr = " ".join(c[2] for c in (_cues or []))
            if not _tr or _x_is_quran_text(_tr):
                bot.reply_to(message, "مش قادر أتأكد من نوع الفيديو دلوقتي، جرب بعد شوية.")
                return
        # Gemini first: it reads the video itself, no caption fetch needed
        # (YouTube rate-limits caption downloads from this egress with 429).
        ai_summary = _x_gemini_summarize(url)
        if ai_summary:
            bot.reply_to(message, f"📝 ملخص الفيديو:\n\n{ai_summary[:3800]}")
            return
        captions = _x_fetch_captions(url)
        if captions and _x_is_quran_text(captions):
            bot.reply_to(message, "القرآن ما بلخصوش ولا بترجمه، عشان ما يحصلش أي خطأ في النص أو معناه.")
            return
        if not captions:
            bot.reply_to(message, "الفيديو ده ملوش ترجمة متاحة، معرفتش ألخصه.")
            return
        summary = _x_summarize(captions)
        if not summary:
            bot.reply_to(message, "معرفتش أطلع ملخص من الترجمة.")
            return
        arabic = _x_is_arabic(captions)
        if arabic:
            bot.reply_to(message, f"📝 ملخص الفيديو:\n\n{summary}")
        else:
            ar_summary = _x_translate_ar(summary) or summary
            bot.reply_to(message, f"📝 ملخص الفيديو:\n\n{ar_summary}")
            full = _x_translate_ar(captions[:20000])
            if full:
                tmp = tempfile.mkdtemp(prefix="xtrans_")
                try:
                    path = os.path.join(tmp, "translation.txt")
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(full)
                    with open(path, "rb") as f:
                        bot.send_document(
                            message.chat.id, f,
                            caption=_media_caption(title="🌐 الترجمة الكاملة"),
                        )
                finally:
                    shutil.rmtree(tmp, ignore_errors=True)
    except Exception as e:
        print(f"[summary] failed: {e}", flush=True)
        try:
            bot.reply_to(message, "حصلت مشكلة في التلخيص. جرب تاني.")
        except Exception:
            pass
    finally:
        try:
            bot.delete_message(message.chat.id, notice.message_id)
        except Exception:
            pass


# --- Threads + Kwai resolvers (نور: beat the competitor's app list) -------


_X_GOOGLEBOT_UA = "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
_X_DESKTOP_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                 "(KHTML, like Gecko) Chrome/124.0 Safari/537.36")


def _x_http_get(url, use_warp=True, ua=None):
    import requests as _rq
    headers = {
        "User-Agent": ua or ("Mozilla/5.0 (Linux; Android 13; SM-S918B) AppleWebKit/537.36 "
                              "(KHTML, like Gecko) Chrome/124.0 Mobile Safari/537.36"),
        "Accept-Language": "en-US,en;q=0.9",
    }
    proxies = None
    if use_warp:
        proxy = _x_warp_proxy()
        if proxy:
            proxies = {"http": proxy, "https": proxy}
    r = _rq.get(url, headers=headers, proxies=proxies, timeout=12, allow_redirects=True)
    return r


_X_HTML_MARKERS = ("og:video", "video_url", "playaddr", "videourl",
                   "play_url", "aweme", "snapcdn",
                   "sc-cdn", "media_url", "contenturl",
                   "video_versions", "image_versions2")


def _x_fetch_html(url, uas):
    """Fetch a platform page trying (UA, WARP) pairs; return (html, final_url, status).

    Threads/Kwai serve their media data only in crawler (Googlebot)
    SSR HTML; Snapchat needs a desktop UA. Plain mobile fetches get
    JS shells with no media (proven 2026-12-04).

    F10 (2026-12-05): pairs race concurrently; the first 200
    carrying a media marker wins (a JS-shell 200 used to
    short-circuit the remaining pairs and dead-end the resolver,
    and sequential 30s timeouts burned up to 120s). Falls back
    to the first plain 200 when no pair has a marker."""
    _combos = [(ua, uw) for ua in uas for uw in (True, False)]
    _first_200 = [None]
    _last = [("", url, 0)]

    def _attempt(combo):
        ua, use_warp = combo
        try:
            r = _x_http_get(url, use_warp=use_warp, ua=ua)
        except Exception as e:
            print(f"[platform] fetch failed warp={use_warp}: {e}",
                  flush=True)
            return None
        if r.status_code == 200 and (r.text or ""):
            if _first_200[0] is None:
                _first_200[0] = (r.text, r.url, 200)
            _low = r.text.lower()
            if any(_m in _low for _m in _X_HTML_MARKERS):
                return (r.text, r.url, 200)
            return None
        _last[0] = (r.text or "", r.url, r.status_code)
        return None

    from concurrent.futures import ThreadPoolExecutor as _TPE3, as_completed as _asc3
    _ex = _TPE3(max_workers=min(6, len(_combos)))
    try:
        _futs = [_ex.submit(_attempt, _c) for _c in _combos]
        for _fut in _asc3(_futs, timeout=25):
            try:
                _res = _fut.result()
            except Exception:
                _res = None
            if _res:
                return _res
    except Exception:
        pass
    finally:
        _ex.shutdown(wait=False, cancel_futures=True)
    return _first_200[0] or _last[0]


def _x_download_file(url, dest):
    import requests as _rq
    proxy = _x_warp_proxy()
    proxies = {"http": proxy, "https": proxy} if proxy else None
    with _rq.get(url, stream=True, timeout=60, proxies=proxies,
                 headers={"User-Agent": "Mozilla/5.0"}) as r:
        r.raise_for_status()
        with open(dest, "wb") as f:
            for chunk in r.iter_content(1024 * 256):
                f.write(chunk)
    return dest


def _x_unescape_url(u):
    return (u.replace("\\u0026", "&").replace("\\u002F", "/").replace("\\/", "/")
             .replace("&amp;", "&").replace("\\u003D", "="))


# ------------------------------------------------------------------
# WitAnime (نور, 2026-12-06): season + movie downloads from
# witanime.site. Episode URLs are numbered (/watch/{slug}/{n}), so
# the bot reads the episode count once from the anime page and
# generates URLs by number — never scrapes hundreds of links.
# Season jobs run in the background one episode at a time:
# download -> send -> delete server copy (the chat copy stays),
# with one progress message + stop button. HD (720) quality,
# gentle pacing + browser-TLS requests so the site does not ban
# the bot. Additive only.
# ------------------------------------------------------------------
_WA_BASE = "https://witanime.site"
_WA_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
          "AppleWebKit/537.36 (KHTML, like Gecko) "
          "Chrome/131.0.0.0 Safari/537.36")
_WA_JOBS = {}
_WA_JOBS_LOCK = threading.Lock()
_WA_COUNT_CACHE = {}


def _wa_parse_url(url):
    """('anime'|'watch'|'movie', slug, ep|None) or None."""
    m = re.search(r"witanime\.(?:site|com|net)/(anime|watch)/"
                  r"([a-z0-9][a-z0-9\-]*)(?:/(\d+))?", url or "")
    if not m:
        return None
    kind, slug, ep = m.group(1), m.group(2), m.group(3)
    if kind == "watch":
        return ("watch", slug, int(ep) if ep else 1)
    return ("anime", slug, None)


def _wa_session():
    from curl_cffi import requests as _crq
    s = _crq.Session(impersonate="chrome")
    s.headers.update({"User-Agent": _WA_UA,
                      "Accept-Language": "ar,en;q=0.8"})
    return s


def _wa_csrf(html):
    m = re.search(r'name="csrf-token" content="([^"]+)"', html or "")
    return m.group(1) if m else ""


def _wa_episode_count(slug):
    """(count, title) for an anime slug; count from the highest
    /watch/{slug}/{n} link on the anime page (cached 1h)."""
    now = time.time()
    hit = _WA_COUNT_CACHE.get(slug)
    if hit and now - hit[0] < 3600:
        return hit[1], hit[2]
    s = _wa_session()
    r = s.get(f"{_WA_BASE}/anime/{slug}",
              headers={"Referer": _WA_BASE + "/"}, timeout=25)
    html = r.text or ""
    eps = [int(x) for x in re.findall(
        rf"/watch/{re.escape(slug)}/(\d+)", html)]
    count = max(eps) if eps else 0
    tm = re.search(r'<meta property="og:title" content="([^"]+)"',
                   html) or re.search(r"<title>([^<]+)</title>", html)
    title = (tm.group(1).strip()[:80] if tm else slug)
    title = re.sub(r"\s*[-|]\s*WitAnime.*$", "", title).strip()
    _WA_COUNT_CACHE[slug] = (now, count, title)
    return count, title


def _wa_resolve_via_relay(slug, ep):
    """Resolve via the Cloudflare Worker relay (Botkeep egress is
    IP-blocked on /sources). Relay returns {host, quality}."""
    relay = os.environ.get("WA_RELAY_URL", "").strip()
    if not relay:
        return None, ""
    import requests as _rq
    r = _rq.get(relay, params={"slug": slug, "ep": ep},
                timeout=40)
    if r.status_code != 200:
        return None, ""
    d = r.json()
    return d.get("host") or None, d.get("quality") or ""




_WA_PW_LOCK = threading.Lock()
_WA_PW_READY = False


def _wa_playwright():
    """Lazily install Playwright + headless Chromium shell into the
    workspace pylibs (janitor-protected). Returns sync_playwright
    factory or None. Real-browser fingerprint is the remaining
    route past witanime's app-level bot check on /sources."""
    global _WA_PW_READY
    import sys as _sys
    target = os.path.join(DOWNLOAD_DIR, "pylibs")
    if target not in _sys.path:
        _sys.path.insert(0, target)
    def _browser_present():
        import glob as _g
        return bool(_g.glob(os.path.join(
            target, "pw-browsers", "chromium_headless_shell-*",
            "chrome-headless-shell-linux64", "chrome-headless-shell")))
    try:
        from patchright.sync_api import sync_playwright
        if _browser_present():
            return sync_playwright
    except Exception:
        pass
    with _WA_PW_LOCK:
        try:
            from patchright.sync_api import sync_playwright
            if _browser_present():
                return sync_playwright
        except Exception:
            pass
        try:
            # Never install a browser into a nearly-full disk: the
            # 2026-12-07 patchright install pushed storage past the
            # 1GB quota and Botkeep refused to start the bot.
            # Trim dead weight first: the old playwright package and
            # stale browser builds are no longer used.
            for _dead in ("playwright", "playwright-1.0.dist-info"):
                shutil.rmtree(os.path.join(target, _dead),
                              ignore_errors=True)
            for _n in os.listdir(target):
                if _n.startswith("playwright-") and _n.endswith(
                        ".dist-info"):
                    shutil.rmtree(os.path.join(target, _n),
                                  ignore_errors=True)
            # nodejs-wheel (~120MB) is unused by the bot code paths;
            # freeing it makes room for the browser install. yt-dlp
            # falls back to its own extractors without it.
            try:
                import glob as _glob
                for _p in _glob.glob(os.path.expanduser(
                        "~/.local/lib/python*/site-packages/"
                        "nodejs_wheel*")):
                    shutil.rmtree(_p, ignore_errors=True)
                for _p in _glob.glob(os.path.expanduser(
                        "~/.local/bin/node*")):
                    try:
                        os.remove(_p)
                    except Exception:
                        pass
            except Exception:
                pass
            try:
                _free = _x_free_disk()
            except Exception:
                _free = 0
            if _free < 340 * 1024 * 1024:
                print(f"[wa-pw] skip install: free={_free//1048576}MB "
                      f"< 340MB", flush=True)
                return None
            print("[wa-pw] installing patchright...", flush=True)
            os.makedirs(target, exist_ok=True)
            _tmpd = os.path.join(target, "tmp")
            os.makedirs(_tmpd, exist_ok=True)
            _env = dict(os.environ)
            _env["TMPDIR"] = _tmpd
            _env["PIP_CACHE_DIR"] = os.path.join(target, "pip-cache")
            _r = subprocess.run([_sys.executable, "-m", "pip", "install",
                                 "--quiet", "--no-cache-dir",
                                 "--target", target, "patchright"],
                                capture_output=True, text=True,
                                timeout=600, env=_env)
            if _r.returncode != 0:
                print(f"[wa-pw] pip failed: {(_r.stderr or '')[-300:]}",
                      flush=True)
                return None
            env = dict(os.environ)
            env["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(target,
                                                           "pw-browsers")
            env["PYTHONPATH"] = target
            env["TMPDIR"] = _tmpd
            _bdir = os.path.join(target, "pw-browsers")
            if os.path.isdir(_bdir):
                for _n in os.listdir(_bdir):
                    if "headless" in _n:
                        shutil.rmtree(os.path.join(_bdir, _n),
                                      ignore_errors=True)
            _r2 = subprocess.run([_sys.executable, "-m", "patchright",
                                  "install", "chromium-headless-shell"],
                                 capture_output=True, text=True,
                                 timeout=900, env=env)
            if _r2.returncode != 0:
                print(f"[wa-pw] browser install failed: "
                      f"{(_r2.stderr or _r2.stdout or '')[-300:]}",
                      flush=True)
                return None
            # Headless Chromium needs system libs the container may
            # lack; best-effort apt install (ignored when no apt).
            try:
                subprocess.run(["apt-get", "update", "-qq"],
                               capture_output=True, timeout=300, env=env)
                subprocess.run(["apt-get", "install", "-y", "-qq",
                                "libnss3", "libatk1.0-0",
                                "libatk-bridge2.0-0", "libcups2",
                                "libdrm2", "libxkbcommon0",
                                "libxcomposite1", "libxdamage1",
                                "libxfixes3", "libxrandr2", "libgbm1",
                                "libasound2", "libpango-1.0-0",
                                "libcairo2", "libx11-6", "libxcb1",
                                "libxext6", "libxi6", "libxtst6",
                                "libdbus-1-3", "libexpat1",
                                "libfontconfig1", "libgcc-s1",
                                "libglib2.0-0", "libnspr4", "libstdc++6",
                                "libudev1", "libvulkan1", "libxshmfence1",
                                "libegl1", "libgl1", "fonts-liberation"],
                               capture_output=True, timeout=600, env=env)
            except Exception:
                pass
            for _junk in ("tmp", "pip-cache"):
                shutil.rmtree(os.path.join(target, _junk),
                              ignore_errors=True)
            from patchright.sync_api import sync_playwright
            _WA_PW_READY = True
            print("[wa-pw] patchright ready", flush=True)
            return sync_playwright
        except Exception as e:
            print(f"[wa-pw] install failed: {str(e)[:200]}", flush=True)
            return None


def _wa_browser_resolve(slug, ep):
    """Resolve via headless Chromium on this host: load the watch
    page (real JS + fingerprint), then call /sources and the gate
    from inside the page. Returns (host, quality, debug).

    DISABLED 2026-12-07: every server-side egress is blocked by
    witanime (direct = app-level 404, WARP = CF challenge the
    headless shell cannot clear), and the browser libs starved
    the 1GB disk (free=69MB, downloads denied). The browser
    payload is removed at startup; re-enable only with a proven
    egress."""
    return None, "", {"stage": "browser-disabled"}
    sync_playwright = _wa_playwright()
    if sync_playwright is None:
        return None, "", {"stage": "no-playwright"}
    watch = f"{_WA_BASE}/watch/{slug}/{ep}"
    target = os.path.join(DOWNLOAD_DIR, "pylibs")
    os.environ["PLAYWRIGHT_BROWSERS_PATH"] = os.path.join(target,
                                                          "pw-browsers")
    dbg = {}
    _libs_dir = os.path.join(target, "libs-root", "usr", "lib",
                             "x86_64-linux-gnu")
    if not os.path.exists(os.path.join(_libs_dir, "libnss3.so")):
        try:
            _env = dict(os.environ)
            _env["TMPDIR"] = os.path.join(target, "tmp")
            os.makedirs(_env["TMPDIR"], exist_ok=True)
            _debdir = os.path.join(target, "debs")
            os.makedirs(_debdir, exist_ok=True)
            subprocess.run(["apt-get", "download", "libnspr4", "libnss3",
                            "libatk1.0-0", "libatk-bridge2.0-0",
                            "libxcomposite1", "libxdamage1",
                            "libatspi2.0-0"],
                           capture_output=True, timeout=300, env=_env,
                           cwd=_debdir)
            for _f in os.listdir(_debdir):
                if _f.endswith(".deb"):
                    subprocess.run(["dpkg-deb", "-x",
                                    os.path.join(_debdir, _f),
                                    os.path.join(target, "libs-root")],
                                   capture_output=True, timeout=120)
            shutil.rmtree(_debdir, ignore_errors=True)
            print("[wa-pw] libs extracted: "
                  f"{os.path.exists(os.path.join(_libs_dir, 'libnss3.so'))}",
                  flush=True)
        except Exception as _e:
            print(f"[wa-pw] libs failed: {str(_e)[:150]}", flush=True)
    for _junk in ("tmp", "pip-cache"):
        shutil.rmtree(os.path.join(target, _junk), ignore_errors=True)
    try:
        with sync_playwright() as pw:
            _lenv = dict(os.environ)
            _lenv["LD_LIBRARY_PATH"] = (
                _libs_dir + ":" + _lenv.get("LD_LIBRARY_PATH", ""))
            browser = pw.chromium.launch(headless=True, env=_lenv, args=[
                "--no-sandbox", "--disable-dev-shm-usage",
                "--disable-gpu", "--disable-software-rasterizer",
                "--js-flags=--max-old-space-size=256"])
            def _attempt(_proxy_server):
                _dbg = {}
                _kw = {}
                if _proxy_server:
                    _kw["proxy"] = {"server": _proxy_server}
                    _dbg["proxy"] = "warp"
                else:
                    _dbg["proxy"] = "direct"
                _ctx = browser.new_context(
                    user_agent=("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                "AppleWebKit/537.36 (KHTML, like Gecko) "
                                "Chrome/131.0.0.0 Safari/537.36"),
                    locale="ar-EG", timezone_id="Africa/Cairo",
                    viewport={"width": 1366, "height": 768}, **_kw)
                _page = _ctx.new_page()
                _resp = _page.goto(watch, wait_until="domcontentloaded",
                                   timeout=60000)
                _dbg["watch"] = _resp.status if _resp else 0
                for _try in range(20):
                    _has = _page.evaluate(
                        "() => !!document.querySelector("
                        "'meta[name=\"csrf-token\"]')")
                    if _has:
                        break
                    try:
                        _fr = _page.frame_locator(
                            "iframe[src*='challenges.cloudflare.com']")
                        _fr.locator("input[type='checkbox']").first.click(
                            timeout=2000)
                    except Exception:
                        try:
                            _page.mouse.click(320, 300)
                        except Exception:
                            pass
                    _page.wait_for_timeout(3000)
                    if _try == 9:
                        try:
                            _page.reload(wait_until="domcontentloaded",
                                         timeout=30000)
                        except Exception:
                            pass
                _page.wait_for_timeout(2000)
                _out = _page.evaluate("""async () => {
                  const csrf = document.querySelector(
                    'meta[name="csrf-token"]')?.content || '';
                  const r = await fetch(location.pathname + '/sources', {
                    method: 'POST',
                    headers: {'Accept': 'application/json',
                              'X-CSRF-TOKEN': csrf}});
                  const txt = await r.text();
                  return {status: r.status, body: txt.slice(0, 4000)};
                }""")
                _dbg["sources"] = _out.get("status")
                if _out.get("status") != 200:
                    _dbg["body"] = (_out.get("body") or "")[:200]
                    _ctx.close()
                    return None, "", _dbg, None, None, "download-source"
                _data = json.loads(_out["body"])
                _token, _quality, _kind = None, "", "download-source"
                for _q in ("HD", "FHD", "SD", "4K"):
                    for _src, _k in ((_data.get("downloads") or {},
                                      "download-source"),
                                     (_data.get("players") or {},
                                      "stream-source")):
                        for _e in _src.get(_q) or []:
                            if isinstance(_e, dict) and _e.get("token"):
                                _token, _quality, _kind = _e["token"], _q, _k
                                break
                        if _token:
                            break
                    if _token:
                        break
                if not _token:
                    _ctx.close()
                    return None, "", {**_dbg, "stage": "no-token"}, None, None, "download-source"
                return _token, _quality, _dbg, _ctx, _page, _kind
            _warp_ok = None
            try:
                _warp_ok = _ensure_warp() if _ensure_warp else None
            except Exception:
                _warp_ok = None
            token = quality = None
            ctx = page = None
            kind = "download-source"
            for _srv in (None, "socks5://127.0.0.1:1080" if _warp_ok
                         else None):
                if _srv is None and token:
                    break
                _t, _q, _d, _c, _p, _k = _attempt(_srv)
                dbg.update(_d)
                if _t:
                    token, quality, ctx, page, kind = _t, _q, _c, _p, _k
                    break
                if _srv is None and not _warp_ok:
                    break
            if not token:
                browser.close()
                return None, "", dbg
            gate_out = page.evaluate("""async (args) => {
              const csrf = document.querySelector(
                'meta[name="csrf-token"]')?.content || '';
              const r = await fetch('/watch/' + args.kind + '/' +
                args.token, {method: 'POST', redirect: 'manual',
                headers: {'Accept': 'application/json',
                          'X-CSRF-TOKEN': csrf}});
              let loc = r.headers.get('location') || '';
              let txt = '';
              try { txt = await r.text(); } catch (e) {}
              return {status: r.status, loc, body: txt.slice(0, 500)};
            }""", {"kind": kind, "token": token})
            dbg["gate_status"] = gate_out.get("status")
            gate = gate_out.get("loc") or ""
            if not gate:
                try:
                    gate = (json.loads(gate_out.get("body") or "{}")
                            .get("url") or "")
                except Exception:
                    gate = ""
            if not gate:
                browser.close()
                return None, "", {**dbg, "stage": "no-gate"}
            if gate.startswith("/"):
                gate = _WA_BASE + gate
            # Follow the gate with the browser context request API so
            # cookies carry over; capture the final host redirect.
            r4 = ctx.request.get(gate, max_redirects=0, timeout=30000)
            host = r4.headers.get("location") or gate
            browser.close()
            return host, quality, dbg
    except Exception as e:
        return None, "", {**dbg, "error": str(e)[:1500]}


def _wa_resolve_episode(slug, ep):
    """Resolve one episode to a downloadable host URL (HD/720
    preferred). Returns (host_url, quality) or (None, '')."""
    host, quality = _wa_resolve_via_relay(slug, ep)
    if host:
        return host, quality
    host, quality, _dbg = _wa_browser_resolve(slug, ep)
    if host:
        return host, quality
    watch = f"{_WA_BASE}/watch/{slug}/{ep}"
    s = _wa_session()
    r = s.get(watch, headers={"Referer": f"{_WA_BASE}/anime/{slug}"},
              timeout=25)
    csrf = _wa_csrf(r.text)
    time.sleep(0.6)  # gentle pacing (anti-ban)
    r2 = s.post(f"{watch}/sources", headers={
        "Accept": "application/json", "X-CSRF-TOKEN": csrf,
        "Referer": watch}, timeout=25)
    if r2.status_code != 200:
        return None, ""
    try:
        data = r2.json()
    except Exception:
        return None, ""
    downloads = data.get("downloads") or {}
    players = data.get("players") or {}
    # Quality order: HD (720) first per نور's rule, then FHD, SD.
    token, quality = None, ""
    for q in ("HD", "FHD", "SD", "4K"):
        for src in (downloads, players):
            entries = src.get(q) or []
            for e in entries:
                if isinstance(e, dict) and e.get("token"):
                    token, quality = e["token"], q
                    break
            if token:
                break
        if token:
            break
    if not token:
        return None, ""
    time.sleep(0.6)
    kind = "download-source" if downloads else "stream-source"
    r3 = s.post(f"{_WA_BASE}/watch/{kind}/{token}", headers={
        "Accept": "application/json", "X-CSRF-TOKEN": csrf,
        "Referer": watch}, timeout=25, allow_redirects=False)
    gate = r3.headers.get("Location", "")
    if not gate:
        try:
            gate = (r3.json() or {}).get("url", "")
        except Exception:
            gate = ""
    if not gate:
        return None, ""
    if gate.startswith("/"):
        gate = _WA_BASE + gate
    time.sleep(0.4)
    r4 = s.get(gate, headers={"Referer": watch}, timeout=25,
               allow_redirects=False)
    host = r4.headers.get("Location", "") or gate
    return host, quality


def _wa_download_episode(slug, ep):
    """(files, title) for one episode via existing filehost /
    direct routes. Oversize handling lives in the send path."""
    host, _q = _wa_resolve_episode(slug, ep)
    if not host:
        return [], ""
    if _x_filehost_kind(host):
        files, _t = _x_filehost_media(host)
        return files, _t
    dest = os.path.join(DOWNLOAD_DIR,
                        f"wa_{slug}_{ep}_{int(time.time())}.mp4")
    _x_download_file(host, dest)
    return [dest], ""


def _wa_season_job(chat_id, user_id, slug, count, title, prog_id,
                   job_id):
    sent = 0
    failed = []
    try:
        for ep in range(1, count + 1):
            with _WA_JOBS_LOCK:
                if _WA_JOBS.get(job_id, {}).get("stop"):
                    break
            try:
                def _queued():
                    pass
                files, _t = _JOBMGR.submit(
                    f"wa:{slug}:{ep}", user_id, False,
                    lambda e=ep: _wa_download_episode(slug, e),
                    on_queued=_queued)
            except Exception as e:
                print(f"[witanime] ep {ep} failed: {e}", flush=True)
                files = []
            if files:
                try:
                    _deliver_dl_files(
                        _wa_fake_msg(chat_id, user_id), files,
                        f"{_WA_BASE}/watch/{slug}/{ep}",
                        f"{title} - الحلقة {ep}")
                    sent += 1
                except Exception as e:
                    print(f"[witanime] send ep {ep}: {e}", flush=True)
                    failed.append(ep)
            else:
                failed.append(ep)
            pct = int(ep * 100 / max(count, 1))
            try:
                bot.edit_message_text(
                    f"🎌 {title}\nالحلقة {ep} من {count} — {pct}%\n"
                    f"اتبعت {sent} ✅" +
                    (f" · فشل {len(failed)} ❌" if failed else ""),
                    chat_id, prog_id,
                    reply_markup=_wa_stop_markup(job_id))
            except Exception:
                pass
            time.sleep(1.0)  # pacing between episodes (anti-ban)
    finally:
        with _WA_JOBS_LOCK:
            stopped = _WA_JOBS.pop(job_id, {}).get("stop")
        try:
            bot.edit_message_text(
                f"🎌 {title}\n" +
                ("⏹ اتوقف التحميل." if stopped else "✅ خلص الموسم!") +
                f"\nاتبعت {sent} من {count} حلقة." +
                (f"\nفشل: {', '.join(map(str, failed))}"
                 if failed else ""),
                chat_id, prog_id)
        except Exception:
            pass


def _wa_fake_msg(chat_id, user_id):
    from types import SimpleNamespace as _NS
    return _NS(chat=_NS(id=chat_id), from_user=_NS(id=user_id),
               message_id=0, text="", caption=None)


def _wa_stop_markup(job_id):
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton("⏹ إيقاف", callback_data=f"wa_stop_{job_id}"))
    return kb


@bot.callback_query_handler(func=lambda c: (c.data or "").startswith("wa_"))
def _wa_callback(call):
    data = call.data or ""
    if data.startswith("wa_stop_"):
        job_id = data[len("wa_stop_"):]
        with _WA_JOBS_LOCK:
            if job_id in _WA_JOBS:
                _WA_JOBS[job_id]["stop"] = True
        try:
            bot.answer_callback_query(call.id, "هيتوقف بعد الحلقة الحالية ⏹")
        except Exception:
            pass
        return
    if data.startswith("wa_go_"):
        slug = data[len("wa_go_"):]
        chat_id = call.message.chat.id
        user_id = call.from_user.id
        try:
            count, title = _wa_episode_count(slug)
        except Exception:
            count, title = 0, slug
        if not count:
            bot.answer_callback_query(call.id, "معرفتش عدد الحلقات")
            return
        job_id = f"{user_id}_{int(time.time())}"
        with _WA_JOBS_LOCK:
            _WA_JOBS[job_id] = {"stop": False}
        try:
            bot.edit_message_text(
                f"🎌 {title}\nبدأ تحميل الموسم: {count} حلقة، "
                "واحدة واحدة في الخلفية ⏳",
                chat_id, call.message.message_id,
                reply_markup=_wa_stop_markup(job_id))
        except Exception:
            pass
        threading.Thread(
            target=_wa_season_job,
            args=(chat_id, user_id, slug, count, title,
                  call.message.message_id, job_id),
            daemon=True).start()
        try:
            bot.answer_callback_query(call.id, "بدأ التحميل 🎌")
        except Exception:
            pass


def _wa_handle(message, url):
    """Entry point for witanime.site links. Returns True if handled."""
    parsed = _wa_parse_url(url)
    if not parsed:
        return False
    kind, slug, ep = parsed
    if kind == "watch":
        notice = bot.reply_to(message, "بحمل الحلقة... استنى شوية ⏳")
        try:
            files, _t = _JOBMGR.submit(
                f"wa:{slug}:{ep}", message.from_user.id, False,
                lambda: _wa_download_episode(slug, ep),
                on_queued=lambda: None)
        except Exception as e:
            print(f"[witanime] single failed: {e}", flush=True)
            files = []
        if files:
            _deliver_dl_files(message, files, url,
                              f"الحلقة {ep}")
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
        else:
            bot.reply_to(message, "معرفتش أحمل الحلقة دي، جرّب تاني.")
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
        return True
    # anime page: confirm season download
    try:
        count, title = _wa_episode_count(slug)
    except Exception:
        count, title = 0, slug
    if not count:
        bot.reply_to(message, "معرفتش أقرأ عدد حلقات الأنمي ده.")
        return True
    from telebot.types import InlineKeyboardMarkup, InlineKeyboardButton
    kb = InlineKeyboardMarkup()
    kb.add(InlineKeyboardButton(
        f"🎌 حمّل الموسم كله ({count} حلقة)",
        callback_data=f"wa_go_{slug}"))
    bot.reply_to(
        message,
        f"🎌 {title}\nعدد الحلقات: {count}\n"
        "التحميل هيتم حلقة حلقة في الخلفية، وكل حلقة تتبعت "
        "وتتمسح من السيرفر بعد الإرسال.",
        reply_markup=kb)
    return True


def _x_threads_media(url):
    """Return (files, title) for a Threads post, or ([], '').

    Threads serves media JSON only in crawler SSR HTML (Googlebot UA);
    regular fetches get a JS shell (proven 2026-12-04)."""
    html, _final, _st = _x_fetch_html(url, [_X_GOOGLEBOT_UA, None])
    files = []
    title = ""
    m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    if m:
        title = m.group(1)[:80]
    # Videos: first URL of each video_versions block (best rendition first).
    seen = set()
    for block in re.finditer(r'"video_versions":\[(.*?)\]', html):
        vm = re.search(r'"url":"([^"]+)"', block.group(1))
        if vm:
            u = _x_unescape_url(vm.group(1))
            key = u.split("?")[0]
            if key not in seen:
                seen.add(key)
                files.append(u)
    if not files:
        vm = re.search(r'"url":"([^"]+\.mp4[^"]*)"', html)
        if vm:
            files.append(_x_unescape_url(vm.group(1)))
    if not files:
        for block in re.finditer(r'"image_versions2":\{"candidates":\[(.*?)\]', html):
            im = re.search(r'"url":"([^"]+)"', block.group(1))
            if im:
                u = _x_unescape_url(im.group(1))
                key = u.split("?")[0]
                if key not in seen:
                    seen.add(key)
                    files.append(u)
    out = []
    for i, u in enumerate(files[:10]):
        ext = ".mp4" if ".mp4" in u else ".jpg"
        dest = os.path.join(DOWNLOAD_DIR, f"threads_{int(time.time())}_{i}{ext}")
        try:
            _x_download_file(u, dest)
            out.append(dest)
        except Exception as e:
            print(f"[threads] file failed: {e}", flush=True)
    return out, title


def _x_kwai_media(url):
    """Return (files, title) for a Kwai/SnackVideo link, or ([], '').

    Crawler SSR HTML carries <a-video-player src=...> for the main
    video plus main_mv_urls in the page state (proven 2026-12-04)."""
    html, _final, _st = _x_fetch_html(url, [_X_GOOGLEBOT_UA, _X_DESKTOP_UA])
    title = ""
    m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    if m:
        title = m.group(1)[:80]
    candidates = []
    pm = re.search(r'<a-video-player[^>]*\bsrc="([^"]+\.mp4[^"]*)"', html)
    if pm:
        candidates.append(_x_unescape_url(pm.group(1)))
    if not candidates:
        mm = re.search(r'main_mv_urls:\[\{[^}]*url:"([^"]+)"', html)
        if mm:
            candidates.append(_x_unescape_url(mm.group(1)))
    if not candidates:
        for pat in (r'videoUrl\s*:\s*"([^"]+)"', r'"video_url":"([^"]+)"',
                    r'(https://[^"\\]+\.mp4[^"\\]*)'):
            for vm in re.finditer(pat, html):
                u = _x_unescape_url(vm.group(1))
                if u.startswith("http") and "kwai" in u and u not in candidates:
                    candidates.append(u)
            if candidates:
                break
    out = []
    for i, u in enumerate(candidates[:1]):
        dest = os.path.join(DOWNLOAD_DIR, f"kwai_{int(time.time())}_{i}.mp4")
        try:
            _x_download_file(u, dest)
            out.append(dest)
        except Exception as e:
            print(f"[kwai] file failed: {e}", flush=True)
    return out, title


def _x_likee_media(url):
    """Return (files, title) for a Likee link, or ([], '').

    Likee share pages carry og:video / video_url server-side
    (proven 2026-12-04); yt-dlp has no Likee extractor."""
    html, _final, _st = _x_fetch_html(url, [None, _X_DESKTOP_UA])
    title = ""
    m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    if m:
        title = m.group(1)[:80]
    candidates = []
    vm = re.search(r'og:video[^>]*content="([^"]+)"', html)
    if vm:
        candidates.append(_x_unescape_url(vm.group(1)))
    if not candidates:
        vm = re.search(r'"video_url":"([^"]+)"', html)
        if vm:
            candidates.append(_x_unescape_url(vm.group(1)))
    if not candidates:
        im = re.search(r'og:image[^>]*content="([^"]+)"', html)
        if im:
            candidates.append(_x_unescape_url(im.group(1)))
    out = []
    for i, u in enumerate(candidates[:1]):
        ext = ".mp4" if ".mp4" in u else ".jpg"
        dest = os.path.join(DOWNLOAD_DIR, f"likee_{int(time.time())}_{i}{ext}")
        try:
            _x_download_file(u, dest)
            out.append(dest)
        except Exception as e:
            print(f"[likee] file failed: {e}", flush=True)
    return out, title


def _x_snapchat_media(url):
    """Return (files, title) for a Snapchat link, or ([], '').

    Desktop-UA HTML carries og:video pointing at the sc-cdn media
    (proven 2026-12-04); yt-dlp stays as the fallback chain."""
    html, _final, _st = _x_fetch_html(url, [_X_DESKTOP_UA, _X_GOOGLEBOT_UA])
    title = ""
    m = re.search(r'<meta property="og:title" content="([^"]+)"', html)
    if m:
        title = m.group(1)[:80]
    candidates = []
    vm = re.search(r'og:video[^>]*content="([^"]+)"', html)
    if vm:
        candidates.append(_x_unescape_url(vm.group(1)))
    if not candidates:
        vm = re.search(r'"videoUrl":"(https:[^"]*sc-cdn[^"]*)"', html)
        if vm:
            candidates.append(_x_unescape_url(vm.group(1)))
    out = []
    for i, u in enumerate(candidates[:1]):
        dest = os.path.join(DOWNLOAD_DIR, f"snap_{int(time.time())}_{i}.mp4")
        try:
            _x_download_file(u, dest)
            out.append(dest)
        except Exception as e:
            print(f"[snapchat] file failed: {e}", flush=True)
    return out, title


# --- File hosts + direct links (expansion 2026-12-05) --------------------
# Dropbox / Google Drive / MediaFire / Pixeldrain / OneDrive / MEGA /
# direct file links. Every resolver returns a direct download URL
# (+ name/size hints when the host exposes them); the fetch itself
# is one capped, admission-controlled, parallel-range downloader so
# disk guards apply exactly like every other platform. Oversize
# videos still go through send_file's fit-to-cap re-encode;
# oversize non-videos are refused politely with the size shown.

_X_FILE_EXTS = (
    ".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi", ".mp3", ".m4a",
    ".ogg", ".opus", ".wav", ".flac", ".jpg", ".jpeg", ".png",
    ".webp", ".gif", ".pdf", ".zip", ".rar", ".7z", ".tar", ".gz",
    ".apk", ".exe", ".dmg", ".iso", ".txt", ".srt", ".epub", ".bin",
)
_X_VIDEO_EXTS_ALL = (".mp4", ".mov", ".webm", ".mkv", ".m4v", ".avi")
_X_AUDIO_EXTS = (".mp3", ".m4a", ".ogg", ".opus", ".wav", ".flac")


def _x_filehost_kind(url):
    u = (url or "").lower()
    if "dropbox.com" in u or "dropboxusercontent.com" in u:
        return "dropbox"
    if "drive.google.com" in u or "drive.usercontent.google.com" in u:
        return "gdrive"
    if "mediafire.com" in u:
        return "mediafire"
    if "pixeldrain.com" in u:
        return "pixeldrain"
    if "onedrive.live.com" in u or "1drv" ".ms" in u or "sharepoint.com" in u:
        return "onedrive"
    if "mega" ".nz" in u:
        return "mega"
    return None


def _x_looks_like_direct_file(url):
    """URL path ends with a known file extension (query ignored)."""
    try:
        path = url.split("?", 1)[0].split("#", 1)[0].lower()
        return path.endswith(_X_FILE_EXTS)
    except Exception:
        return False


def _x_safe_filename(name, fallback="file"):
    name = (name or "").strip().replace("\\", "/").split("/")[-1]
    name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name).strip(" .")
    return (name or fallback)[:120]


def _x_filename_from_headers(headers, url):
    cd = headers.get("content-disposition") or ""
    m = re.search(r"filename\*=UTF-8''([^;]+)", cd, re.I)
    if m:
        from urllib.parse import unquote
        return _x_safe_filename(unquote(m.group(1)))
    m = re.search(r'filename="?([^";]+)"?', cd, re.I)
    if m:
        return _x_safe_filename(m.group(1))
    from urllib.parse import unquote, urlparse
    base = unquote(urlparse(url).path.rstrip("/").split("/")[-1])
    return _x_safe_filename(base)


def _x_probe_url(url, session=None, headers=None):
    """Range-probe a direct URL: (final_url, total_bytes, filename,
    content_type, range_ok). total 0 = unknown. Never raises."""
    import requests as _rq
    sess = session or _rq
    hdrs = {"User-Agent": _X_DESKTOP_UA, "Range": "bytes=0-0",
            "Accept": "*/*", "Accept-Language": "en-US,en;q=0.9"}
    if headers:
        hdrs.update(headers)
    try:
        r = sess.get(url, headers=hdrs, timeout=30, stream=True,
                     allow_redirects=True)
        try:
            total = 0
            cr = r.headers.get("content-range") or ""
            m = re.search(r"/(\d+)\s*$", cr)
            if m:
                total = int(m.group(1))
            if not total and r.status_code == 200:
                total = int(r.headers.get("content-length") or 0)
            range_ok = r.status_code == 206
            name = _x_filename_from_headers(r.headers, r.url)
            ctype = (r.headers.get("content-type") or "").split(";")[0]
            return r.url, total, name, ctype, range_ok
        finally:
            r.close()
    except Exception:
        return url, 0, _x_filename_from_headers({}, url), "", False


class _X403Error(RuntimeError):
    """Every egress got 403/401/429 for this fetch."""


class _XCaptchaError(_X403Error):
    """The source demands a captcha for this egress/file."""


class _XLayoutError(RuntimeError):
    """Download-time faststart layout failed verification; the
    caller retries the ranged fetch without the layout."""


def _x_fetch_session(workers, proxy=None):
    import requests as _rq
    sess = _rq.Session()
    ad = _rq.adapters.HTTPAdapter(pool_connections=workers,
                                  pool_maxsize=workers * 2)
    sess.mount("https://", ad)
    sess.mount("http://", ad)
    if proxy:
        sess.proxies = {"http": proxy, "https": proxy}
    return sess


def _x_fetch_capped(url, dest, max_bytes, session=None, headers=None,
                    total_hint=0, range_ok=False, referer=None,
                    prefetch_box=None, egress_sessions=None,
                    span_cb=None):
    """Download url to dest with a hard byte cap. Ranged fetch v3
    (2026-12-05): pooled sessions, size-scaled workers/chunks
    (32x2MB for >=256MB — per-connection throttling rewards
    parallelism; 16x4MB measured 2.8MB/s vs 2.3MB/s for 8x8MB
    on Pixeldrain), per-span retry, dual egress (direct + WARP
    spans — Pixeldrain throttles per IP, two egresses beat
    one), download-time faststart layout for MP4s (moov
    pre-placed; no serial post-download shift), browser
    headers + Referer, and a 403 ladder (Botkeep evidence
    21:36: plain ?download GET 403'd while ranged probes
    passed — Pixeldrain is now always fetched ranged, and a
    403 rotates WARP and retries with smaller ranges).
    Range-ignored (200) responses fall back to a single stream
    instead of corrupting offsets.
    prefetch_box: when given, a head-ready callback probes
    meta+thumbnail from the .part file while the tail downloads.
    Returns bytes written."""
    import requests as _rq
    hdrs = {"User-Agent": _X_DESKTOP_UA, "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        hdrs["Referer"] = referer
    if headers:
        hdrs.update(headers)
    part = dest + ".part"
    _dl_register_active(dest)
    _dl_register_active(part)
    t0 = time.monotonic()
    total = int(total_hint or 0)

    def _egresses(workers):
        """[(name, session)] — explicit egress_sessions win
        (Pixeldrain dual-egress: per-IP throttling makes two
        egresses beat one); else caller's session alone;
        otherwise direct, plus WARP when the tunnel is up."""
        if egress_sessions:
            return list(egress_sessions)
        if session is not None:
            return [("direct", session)]
        out = [("direct", _x_fetch_session(workers))]
        try:
            proxy = _x_warp_proxy()
        except Exception:
            proxy = None
        if proxy:
            out.append(("warp", _x_fetch_session(workers, proxy)))
        return out

    def _ranged(egresses, workers, chunk, allow_layout=True):
        spans = [(s, min(s + chunk - 1, total - 1))
                 for s in range(0, total, chunk)]
        with open(part, "wb") as f:
            f.truncate(total)
        fd = os.open(part, os.O_WRONLY)
        # Download-time faststart (speed pass 2026-12-05): lay
        # the file out faststarted as spans land, so the serial
        # post-download moov shift disappears. Any doubt -> no
        # layout (plain offsets; send path faststarts in place).
        layout = None
        if allow_layout and dest.lower().endswith(
                (".mp4", ".mov", ".m4v")):
            def _fetch_range(s, e):
                last = None
                for _n, _sess in egresses:
                    h = dict(hdrs)
                    h["Range"] = f"bytes={s}-{e}"
                    try:
                        with _sess.get(url, headers=h,
                                       timeout=(10, 30),
                                       stream=True) as r:
                            if r.status_code != 206:
                                raise IOError(
                                    f"layout probe http {r.status_code}")
                            buf = b"".join(r.iter_content(512 * 1024))
                        if len(buf) != e - s + 1:
                            raise IOError("layout probe short read")
                        return buf
                    except Exception as exc:
                        last = exc
                raise last or IOError("layout probe failed")
            layout = _x_mp4_layout_plan(_fetch_range, total)
            if layout is not None:
                os.pwrite(fd, layout[2], layout[0])
                if span_cb:
                    span_cb(layout[0], layout[2])
                print(f"[faststart] download-time layout: moov "
                      f"{len(layout[2]) // 1024}KB pre-placed at "
                      f"{layout[0]}", flush=True)

        def _write_span(data, src_off):
            if layout is None:
                os.pwrite(fd, data, src_off)
                if span_cb:
                    span_cb(src_off, data)
                return
            insert_at, moov_end, _moov = layout
            shift = len(_moov)
            moov_pos = moov_end - shift
            end = src_off + len(data)
            for rs, re_, sh in ((0, insert_at, 0),
                                (insert_at, moov_pos, shift),
                                (moov_end, total, 0)):
                s = max(src_off, rs)
                e = min(end, re_)
                if s < e:
                    _seg = data[s - src_off:e - src_off]
                    os.pwrite(fd, _seg, s + sh)
                    if span_cb:
                        span_cb(s + sh, _seg)
            # Bytes inside [moov_pos, moov_end) are the source
            # moov: already written (shifted) at insert_at.

        done_spans = set()
        lock = threading.Lock()
        bad_egress = set()
        head_state = {"fired": False, "thread": None}
        head_need = {i for i, (s, e) in enumerate(spans)
                     if s < 16 * 1024 * 1024}
        if layout is None:
            # Without the layout, probing needs the tail moov.
            head_need.add(len(spans) - 1)

        def _maybe_head():
            if prefetch_box is None or head_state["fired"]:
                return
            with lock:
                if not head_need.issubset(done_spans):
                    return
                head_state["fired"] = True
            def _job():
                try:
                    meta = _x_probe_video_meta(part)
                    thumb = None
                    if meta.get("duration"):
                        thumb = _x_video_thumbnail(
                            part, meta=meta,
                            dest=dest + ".prethumb.jpg")
                    prefetch_box["meta"] = meta
                    prefetch_box["thumb"] = thumb
                    print(f"[prefetch] meta+thumb ready during "
                          f"download dur={meta.get('duration', 0):.0f}s "
                          f"thumb={'ok' if thumb else 'none'}",
                          flush=True)
                except Exception:
                    pass
            th = threading.Thread(target=_job, daemon=True)
            th.start()
            head_state["thread"] = th

        def _one(item):
            idx, (s, e) = item
            order = [egresses[(idx + k) % len(egresses)]
                     for k in range(len(egresses))]
            last = None
            for _try in range(3):
                name, sess = order[_try % len(order)]
                if name in bad_egress and len(egresses) > 1:
                    continue
                h = dict(hdrs)
                h["Range"] = f"bytes={s}-{e}"
                try:
                    with sess.get(url, headers=h, timeout=(10, 60),
                                  stream=True) as r:
                        if r.status_code in (401, 403, 429):
                            _body = ""
                            try:
                                _body = r.text[:300]
                            except Exception:
                                pass
                            if "captcha" in _body.lower():
                                with lock:
                                    bad_egress.add(name)
                                raise _XCaptchaError(
                                    f"captcha via {name}")
                            with lock:
                                bad_egress.add(name)
                            raise _X403Error(
                                f"http {r.status_code} via {name}")
                        if r.status_code == 200:
                            raise _XNoRangeError(
                                "server ignored Range")
                        r.raise_for_status()
                        off = s
                        for blk in r.iter_content(512 * 1024):
                            if not blk:
                                continue
                            _write_span(blk, off)
                            off += len(blk)
                    if off != e + 1:
                        raise IOError(
                            f"span {s}-{e} got {off - s}B")
                    with lock:
                        done_spans.add(idx)
                    _maybe_head()
                    return
                except _XNoRangeError:
                    raise
                except _X403Error as exc:
                    # Egress marked bad above; retry the span on
                    # the other egress before failing the fetch.
                    last = exc
                    continue
                except Exception as exc:
                    last = exc
                    time.sleep(0.5 * (_try + 1))
            if isinstance(last, _X403Error):
                raise last
            raise IOError(f"span {s}-{e} failed: {last}")

        def _run_spans(items):
            from concurrent.futures import ThreadPoolExecutor, \
                as_completed
            errors = {}
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futs = {pool.submit(_one, it): it[0]
                        for it in items}
                for fut in as_completed(futs):
                    idx = futs[fut]
                    try:
                        fut.result()
                    except Exception as exc:
                        errors[idx] = exc
            return errors

        try:
            errors = _run_spans(list(enumerate(spans)))
            if errors:
                # Retry only the missing spans on egresses that
                # have not 403'd (dual-egress resilience: one bad
                # egress must not restart the whole file).
                missing = [(i, spans[i]) for i in errors]
                alive = [(n, s) for n, s in egresses
                         if n not in bad_egress]
                if alive and len(alive) < len(egresses):
                    print(f"[filehost] retrying {len(missing)} "
                          f"spans on {alive[0][0]}", flush=True)
                    saved = list(egresses)
                    egresses[:] = alive
                    try:
                        errors = _run_spans(missing)
                    finally:
                        egresses[:] = saved
                if errors:
                    first = next(iter(errors.values()))
                    if isinstance(first, (_X403Error,
                                          _XNoRangeError)):
                        raise first
                    raise IOError(
                        f"ranged fetch failed: {first}")
        finally:
            os.close(fd)
            th = head_state.get("thread")
            if th is not None:
                th.join(timeout=15)
        if len(done_spans) != len(spans):
            raise RuntimeError("incomplete ranged download")
        if layout is not None:
            _order = _x_mp4_box_order(part)
            if not _order or _order[0] is None \
                    or _order[1] is None or _order[0] > _order[1]:
                raise _XLayoutError(
                    "layout verification failed (moov not first)")
        os.replace(part, dest)
        dt = time.monotonic() - t0
        print(f"[filehost] ranged fetch {total // (1024 * 1024)}MB "
              f"in {dt:.1f}s ({total / 1048576 / max(dt, 0.1):.1f}MB/s "
              f"workers={workers} chunk={chunk // 1048576}MB "
              f"egress={'+'.join(n for n, _ in egresses)})",
              flush=True)
        return total

    def _streamed(egresses):
        last = None
        for name, sess in egresses:
            written = 0
            try:
                with sess.get(url, headers=hdrs, timeout=(10, 120),
                              stream=True) as r:
                    if r.status_code in (401, 403, 429):
                        _body = ""
                        try:
                            _body = r.text[:500]
                        except Exception:
                            pass
                        if "captcha" in _body.lower():
                            raise _XCaptchaError(
                                f"captcha via {name}")
                        raise _X403Error(
                            f"http {r.status_code} via {name}")
                    r.raise_for_status()
                    _clen = int(r.headers.get("content-length") or 0)
                    _feed_ok = bool(span_cb) and _clen == total
                    with open(part, "wb") as f:
                        for blk in r.iter_content(512 * 1024):
                            if not blk:
                                continue
                            if _feed_ok:
                                span_cb(written, blk)
                            written += len(blk)
                            if written > max_bytes:
                                raise RuntimeError(
                                    f"USERMSG: الملف أكبر من الحد "
                                    f"الحالي (حوالي "
                                    f"{_x_cap_mb()}MB)، وقفت "
                                    f"التحميل.")
                            f.write(blk)
                os.replace(part, dest)
                dt = time.monotonic() - t0
                print(f"[filehost] streamed fetch "
                      f"{written // 1024}KB in {dt:.1f}s via "
                      f"{name}", flush=True)
                return written
            except _X403Error as exc:
                last = exc
                continue
        raise last or _X403Error("all egresses refused")

    try:
        if range_ok and total > 4 * 1024 * 1024:
            if total > max_bytes:
                raise RuntimeError(
                    f"USERMSG: الملف كبير ({total // (1024 * 1024)}MB) "
                    f"وأكبر من الحد الحالي "
                    f"(حوالي {_x_cap_mb()}MB).")
            # Speed pass (2026-12-05, نور: "ينفع تخليه اسرع؟"):
            # more, smaller spans — per-connection throttling
            # (Pixeldrain) rewards parallelism, and 2MB spans
            # shrink the straggler tail vs 4MB spans.
            if total >= 256 * 1024 * 1024:
                workers, chunk = 32, 2 * 1024 * 1024
            elif total >= 64 * 1024 * 1024:
                workers, chunk = 24, 2 * 1024 * 1024
            elif total >= 8 * 1024 * 1024:
                workers, chunk = 12, 2 * 1024 * 1024
            else:
                workers, chunk = 4, 2 * 1024 * 1024
            try:
                try:
                    return _ranged(_egresses(workers), workers, chunk)
                except _XLayoutError:
                    print("[faststart] layout failed; plain "
                          "re-fetch", flush=True)
                    return _ranged(_egresses(workers), workers,
                                   chunk, allow_layout=False)
            except _XNoRangeError:
                print("[filehost] range ignored; streamed "
                      "fallback", flush=True)
                return _streamed(_egresses(4))
            except _X403Error:
                # 403 ladder: fresh WARP endpoint + smaller
                # ranges (Pixeldrain 21:36 lesson).
                print("[filehost] 403 on ranged fetch; rotating "
                      "WARP and retrying small ranges",
                      flush=True)
                _proxy = None
                if _rotate_warp is not None:
                    try:
                        _proxy = _rotate_warp()
                    except Exception:
                        _proxy = None
                if not _proxy and _ensure_warp is not None:
                    try:
                        _proxy = _ensure_warp()
                    except Exception:
                        _proxy = None
                if _proxy:
                    return _ranged(
                        [("warp-fresh",
                          _x_fetch_session(12, _proxy))],
                        12, 2 * 1024 * 1024)
                raise
        try:
            return _streamed(_egresses(4))
        except _X403Error:
            _proxy = None
            if _rotate_warp is not None:
                try:
                    _proxy = _rotate_warp()
                except Exception:
                    _proxy = None
            if _proxy:
                return _streamed(
                    [("warp-fresh", _x_fetch_session(4, _proxy))])
            raise
    except Exception:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    finally:
        _dl_unregister_active(dest)
        _dl_unregister_active(part)

def _x_resolve_dropbox(url):
    """Shared link -> direct URL (dl=1 forces download; folder
    links stream a generated zip). Password-protected and dead
    links get clear refusals (verified 2026-12-05)."""
    u = url
    if "dropboxusercontent.com" in u:
        return u, None, 0, None
    if "dl=" in u:
        u = re.sub(r"dl=[01]", "dl=1", u)
    else:
        u += ("&" if "?" in u else "?") + "dl=1"
    _f, _t, _n, _c, _r = _x_probe_url(u)
    if _r in (404, 410) or (_c and "text/html" in _c):
        try:
            _pg = requests.get(url, timeout=20,
                               headers={"User-Agent": _X_DESKTOP_UA})
            _html = _pg.text or ""
        except Exception:
            _html = ""
        if "/sm/password" in _html:
            raise RuntimeError("USERMSG: الرابط ده محمي بكلمة سر.")
        if "File Deleted" in _html or "file deleted" in _html.lower():
            raise RuntimeError("USERMSG: الملف ده اتمسح من دروبوكس.")
        if _r in (404, 410):
            raise RuntimeError("USERMSG: الرابط ده مش شغال.")
    return u, _n, _t, None


def _x_resolve_gdrive(url):
    """Public Drive file -> (direct_url, name, size). Verified
    2026-12-05 (child B): small files 303 straight to
    drive.usercontent; large files return a virus-scan form
    whose action+hidden fields (confirm=t, uuid) must be
    followed; resourcekey is forwarded when present. Docs
    exports and folders (embeddedfolderview, <=5 children)
    supported."""
    _m = re.search(r"/file/d/([\w-]{10,})", url) or re.search(
        r"[?&]id=([\w-]{10,})", url)
    _rk = re.search(r"[?&]resourcekey=([\w-]+)", url)
    _rk_q = f"&resourcekey={_rk.group(1)}" if _rk else ""
    if "docs.google.com" in url:
        _dm = re.search(r"docs\.google\.com/(\w+)/d/([\w-]{10,})", url)
        if _dm:
            _fmt = {"document": "pdf", "spreadsheets": "xlsx",
                    "presentation": "pptx"}.get(_dm.group(1), "pdf")
            _du = (f"https://docs.google.com/{_dm.group(1)}/d/"
                   f"{_dm.group(2)}/export?format={_fmt}")
            _f, _t, _n, _c, _r = _x_probe_url(_du)
            return _f, _n, _t, None
        raise RuntimeError("USERMSG: رابط جوجل درايف ده مش مدعوم.")
    if not _m:
        _fm = re.search(r"/folders/([\w-]{10,})", url)
        if _fm:
            return ("__folder__", _fm.group(1), 0, None)
        raise RuntimeError("USERMSG: رابط جوجل درايف ده مش مدعوم.")
    _fid = _m.group(1)
    _uc = ("https://drive.google.com/uc?export=download"
           f"&id={_fid}{_rk_q}")
    _f, _t, _n, _c, _r = _x_probe_url(_uc)
    if _t or (_c and "text/html" not in _c):
        return _f, _n, _t, None
    try:
        _r2 = requests.get(_uc, timeout=20,
                           headers={"User-Agent": _X_DESKTOP_UA})
        _html = _r2.text or ""
    except Exception:
        _html = ""
    _am = re.search(r'action="([^"]*drive\.usercontent[^"]*)"', _html)
    if _am:
        _fields = dict(re.findall(
            r'name="([\w-]+)"\s+value="([^"]*)"', _html))
        _fields.setdefault("id", _fid)
        _fields.setdefault("export", "download")
        _fields.setdefault("confirm", "t")
        from urllib.parse import urlencode as _ue
        _du = _am.group(1).replace("&amp;", "&") + "?" + _ue(_fields)
        _f, _t, _n, _c, _r = _x_probe_url(_du)
        if _t or _f:
            return _f, _n, _t, None
    _du = ("https://drive.usercontent.google.com/download"
           f"?id={_fid}&export=download&confirm=t{_rk_q}")
    _f, _t, _n, _c, _r = _x_probe_url(_du)
    if _r == 403:
        raise RuntimeError(
            "USERMSG: جوجل درايف حاجب التحميل مؤقتاً (حد التحميل). "
            "جرب بعدين.")
    if not _f or (_c and "text/html" in _c):
        raise RuntimeError(
            "USERMSG: الملف ده مش عام أو الرابط مش شغال.")
    return _f, _n, _t, None


def _x_gdrive_folder_files(folder_id):
    """[file_id] from embeddedfolderview (<=5)."""
    try:
        _r = requests.get(
            "https://drive.google.com/embeddedfolderview"
            f"?id={folder_id}",
            timeout=20, headers={"User-Agent": _X_DESKTOP_UA})
        _ids = re.findall(r"/file/d/([\w-]{10,})", _r.text or "")
        _seen = []
        for _i in _ids:
            if _i not in _seen:
                _seen.append(_i)
        return _seen[:5]
    except Exception:
        return []


def _x_resolve_mediafire(url):
    """MediaFire page -> downloadButton direct link (verified
    2026-12-05). Password pages and broken-node repair pages
    get clear refusals."""
    try:
        _r = requests.get(url, timeout=20,
                          headers={"User-Agent": _X_DESKTOP_UA})
        _html = _r.text or ""
        _final = _r.url or ""
    except Exception:
        raise RuntimeError(
            "USERMSG: ميديافاير مش بيرد دلوقتي، جرب بعدين.")
    if 'name="downloadp"' in _html:
        raise RuntimeError("USERMSG: الرابط ده محمي بكلمة سر.")
    _m = re.search(r'href="([^"]+)"[^>]*id="downloadButton"', _html)
    if not _m:
        if "download_repair" in _final or "download_repair" in _html:
            raise RuntimeError(
                "USERMSG: الملف ده مش متاح على سيرفرات ميديافاير دلوقتي.")
        raise RuntimeError(
            "USERMSG: الملف ده مش موجود أو الرابط مش شغال.")
    _f, _t, _n, _c, _r2 = _x_probe_url(_m.group(1).replace("&amp;", "&"))
    return _f, _n, _t, None


_X_PIXELDRAIN_BACKOFF = (2, 5, 10)
_X_PIXELDRAIN_ROTATE_LOCK = threading.Lock()
_X_PIXELDRAIN_CAPTCHA_MSG = (
    "USERMSG: Pixeldrain قافل التحميل المباشر للملف ده دلوقتي "
    "وطالب تحقق كابتشا (بسبب كتر التحميل منه). افتح الرابط "
    "في المتصفح وحل التحقق ونزّله، أو جرب بعد شوية.")


def _x_pixeldrain_file_id(url):
    m = re.search(r"/u/([A-Za-z0-9_-]+)", url or "") or re.search(
        r"/api/file/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else None


def _x_pixeldrain_list_id(url):
    m = re.search(r"/l/([A-Za-z0-9_-]+)", url or "") or re.search(
        r"/api/list/([A-Za-z0-9_-]+)", url or "")
    return m.group(1) if m else None


def _x_pixeldrain_forms(fid):
    return [
        ("plain", f"https://pixeldrain.com/api/file/{fid}"),
        ("download", f"https://pixeldrain.com/api/file/{fid}?download"),
    ]


def _x_pixeldrain_headers(referer=None, range_header=None):
    hdrs = {"User-Agent": _X_DESKTOP_UA, "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        hdrs["Referer"] = referer
    if range_header:
        hdrs["Range"] = range_header
    return hdrs


def _x_pixeldrain_is_captcha(status, body=""):
    text = (body or "").lower()
    return status in (401, 403, 429) and (
        "file_rate_limited_captcha_required" in text
        or "captcha" in text)


def _x_pixeldrain_probe(fid, form_url, sess, referer=None,
                        probe_bytes=1):
    """Probe one Pixeldrain form/egress with a tiny range.

    Returns (total_bytes, range_ok). Raises _XCaptchaError /
    _X403Error for refused egresses so callers can advance the
    ladder instead of failing the whole download."""
    end = max(0, int(probe_bytes or 1) - 1)
    with sess.get(
            form_url,
            headers=_x_pixeldrain_headers(
                referer, f"bytes=0-{end}"),
            timeout=(10, 30), stream=True) as r:
        if r.status_code in (401, 403, 429):
            body = ""
            try:
                body = r.text[:1000]
            except Exception:
                pass
            if _x_pixeldrain_is_captcha(r.status_code, body):
                raise _XCaptchaError(
                    f"pixeldrain captcha http {r.status_code}")
            raise _X403Error(f"pixeldrain http {r.status_code}")
        if r.status_code not in (200, 206):
            raise IOError(f"pixeldrain http {r.status_code}")
        total = 0
        m = re.search(r"/(\d+)\s*$",
                      r.headers.get("content-range") or "")
        if m:
            total = int(m.group(1))
        if not total:
            try:
                total = int(r.headers.get("content-length") or 0)
            except Exception:
                total = 0
        return total, r.status_code == 206


def _x_pixeldrain_rotated_session():
    with _X_PIXELDRAIN_ROTATE_LOCK:
        proxy = None
        if _rotate_warp is not None:
            try:
                proxy = _rotate_warp()
            except Exception:
                proxy = None
        if not proxy and _ensure_warp is not None:
            try:
                proxy = _ensure_warp()
            except Exception:
                proxy = None
        if proxy:
            _X_WARP_CACHE["proxy"] = proxy
            _X_WARP_CACHE["ts"] = time.monotonic()
            return _x_fetch_session(16, proxy)
    return None


def _x_pixeldrain_candidates(fid, referer=None):
    """Yield (label, form_url, session) in ladder order.

    Direct forms first, then the current WARP egress, then fresh
    WARP identities with backoff. The generator only sleeps /
    rotates when the caller actually reaches that rung."""
    forms = _x_pixeldrain_forms(fid)
    direct = _x_fetch_session(16)
    for form_name, form_url in forms:
        yield f"direct-{form_name}", form_url, direct
    proxy = None
    try:
        proxy = _x_warp_proxy()
    except Exception:
        proxy = None
    if proxy:
        warp_sess = _x_fetch_session(16, proxy)
        for form_name, form_url in forms:
            yield f"warp-{form_name}", form_url, warp_sess
    for idx, delay in enumerate(_X_PIXELDRAIN_BACKOFF):
        if delay:
            time.sleep(delay)
        sess = _x_pixeldrain_rotated_session()
        if sess is None:
            continue
        for form_name, form_url in forms:
            yield f"warp-rot{idx + 1}-{form_name}", form_url, sess


def _x_pixeldrain_info(fid):
    """File info via direct, then WARP. Captcha availability is
    reported in the payload but does not stop resolution: the
    fetch ladder may still find a working egress/form."""
    last = None
    sessions = [("direct", _x_fetch_session(4))]
    try:
        proxy = _x_warp_proxy()
    except Exception:
        proxy = None
    if proxy:
        sessions.append(("warp", _x_fetch_session(4, proxy)))
    for _name, sess in sessions:
        try:
            r = sess.get(
                f"https://pixeldrain.com/api/file/{fid}/info",
                headers=_x_pixeldrain_headers(
                    f"https://pixeldrain.com/u/{fid}"),
                timeout=20)
            data = r.json()
            if isinstance(data, dict) and data.get("success"):
                return data
            last = RuntimeError(str(data)[:160])
            if isinstance(data, dict) and data.get("value") == "not_found":
                raise RuntimeError(
                    "USERMSG: ملف Pixeldrain ده مش موجود أو اتمسح.")
        except RuntimeError:
            raise
        except Exception as exc:
            last = exc
    raise RuntimeError(
        f"USERMSG: معرفتش أقرأ رابط Pixeldrain ده. ({last})")


def _x_pixeldrain_list(lid):
    last = None
    sessions = [("direct", _x_fetch_session(4))]
    try:
        proxy = _x_warp_proxy()
    except Exception:
        proxy = None
    if proxy:
        sessions.append(("warp", _x_fetch_session(4, proxy)))
    for _name, sess in sessions:
        try:
            r = sess.get(
                f"https://pixeldrain.com/api/list/{lid}",
                headers=_x_pixeldrain_headers(
                    f"https://pixeldrain.com/l/{lid}"),
                timeout=20)
            data = r.json()
            if isinstance(data, dict) and data.get("success"):
                return data
            last = RuntimeError(str(data)[:160])
            if isinstance(data, dict) and data.get("value") == "not_found":
                raise RuntimeError(
                    "USERMSG: قائمة Pixeldrain دي مش موجودة أو اتمسحت.")
        except RuntimeError:
            raise
        except Exception as exc:
            last = exc
    raise RuntimeError(
        f"USERMSG: معرفتش أقرأ قائمة Pixeldrain دي. ({last})")


class _XStreamReader:
    """Buffered reader over a requests streaming response."""

    def __init__(self, response):
        self._it = response.iter_content(512 * 1024)
        self._buf = bytearray()
        self._eof = False

    def _fill(self, need):
        while len(self._buf) < need and not self._eof:
            try:
                chunk = next(self._it)
            except StopIteration:
                self._eof = True
                break
            if chunk:
                self._buf.extend(chunk)

    def read_exact(self, n):
        self._fill(n)
        if len(self._buf) < n:
            raise IOError("unexpected end of zip stream")
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def read_some(self, n=512 * 1024):
        if not self._buf:
            self._fill(1)
        out = bytes(self._buf[:n])
        del self._buf[:n]
        return out

    def unread(self, data):
        if data:
            self._buf[:0] = data


def _x_pixeldrain_zip_stream(fid, write_cb, *, size_hint=0,
                             name_hint=None, referer=None):
    """Stream the official multi-file zip form and write the
    requested entry's bytes to write_cb. Returns bytes written.

    Pixeldrain serves comma-separated file IDs as a generated
    zip; repeating the ID yields a zip whose first entry is the
    file. The entry is decompressed on the fly (stored/deflate/
    bzip2), so the zip itself is never stored."""
    import bz2 as _bz2
    import struct as _struct
    import zlib as _zlib

    zip_url = f"https://pixeldrain.com/api/file/{fid},{fid}"
    wanted = os.path.basename(name_hint or "")
    last = None
    captcha_seen = False

    def _sessions():
        yield "direct", _x_fetch_session(4)
        try:
            proxy = _x_warp_proxy()
        except Exception:
            proxy = None
        if proxy:
            yield "warp", _x_fetch_session(4, proxy)
        for idx, delay in enumerate(_X_PIXELDRAIN_BACKOFF):
            if delay:
                time.sleep(delay)
            sess = _x_pixeldrain_rotated_session()
            if sess is not None:
                yield f"warp-rot{idx + 1}", sess

    for label, sess in _sessions():
        try:
            with sess.get(
                    zip_url,
                    headers=_x_pixeldrain_headers(referer),
                    timeout=(10, 120), stream=True) as r:
                if r.status_code in (401, 403, 429):
                    body = ""
                    try:
                        body = r.text[:1000]
                    except Exception:
                        pass
                    if _x_pixeldrain_is_captcha(r.status_code, body):
                        captcha_seen = True
                        raise _XCaptchaError(
                            f"pixeldrain zip captcha via {label}")
                    raise _X403Error(
                        f"pixeldrain zip http {r.status_code} via {label}")
                if r.status_code != 200:
                    raise IOError(
                        f"pixeldrain zip http {r.status_code}")
                reader = _XStreamReader(r)
                written = 0
                entry_index = 0
                while True:
                    header = reader.read_exact(30)
                    sig, _ver, flags, method, _mt, _md, _crc, \
                        comp_size, uncomp_size, name_len, \
                        extra_len = _struct.unpack(
                            "<IHHHHHIIIHH", header)
                    if sig != 0x04034B50:
                        raise IOError("zip stream: bad local header")
                    name = reader.read_exact(name_len).decode(
                        "utf-8", "replace")
                    extra = reader.read_exact(extra_len) if extra_len else b""
                    zip64 = False
                    _ep = 0
                    while _ep + 4 <= len(extra):
                        _tag, _elen = _struct.unpack_from(
                            "<HH", extra, _ep)
                        if _tag == 0x0001:
                            zip64 = True
                        _ep += 4 + _elen
                    match = (not wanted
                             or os.path.basename(name) == wanted)
                    entry_index += 1
                    sink = write_cb if match else (lambda _b: None)
                    if method == 0:
                        remaining = comp_size or int(size_hint or 0)
                        if remaining <= 0:
                            raise IOError(
                                "zip stream: stored entry size unknown")
                        while remaining > 0:
                            chunk = reader.read_some(
                                min(512 * 1024, remaining))
                            if not chunk:
                                raise IOError(
                                    "zip stream: truncated stored entry")
                            sink(chunk)
                            if match:
                                written += len(chunk)
                            remaining -= len(chunk)
                    elif method in (8, 12):
                        decomp = (_zlib.decompressobj(-15)
                                  if method == 8
                                  else _bz2.BZ2Decompressor())
                        while not decomp.eof:
                            chunk = reader.read_some(512 * 1024)
                            if not chunk:
                                raise IOError(
                                    "zip stream: truncated deflate entry")
                            out = decomp.decompress(chunk)
                            if out:
                                sink(out)
                                if match:
                                    written += len(out)
                                    if size_hint and written > int(size_hint):
                                        raise IOError(
                                            "zip stream: entry larger than info size")
                        if decomp.unused_data:
                            reader.unread(decomp.unused_data)
                        tail = decomp.flush() if method == 8 else b""
                        if tail:
                            sink(tail)
                            if match:
                                written += len(tail)
                    else:
                        raise IOError(
                            f"zip stream: unsupported method {method}")
                    if match:
                        if size_hint and written != int(size_hint):
                            raise IOError(
                                f"zip stream: got {written}B, "
                                f"expected {int(size_hint)}B")
                        print(f"[pixeldrain] zip form via {label} "
                              f"extracted {written // 1048576}MB",
                              flush=True)
                        return written
                    if flags & 0x8:
                        # Data descriptor after the entry data:
                        # optional PK\x07\x08 signature, CRC, then
                        # compressed/uncompressed sizes (8 bytes
                        # each for ZIP64, else 4).
                        _sig = reader.read_exact(4)
                        _tail = 20 if zip64 else 12
                        if _sig == b"PK\x07\x08":
                            reader.read_exact(_tail)
                        else:
                            reader.read_exact(_tail - 4)
        except (_XCaptchaError, _X403Error) as exc:
            last = exc
            print(f"[pixeldrain] zip form via {label} refused: "
                  f"{exc}", flush=True)
            continue
        except Exception as exc:
            last = exc
            print(f"[pixeldrain] zip form via {label} failed: "
                  f"{exc}", flush=True)
            continue
    if captcha_seen:
        raise _XCaptchaError("pixeldrain zip captcha on all egresses")
    raise last or IOError("pixeldrain zip form failed")


def _x_pixeldrain_zip_fetch(fid, dest, max_bytes, *, size_hint=0,
                            name_hint=None, referer=None):
    part = dest + ".part"
    _dl_register_active(dest)
    _dl_register_active(part)
    try:
        with open(part, "wb") as f:
            written = _x_pixeldrain_zip_stream(
                fid, f.write, size_hint=size_hint,
                name_hint=name_hint, referer=referer)
        if written > max_bytes:
            raise RuntimeError(
                f"USERMSG: الملف أكبر من الحد الحالي "
                f"(حوالي {_x_cap_mb()}MB)، وقفت التحميل.")
        os.replace(part, dest)
        return written
    except Exception:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    finally:
        _dl_unregister_active(dest)
        _dl_unregister_active(part)


def _x_pixeldrain_fetch(fid, dest, max_bytes, *, size_hint=0,
                        name_hint=None, referer=None,
                        prefetch_box=None):
    """Pixeldrain download ladder: probe ranged forms across
    direct/WARP/rotated-WARP egresses with backoff, fetch via
    the first working route, fall back to the multi-file zip
    form, and only then report captcha. Speed pass
    (2026-12-05): when BOTH current egresses pass the probe,
    the ranged fetch runs dual-egress (Pixeldrain throttles
    per IP — one egress was the 447MB/~2min bottleneck)."""
    last = None
    captcha_seen = False
    primary = None  # (label, form_url, sess, total, range_ok)
    second = None   # (label, sess)
    tried_groups = set()
    # Both non-rotation egresses count as "current": the
    # candidate iterator only yields warp forms when a WARP
    # session exists, so probing warp when yielded is right
    # even if the proxy check raced.
    current_groups = {"direct", "warp"}
    _cand_iter = iter(_x_pixeldrain_candidates(fid, referer))
    while True:
        if primary is not None and current_groups <= tried_groups:
            break  # both current egresses probed; no rotations
        try:
            label, form_url, sess = next(_cand_iter)
        except StopIteration:
            break
        group = label.rsplit("-", 1)[0]
        if primary is not None:
            # Primary found: only still probe the OTHER current
            # egress as a second span source; rotations (which
            # sleep + rotate) are not worth it once a route works.
            if group.startswith("warp-rot"):
                break
            if group == primary[0].rsplit("-", 1)[0] \
                    or group in tried_groups:
                continue
        tried_groups.add(group)
        try:
            total, range_ok = _x_pixeldrain_probe(
                fid, form_url, sess, referer)
            print(f"[pixeldrain] route {label} probe ok "
                  f"range={range_ok}", flush=True)
            if primary is None:
                primary = (label, form_url, sess, total, range_ok)
                if group.startswith("warp-rot"):
                    break  # rotated route: single-egress fetch
                continue
            second = (label, sess)
            break
        except _XCaptchaError as exc:
            captcha_seen = True
            last = exc
            print(f"[pixeldrain] route {label} captcha; "
                  f"advancing ladder", flush=True)
            continue
        except _X403Error as exc:
            last = exc
            print(f"[pixeldrain] route {label} refused: {exc}; "
                  f"advancing ladder", flush=True)
            continue
        except Exception as exc:
            last = exc
            print(f"[pixeldrain] route {label} failed: {exc}; "
                  f"advancing ladder", flush=True)
            continue
    if primary is not None:
        label, form_url, sess, total, range_ok = primary
        egresses = [(label, sess)]
        if second is not None:
            egresses.append(second)
            print(f"[pixeldrain] dual-egress fetch "
                  f"{label}+{second[0]}", flush=True)
        try:
            return _x_fetch_capped(
                form_url, dest, max_bytes,
                egress_sessions=egresses,
                total_hint=int(size_hint or total or 0),
                range_ok=range_ok, referer=referer,
                prefetch_box=prefetch_box)
        except _XCaptchaError as exc:
            captcha_seen = True
            last = exc
            print(f"[pixeldrain] fetch captcha on {label}; "
                  f"zip fallback next", flush=True)
        except Exception as exc:
            last = exc
            print(f"[pixeldrain] fetch failed on {label}: "
                  f"{exc}; zip fallback next", flush=True)
    try:
        return _x_pixeldrain_zip_fetch(
            fid, dest, max_bytes, size_hint=size_hint,
            name_hint=name_hint, referer=referer)
    except _XCaptchaError as exc:
        captcha_seen = True
        last = exc
    except Exception as exc:
        last = exc
    if captcha_seen:
        raise RuntimeError(_X_PIXELDRAIN_CAPTCHA_MSG)
    raise last or IOError("pixeldrain fetch failed")


def _x_pixeldrain_range_source(fid, total, *, referer=None,
                               prefetch_ahead=0):
    """Range source whose blocks advance the Pixeldrain egress
    ladder on captcha/403 (oversize pipe/ZIP paths)."""
    total = int(total)
    state = {
        "candidates": None,
        "route": None,
        "generation": 0,
        "captcha": False,
        "exhausted": False,
    }
    lock = threading.Lock()

    def _advance_locked():
        if state["candidates"] is None:
            state["candidates"] = iter(
                _x_pixeldrain_candidates(fid, referer))
        try:
            state["route"] = next(state["candidates"])
            state["generation"] += 1
            print(f"[pixeldrain] range route "
                  f"{state['route'][0]}", flush=True)
            return True
        except StopIteration:
            state["exhausted"] = True
            return False

    def _fetch(s, e):
        last = None
        while True:
            with lock:
                if state["route"] is None:
                    if not _advance_locked():
                        if state["captcha"]:
                            raise RuntimeError(
                                _X_PIXELDRAIN_CAPTCHA_MSG)
                        raise last or _X403Error(
                            "pixeldrain range: all egresses refused")
                generation = state["generation"]
                label, form_url, sess = state["route"]
            try:
                with sess.get(
                        form_url,
                        headers=_x_pixeldrain_headers(
                            referer, f"bytes={s}-{e}"),
                        timeout=(15, 60), stream=True) as r:
                    if r.status_code in (401, 403, 429):
                        body = ""
                        try:
                            body = r.text[:1000]
                        except Exception:
                            pass
                        if _x_pixeldrain_is_captcha(
                                r.status_code, body):
                            raise _XCaptchaError(
                                f"pixeldrain range captcha via {label}")
                        raise _X403Error(
                            f"pixeldrain range http "
                            f"{r.status_code} via {label}")
                    if r.status_code == 200 and s > 0:
                        raise _XNoRangeError(
                            "pixeldrain: server ignored Range")
                    if r.status_code not in (200, 206):
                        raise IOError(f"http {r.status_code}")
                    data = r.content
                if len(data) != e - s + 1:
                    raise IOError(
                        f"range {s}-{e} got {len(data)}B")
                return data
            except (_XCaptchaError, _X403Error) as exc:
                last = exc
                with lock:
                    if isinstance(exc, _XCaptchaError):
                        state["captcha"] = True
                    if state["generation"] == generation:
                        print(f"[pixeldrain] range route {label} "
                              f"refused; advancing ladder",
                              flush=True)
                        state["route"] = None
                continue
            except _XNoRangeError:
                raise
            except Exception as exc:
                last = exc
                # Transient block failure: retry the same route a
                # couple of times before advancing egresses.
                for _attempt in range(2):
                    time.sleep(1)
                    try:
                        with sess.get(
                                form_url,
                                headers=_x_pixeldrain_headers(
                                    referer, f"bytes={s}-{e}"),
                                timeout=(15, 60), stream=True) as r:
                            if r.status_code in (401, 403, 429):
                                raise _X403Error(
                                    f"pixeldrain range http "
                                    f"{r.status_code}")
                            r.raise_for_status()
                            data = r.content
                        if len(data) == e - s + 1:
                            return data
                    except (_XCaptchaError, _X403Error) as exc2:
                        last = exc2
                        with lock:
                            if isinstance(exc2, _XCaptchaError):
                                state["captcha"] = True
                            if state["generation"] == generation:
                                state["route"] = None
                        break
                    except Exception as exc2:
                        last = exc2
                else:
                    raise IOError(
                        f"pixeldrain range fetch failed: {last}")
                continue

    return _XRangeSource(total, _fetch, tag="pixeldrain-range",
                         prefetch_ahead=prefetch_ahead)


def _x_resolve_pixeldrain(url):
    """Returns list of (direct_url, name, size) — one per file.

    A captcha availability flag no longer fails resolution: the
    fetch ladder tries other egresses/forms first and only
    reports captcha after exhausting them."""
    fid = _x_pixeldrain_file_id(url)
    if fid:
        info = _x_pixeldrain_info(fid)
        if "captcha" in str(info.get("availability") or ""):
            print(f"[pixeldrain] {fid} captcha-flagged; "
                  f"fetch ladder will try egresses/forms",
                  flush=True)
        return [(f"https://pixeldrain.com/api/file/{fid}",
                 info.get("name"), int(info.get("size") or 0))]
    lid = _x_pixeldrain_list_id(url)
    if lid:
        data = _x_pixeldrain_list(lid)
        out = []
        for f in (data.get("files") or [])[:5]:
            out.append((f"https://pixeldrain.com/api/file/{f['id']}",
                        f.get("name"), int(f.get("size") or 0)))
        if out:
            return out
    raise RuntimeError("USERMSG: معرفتش أقرأ رابط Pixeldrain ده.")


_X_BADGER = {"token": "", "at": 0.0}


def _x_badger_token(force=False):
    """OneDrive anonymous access token (badger flow, verified
    2026-12-05: the plain shares API is 401 without it).
    Cached ~6 days; re-minted on demand/401."""
    if (not force and _X_BADGER["token"]
            and time.monotonic() - _X_BADGER["at"] < 6 * 86400):
        return _X_BADGER["token"]
    _tok = ""
    for _attempt in (0, 1):
        try:
            _r = requests.post(
                "https://api-badgerp.svc.ms/v1.0/token",
                json={"appId": "5cbed6ac-a083-4e14-b191-b4ba07653de2"},
                timeout=30)
            _tok = (_r.json() or {}).get("token") or ""
            if _tok:
                break
        except Exception:
            if _attempt == 0:
                time.sleep(2)
    if _tok:
        _X_BADGER["token"] = _tok
        _X_BADGER["at"] = time.monotonic()
    return _tok


def _x_resolve_onedrive(url):
    """OneDrive share -> (direct_url, name, size) via the badger
    token shares API (verified 2026-12-05). Folders return
    ("__folder__", share_id, 0) for child enumeration."""
    import base64 as _b64
    _enc = _b64.urlsafe_b64encode(url.encode()).decode().rstrip("=")
    _share = "u!" + _enc
    for _attempt in (0, 1):
        _tok = _x_badger_token(force=bool(_attempt))
        if not _tok:
            break
        try:
            _r = requests.get(
                "https://api.onedrive.com/v1.0/shares/"
                f"{_share}/driveItem",
                headers={"Authorization": f"Badger {_tok}",
                         "Prefer": "autoredeem"},
                timeout=20)
        except Exception:
            continue
        if _r.status_code == 401 and not _attempt:
            continue
        if _r.status_code == 404:
            raise RuntimeError(
                "USERMSG: الرابط ده مش شغال أو الملف اتشال.")
        if _r.status_code == 403:
            raise RuntimeError("USERMSG: الملف ده مش عام.")
        _j = _r.json() or {}
        if _j.get("folder"):
            return "__folder__", _share, 0, None
        _du = _j.get("@content.downloadUrl") or ""
        if _du:
            return (_du, _j.get("name") or "",
                    int(_j.get("size") or 0), None)
    raise RuntimeError("USERMSG: ون درايف مش بيرد دلوقتي، جرب بعدين.")


def _x_onedrive_folder_files(share_id):
    """[(direct_url, name, size)] children of a folder share."""
    _tok = _x_badger_token()
    if not _tok:
        return []
    try:
        _r = requests.get(
            "https://api.onedrive.com/v1.0/shares/"
            f"{share_id}/driveItem?$expand=children",
            headers={"Authorization": f"Badger {_tok}",
                     "Prefer": "autoredeem"},
            timeout=20)
        _kids = (_r.json() or {}).get("children") or []
        _out = []
        for _k in _kids[:5]:
            _du = _k.get("@content.downloadUrl") or ""
            if _du:
                _out.append((_du, _k.get("name") or "",
                             int(_k.get("size") or 0)))
        return _out
    except Exception:
        return []


def _x_mega_b64d(text):
    import base64 as _b64
    _t = (text or "").replace("-", "+").replace("_", "/")
    _t += "=" * (-len(_t) % 4)
    return _b64.b64decode(_t)


def _x_mega_file_key(key32):
    """32-byte file key -> (aes_key, ctr_iv) via word XOR."""
    aes_key = bytes(a ^ b for a, b in zip(key32[:16], key32[16:32]))
    return aes_key, key32[16:24]


def _x_mega_decrypt_attrs(at_b64, aes_key):
    """Attrs are AES-CBC (IV 0), 'MEGA' + JSON + NUL padding."""
    from Cryptodome.Cipher import AES
    _raw = AES.new(aes_key, AES.MODE_CBC, iv=b"\0" * 16).decrypt(
        _x_mega_b64d(at_b64))
    _raw = _raw.rstrip(b"\0")
    if _raw.startswith(b"MEGA"):
        _raw = _raw[4:]
    try:
        return json.loads(_raw.decode("utf-8", "replace"))
    except Exception:
        return {}


_MEGA_ERRORS = {
    -9: "USERMSG: الملف ده مش موجود على MEGA أو الرابط غلط.",
    -16: "USERMSG: الملف ده محجوب على MEGA.",
    -17: "USERMSG: MEGA واصل لحد التحميل دلوقتي، جرب بعدين.",
    -3: "USERMSG: MEGA مشغول دلوقتي، جرب بعد شوية.",
    -4: "USERMSG: MEGA مشغول دلوقتي، جرب بعد شوية.",
}


def _x_mega_api(payload, node_id):
    """Anonymous MEGA API call (verified 2026-12-05)."""
    _last = None
    for _attempt in range(3):
        try:
            _r = requests.post(
                "https://g.api.mega.co.nz/cs",
                params={"id": 0, "n": node_id}, json=payload, timeout=60,
                headers={"User-Agent": _X_DESKTOP_UA})
            break
        except Exception as _e:
            _last = _e
            time.sleep(2 * (_attempt + 1))
    else:
        raise RuntimeError("USERMSG: MEGA مش بيرد دلوقتي، جرب بعدين.")
    _j = _r.json()
    if isinstance(_j, int):
        raise RuntimeError(_MEGA_ERRORS.get(
            _j, "USERMSG: MEGA رفض الرابط ده."))
    if isinstance(_j, list) and _j:
        _first = _j[0]
        if isinstance(_first, int):
            raise RuntimeError(_MEGA_ERRORS.get(
                _first, "USERMSG: MEGA رفض الرابط ده."))
        return _first
    raise RuntimeError("USERMSG: MEGA مش بيرد دلوقتي، جرب بعدين.")


def _x_resolve_mega(url):
    """MEGA public link -> list of targets (direct_g_url, name,
    size, ("mega", aes_key, iv)). Single file and folder (first
    5 files) supported; anonymous API, no account."""
    from Cryptodome.Cipher import AES
    m = re.search(r"/file/([A-Za-z0-9_-]+)#([A-Za-z0-9_-]+)", url) or \
        re.search(r"#!([A-Za-z0-9_-]+)!([A-Za-z0-9_-]+)", url)
    if m:
        fid, key_b64 = m.group(1), m.group(2)
        key32 = _x_mega_b64d(key_b64)
        aes_key, iv = _x_mega_file_key(key32)
        info = _x_mega_api([{"a": "g", "p": fid, "g": 1, "ssl": 1}], fid)
        attrs = _x_mega_decrypt_attrs(info["at"], aes_key)
        return [(info["g"], attrs.get("n"), int(info.get("s") or 0),
                 ("mega", aes_key, iv))]
    m = re.search(r"/folder/([A-Za-z0-9_-]+)#([A-Za-z0-9_-]+)", url) or \
        re.search(r"#F!([A-Za-z0-9_-]+)!([A-Za-z0-9_-]+)", url)
    if m:
        folder_id, fkey_b64 = m.group(1), m.group(2)
        folder_key = _x_mega_b64d(fkey_b64)[:16]
        listing = _x_mega_api([{"a": "f", "c": 1, "ca": 1}], folder_id)
        out = []
        for node in listing.get("f") or []:
            if node.get("t") != 0 or len(out) >= 5:
                continue
            enc_key = node.get("k", "").split(":")[-1]
            key32 = AES.new(folder_key, AES.MODE_ECB).decrypt(
                _x_mega_b64d(enc_key))
            aes_key, iv = _x_mega_file_key(key32)
            attrs = _x_mega_decrypt_attrs(node.get("a", ""), aes_key)
            info = _x_mega_api(
                [{"a": "g", "g": 1, "ssl": 1, "n": node["h"]}], folder_id)
            out.append((info["g"], attrs.get("n"),
                        int(info.get("s") or node.get("s") or 0),
                        ("mega", aes_key, iv)))
        if out:
            return out
    raise RuntimeError(
        "USERMSG: معرفتش أقرأ رابط MEGA ده. اتأكد إنه رابط ملف "
        "أو مجلد عام.")


def _x_fetch_mega(url, dest, max_bytes, aes_key, iv, size=0):
    """Download a MEGA g-URL decrypting AES-CTR. Parallel ranges
    with per-range counter seek (verified 2026-12-05: CTR is
    seekable at 16-byte boundaries); single-stream fallback."""
    import requests as _rq
    from Cryptodome.Cipher import AES
    from Cryptodome.Util import Counter as _Ctr
    part = dest + ".part"
    _dl_register_active(dest)
    _dl_register_active(part)
    t0 = time.monotonic()
    try:
        if size and size > 4 * 1024 * 1024:
            _chunk = 8 * 1024 * 1024
            _ranges = [(s0, min(s0 + _chunk, size))
                       for s0 in range(0, size, _chunk)]
            _written = [0]

            def _one(rng):
                s0, e0 = rng
                _aligned = (s0 // 16) * 16
                _skip = s0 - _aligned
                _ctr = _Ctr.new(64, prefix=iv,
                                initial_value=_aligned // 16)
                _cipher = AES.new(aes_key, AES.MODE_CTR, counter=_ctr)
                _r = _rq.get(url, timeout=120, stream=True,
                             headers={"User-Agent": "Mozilla/5.0",
                                      "Range": f"bytes={_aligned}-{e0 - 1}"})
                _r.raise_for_status()
                _buf = b""
                for _blk in _r.iter_content(256 * 1024):
                    _buf += _blk
                _plain = _cipher.decrypt(_buf)[_skip:]
                with open(part, "r+b") as _f:
                    _f.seek(s0)
                    _f.write(_plain)
                _written[0] += len(_plain)

            with open(part, "wb") as _f:
                _f.truncate(size)
            from concurrent.futures import ThreadPoolExecutor as _TPE5
            with _TPE5(max_workers=8) as _ex:
                list(_ex.map(_one, _ranges))
            if _written[0] > max_bytes:
                raise RuntimeError(
                    f"USERMSG: الملف أكبر من الحد الحالي "
                    f"(حوالي {_x_cap_mb()}MB).")
            os.replace(part, dest)
            print(f"[filehost] mega fetch {_written[0] // 1024}KB "
                  f"in {time.monotonic() - t0:.1f}s (parallel)",
                  flush=True)
            return _written[0]
        cipher = AES.new(aes_key, AES.MODE_CTR, nonce=iv, initial_value=0)
        written = 0
        with _rq.get(url, timeout=120, stream=True,
                     headers={"User-Agent": "Mozilla/5.0"}) as r:
            r.raise_for_status()
            with open(part, "wb") as f:
                for blk in r.iter_content(256 * 1024):
                    if not blk:
                        continue
                    written += len(blk)
                    if written > max_bytes:
                        raise RuntimeError(
                            f"USERMSG: الملف أكبر من الحد الحالي "
                            f"(حوالي {_x_cap_mb()}MB)، "
                            f"وقفت التحميل.")
                    f.write(cipher.decrypt(blk))
        os.replace(part, dest)
        print(f"[filehost] mega fetch {written // 1024}KB "
              f"in {time.monotonic() - t0:.1f}s", flush=True)
        return written
    except Exception:
        try:
            os.remove(part)
        except OSError:
            pass
        raise
    finally:
        _dl_unregister_active(dest)
        _dl_unregister_active(part)


_X_FILEHOST_RESOLVERS = {
    "dropbox": _x_resolve_dropbox,
    "gdrive": _x_resolve_gdrive,
    "mediafire": _x_resolve_mediafire,
    "onedrive": _x_resolve_onedrive,
}


# --- Oversize handling v2 (2026-12-05, نور: "لو حاجه حجمها كبير تتضغط") --
# Oversize things get compressed/extracted, not refused:
#   * oversize VIDEO (file hosts, direct links, yt-dlp platforms,
#     MEGA): ranged pipe fit-encode — the input is range-fetched
#     in parallel and served to ffmpeg through a localhost Range
#     server (seekable, so moov-at-end MP4s work); peak disk =
#     output + buffers, the full input never lands on disk.
#   * oversize ZIP: ranged extraction — EOCD + central directory
#     via Range, per-entry ranged decompress; video entries are
#     fit-encoded, oversize non-video entries are skipped and
#     reported; cumulative extracted budget = effective cap.
#   * oversize 7Z: py7zr over a ranged file-like (lazy import;
#     entries extracted one at a time under the same budget).
#   * oversize RAR: no unrar binary exists on the host and no
#     pure-Python RAR decoder is viable -> clear refusal naming
#     the cap and format.
# Messages always state the real current cap and what was done.

_X_FH_NOTES = {}
_X_FH_NOTES_LOCK = threading.Lock()


def _x_fh_note_set(url, note):
    if not url or not note:
        return
    with _X_FH_NOTES_LOCK:
        _X_FH_NOTES[url] = note


def _x_fh_note_pop(url):
    if not url:
        return None
    with _X_FH_NOTES_LOCK:
        return _X_FH_NOTES.pop(url, None)


def _x_effective_cap():
    """Largest file we can produce and send right now. Local mode:
    a file:// send reads the file in place and deletes it after,
    so the producible ceiling is free - 30MB margin (round-4
    accounting). Cloud mode: Telegram's 50MB."""
    if not _x_local_active():
        return _CLOUD_SEND_BYTES
    return max(_CLOUD_SEND_BYTES, _x_free_disk() - _SEND_MARGIN_BYTES)


def _x_cap_mb():
    return _x_effective_cap() // (1024 * 1024)


class _XNoRangeError(RuntimeError):
    """The server ignored Range requests (answered 200)."""


class _XRangeSource:
    """Random-access ranged reader with a bounded block cache.
    fetch_range(s, e_inclusive) -> bytes (exact length). Blocks
    are 8MB; at most 8 cached (~64MB RAM on the 512MB host).
    prefetch_ahead>0 (video pipe paths only): background-fetch
    the next blocks so sequential ffmpeg reads never wait on a
    cold block. ZIP/7Z sources keep prefetch 0 — skipped entries'
    bytes must never be fetched."""

    _BLOCK = 8 * 1024 * 1024
    _MAX_BLOCKS = 8

    def __init__(self, total, fetch_range, tag="range",
                 prefetch_ahead=0):
        self.total = int(total)
        self._fetch = fetch_range
        self.tag = tag
        self.prefetch_ahead = int(prefetch_ahead or 0)
        self._cache = {}
        self._order = []
        self._lock = threading.Lock()
        self._block_locks = {}
        self._prefetching = set()

    def _block(self, idx):
        with self._lock:
            data = self._cache.get(idx)
            if data is not None:
                return data
            lock = self._block_locks.setdefault(idx, threading.Lock())
        with lock:
            with self._lock:
                data = self._cache.get(idx)
                if data is not None:
                    return data
            s = idx * self._BLOCK
            e = min(s + self._BLOCK, self.total) - 1
            data = self._fetch(s, e)
            if len(data) != e - s + 1:
                raise IOError(f"{self.tag}: range {s}-{e} "
                              f"got {len(data)}B")
            with self._lock:
                self._cache[idx] = data
                self._order.append(idx)
                while len(self._order) > self._MAX_BLOCKS:
                    old = self._order.pop(0)
                    self._cache.pop(old, None)
            self._kick_prefetch(idx)
            return data

    def _kick_prefetch(self, idx):
        if self.prefetch_ahead <= 0:
            return
        last = (self.total - 1) // self._BLOCK
        for nxt in range(idx + 1, idx + 1 + self.prefetch_ahead):
            if nxt > last:
                break
            with self._lock:
                if nxt in self._cache or nxt in self._prefetching:
                    continue
                self._prefetching.add(nxt)

            def _job(n=nxt):
                try:
                    self._block(n)
                except Exception:
                    pass
                finally:
                    with self._lock:
                        self._prefetching.discard(n)

            threading.Thread(target=_job, daemon=True).start()

    def read_range(self, s, e):
        """Bytes for [s, e] inclusive (clamped to total)."""
        s = max(0, int(s))
        e = min(int(e), self.total - 1)
        if s > e:
            return b""
        out = []
        pos = s
        while pos <= e:
            idx = pos // self._BLOCK
            blk = self._block(idx)
            off = pos - idx * self._BLOCK
            take = min(e - pos + 1, len(blk) - off)
            out.append(blk[off:off + take])
            pos += take
        return b"".join(out)


def _x_http_range_source(url, total, session=None, headers=None,
                         tag="http-range", prefetch_ahead=0,
                         referer=None):
    import requests as _rq
    sess = session or _x_fetch_session(8)
    hdrs = {"User-Agent": _X_DESKTOP_UA, "Accept": "*/*",
            "Accept-Language": "en-US,en;q=0.9"}
    if referer:
        hdrs["Referer"] = referer
    if headers:
        hdrs.update(headers)

    def _fetch(s, e):
        last = None
        for _attempt in range(3):
            try:
                with sess.get(url, headers={**hdrs,
                                            "Range": f"bytes={s}-{e}"},
                              timeout=(15, 60), stream=True) as r:
                    if r.status_code == 200 and s > 0:
                        raise _XNoRangeError(
                            f"{tag}: server ignored Range")
                    if r.status_code in (401, 403, 429):
                        _body = ""
                        try:
                            _body = r.text[:500]
                        except Exception:
                            pass
                        if "captcha" in _body.lower():
                            raise _XCaptchaError(
                                f"{tag}: captcha")
                        raise _X403Error(
                            f"{tag}: http {r.status_code}")
                    if r.status_code not in (200, 206):
                        raise IOError(f"http {r.status_code}")
                    data = r.content
                if len(data) != e - s + 1:
                    raise IOError(f"range {s}-{e} got {len(data)}B")
                return data
            except (_XNoRangeError, _X403Error):
                raise
            except Exception as exc:
                last = exc
                time.sleep(1)
        raise IOError(f"{tag}: range fetch failed: {last}")

    return _XRangeSource(total, _fetch, tag=tag,
                         prefetch_ahead=prefetch_ahead)


def _x_mega_range_source(url, total, aes_key, iv):
    """MEGA plaintext ranges: AES-CTR is seekable at 16-byte
    boundaries, so each range decrypts independently."""
    import requests as _rq
    from Cryptodome.Cipher import AES
    from Cryptodome.Util import Counter as _Ctr

    def _fetch(s, e):
        aligned = (s // 16) * 16
        skip = s - aligned
        last = None
        for _attempt in range(3):
            try:
                ctr = _Ctr.new(64, prefix=iv,
                               initial_value=aligned // 16)
                cipher = AES.new(aes_key, AES.MODE_CTR, counter=ctr)
                with _rq.get(url, timeout=(15, 60), stream=True,
                             headers={"User-Agent": "Mozilla/5.0",
                                      "Range": f"bytes={aligned}-{e}"}) as r:
                    r.raise_for_status()
                    buf = r.content
                return cipher.decrypt(buf)[skip:skip + (e - s + 1)]
            except Exception as exc:
                last = exc
                time.sleep(1)
        raise IOError(f"mega range fetch failed: {last}")

    return _XRangeSource(total, _fetch, tag="mega-range")


def _x_ranged_producer(source, start, end, chunk=8 * 1024 * 1024,
                       window=8, workers=8):
    """Yield bytes of source[start..end] in order, fetching
    chunks in parallel ahead of the consumer (bounded RAM:
    window * chunk). Raises RuntimeError on fetch failure."""
    from concurrent.futures import ThreadPoolExecutor as _TPE
    spans = [(s, min(s + chunk - 1, end))
             for s in range(start, end + 1, chunk)]
    results = {}
    lock = threading.Lock()
    slots = threading.Semaphore(window)
    abort = threading.Event()
    err = []

    def _fetch(item):
        idx, (s, e) = item
        slots.acquire()
        if abort.is_set():
            slots.release()
            return
        try:
            data = source.read_range(s, e)
            if len(data) != e - s + 1:
                raise IOError(f"short range {s}-{e}")
            with lock:
                results[idx] = data
        except Exception as exc:
            err.append(str(exc))
            abort.set()
            slots.release()

    pool = _TPE(max_workers=workers)
    try:
        for item in enumerate(spans):
            pool.submit(_fetch, item)
        for idx in range(len(spans)):
            while True:
                with lock:
                    data = results.pop(idx, None)
                if data is not None:
                    break
                if abort.is_set():
                    raise RuntimeError(
                        f"ranged producer failed: {err[0][:160]}")
                time.sleep(0.02)
            yield data
            slots.release()
    finally:
        abort.set()
        pool.shutdown(wait=False, cancel_futures=True)


def _x_probe_ranged_meta(source, total):
    """(meta, head_streamable) from a head+tail sparse probe.
    meta is _x_probe_video_meta's dict (duration, dims, codecs,
    stream bitrates — the fit-encode quality decisions need the
    stream bitrates, not just the total). head_streamable =
    duration found in the first 16MB alone."""
    tmp = os.path.join(DOWNLOAD_DIR,
                       f"probe_{int(time.time() * 1000) % 100000000}.bin")
    head_tmp = tmp + ".head"
    _dl_register_active(tmp)
    _dl_register_active(head_tmp)
    try:
        head_len = min(total, 16 * 1024 * 1024)
        head = source.read_range(0, head_len - 1)
        with open(head_tmp, "wb") as f:
            f.write(head)
        head_meta = _x_probe_video_meta(head_tmp)
        if total <= head_len:
            return head_meta, head_meta.get("duration", 0) > 0
        tail_len = min(total, 16 * 1024 * 1024)
        tail = source.read_range(total - tail_len, total - 1)
        with open(tmp, "wb") as f:
            f.write(head)
            f.seek(total - tail_len)
            f.write(tail)
            f.truncate(total)
        meta = _x_probe_video_meta(tmp)
        if not meta.get("duration") and meta.get("bitrate_kbps"):
            meta["duration"] = total * 8 / (meta["bitrate_kbps"] * 1000)
        return meta, head_meta.get("duration", 0) > 0
    except Exception as e:
        print(f"[probe] ranged probe failed: {e}", flush=True)
        return {"duration": 0.0, "width": 0, "height": 0,
                "vcodec": "", "acodec": "", "vbitrate_kbps": 0,
                "abitrate_kbps": 0, "bitrate_kbps": 0,
                "probe_s": 0.0}, False
    finally:
        for p in (tmp, head_tmp):
            try:
                os.remove(p)
            except OSError:
                pass
            _dl_unregister_active(p)


def _x_probe_ranged_info(source, total):
    """(duration_s, bitrate_kbps, head_streamable) — compat
    wrapper over _x_probe_ranged_meta."""
    meta, head_ok = _x_probe_ranged_meta(source, total)
    return (float(meta.get("duration") or 0),
            int(meta.get("bitrate_kbps") or 0), head_ok)


def _x_probe_av(path):
    """(duration_s, total_bitrate_kbps) via ffmpeg -i banner."""
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    try:
        proc = subprocess.run([ffmpeg, "-i", path],
                              capture_output=True, text=True,
                              errors="replace", timeout=30)
        err = proc.stderr or ""
        dur = 0.0
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", err)
        if m:
            dur = (int(m.group(1)) * 3600 + int(m.group(2)) * 60
                   + float(m.group(3)))
        br = 0
        m2 = re.search(r"bitrate:\s*(\d+)\s*kb/s", err)
        if m2:
            br = int(m2.group(1))
        return dur, br
    except Exception:
        return 0.0, 0


class _XRangedHTTPServer:
    """Localhost Range server over _XRangeSource resources, so
    ffmpeg gets a seekable HTTP input (moov-at-end MP4s work)
    while bytes arrive via parallel ranged fetches. Peak disk =
    ffmpeg output only."""

    def __init__(self, resources):
        # resources: {"/v": source, "/a": source}
        self.resources = resources
        self._srv = None
        self._thread = None
        self.port = 0

    def __enter__(self):
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        resources = self.resources

        class _H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def _src(self):
                path = self.path.split("?", 1)[0]
                return resources.get(path)

            def do_HEAD(self):
                src = self._src()
                if src is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(src.total))
                self.end_headers()

            def do_GET(self):
                src = self._src()
                if src is None:
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                total = src.total
                s, e = 0, total - 1
                rng = self.headers.get("Range") or ""
                m = re.match(r"bytes=(\d*)-(\d*)", rng)
                partial = False
                if m and (m.group(1) or m.group(2)):
                    if m.group(1):
                        s = int(m.group(1))
                        e = int(m.group(2)) if m.group(2) else total - 1
                    else:
                        s = max(0, total - int(m.group(2)))
                    e = min(e, total - 1)
                    partial = True
                if s > e or s >= total:
                    self.send_response(416)
                    self.send_header("Content-Range",
                                     f"bytes */{total}")
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(206 if partial else 200)
                self.send_header("Accept-Ranges", "bytes")
                if partial:
                    self.send_header("Content-Range",
                                     f"bytes {s}-{e}/{total}")
                self.send_header("Content-Length", str(e - s + 1))
                self.end_headers()
                pos = s
                try:
                    while pos <= e:
                        take = min(e - pos + 1, 1024 * 1024)
                        self.wfile.write(src.read_range(pos,
                                                        pos + take - 1))
                        pos += take
                except (BrokenPipeError, ConnectionResetError, OSError):
                    pass

        self._srv = ThreadingHTTPServer(("127.0.0.1", 0), _H)
        self.port = self._srv.server_address[1]
        self._thread = threading.Thread(target=self._srv.serve_forever,
                                        daemon=True)
        self._thread.start()
        return self

    def url(self, path):
        return f"http://127.0.0.1:{self.port}{path}"

    def __exit__(self, *exc):
        try:
            self._srv.shutdown()
            self._srv.server_close()
        except Exception:
            pass
        return False


_X_FIT_INFO = {}
_X_FIT_INFO_LOCK = threading.Lock()


def _x_fit_info_set(dest, info):
    with _X_FIT_INFO_LOCK:
        _X_FIT_INFO[os.path.abspath(dest)] = dict(info)


def _x_fit_info_pop(dest):
    with _X_FIT_INFO_LOCK:
        return _X_FIT_INFO.pop(os.path.abspath(dest), {}) or {}


def _x_fit_preset(duration):
    """x264 preset by duration (نور 2026-12-06: long encodes
    must not crawl): ultrafast beyond 10 minutes — at a
    fitted maxrate the quality difference vs veryfast is
    small, the speed difference is several×."""
    if duration <= 120:
        return "medium"
    if duration <= 600:
        return "fast"
    return "ultrafast"


def _x_fit_enc_args(meta, target, duration):
    """Quality-first fitted encode args (نور 2026-12-05: compress
    without reducing quality when possible): CRF 21 capped by the
    fitted maxrate — when the cap is generous CRF holds quality
    and undershoots; when tight, maxrate binds and bitrate drops
    only as much as the cap requires. Same resolution always (no
    scale filter). AAC audio is stream-copied; other audio gets
    128-160k AAC. Video bitrate never exceeds the source's.
    Returns (enc_args, v_kbps, audio_copied)."""
    meta = meta or {}
    total_kbps = int(target * 8 / duration / 1000)
    acodec = meta.get("acodec") or ""
    abit = int(meta.get("abitrate_kbps") or 0)
    audio_copied = acodec == "aac" and 0 < abit <= 320
    # Tight-cap guard: copied audio alone must not bust the
    # target (90min x 129k = 87MB > a 48MB target — the encode
    # then overshoots no matter the video rate). Re-encode
    # audio at a fitted rate when copy leaves <40% for video.
    if audio_copied and abit > total_kbps * 0.6:
        audio_copied = False
    if audio_copied:
        a_args = ["-c:a", "copy"]
        a_kbps = abit
    else:
        if total_kbps > 1600:
            a_kbps = 160
        elif total_kbps > 400:
            a_kbps = 128
        else:
            a_kbps = max(32, int(total_kbps * 0.3))
        a_args = ["-c:a", "aac", "-b:a", f"{a_kbps}k"]
    v_kbps = max(80, total_kbps - a_kbps)
    src_v = int(meta.get("vbitrate_kbps") or 0)
    if src_v and v_kbps > src_v:
        v_kbps = src_v
    enc = ["-c:v", "libx264", "-preset", _x_fit_preset(duration),
           "-crf", "21", "-maxrate", f"{v_kbps}k",
           "-bufsize", f"{v_kbps * 2}k"] + a_args
    return enc, v_kbps, audio_copied


def _x_fit_copy_estimate(meta, duration):
    """Estimated bytes of a lossless stream-copy remux keeping
    only v:0 + first audio (extra tracks/attachments/metadata
    dropped). 0 = cannot estimate."""
    meta = meta or {}
    if duration <= 0:
        return 0
    v = int(meta.get("vbitrate_kbps") or 0)
    a = int(meta.get("abitrate_kbps") or 0)
    if v and a:
        return int((v + a) * 1000 * duration / 8 * 1.02)
    total = int(meta.get("bitrate_kbps") or 0)
    if total and v:
        return int(v * 1000 * duration / 8 * 1.05)
    return 0


def _x_fit_encode_run(input_args, dest, duration, tag, map_args=None,
                      copy=False, abort_check=None, meta=None):
    """Fitted re-encode (or stream-copy merge) with monitoring.
    input_args: ffmpeg input args (['-i', X] or ['-i', V, '-i', A]).
    Same resolution as source (no scaling — نور's floor rule);
    bitrate fitted so the output lands under the effective cap.
    Peak disk = output only (inputs are streamed). Returns dest."""
    import subprocess
    if map_args is None:
        map_args = ["-map", "0:v:0", "-map", "0:a?"]
    cap_out = _x_effective_cap()
    # cap already includes the 30MB disk safety; 0.97 leaves
    # muxing headroom without wasting quality (نور: "مساحته
    # ماتنخفضش اوي"). The monitor aborts past cap*1.05 and the
    # post-check retries at a scaled bitrate.
    target = int(cap_out * 0.97)
    if target < 5 * 1024 * 1024:
        raise RuntimeError(
            f"USERMSG: المساحة الحالية مش كفاية للضغط "
            f"(الحد الحالي حوالي {_x_cap_mb()}MB).")
    if not copy and duration <= 0:
        raise RuntimeError(f"{tag}: duration unknown, cannot fit")
    part = dest + ".part"
    _dl_register_active(dest)
    _dl_register_active(part)
    sem = globals().get("_dl_processing_sem")
    # Quality-first ladder (نور 2026-12-05): lossless stream-copy
    # remux first when the kept streams provably fit (oversize
    # often comes from extra tracks/attachments/metadata), else
    # CRF-capped encode. Copy overshoot falls through to encode.
    if copy:
        _modes = ["copy"]
    else:
        _est = _x_fit_copy_estimate(meta, duration)
        _modes = (["copy", "encode"] if 0 < _est <= cap_out
                  else ["encode"])
        if _modes[0] == "copy":
            print(f"[pipefit] {tag}: lossless remux estimate "
                  f"{_est // 1048576}MB <= cap "
                  f"{cap_out // 1048576}MB", flush=True)
    try:
        _round = 0
        while _round < len(_modes) + 1:
            _mode = _modes[min(_round, len(_modes) - 1)]
            _round += 1
            if _mode == "copy":
                enc = ["-c", "copy"]
                v_kbps = 0
                _audio_copied = True
            else:
                enc, v_kbps, _audio_copied = _x_fit_enc_args(
                    meta, target, duration)
            cmd = [_x_ffmpeg(), "-y", "-nostdin",
                   "-loglevel", "error"] + input_args \
                + map_args + enc \
                + ["-map_metadata", "-1", "-map_chapters", "-1",
                   "-f", "mp4", part]
            print(f"[pipefit] {tag}: mode={_mode} "
                  f"target={target // 1048576}MB "
                  f"cap={cap_out // 1048576}MB dur={duration:.0f}s "
                  f"v={v_kbps}k preset="
                  f"{_x_fit_preset(duration) if _mode == 'encode' else '-'}",
                  flush=True)
            timeout = min(3600, max(900, int(duration * 3) + 300))
            t0 = time.monotonic()
            _overshoot = False
            if sem is not None:
                sem.acquire()
            _errf = open(part + ".errlog", "wb")
            _dl_register_active(part + ".errlog")
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL,
                                        stderr=_errf)
                last_size, last_growth = 0, time.monotonic()
                err_tail = ""
                while True:
                    rc = proc.poll()
                    try:
                        size = os.path.getsize(part)
                    except OSError:
                        size = 0
                    now = time.monotonic()
                    if size > last_size:
                        last_size, last_growth = size, now
                    if abort_check is not None:
                        _ae = abort_check()
                        if _ae:
                            proc.kill()
                            raise RuntimeError(f"{tag}: {_ae}")
                    if size > cap_out * 1.05:
                        proc.kill()
                        proc.wait()
                        _overshoot = True
                        break
                    if size > 0 and _x_free_disk() < 30 * 1024 * 1024:
                        proc.kill()
                        raise RuntimeError(
                            f"{tag}: no space left during encode")
                    if rc is not None:
                        break
                    if now - last_growth > 90:
                        proc.kill()
                        raise RuntimeError(f"{tag}: encode stalled 90s")
                    if now - t0 > timeout:
                        proc.kill()
                        raise RuntimeError(f"{tag}: encode timeout")
                    time.sleep(0.5)
                try:
                    _errf.flush()
                    with open(part + ".errlog", "rb") as _ef:
                        err_tail = _ef.read()[-500:].decode(
                            "utf-8", errors="replace")
                except Exception:
                    pass
            finally:
                try:
                    _errf.close()
                    os.remove(part + ".errlog")
                except OSError:
                    pass
                _dl_unregister_active(part + ".errlog")
                if sem is not None:
                    sem.release()
            if _overshoot:
                try:
                    os.remove(part)
                except OSError:
                    pass
                if _mode == "encode":
                    target = int(target * 0.85)
                print(f"[pipefit] {tag}: {_mode} overshot cap "
                      f"during run; next round target="
                      f"{target // 1048576}MB", flush=True)
                continue
            if rc != 0:
                raise RuntimeError(
                    f"{tag}: ffmpeg rc={rc}: {err_tail[-200:]}")
            size = os.path.getsize(part) if os.path.exists(part) else 0
            if size <= 0:
                raise RuntimeError(f"{tag}: empty output")
            send_cap = _x_send_cap(file_size=size)
            if size <= send_cap:
                if duration > 0:
                    out_dur = _x_probe_duration(part)
                    if out_dur and out_dur < duration * 0.8:
                        raise RuntimeError(
                            f"{tag}: truncated output "
                            f"({out_dur:.0f}s < {duration:.0f}s)")
                _x_mp4_faststart_inplace(part)
                os.replace(part, dest)
                _x_fit_info_set(dest, {
                    "lossless": _mode == "copy",
                    "v_kbps": v_kbps,
                    "audio_copied": _audio_copied,
                    "preset": (_x_fit_preset(duration)
                               if _mode == "encode" else "copy")})
                print(f"[pipefit] {tag}: done {size // 1048576}MB in "
                      f"{time.monotonic() - t0:.0f}s "
                      f"mode={_mode}", flush=True)
                return dest
            # Overshot the cap: retry with scaled bitrate (copy
            # overshoot falls through to the encode mode).
            target = int(target * (send_cap / size) * 0.9)
            print(f"[pipefit] {tag}: overshot ({size // 1048576}MB > "
                  f"{send_cap // 1048576}MB), retry target="
                  f"{target // 1048576}MB", flush=True)
            try:
                os.remove(part)
            except OSError:
                pass
        raise RuntimeError(f"{tag}: could not fit under cap")
    finally:
        _dl_unregister_active(dest)
        _dl_unregister_active(part)
        try:
            os.remove(part)
        except OSError:
            pass


def _x_pipe_fit_encode(source, total, dest, *, duration_hint=0,
                       audio_source=None, audio_total=0,
                       hls_url=None, hls_headers=None,
                       copy=False, tag="pipefit"):
    """Fit-encode (or copy-merge) an oversize video without
    storing the input. source: _XRangeSource for the video
    stream (None when hls_url is used). audio_source: separate
    audio _XRangeSource (yt-dlp bv+ba pairs)."""
    duration = float(duration_hint or 0)
    meta = None
    if hls_url:
        input_args = []
        if hls_headers:
            _hs = "".join(f"{k}: {v}\r\n"
                          for k, v in hls_headers.items())
            input_args += ["-headers", _hs]
        input_args += ["-i", hls_url]
        if not copy:
            meta = _x_probe_video_meta(hls_url)
            if duration <= 0:
                duration = float(meta.get("duration") or 0)
        return _x_fit_encode_run(input_args, dest, duration, tag,
                                 copy=copy, meta=meta)
    meta, _hs = _x_probe_ranged_meta(source, total)
    if duration <= 0:
        duration = float(meta.get("duration") or 0)
    if duration <= 0 and not copy:
        raise RuntimeError(f"{tag}: duration unknown")
    resources = {"/v": source}
    audio_file = None
    try:
        map_args = ["-map", "0:v:0", "-map", "0:a?"]
        if audio_source is not None:
            if audio_total and audio_total <= 96 * 1024 * 1024:
                audio_file = dest + ".audio"
                _dl_register_active(audio_file)
                with open(audio_file, "wb") as f:
                    for blk in _x_ranged_producer(
                            audio_source, 0, audio_total - 1):
                        f.write(blk)
                map_args = ["-map", "0:v:0", "-map", "1:a:0"]
            else:
                resources["/a"] = audio_source
                map_args = ["-map", "0:v:0", "-map", "1:a:0"]
        with _XRangedHTTPServer(resources) as srv:
            input_args = ["-i", srv.url("/v")]
            if audio_source is not None:
                input_args += ["-i", audio_file or srv.url("/a")]
            return _x_fit_encode_run(input_args, dest, duration, tag,
                                     map_args=map_args, copy=copy,
                                     meta=meta)
    finally:
        if audio_file:
            try:
                os.remove(audio_file)
            except OSError:
                pass
            _dl_unregister_active(audio_file)


def _x_fifo_fit_encode(write_fn, dest, duration, tag="fifofit"):
    """Fit-encode from a one-way byte producer (ZIP entry
    decompression) through a FIFO. Only for streamable inputs
    (headers front-loaded — caller probes first)."""
    if duration <= 0:
        raise RuntimeError(f"{tag}: duration unknown")
    if int(_x_effective_cap() * 0.97) < 5 * 1024 * 1024:
        raise RuntimeError(
            f"USERMSG: المساحة الحالية مش كفاية للضغط "
            f"(الحد الحالي حوالي {_x_cap_mb()}MB).")
    fifo = dest + ".fifo"
    _dl_register_active(fifo)
    werr = []
    _stop = threading.Event()
    try:
        try:
            os.mkfifo(fifo)
        except FileExistsError:
            pass

        def _writer():
            # Non-blocking open loop: a plain open("wb") blocks
            # forever if ffmpeg never starts reading.
            fd = None
            try:
                while not _stop.is_set():
                    try:
                        fd = os.open(fifo,
                                     os.O_WRONLY | os.O_NONBLOCK)
                        break
                    except OSError:
                        time.sleep(0.05)
                if fd is None:
                    return
                # Back to blocking writes for the producer.
                import fcntl as _fcntl
                _fl = _fcntl.fcntl(fd, _fcntl.F_GETFL)
                _fcntl.fcntl(fd, _fcntl.F_SETFL,
                             _fl & ~os.O_NONBLOCK)
                with os.fdopen(fd, "wb") as f:
                    write_fn(f)
            except (BrokenPipeError, OSError):
                pass
            except Exception as e:
                werr.append(str(e))

        wt = threading.Thread(target=_writer, daemon=True)
        wt.start()
        return _x_fit_encode_run(
            ["-i", fifo], dest, duration, tag,
            abort_check=lambda: (f"producer failed: {werr[0][:120]}"
                                 if werr else None))
    finally:
        _stop.set()
        try:
            os.remove(fifo)
        except OSError:
            pass
        _dl_unregister_active(fifo)


def _x_archive_kind(name, ctype=""):
    n = (name or "").lower()
    c = (ctype or "").lower()
    if n.endswith(".zip") or "application/zip" in c:
        return "zip"
    if n.endswith(".7z") or "7z-compressed" in c:
        return "7z"
    if n.endswith(".rar") or re.search(r"\.r\d\d$", n) \
            or "rar" in c:
        return "rar"
    return None


def _x_archive_sniff(source):
    """Magic-byte archive detection for extension-less names."""
    try:
        head = source.read_range(0, 7)
    except Exception:
        return None
    if head[:4] in (b"PK\x03\x04", b"PK\x05\x06", b"PK\x07\x08"):
        return "zip"
    if head[:6] == b"7z\xbc\xaf'\x1c":
        return "7z"
    if head[:4] == b"Rar!":
        return "rar"
    return None


def _x_zip_parse_cd(source, total):
    """Parse the ZIP central directory via ranged reads.
    Returns [ {name, method, flags, comp, uncomp, offset} ]."""
    import struct
    tail_len = min(total, 66000)
    tail = source.read_range(total - tail_len, total - 1)
    # Find the real EOCD: the signature can also appear inside
    # the archive comment, so validate comment length.
    epos = -1
    _search = len(tail)
    while True:
        _cand = tail.rfind(b"PK\x05\x06", 0, _search)
        if _cand < 0:
            break
        if _cand + 22 <= len(tail):
            _cl = struct.unpack_from("<H", tail, _cand + 20)[0]
            if _cand + 22 + _cl == len(tail):
                epos = _cand
                break
        _search = _cand
    if epos < 0:
        raise RuntimeError("zip: EOCD not found")
    (_sig, _disk, _cddisk, _n_disk, n_total, cd_size, cd_off,
     _clen) = struct.unpack_from("<IHHHHIIH", tail, epos)
    if n_total == 0xFFFF or cd_size == 0xFFFFFFFF \
            or cd_off == 0xFFFFFFFF:
        # ZIP64: locator sits 20 bytes before the EOCD.
        lpos = epos - 20
        if lpos < 0 or tail[lpos:lpos + 4] != b"PK\x06\x07":
            raise RuntimeError("zip: ZIP64 locator missing")
        z64_off = struct.unpack_from("<Q", tail, lpos + 8)[0]
        z64 = source.read_range(z64_off, z64_off + 55)
        if z64[:4] != b"PK\x06\x06":
            raise RuntimeError("zip: ZIP64 EOCD missing")
        n_total, cd_size, cd_off = struct.unpack_from("<QQQ", z64, 32)
    cd = source.read_range(cd_off, cd_off + cd_size - 1)
    entries = []
    pos = 0
    while pos + 46 <= len(cd):
        if cd[pos:pos + 4] != b"PK\x01\x02":
            break
        (_s, _vmade, _vneed, flags, method, _mt, _md, _crc,
         comp, uncomp, nlen, elen, clen, _dstart, _iattr,
         _xattr, loff) = struct.unpack_from("<IHHHHHHIIIHHHHHII",
                                            cd, pos)
        name_raw = cd[pos + 46:pos + 46 + nlen]
        extra = cd[pos + 46 + nlen:pos + 46 + nlen + elen]
        # ZIP64 extra field (0x0001): 8-byte values in order
        # uncomp, comp, offset — present only when the 32-bit
        # field is 0xFFFFFFFF.
        if uncomp == 0xFFFFFFFF or comp == 0xFFFFFFFF \
                or loff == 0xFFFFFFFF:
            ep = 0
            while ep + 4 <= len(extra):
                hid, hlen = struct.unpack_from("<HH", extra, ep)
                if hid == 0x0001:
                    vals = struct.unpack_from(
                        f"<{hlen // 8}Q", extra, ep + 4)
                    vi = 0
                    if uncomp == 0xFFFFFFFF:
                        uncomp = vals[vi]
                        vi += 1
                    if comp == 0xFFFFFFFF:
                        comp = vals[vi]
                        vi += 1
                    if loff == 0xFFFFFFFF:
                        loff = vals[vi]
                    break
                ep += 4 + hlen
        try:
            name = name_raw.decode(
                "utf-8" if flags & 0x800 else "cp437",
                errors="replace")
        except Exception:
            name = name_raw.decode("utf-8", errors="replace")
        entries.append({"name": name, "method": method,
                        "flags": flags, "comp": int(comp),
                        "uncomp": int(uncomp), "offset": int(loff)})
        pos += 46 + nlen + elen + clen
    return entries


def _x_zip_entry_data_start(source, entry):
    import struct
    hdr = source.read_range(entry["offset"], entry["offset"] + 29)
    if hdr[:4] != b"PK\x03\x04":
        raise RuntimeError("zip: bad local header")
    nlen, elen = struct.unpack_from("<HH", hdr, 26)
    return entry["offset"] + 30 + nlen + elen


def _x_zip_decompress(source, entry, data_start, write,
                      max_out=None):
    """Stream-decompress one entry into write(bytes) calls.
    Returns output bytes. Aborts past max_out or past the
    declared uncompressed size (bomb/corruption guard)."""
    import zlib
    method = entry["method"]
    if method == 0:
        dec = None
    elif method == 8:
        dec = zlib.decompressobj(-15)
    elif method == 12:
        import bz2
        dec = bz2.BZ2Decompressor()
    else:
        raise RuntimeError(f"zip: unsupported method {method}")
    limit = entry["uncomp"] + max(1024 * 1024, entry["uncomp"] // 50)
    if max_out is not None:
        limit = min(limit, max_out)
    written = 0
    comp_end = data_start + entry["comp"] - 1
    if entry["comp"] > 0:
        for blk in _x_ranged_producer(source, data_start, comp_end):
            out = blk if dec is None else dec.decompress(blk)
            if out:
                written += len(out)
                if written > limit:
                    raise RuntimeError("zip: entry output over limit")
                write(out)
    if dec is not None:
        _flush = getattr(dec, "flush", None)
        out = _flush() if _flush else b""
        if out:
            written += len(out)
            if written > limit:
                raise RuntimeError("zip: entry output over limit")
            write(out)
    return written


def _x_archive_note(archive_name, total_size, sent_names, skipped,
                    compressed):
    """Arabic user note: what was extracted/compressed/skipped."""
    cap = _x_cap_mb()
    lines = []
    if sent_names:
        lines.append(
            f"الملف المضغوط ({total_size // 1048576}MB): فككته "
            f"وبعت {len(sent_names)} ملفات.")
    if compressed:
        lines.append(
            "اتضغطت عشان تعدي الحد: " + "، ".join(compressed) + ".")
    if skipped:
        parts = []
        for name, size, why in skipped[:6]:
            parts.append(f"{name} ({size // 1048576}MB — {why})")
        more = f" و{len(skipped) - 6} غيرهم" if len(skipped) > 6 else ""
        lines.append(
            f"تخطيت: " + "، ".join(parts) + more +
            f". الحد الحالي حوالي {cap}MB.")
    return "\n".join(lines)


def _x_zip_ranged_extract(source, total, archive_name):
    """Ranged ZIP extraction under a cumulative disk budget.
    Returns (files, title, note). Peak disk = cumulative budget
    (<= effective cap); the archive itself is never downloaded."""
    entries = _x_zip_parse_cd(source, total)
    budget = _x_effective_cap()
    cap = budget
    files, skipped, sent_names, compressed = [], [], [], []
    used = 0
    real = [e for e in entries
            if not e["name"].endswith("/") and e["name"]]
    videos = [e for e in real
              if e["name"].lower().endswith(_X_VIDEO_EXTS_ALL)]
    others = sorted(
        (e for e in real if e not in videos),
        key=lambda e: e["uncomp"])
    ordered = videos + others
    for entry in ordered:
        name = _x_safe_filename(entry["name"].split("/")[-1])
        uncomp = entry["uncomp"]
        if len(files) >= 10:
            skipped.append((name, uncomp, "وصلت لحد 10 ملفات"))
            continue
        if entry["flags"] & 0x1:
            skipped.append((name, uncomp, "محمي بكلمة سر"))
            continue
        if entry["method"] not in (0, 8, 12):
            skipped.append((name, uncomp, "صيغة ضغط مش مدعومة"))
            continue
        is_video = entry["name"].lower().endswith(_X_VIDEO_EXTS_ALL)
        try:
            data_start = _x_zip_entry_data_start(source, entry)
        except Exception as e:
            skipped.append((name, uncomp, "رأس الملف تالف"))
            print(f"[zip] {name}: {e}", flush=True)
            continue
        dest = os.path.join(
            DOWNLOAD_DIR,
            f"zip_{int(time.time())}_{len(files)}_{name}")
        _dl_register_active(dest)
        try:
            if is_video and uncomp > cap:
                # Stream-fit path: probe the decompressed head
                # for duration + streamability first.
                probe = dest + ".probe"
                _dl_register_active(probe)
                try:
                    _head = [0]

                    def _w_head(blk):
                        if _head[0] < 16 * 1024 * 1024:
                            with open(probe, "ab") as f:
                                f.write(blk[:16 * 1024 * 1024
                                            - _head[0]])
                        _head[0] += len(blk)

                    try:
                        _x_zip_decompress(
                            source, entry, data_start, _w_head,
                            max_out=16 * 1024 * 1024)
                    except RuntimeError as _pe:
                        # Hitting the 16MB probe cap is expected:
                        # the probe file already holds the head.
                        if "over limit" not in str(_pe):
                            raise
                    dur, _br = _x_probe_av(probe)
                except Exception:
                    dur = 0.0
                finally:
                    try:
                        os.remove(probe)
                    except OSError:
                        pass
                    _dl_unregister_active(probe)
                if dur <= 0:
                    skipped.append(
                        (name, uncomp,
                         "أكبر من المساحة المتاحة للمعالجة"))
                    continue
                out = dest.rsplit(".", 1)[0] + ".mp4"

                def _write_fifo(f, _e=entry, _ds=data_start):
                    _x_zip_decompress(
                        source, _e, _ds, f.write)

                _x_fifo_fit_encode(_write_fifo, out, dur,
                                   tag=f"zip:{name}")
                out_size = os.path.getsize(out)
                if used + out_size > budget:
                    os.remove(out)
                    skipped.append((name, uncomp, "مساحة السيرفر"))
                    continue
                used += out_size
                files.append(out)
                sent_names.append(name)
                compressed.append(
                    f"{name} ({uncomp // 1048576}MB ← "
                    f"{out_size // 1048576}MB)")
                continue
            if uncomp > cap:
                skipped.append((name, uncomp, "أكبر من الحد الحالي"))
                continue
            if used + uncomp > budget:
                skipped.append((name, uncomp, "مساحة السيرفر"))
                continue
            with open(dest, "wb") as f:
                _x_zip_decompress(source, entry, data_start, f.write)
            got = os.path.getsize(dest)
            if got == 0:
                os.remove(dest)
                skipped.append((name, uncomp, "فاضي بعد الفك"))
                continue
            used += got
            files.append(dest)
            sent_names.append(name)
        except Exception as e:
            print(f"[zip] {name} failed: {e}", flush=True)
            for p in (dest, dest.rsplit(".", 1)[0] + ".mp4"):
                try:
                    os.remove(p)
                except OSError:
                    pass
            skipped.append((name, uncomp, "فشل الفك"))
        finally:
            _dl_unregister_active(dest)
    if not files:
        raise RuntimeError(
            f"USERMSG: الملف المضغوط ({total // 1048576}MB) مفيهوش "
            f"ملفات أقدر أبعتها — كلها أكبر من الحد الحالي "
            f"(حوالي {_x_cap_mb()}MB) أو محمية.")
    title = os.path.splitext(archive_name)[0]
    note = _x_archive_note(archive_name, total, sent_names,
                           skipped, compressed)
    return files, title, note


import io as _io


class _XRangedFile(_io.RawIOBase):
    """Seekable read-only file adapter over _XRangeSource
    (py7zr input; must be a real io.IOBase for py7zr)."""

    def __init__(self, source):
        self._src = source
        self._pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self._pos

    def seek(self, off, whence=0):
        if whence == 0:
            self._pos = int(off)
        elif whence == 1:
            self._pos += int(off)
        else:
            self._pos = self._src.total + int(off)
        return self._pos

    def read(self, n=-1):
        if n is None or n < 0:
            n = self._src.total - self._pos
        if n <= 0 or self._pos >= self._src.total:
            return b""
        data = self._src.read_range(self._pos, self._pos + n - 1)
        self._pos += len(data)
        return data

    def readinto(self, b):
        data = self.read(len(b))
        b[:len(data)] = data
        return len(data)

    def close(self):
        pass


def _x_7z_ranged_extract(source, total, archive_name):
    """7Z extraction over ranged reads (py7zr). Entries are
    extracted one at a time under the cumulative budget; video
    entries over the cap are extracted only when they fit the
    free disk, then fitted at send time by send_file."""
    try:
        import py7zr
    except ImportError:
        raise RuntimeError(
            f"USERMSG: الملف ({total // 1048576}MB) بصيغة 7Z، "
            f"والحد الحالي حوالي {_x_cap_mb()}MB — مكتبة فك 7Z "
            f"مش متاحة على السيرفر دلوقتي.")
    rf = _XRangedFile(source)
    with py7zr.SevenZipFile(rf, "r") as z:
        if z.needs_password():
            raise RuntimeError(
                "USERMSG: الملف المضغوط ده محمي بكلمة سر.")
        infos = z.list()
    entries = []
    for info in infos:
        if info.is_directory:
            continue
        entries.append({
            "name": info.filename,
            "uncomp": int(info.uncompressed or 0),
            "encrypted": bool(getattr(info, "encrypted", False)),
        })
    budget = _x_effective_cap()
    cap = budget
    files, skipped, sent_names, compressed = [], [], [], []
    used = 0
    videos = [e for e in entries
              if e["name"].lower().endswith(_X_VIDEO_EXTS_ALL)]
    others = sorted((e for e in entries if e not in videos),
                    key=lambda e: e["uncomp"])
    tmpdir = os.path.join(
        DOWNLOAD_DIR, f"7z_{int(time.time())}_{secrets.token_hex(3)}")
    os.makedirs(tmpdir, exist_ok=True)
    _dl_register_active(tmpdir)
    try:
        for entry in videos + others:
            name = _x_safe_filename(entry["name"].split("/")[-1])
            uncomp = entry["uncomp"]
            if len(files) >= 10:
                skipped.append((name, uncomp, "وصلت لحد 10 ملفات"))
                continue
            if entry["encrypted"]:
                skipped.append((name, uncomp, "محمي بكلمة سر"))
                continue
            is_video = entry["name"].lower().endswith(
                _X_VIDEO_EXTS_ALL)
            free_now = _x_free_disk()
            if not is_video and uncomp > cap:
                skipped.append((name, uncomp, "أكبر من الحد الحالي"))
                continue
            if uncomp > free_now - 30 * 1024 * 1024:
                skipped.append(
                    (name, uncomp, "أكبر من المساحة المتاحة للمعالجة"))
                continue
            if used + min(uncomp, cap) > budget and not is_video:
                skipped.append((name, uncomp, "مساحة السيرفر"))
                continue
            try:
                rf.seek(0)
                with py7zr.SevenZipFile(rf, "r") as z:
                    z.extract(path=tmpdir, targets=[entry["name"]])
                got_path = os.path.join(tmpdir, entry["name"])
                if not os.path.exists(got_path):
                    raise RuntimeError("7z: entry missing after "
                                       "extract")
                dest = os.path.join(
                    DOWNLOAD_DIR,
                    f"7z_{int(time.time())}_{len(files)}_{name}")
                os.replace(got_path, dest)
                got = os.path.getsize(dest)
                if is_video and got > cap:
                    fitted = _x_fit_video(dest)
                    if fitted:
                        os.remove(dest)
                        dest = fitted
                        got = os.path.getsize(dest)
                        compressed.append(
                            f"{name} ({uncomp // 1048576}MB ← "
                            f"{got // 1048576}MB)")
                    else:
                        os.remove(dest)
                        skipped.append(
                            (name, uncomp, "فشل الضغط"))
                        continue
                if used + got > budget:
                    os.remove(dest)
                    skipped.append((name, uncomp, "مساحة السيرفر"))
                    continue
                used += got
                files.append(dest)
                sent_names.append(name)
            except Exception as e:
                print(f"[7z] {name} failed: {e}", flush=True)
                skipped.append((name, uncomp, "فشل الفك"))
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
        _dl_unregister_active(tmpdir)
    if not files:
        raise RuntimeError(
            f"USERMSG: الملف المضغوط ({total // 1048576}MB) مفيهوش "
            f"ملفات أقدر أبعتها — كلها أكبر من الحد الحالي "
            f"(حوالي {_x_cap_mb()}MB) أو محمية.")
    title = os.path.splitext(archive_name)[0]
    note = _x_archive_note(archive_name, total, sent_names,
                           skipped, compressed)
    return files, title, note



def _x_filehost_media(url):
    """Return (files, title) for a file-host / direct-file URL.

    Admission + disk guards apply before any byte moves. Oversize
    v2 (2026-12-05, نور: "لو حاجه حجمها كبير تتضغط"): a file
    over the effective cap is no longer refused outright —
    videos are ranged pipe fit-encoded (peak = output only),
    ZIP/7Z archives are extracted entry-by-entry via ranged
    reads under a cumulative budget, RAR gets a clear refusal
    (no unrar on the host). User notes (compressed/extracted/
    skipped) ride _X_FH_NOTES keyed by URL."""
    kind = _x_filehost_kind(url) or "direct"
    targets = []  # (direct_url, name_hint, size_hint, session)
    if kind == "pixeldrain":
        for direct, name, size in _x_resolve_pixeldrain(url):
            targets.append((direct, name, size, None))
    elif kind == "mega":
        targets.extend(_x_resolve_mega(url))
    elif kind in _X_FILEHOST_RESOLVERS:
        _one = _X_FILEHOST_RESOLVERS[kind](url)
        if _one[0] == "__folder__":
            if kind == "gdrive":
                for _fid in _x_gdrive_folder_files(_one[1]):
                    targets.append(_x_resolve_gdrive(
                        "https://drive.google.com/file/d/"
                        f"{_fid}/view"))
            elif kind == "onedrive":
                for _du, _nm, _sz in _x_onedrive_folder_files(_one[1]):
                    targets.append((_du, _nm, _sz, None))
            if not targets:
                raise RuntimeError(
                    "USERMSG: المجلد ده فاضي أو مش عام.")
        else:
            targets.append(_one)
    else:
        targets.append((url, None, 0, None))
    files = []
    title = ""
    for direct, name_hint, size_hint, sess in targets[:5]:
        _is_mega = isinstance(sess, tuple) and sess and sess[0] == "mega"
        _referer = None
        if _is_mega:
            final, total, probed_name, ctype, range_ok = (
                direct, int(size_hint or 0), name_hint, "", False)
        elif kind == "pixeldrain" and size_hint:
            # Pixeldrain hardening (Botkeep 21:36 evidence): the
            # plain ?download GET 403s from datacenter egress
            # while ranged requests pass. The info API already
            # gave name+size, so skip the probe and always fetch
            # ranged with a browser Referer; the fetch ladder
            # rotates WARP on any 403.
            final, total, probed_name, ctype, range_ok = (
                direct, int(size_hint), name_hint, "", True)
            _referer = url
        else:
            final, total, probed_name, ctype, range_ok = _x_probe_url(
                direct, session=sess)
            if kind in ("mediafire", "dropbox", "gdrive",
                        "onedrive"):
                _referer = url
        name = _x_safe_filename(name_hint or probed_name)
        size = int(size_hint or total or 0)
        is_video = name.lower().endswith(_X_VIDEO_EXTS_ALL) or \
            (ctype or "").startswith("video/")
        free = _x_free_disk()
        fetch_cap = max(0, free - 30 * 1024 * 1024)
        cap = _x_effective_cap()
        dest = os.path.join(
            DOWNLOAD_DIR,
            f"fh_{kind}_{int(time.time())}_{name}")
        if size and size > cap:
            # --- Oversize v2: compress/extract, never just refuse
            _src_box = [None]

            def _get_source():
                if _src_box[0] is None:
                    if _is_mega:
                        _src_box[0] = _x_mega_range_source(
                            final, size, sess[1], sess[2])
                    elif kind == "pixeldrain":
                        _src_box[0] = _x_pixeldrain_range_source(
                            _x_pixeldrain_file_id(final), size,
                            referer=_referer,
                            prefetch_ahead=3 if is_video else 0)
                    else:
                        _src_box[0] = _x_http_range_source(
                            final, size, session=sess,
                            tag=f"fh:{kind}",
                            prefetch_ahead=3 if is_video else 0,
                            referer=_referer)
                return _src_box[0]

            arch = _x_archive_kind(name, ctype)
            if arch is None and not is_video and (range_ok or _is_mega):
                arch = _x_archive_sniff(_get_source())
            if not _x_admit(cap,
                            tag=f"filehost:{kind}:oversize",
                            wait_s=120):
                raise RuntimeError(
                    "USERMSG: السيرفر مضغوط دلوقتي، جرب بعد دقيقة.")
            if is_video:
                out = os.path.splitext(dest)[0] + ".mp4"
                print(f"[filehost] oversize video {size // 1048576}MB "
                      f"> cap {cap // 1048576}MB -> pipe fit-encode",
                      flush=True)
                try:
                    if range_ok or _is_mega:
                        _x_pipe_fit_encode(
                            _get_source(), size, out,
                            tag=f"fh:{kind}")
                    else:
                        _x_pipe_fit_encode(
                            None, size, out, hls_url=final,
                            tag=f"fh:{kind}")
                except _XNoRangeError:
                    _x_pipe_fit_encode(
                        None, size, out, hls_url=final,
                        tag=f"fh:{kind}")
                out_size = os.path.getsize(out)
                _fi = _x_fit_info_pop(out)
                if _fi.get("lossless"):
                    _x_fh_note_set(
                        url,
                        f"الفيديو كان {size // 1048576}MB، بعته "
                        f"من غير إعادة ضغط (شلت الزيادات بس) وبقى "
                        f"{out_size // 1048576}MB (الحد الحالي "
                        f"حوالي {_x_cap_mb()}MB).")
                else:
                    _x_fh_note_set(
                        url,
                        f"الفيديو كان {size // 1048576}MB، ضغطته "
                        f"لـ{out_size // 1048576}MB بنفس الأبعاد "
                        f"وبأعلى جودة ممكنة عشان يتبعت (الحد "
                        f"الحالي حوالي {_x_cap_mb()}MB).")
                files.append(out)
                if not title:
                    title = os.path.splitext(name)[0]
                continue
            if arch in ("zip", "7z"):
                if not (range_ok or _is_mega):
                    raise RuntimeError(
                        f"USERMSG: الملف المضغوط "
                        f"({size // 1048576}MB) أكبر من الحد الحالي "
                        f"(حوالي {_x_cap_mb()}MB) والمصدر مش بيدعم "
                        f"التحميل الجزئي عشان أفكه من غير ما أنزله "
                        f"كله.")
                _extract = (_x_zip_ranged_extract if arch == "zip"
                            else _x_7z_ranged_extract)
                _xf, _xt, _xn = _extract(_get_source(), size, name)
                files.extend(_xf)
                if _xn:
                    _x_fh_note_set(url, _xn)
                if not title:
                    title = _xt
                continue
            if arch == "rar":
                raise RuntimeError(
                    f"USERMSG: الملف ({size // 1048576}MB) بصيغة "
                    f"RAR، والحد الحالي حوالي {_x_cap_mb()}MB. "
                    f"صيغة RAR مش أقدر أفكها على السيرفر — ابعته "
                    f"ZIP أو فككه وابعت الملفات اللي جواه.")
            raise RuntimeError(
                f"USERMSG: الملف ({size // 1048576}MB) أكبر من "
                f"الحد الحالي (حوالي {_x_cap_mb()}MB) ومش فيديو "
                f"أقدر أضغطه ولا ملف مضغوط أقدر أفكه.")
        reserve = (size if size else min(150 * 1024 * 1024, fetch_cap))
        if not _x_admit(reserve, tag=f"filehost:{kind}"):
            raise RuntimeError(
                "USERMSG: السيرفر مضغوط دلوقتي، جرب بعد دقيقة.")
        if _is_mega:
            _x_fetch_mega(final, dest, fetch_cap, sess[1], sess[2],
                          size=size)
        elif kind == "pixeldrain":
            _prefetch = {} if is_video else None
            _x_pixeldrain_fetch(
                _x_pixeldrain_file_id(final), dest, fetch_cap,
                size_hint=size, name_hint=name, referer=_referer,
                prefetch_box=_prefetch)
            if _prefetch and (_prefetch.get("meta")
                              or _prefetch.get("thumb")):
                _x_prefetch_register(
                    dest, meta=_prefetch.get("meta"),
                    thumb=_prefetch.get("thumb"))
        else:
            _prefetch = {} if is_video else None
            try:
                _x_fetch_capped(final, dest, fetch_cap, session=sess,
                                total_hint=size, range_ok=range_ok,
                                referer=_referer,
                                prefetch_box=_prefetch)
            except _XCaptchaError:
                raise RuntimeError(
                    "USERMSG: المصدر طالب تحقق كابتشا للملف ده "
                    "دلوقتي (بسبب كتر التحميل). افتح الرابط في "
                    "المتصفح وحل التحقق ونزّله، أو جرب بعد شوية.")
            if _prefetch and (_prefetch.get("meta")
                              or _prefetch.get("thumb")):
                _x_prefetch_register(
                    dest, meta=_prefetch.get("meta"),
                    thumb=_prefetch.get("thumb"))
        if os.path.getsize(dest) == 0:
            os.remove(dest)
            raise RuntimeError("empty file downloaded")
        files.append(dest)
        if not title:
            title = os.path.splitext(name)[0]
    return files, title


_X_USERS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "users.json")
_X_USERS_LOCK = threading.Lock()


def _x_track_user(user_id):
    try:
        uid = str(user_id)
        with _X_USERS_LOCK:
            try:
                with open(_X_USERS_PATH, encoding="utf-8") as f:
                    data = json.load(f)
            except Exception:
                data = {}
            if uid not in data:
                data[uid] = int(time.time())
                with open(_X_USERS_PATH, "w", encoding="utf-8") as f:
                    json.dump(data, f)
    except Exception:
        pass


def _x_user_count():
    try:
        with open(_X_USERS_PATH, encoding="utf-8") as f:
            return len(json.load(f))
    except Exception:
        return 0


# --- Deep-link source tracking (promo round 3, 2026-12-06) -------------
# t.me/Dmanager_app?start=src_<venue> records where each user first
# arrived from, so promotion venues can be measured per source in
# /stats. First-touch only: a user keeps their original source.

_X_SOURCES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "sources.json")
_X_SOURCES_LOCK = threading.Lock()


def _x_sources_load():
    try:
        with open(_X_SOURCES_PATH, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("counts", {})
        data.setdefault("users", {})
        return data
    except Exception:
        return {"counts": {}, "users": {}}


def _x_source_record(user_id, payload):
    """Record first-touch venue from a /start src_<venue> payload."""
    try:
        if not payload or not payload.startswith("src_"):
            return
        venue = payload[4:].lower()
        if not venue or len(venue) > 32 or not all(
                c.isalnum() or c == "_" for c in venue):
            return
        uid = str(user_id)
        with _X_SOURCES_LOCK:
            data = _x_sources_load()
            if uid in data["users"]:
                return
            data["users"][uid] = venue
            data["counts"][venue] = int(data["counts"].get(venue, 0)) + 1
            try:
                with open(_X_SOURCES_PATH, "w", encoding="utf-8") as f:
                    json.dump(data, f)
            except Exception:
                pass
    except Exception:
        pass


def _x_sources_text():
    counts = _x_sources_load()["counts"]
    if not counts:
        return "📊 مصادر المستخدمين: لسه مفيش بيانات"
    lines = ["📊 مصادر المستخدمين (أول وصول):"]
    for venue, n in sorted(counts.items(), key=lambda kv: -int(kv[1])):
        lines.append(f"• {venue}: {n}")
    return "\n".join(lines)


# --- Referrals (نور, 2026-12-04): invite friends, unlock features -------
# t.me/Dmanager_app?start=ref<uid>. The inviter is credited once the
# invited user passes the channel gate. Rewards: 3 invites -> bulk
# download (3 links), 5 -> subtitles up to 20 min, 10 -> bulk 5 links.

_X_REFS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "refs.json")
_X_REFS_LOCK = threading.Lock()


def _x_refs_load():
    try:
        with open(_X_REFS_PATH, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("counts", {})
        data.setdefault("pending", {})
        return data
    except Exception:
        return {"counts": {}, "pending": {}}


def _x_refs_save(data):
    try:
        with open(_X_REFS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass


def _x_is_known_user(user_id):
    try:
        with open(_X_USERS_PATH, encoding="utf-8") as f:
            return str(user_id) in json.load(f)
    except Exception:
        return False


def _x_ref_count(user_id):
    if str(user_id) == str(ADMIN_CHAT_ID):
        return 999
    return int(_x_refs_load()["counts"].get(str(user_id), 0))


def _x_bulk_limit(user_id):
    n = _x_ref_count(user_id)
    if n >= 10:
        return 5
    if n >= 3:
        return 3
    return 1


def _x_subs_cap(user_id):
    return 1200 if _x_ref_count(user_id) >= 5 else _SUBS_MAX_SEC


def _x_ref_register(new_uid, inviter_uid):
    """Store a pending referral for a genuinely new user."""
    try:
        new_uid, inviter_uid = int(new_uid), int(inviter_uid)
    except (TypeError, ValueError):
        return
    if new_uid == inviter_uid or _x_is_known_user(new_uid):
        return
    with _X_REFS_LOCK:
        data = _x_refs_load()
        if str(new_uid) not in data["pending"]:
            data["pending"][str(new_uid)] = inviter_uid
            _x_refs_save(data)


def _x_ref_credit_check(user_id):
    """Award the inviter once the invited user is inside (gate passed)."""
    uid = str(user_id)
    with _X_REFS_LOCK:
        data = _x_refs_load()
        inviter = data["pending"].pop(uid, None)
        if inviter is None:
            return
        data["counts"][str(inviter)] = int(data["counts"].get(str(inviter), 0)) + 1
        total = data["counts"][str(inviter)]
        _x_refs_save(data)
    reward = ""
    if total == 3:
        reward = "\n🔓 اتفتحلك التحميل الجماعي (3 روابط في رسالة واحدة)!"
    elif total == 10:
        reward = "\n🔓 التحميل الجماعي بقى 5 روابط!"
    try:
        bot.send_message(inviter, f"🎉 صاحبك انضم للبوت من رابطك! دعواتك: {total}{reward}")
    except Exception:
        pass


def _x_ref_text(user_id):
    n = _x_ref_count(user_id)
    link = f"https://t.me/Dmanager_app?start=ref{user_id}"
    lines = [
        "🎁 ادعُ أصحابك وافتح مزايا:",
        "",
        "🔓 3 دعوات → تحميل جماعي (3 روابط مرة واحدة)",
        "🔓 10 دعوات → تحميل جماعي 5 روابط",
        "",
        f"دعواتك الناجحة: {n if n < 999 else '∞'}",
        "",
        "رابطك الشخصي:",
        link,
    ]
    return "\n".join(lines), link


@bot.message_handler(commands=["stats"])
def _x_stats(message):
    if str(message.from_user.id) != str(ADMIN_CHAT_ID):
        return
    _refs_total = sum(int(v) for v in _x_refs_load()["counts"].values())
    bot.reply_to(message, f"👥 عدد مستخدمي البوت المسجلين: {_x_user_count()}\n🎁 دعوات ناجحة: {_refs_total}\n{_x_sources_text()}")


@app.get("/selftest/stats")
def selftest_stats():
    """Server-side stats readout (نور deleted the Telegram app
    2026-12-10 and asked إيلين to verify herself). Counts only —
    never user ids. Mirrors the admin /stats command."""
    try:
        _data = _x_sources_load()
        _arrivals = {}
        try:
            with open(_X_USERS_PATH, encoding="utf-8") as _f:
                for _ts in json.load(_f).values():
                    _day = time.strftime(
                        "%Y-%m-%d", time.gmtime(int(_ts) + 7200))
                    _arrivals[_day] = _arrivals.get(_day, 0) + 1
        except Exception:
            pass
        return {
            "ok": True,
            "users": _x_user_count(),
            "refs_total": sum(int(v) for v in
                              _x_refs_load()["counts"].values()),
            "sources": {k: int(v) for k, v in
                        _data["counts"].items()},
            "sourced_users": len(_data["users"]),
            "arrivals_by_day": dict(sorted(_arrivals.items())),
        }, 200
    except Exception as e:
        return {"ok": False, "error": str(e)[:200]}, 200


# --- Channel publishing pipeline (for channel admins) ---------------------
# /setchannel @chan  -> link your channel (bot must be an admin there,
#                        and you must be an admin/creator of it)
# /post <link>       -> download the media and publish it to your
#                        channel with an AI-written Arabic caption
# /mychannel         -> show the linked channel

_X_CHANNELS_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "channels.json")
_X_CHANNELS_LOCK = threading.Lock()


def _x_channels_load():
    try:
        with open(_X_CHANNELS_PATH, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def _x_channels_save(data):
    with _X_CHANNELS_LOCK:
        with open(_X_CHANNELS_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)


@bot.message_handler(commands=["setchannel"])
def _x_setchannel(message):
    if _gate_blocks(message):
        return
    parts = (message.text or "").split()
    if len(parts) < 2:
        bot.reply_to(message, "اكتب: /setchannel @اسم_قناتك\nولازم تضيف البوت أدمن في القناة الأول.")
        return
    chan = parts[1].strip()
    if not chan.startswith("@"):
        chan = "@" + chan
    try:
        me = bot.get_me()
        bot_member = bot.get_chat_member(chan, me.id)
        if bot_member.status not in ("administrator", "creator"):
            bot.reply_to(message, "البوت مش أدمن في القناة دي. ضيفه أدمن الأول وبعدين جرب تاني.")
            return
        user_member = bot.get_chat_member(chan, message.from_user.id)
        if user_member.status not in ("administrator", "creator"):
            bot.reply_to(message, "لازم تكون أدمن أو صاحب القناة عشان تربطها.")
            return
    except Exception:
        bot.reply_to(message, "معرفتش أوصل للقناة. اتأكد من اليوزر وإن البوت أدمن فيها.")
        return
    data = _x_channels_load()
    data[str(message.from_user.id)] = chan
    _x_channels_save(data)
    bot.reply_to(message, f"✅ اتربطت قناتك {chan}\nدلوقتي ابعت: /post + رابط أي فيديو، وأنا أنشرهولك فيها.")


@bot.message_handler(commands=["mychannel"])
def _x_mychannel(message):
    if _gate_blocks(message):
        return
    chan = _x_channels_load().get(str(message.from_user.id))
    bot.reply_to(message, f"📺 قناتك المربوطة: {chan}" if chan else "لسه مفيش قناة مربوطة. اكتب /setchannel @اسم_قناتك")


@bot.message_handler(commands=["post"])
def _x_post(message):
    if _gate_blocks(message):
        return
    chan = _x_channels_load().get(str(message.from_user.id))
    if not chan:
        bot.reply_to(message, "اربط قناتك الأول: /setchannel @اسم_قناتك")
        return
    m = URL_RE.search(message.text or "")
    if not m:
        reply = getattr(message, "reply_to_message", None)
        if reply is not None:
            m = URL_RE.search(reply.text or "")
    if not m:
        bot.reply_to(message, "ابعت رابط مع الأمر: /post + الرابط")
        return
    url = m.group(0)
    notice = bot.reply_to(message, "⏳ بحمّل المحتوى وبجهز النشر...")

    def _job():
        try:
            if _x_publish(chan, url):
                bot.reply_to(message, f"✅ اتنشر في {chan}")
            else:
                bot.reply_to(message, "معرفتش أنشر الرابط ده. اتأكد إنه شغال وإن البوت لسه أدمن في القناة.")
        finally:
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass

    threading.Thread(target=_job, daemon=True).start()


def _x_publish(chan, url):
    """Download url and publish it to chan with an AI Arabic caption."""
    path = None
    try:
        path, info = _download_with_ytdlp(url, None)
        title = (info or {}).get("title") or ""
        caption = None
        if title:
            caption = _x_gemini_call([
                {"text": "اكتب كابشن قصير وجذاب بالعربية لمنشور قناة تيليغرام عن فيديو عنوانه: "
                         f"«{title}». سطر أو سطرين بالكتير، من غير هاشتاجات كتير (واحد أو اتنين)."}
            ], timeout=60)
        if not caption:
            caption = f"🎬 {title}" if title else "🎬 جديد"
        ext = os.path.splitext(path)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            with open(path, "rb") as f:
                bot.send_photo(chan, f, caption=caption[:1000])
        elif ext in (".mp3", ".m4a", ".ogg", ".opus"):
            with open(path, "rb") as f:
                bot.send_audio(chan, f, caption=caption[:1000], title=title or None)
        else:
            _x_send_media_file(chan, "video", path,
                               caption=caption[:1000],
                               duration_hint=(info or {}).get(
                                   "duration") or 0)
        return True
    except Exception as e:
        print(f"[post] failed: {e}", flush=True)
        return False
    finally:
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


# --- Scheduled channel posts (نور, 2026-12-04) ---------------------------
# /schedule <link> <when> queues a post for the user's linked channel.
# Duplicate links (already queued or already published to that channel)
# are refused. Times are Africa/Cairo.

_X_SCHED_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "schedule.json")
_X_SCHED_LOCK = threading.Lock()


def _x_sched_load():
    try:
        with open(_X_SCHED_PATH, encoding="utf-8") as f:
            data = json.load(f)
        data.setdefault("jobs", [])
        data.setdefault("published", {})
        return data
    except Exception:
        return {"jobs": [], "published": {}}


def _x_sched_save(data):
    try:
        with open(_X_SCHED_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f)
    except Exception:
        pass


def _x_parse_when(text):
    """Parse an Arabic schedule time -> epoch seconds (Africa/Cairo)."""
    from datetime import datetime, timedelta
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Africa/Cairo")
    except Exception:
        tz = None
    now = datetime.now(tz)
    t = (text or "").strip()
    m = re.search(r"بعد\s+(\d+)\s*(ساعة|ساعات|دقيقة|دقائق|دقيقه)", t)
    if m:
        n = int(m.group(1))
        delta = timedelta(hours=n) if m.group(2).startswith("ساع") else timedelta(minutes=n)
        return (now + delta).timestamp()
    if "بعد ساعتين" in t:
        return (now + timedelta(hours=2)).timestamp()
    if "بعد ساعة" in t:
        return (now + timedelta(hours=1)).timestamp()
    if "بعد نص ساعة" in t:
        return (now + timedelta(minutes=30)).timestamp()
    m = re.search(r"(\d{4})-(\d{1,2})-(\d{1,2})\s+(\d{1,2}):(\d{2})", t)
    if m:
        dt = datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                      int(m.group(4)), int(m.group(5)), tzinfo=tz)
        return dt.timestamp()
    m = re.search(r"(\d{1,2}):(\d{2})", t)
    if m:
        dt = now.replace(hour=int(m.group(1)), minute=int(m.group(2)), second=0, microsecond=0)
        if "بكره" in t or "بكرة" in t or "غدا" in t or dt <= now:
            dt = dt + timedelta(days=1)
        return dt.timestamp()
    return None


def _x_fmt_when(epoch):
    from datetime import datetime
    try:
        from zoneinfo import ZoneInfo
        tz = ZoneInfo("Africa/Cairo")
    except Exception:
        tz = None
    return datetime.fromtimestamp(epoch, tz).strftime("%Y-%m-%d %H:%M")


def _x_schedule_create(message, text):
    uid = message.from_user.id
    chan = _x_channels_load().get(str(uid))
    if not chan:
        bot.reply_to(message, "اربط قناتك الأول: /setchannel @اسم_قناتك")
        return
    m = URL_RE.search(text or "")
    if not m:
        bot.reply_to(message, "ابعت الرابط + الوقت، مثال:\nhttps://youtu.be/xxxx بكره 18:30")
        return
    url = m.group(0)
    when = _x_parse_when(text)
    if not when:
        bot.reply_to(message, "مش فاهم الوقت. اكتبه كده: 18:30 أو بكره 18:30 أو بعد ساعتين")
        return
    with _X_SCHED_LOCK:
        data = _x_sched_load()
        if url in data["published"].get(chan, []):
            bot.reply_to(message, "الرابط ده اتنشر في قناتك قبل كده، مش هكرره.")
            return
        if any(j["url"] == url and j["channel"] == chan and not j.get("done") for j in data["jobs"]):
            bot.reply_to(message, "الرابط ده مجدول بالفعل في قناتك.")
            return
        job = {"id": secrets.token_hex(4), "uid": uid, "channel": chan,
               "url": url, "at": int(when), "done": False, "created": int(time.time())}
        data["jobs"].append(job)
        _x_sched_save(data)
    bot.reply_to(message, f"🕐 اتجدول! هيتنشر في {chan} يوم {_x_fmt_when(when)} (بتوقيت القاهرة)")


@bot.message_handler(commands=["schedule"])
def _x_schedule_command(message):
    if _gate_blocks(message):
        return
    _x_schedule_create(message, message.text or "")


def _x_schedules_list(chat_id, uid):
    with _X_SCHED_LOCK:
        data = _x_sched_load()
    mine = [j for j in data["jobs"] if j["uid"] == uid and not j.get("done")]
    mine.sort(key=lambda j: j["at"])
    if not mine:
        bot.send_message(chat_id, "مفيش منشورات مجدولة.\nجدول واحد بـ /schedule + رابط + وقت")
        return
    lines = ["🕐 منشوراتك المجدولة:"]
    kb = telebot.types.InlineKeyboardMarkup()
    for j in mine[:10]:
        lines.append(f"• {_x_fmt_when(j['at'])} — {j['channel']}\n{j['url']}")
        kb.row(_x_btn(f"❌ إلغاء {_x_fmt_when(j['at'])}", f"sched:del:{j['id']}"))
    kb.row(_x_btn("🏠 القائمة · Menu", "menu:back"))
    bot.send_message(chat_id, "\n".join(lines), reply_markup=kb)


@bot.message_handler(commands=["myschedules"])
def _x_myschedules_command(message):
    if _gate_blocks(message):
        return
    _x_schedules_list(message.chat.id, message.from_user.id)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("sched:"))
def _x_sched_callback(call):
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass
    if not _gate_allowed(call.from_user.id):
        _send_gate(call.message.chat.id, call.from_user.id)
        return
    parts = (call.data or "").split(":")
    if len(parts) == 3 and parts[1] == "del":
        with _X_SCHED_LOCK:
            data = _x_sched_load()
            before = len(data["jobs"])
            data["jobs"] = [j for j in data["jobs"]
                            if not (j["id"] == parts[2] and j["uid"] == call.from_user.id)]
            _x_sched_save(data)
        if len(data["jobs"]) < before:
            bot.send_message(call.message.chat.id, "اتلغى ✅")
        _x_schedules_list(call.message.chat.id, call.from_user.id)


def _x_sched_worker():
    while True:
        try:
            now = time.time()
            due = []
            with _X_SCHED_LOCK:
                data = _x_sched_load()
                # Prune finished jobs older than a week so
                # schedule.json cannot grow without bound.
                _keep = [j for j in data["jobs"]
                         if not j.get("done")
                         or j.get("at", now) > now - 7 * 86400]
                if len(_keep) != len(data["jobs"]):
                    data["jobs"] = _keep
                    _x_sched_save(data)
                for j in data["jobs"]:
                    if not j.get("done") and j["at"] <= now:
                        due.append(dict(j))
            for job in due:
                # Publish FIRST, mark done after (audit
                # 2026-12-05: done was set before publishing, so
                # a crash mid-publish silently lost the post).
                # Failures retry up to 3 attempts, 5 min apart.
                ok = _x_publish(job["channel"], job["url"])
                attempts = int(job.get("attempts") or 0) + 1
                finished = ok or attempts >= 3
                with _X_SCHED_LOCK:
                    data = _x_sched_load()
                    for j in data["jobs"]:
                        if j["id"] == job["id"]:
                            j["attempts"] = attempts
                            if finished:
                                j["done"] = True
                            else:
                                j["at"] = time.time() + 300
                            break
                    if ok:
                        data["published"].setdefault(
                            job["channel"], []).append(job["url"])
                    _x_sched_save(data)
                if finished:
                    try:
                        bot.send_message(job["uid"],
                                         f"✅ المنشور المجدول اتنشر في {job['channel']}" if ok
                                         else f"❌ معرفتش أنشر المنشور المجدول في {job['channel']}. اتأكد إن البوت لسه أدمن.")
                    except Exception:
                        pass
                elif attempts == 1:
                    # First failure: tell the user now, retry
                    # silently after that.
                    try:
                        bot.send_message(
                            job["uid"],
                            f"❌ معرفتش أنشر المنشور المجدول في {job['channel']} دلوقتي، هعيد المحاولة تلقائياً.")
                    except Exception:
                        pass
        except Exception as e:
            print(f"[sched] worker error: {e}", flush=True)
        time.sleep(30)


threading.Thread(target=_x_sched_worker, daemon=True).start()


# --- Features list -----------------------------------------------------------

_X_FEATURES_TEXT = (
    "✨ أقدر أعمل:\n\n"
    "━━━━━━━━━━━━\n\n"
    "📥 التحميل — المواقع المدعومة:\n"
    + _X_SITES_BLOCK
    + "مثال: ابعت رابط الريل أو الفيديو\n\n"
    "🔎 البحث بالاسم\n"
    "اكتب اسم الأغنية بس، واختار من النتائج\n\n"
    "⚡ من أي محادثة\n"
    "اكتب: @Dmanager_app + الرابط\nأو + سؤالك، والذكاء الاصطناعي يجاوبك\n\n"
    "✂️ أدوات الفيديو\n"
    "رد على أي فيديو بـ:\n"
    "قص 0:10 0:20 · gif 0:30 0:40 · صوت · ضغط\n\n"
    "📝 التلخيص\n"
    "اكتب: لخص + رابط يوتيوب\n"
        "🔔 متابعة القنوات\n"
    "/follow @اسم_القناة\n"
    "والجديد يوصلك تلقائياً\n\n"
    "👥 في الجروبات\n"
    "ضيف البوت في الجروب أو القناة، وأي رابط يتبعت هيتحمل على طول\n"
    "ورد على أي فويس بـ: ترجم — ويترجمهولك لغة كلامك\n\n"
    "📺 النشر في قناتك\n"
    "/setchannel @قناتك ثم /post + رابط\n"
    "وأنا أنشرهولك بكابشن جاهز\n\n"
    "🎁 ادعُ أصحابك\n"
    "من القائمة: رابطك الشخصي يفتحلك التحميل الجماعي\n\n"
    "🕐 النشر المجدول\n"
    "/schedule + رابط + وقت (مثال: بكره 18:30)\n"
    "والبوت ينشره في قناتك في معاده\n\n"
    "━━━━━━━━━━━━"
)


@bot.message_handler(
    func=lambda message: (message.text or "").strip() in ("مزايا", "/features")
    or (message.text or "").strip().startswith("/features ")
)
def _x_features(message):
    bot.reply_to(message, _X_FEATURES_TEXT)


# --- Main menu + audio identification (نور, 2026-12-04) ------------------
# Button-first UX: every feature reachable by taps with minimal words.
# "اي الأغنية دي؟" identifies songs AND Quran recitations via Gemini.

_X_MENU_STATE = {}
_X_ID_PENDING = {}
_X_SUBS_PENDING = {}


def _x_state_set(uid, mode):
    _X_MENU_STATE[uid] = (mode, time.time())


def _x_state_get(uid):
    item = _X_MENU_STATE.get(uid)
    if not item:
        return None
    mode, ts = item
    if time.time() - ts > 300:  # a forgotten tap must not hijack later messages
        _X_MENU_STATE.pop(uid, None)
        return None
    return mode


def _x_state_clear(uid):
    _X_MENU_STATE.pop(uid, None)


def _x_has_audio_stream(path):
    """True if the local media file has an audio stream (ffmpeg probe)."""
    if not path or not os.path.exists(path):
        return True  # unknown: keep the button rather than hide a feature
    try:
        ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
        probe = subprocess.run([ffmpeg, "-i", path], capture_output=True, timeout=30)
        return b"Audio:" in (probe.stderr or b"")
    except Exception:
        return True


def _x_media_actions_kb(kind):
    """Contextual buttons under delivered media (built BEFORE the
    send so reply_markup rides in the send call — F13, one API
    round-trip saved per delivery)."""
    kb = telebot.types.InlineKeyboardMarkup()
    if kind == "video":
        kb.row(_x_btn("✂️ أدوات الفيديو · Tools", "menu:tools"))
    kb.row(_x_btn("🏠 القائمة · Menu", "menu:back"))
    return kb


def _x_attach_media_actions(chat_id, msg, kind, path=None, url=None):
    # Contextual buttons under delivered media (نور, 2026-12-04):
    # features are discovered where they are relevant. Best-effort:
    # a failure here must never affect delivery. The identify button
    # only appears when the media actually has sound (نور asked for
    # song/music videos only; silent videos get tools + menu).
    if msg is None or kind not in ("video", "audio", "voice"):
        return
    file_id, ext, _size, _hints = _x_media_file(msg)
    if not file_id:
        return
    token = secrets.token_hex(4)
    _X_ID_PENDING[token] = ("media", file_id, ext)
    if getattr(msg, "reply_markup", None):
        return  # buttons already rode in with the send (F13)
    bot.edit_message_reply_markup(
        chat_id, msg.message_id, reply_markup=_x_media_actions_kb(kind))
_X_MENU_TEXT = (
    "👋 أهلاً بيك في بوت تحميل الكل\n\n"
    "ابعت أي رابط وأنا أحمّلهولك فوراً ✨\n\n"
    "📥 المواقع المدعومة:\n"
    + _X_SITES_BLOCK + "\n"
    + "أو اختار من القائمة 👇"
)


def _x_btn(text, data):
    return telebot.types.InlineKeyboardButton(text, callback_data=data)


def _x_main_menu_kb():
    from urllib.parse import quote

    share_url = (
        "https://t.me/share/url?url="
        + quote("https://t.me/Dmanager_app", safe="")
        + "&text="
        + quote("📥 بوت تحميل الكل — حمّل فيديوهات وصور وصوتيات من يوتيوب وإنستجرام وتيك توك بمجرد إرسال الرابط", safe="")
    )
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(_x_btn("📥 تحميل رابط", "menu:dl"), _x_btn("🔎 بحث بالاسم", "menu:search"))
    kb.row(_x_btn("📝 تلخيص فيديو", "menu:summary"), _x_btn("🌐 المواقع المدعومة · Sites", "menu:sites"))
    kb.row(_x_btn("✂️ أدوات الفيديو · Tools", "menu:tools"))
    kb.row(_x_btn("📺 قناتي", "menu:channel"), _x_btn("🔔 متابعاتي", "menu:follows"))
    kb.row(_x_btn("⚡ من أي محادثة", "menu:inline"), _x_btn("🎁 ادعُ أصحابك", "menu:ref"))
    kb.row(telebot.types.InlineKeyboardButton("📤 شارك البوت مع أصحابك", url=share_url))
    return kb


# Supported-sites screens (نور, 2026-12-05): categorized exactly
# like the competitor's organization — four sections, each listing
# our platforms, plus the generic "any link" catch-all line.
_X_SITES_CATEGORIES = {
    "video": ("🎬 الفيديو",
              "YouTube · Dailymotion · OK.ru · Streamable · Twitch"),
    "social": ("📱 التواصل الاجتماعي",
               "Instagram · TikTok · Facebook · X · Snapchat · Threads · "
               "Pinterest · Kwai · Likee · 9GAG · Bluesky · Imgur · VK"),
    "music": ("🎵 الموسيقى", "SoundCloud · Bandcamp"),
    "files": ("☁️ الملفات والتخزين",
              "روابط مباشرة · Dropbox · Google Drive · MediaFire · "
              "MEGA · OneDrive · Pixeldrain"),
}

_X_SITES_TEXT = (
    "🌐 المواقع المدعومة\n"
    "أرسل الرابط كما هو، ولا تحتاج أي أمر.\n"
    "اختر قسماً:"
)


def _x_sites_kb():
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(_x_btn("📱 التواصل الاجتماعي", "menu:sites:social"),
           _x_btn("🎬 الفيديو", "menu:sites:video"))
    kb.row(_x_btn("🎵 الموسيقى", "menu:sites:music"),
           _x_btn("☁️ الملفات والتخزين", "menu:sites:files"))
    kb.row(_x_btn("↩️ رجوع · Back", "menu:back"))
    return kb


def _x_sites_cat_text(cat):
    title, names = _X_SITES_CATEGORIES[cat]
    return (f"{title}\n\n{names}\n\n"
            "وغيرها مئات المواقع، جرّب أي رابط.")


def _x_sites_cat_kb():
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(_x_btn("↩️ رجوع · Back", "menu:sites"))
    return kb


def _x_tools_kb(on_media=False):
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(_x_btn("✂️ قص · Trim", "menu:tools:cut"), _x_btn("🎞️ GIF", "menu:tools:gif"))
    kb.row(_x_btn("🎧 استخراج صوت · Audio", "menu:tools:audio"), _x_btn("🗜️ ضغط · Compress", "menu:tools:compress"))
    # On a media message Back returns to the media's own
    # Tools/Menu keyboard in place; on a text menu it
    # returns to the main menu.
    kb.row(_x_btn("↩️ رجوع · Back", "menu:media" if on_media else "menu:back"))
    return kb


def _x_channel_kb():
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(_x_btn("📤 نشر فيديو", "menu:channel:post"), _x_btn("📺 قناتي الحالية", "menu:channel:mine"))
    kb.row(_x_btn("🕐 نشر مجدول", "menu:channel:schedule"), _x_btn("🗂 مجدولاتي", "menu:channel:schedules"))
    kb.row(_x_btn("🔗 ربط قناة", "menu:channel:link"))
    kb.row(_x_btn("↩️ رجوع · Back", "menu:back"))
    return kb


def _x_msg_is_media(msg):
    return any(getattr(msg, a, None) for a in
               ("video", "audio", "voice", "animation",
                "photo", "document", "video_note"))


def _x_msg_media_kind(msg):
    if getattr(msg, "video", None) or getattr(msg, "animation", None) \
            or getattr(msg, "video_note", None):
        return "video"
    if getattr(msg, "audio", None):
        return "audio"
    if getattr(msg, "voice", None):
        return "voice"
    return "video"


def _x_menu_show(call, text, kb):
    # Media-attached keyboards swap IN PLACE (نور 2026-12-06):
    # edit_message_text cannot edit a media message, so the
    # old path fell back to a NEW message under the video.
    # Navigation on media = reply-markup edit only.
    msg = call.message
    if _x_msg_is_media(msg):
        try:
            bot.edit_message_reply_markup(
                msg.chat.id, msg.message_id, reply_markup=kb)
            return
        except Exception:
            pass
    try:
        bot.edit_message_text(text, call.message.chat.id, call.message.message_id, reply_markup=kb)
    except Exception:
        try:
            bot.send_message(call.message.chat.id, text, reply_markup=kb)
        except Exception:
            pass


@bot.message_handler(commands=["menu"])
def _x_menu_command(message):
    if _gate_blocks(message):
        return
    bot.reply_to(message, _X_MENU_TEXT, reply_markup=_x_main_menu_kb())


@bot.message_handler(func=lambda m: (m.text or "").strip() in ("القائمة", "قائمة", "menu"))
def _x_menu_word(message):
    if _gate_blocks(message):
        return
    bot.reply_to(message, _X_MENU_TEXT, reply_markup=_x_main_menu_kb())


@bot.message_handler(commands=["sites"])
def _x_sites_command(message):
    if _gate_blocks(message):
        return
    bot.reply_to(message, _X_SITES_TEXT, reply_markup=_x_sites_kb())


def _x_tool_from_button(call, tool_word):
    """Run a video tool directly on the media the button sits on
    (نور, 2026-12-06: the button must do the work, not ask him to
    reply with a word). Builds a synthetic reply message so the
    existing tool handler runs unchanged."""
    import types as _types
    fake = _types.SimpleNamespace(
        text=tool_word,
        chat=call.message.chat,
        message_id=call.message.message_id,
        reply_to_message=call.message,
        from_user=call.from_user,
    )
    threading.Thread(target=_x_tool_handler, args=(fake,),
                     daemon=True).start()


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("menu:"))
def _x_menu_callback(call):
    try:
        bot.answer_callback_query(call.id)
    except Exception:
        pass
    if not _gate_allowed(call.from_user.id):
        _send_gate(call.message.chat.id, call.from_user.id)
        return
    uid = call.from_user.id
    chat_id = call.message.chat.id
    action = (call.data or "")[5:]
    if action == "back":
        _x_state_clear(uid)
        _x_menu_show(call, _X_MENU_TEXT, _x_main_menu_kb())
    elif action == "sites":
        _x_menu_show(call, _X_SITES_TEXT, _x_sites_kb())
    elif action.startswith("sites:") and action[6:] in _X_SITES_CATEGORIES:
        _x_menu_show(call, _x_sites_cat_text(action[6:]), _x_sites_cat_kb())
    elif action == "dl":
        bot.send_message(chat_id, "📥 ابعت الرابط 👇")
    elif action == "search":
        bot.send_message(chat_id, "🔎 اكتب اسم الأغنية أو الفيديو 👇")
    elif action == "summary":
        _x_state_set(uid, "summary")
        bot.send_message(chat_id, "📝 ابعت رابط يوتيوب 👇")
    elif action == "subs":
        bot.send_message(chat_id, "الميزة دي اتشالت.")
    elif action == "tools":
        _x_menu_show(call, "✂️ أدوات الفيديو · Tools — اختار:",
                     _x_tools_kb(on_media=_x_msg_is_media(call.message)))
    elif action == "media":
        # Back from Tools on a media message: restore the
        # media's Tools/Menu keyboard in place.
        _x_menu_show(call, "",
                     _x_media_actions_kb(_x_msg_media_kind(call.message)))
    elif action == "tools:cut":
        bot.send_message(chat_id, "✂️ رد على الفيديو بـ:\nقص 0:10 0:20")
    elif action == "tools:gif":
        if _x_msg_is_media(call.message):
            _x_tool_from_button(call, "gif")
        else:
            bot.send_message(chat_id, "🎞️ رد على الفيديو بـ: gif\nوهخيرك اللقطة منين")
    elif action == "tools:audio":
        if _x_msg_is_media(call.message):
            _x_tool_from_button(call, "صوت")
        else:
            bot.send_message(chat_id, "🎧 رد على الفيديو بـ: صوت")
    elif action == "tools:compress":
        if _x_msg_is_media(call.message):
            _x_tool_from_button(call, "ضغط")
        else:
            bot.send_message(chat_id, "🗜️ رد على الفيديو بـ: ضغط")
    elif action == "channel":
        _x_menu_show(call, "📺 قناتك — اختار:", _x_channel_kb())
    elif action == "channel:mine":
        chan = _x_channels_load().get(str(uid))
        bot.send_message(chat_id, f"📺 قناتك المربوطة: {chan}" if chan else "لسه مفيش قناة مربوطة.\nاضغط «ربط قناة» 👇")
    elif action == "channel:link":
        bot.send_message(chat_id, "🔗 ربط قناتك:\n1) ضيف البوت أدمن في قناتك\n2) اكتب هنا: /setchannel @قناتك")
    elif action == "channel:post":
        chan = _x_channels_load().get(str(uid))
        if not chan:
            bot.send_message(chat_id, "اربط قناتك الأول من «ربط قناة» 👇")
            return
        _x_state_set(uid, "post")
        bot.send_message(chat_id, f"📤 ابعت رابط الفيديو اللي عايز تنشره في {chan} 👇")
    elif action == "channel:schedule":
        chan = _x_channels_load().get(str(uid))
        if not chan:
            bot.send_message(chat_id, "اربط قناتك الأول من «ربط قناة» 👇")
            return
        _x_state_set(uid, "schedule")
        bot.send_message(chat_id, "🕐 ابعت الرابط + وقت النشر في رسالة واحدة.\nمثال: https://youtu.be/xxxx بكره 18:30")
    elif action == "channel:schedules":
        _x_schedules_list(chat_id, uid)
    elif action == "follows":
        with _X_WATCH_LOCK:
            data = _x_watch_load()
            mine = list(data["users"].get(str(uid), []))
            titles = dict(data.get("titles", {}))
        if not mine:
            bot.send_message(chat_id, "مش متابع أي قناة.\nابدأ بـ /follow + رابط القناة")
        else:
            lines = ["📺 قنواتك المتابَعة:"]
            for i, cid in enumerate(mine, 1):
                lines.append(f"{i}. {titles.get(cid) or cid}")
            bot.send_message(chat_id, "\n".join(lines))
    elif action == "inline":
        bot.send_message(
            chat_id,
            "⚡ في أي محادثة اكتب:\n"
            "@Dmanager_app + رابط → تحميل فوري\n"
            "@Dmanager_app + سؤال → الذكاء الاصطناعي يجاوبك",
        )
    elif action == "ref":
        from urllib.parse import quote as _q
        text, link = _x_ref_text(uid)
        kb = telebot.types.InlineKeyboardMarkup()
        kb.row(telebot.types.InlineKeyboardButton(
            "📤 ابعت الرابط لأصحابك",
            url="https://t.me/share/url?url=" + _q(link, safe="") + "&text=" + _q("📥 بوت تحميل الكل — حمّل أي فيديو بمجرد إرسال الرابط", safe="")))
        kb.row(_x_btn("🏠 القائمة · Menu", "menu:back"))
        bot.send_message(chat_id, text, reply_markup=kb)


# ========== Burned-in Arabic subtitles ==========
# نور (2026-12-04): Arabic subtitles burned onto YouTube videos.
# Token protection he asked for: captions first (free), Gemini only
# when captions are unavailable, hard length cap.
_SUBS_MAX_SEC = 600
_SUBS_FONT_URL = ("https://github.com/google/fonts/raw/main/ofl/amiri/"
                  "Amiri-Regular.ttf")


def _x_probe_duration(path):
    try:
        return float(_x_probe_video_meta(path).get("duration") or 0)
    except Exception:
        return 0.0


def _x_subs_font():
    """Path to an Arabic TTF for libass; downloads once into DOWNLOAD_DIR."""
    path = os.path.join(DOWNLOAD_DIR, "Amiri-Regular.ttf")
    if os.path.exists(path) and os.path.getsize(path) > 300000:
        return path
    try:
        import urllib.request
        urllib.request.urlretrieve(_SUBS_FONT_URL, path)
        if os.path.getsize(path) > 300000:
            return path
    except Exception as e:
        print(f"[subs] font download failed: {e}", flush=True)
    return None


def _x_srt_ts(seconds):
    seconds = max(0.0, float(seconds))
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int(round((seconds - int(seconds)) * 1000))
    if ms == 1000:
        s += 1
        ms = 0
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _x_tidy_cues(cues):
    """Cap every cue at 5s and split longer ones so no subtitle
    ever sits stuck on screen (نور, 2026-12-04)."""
    out = []
    for s, e, t in cues:
        t = (t or "").strip()
        if not t or not any(ch.isalpha() for ch in t):
            continue
        if e <= s:
            e = s + 2.0
        out.append((s + 0.75, min(e, s + 6.0) + 0.75, t))
    return out


def _x_cues_to_srt(cues):
    out = []
    for i, (start, end, text) in enumerate(cues, 1):
        text = (text or "").strip()
        if not text:
            continue
        if end <= start:
            end = start + 2.0
        out.append(f"{i}\n{_x_srt_ts(start)} --> {_x_srt_ts(end)}\n{text}\n")
    return "\n".join(out)


def _x_subs_from_captions(url):
    """Timed captions via yt-dlp (json3). Returns (cues, lang) or (None, None)."""
    import json as _json
    tmpbase = os.path.join(DOWNLOAD_DIR, f"subs_{secrets.token_hex(4)}")
    try:
        # Timedtext 429s vary by player client; try several.
        for _client in (None, "android", "ios", "tv"):
            _extra = {}
            if _client:
                _extra["extractor_args"] = {"youtube": {"player_client": [_client]}}
            opts = _x_ydl_opts({
                "skip_download": True,
                "writesubtitles": True,
                "writeautomaticsub": True,
                "subtitleslangs": ["ar", "en", "en-orig"],
                "subtitlesformat": "json3",
                "outtmpl": tmpbase + ".%(ext)s",
                "quiet": True, "no_warnings": True,
                **_extra,
            })
            try:
                with yt_dlp.YoutubeDL(opts) as ydl:
                    ydl.extract_info(url, download=True)
            except Exception as _ce:
                print(f"[subs] captions client={_client} failed: {str(_ce)[:100]}", flush=True)
                continue
            for lang in ("ar", "en", "en-orig"):
                cand = f"{tmpbase}.{lang}.json3"
                if not os.path.exists(cand):
                    continue
                with open(cand, "r", encoding="utf-8", errors="replace") as f:
                    data = _json.load(f)
                cues = []
                for ev in data.get("events", []):
                    segs = ev.get("segs") or []
                    text = "".join(s.get("utf8", "") for s in segs).replace("\n", " ").strip()
                    if not text or text == "[Music]":
                        continue
                    start = (ev.get("tStartMs") or 0) / 1000.0
                    end = start + (ev.get("dDurationMs") or 2000) / 1000.0
                    cues.append((start, end, text))
                if len(cues) >= 3:
                    return cues, lang
        return None, None
    except Exception as e:
        print(f"[subs] captions fetch failed: {str(e)[:120]}", flush=True)
        return None, None
    finally:
        for name in os.listdir(DOWNLOAD_DIR):
            if name.startswith(os.path.basename(tmpbase)):
                try:
                    os.remove(os.path.join(DOWNLOAD_DIR, name))
                except OSError:
                    pass


_X_TR_MODELS = ("gemini-3.5-flash", "gemini-3.5-flash-lite", "gemini-flash-latest")


def _x_parse_numbered(out, count):
    got = {}
    for line in (out or "").splitlines():
        m = re.match(r"\s*(\d+)\s*[.)-]\s*(.+)", line)
        if m:
            got[int(m.group(1))] = m.group(2).strip()
    if len(got) < count:
        return None
    return [got[j + 1] for j in range(count)]


def _x_translate_cues(cues):
    """Translate cue texts to Arabic: stronger model, context-
    aware batches, then a self-review pass (Miraa-level bar)."""
    texts = [t for _s, _e, t in cues]
    translated = []
    batch = 60
    for i in range(0, len(texts), batch):
        chunk = texts[i:i + batch]
        numbered = "\n".join(f"{j + 1}. {t}" for j, t in enumerate(chunk))
        ctx = ""
        if translated:
            _prev = list(zip(texts[max(0, i - 4):i], translated[-4:]))
            ctx = ("سياق الأسطر السابقة وترجمتها (للاستمرارية فقط، لا تترجمها):\n"
                   + "\n".join(f"- {a} ← {b}" for a, b in _prev) + "\n\n")
        prompt = (ctx + "ترجم الأسطر التالية إلى عربية طبيعية واضحة ومختصرة مناسبة لترجمة فيديو. "
                  "ترجم بالمعنى كما يتكلم الناس، لا ترجمة حرفية كلمة كلمة. "
                  "حافظ على أسماء الشخصيات والأماكن والمصطلحات ثابتة كما في السياق، "
                  "وعلى نبرة الكلام (سؤال، تعجب، غضب، سخرية). "
                  "حافظ على نفس عدد الأسطر ونفس الترقيم، سطر لكل ترجمة، ولا تضف أي شرح:\n" + numbered)
        out = _x_gemini_call([{"text": prompt}], models=_X_TR_MODELS)
        got = _x_parse_numbered(out, len(chunk))
        if got is None:
            return None
        translated.extend(got)
    # Self-review pass: fix mistranslations/inconsistencies.
    if 0 < len(texts) <= 150:
        pairs = "\n".join(f"{j + 1}. الأصلي: {texts[j]} | الترجمة: {translated[j]}"
                           for j in range(len(texts)))
        rprompt = ("راجع الترجمات العربية التالية مقابل النص الأصلي سطراً بسطر. "
                   "صحّح أي خطأ في المعنى أو اسم أو مصطلح أو نبرة، ودقّق الإملاء العربي حرفاً حرفاً "
                   "(حروف ناقصة أو زائدة أو همزات خاطئة)، وحسّن الصياغة لتكون طبيعية ومختصرة. "
                   "أعد فقط الأسطر العربية المصححة بنفس الترقيم وعدد الأسطر، دون أي شرح:\n" + pairs)
        rout = _x_gemini_call([{"text": rprompt}], models=_X_TR_MODELS)
        fixed = _x_parse_numbered(rout, len(texts))
        if fixed:
            translated = fixed
    return [(s, e, translated[k]) for k, (s, e, _t) in enumerate(cues)]


def _x_lrclib_synced_cues(title, artist, dur=0):
    """Timed cues from LRCLIB synced lyrics (songs whose YouTube
    captions are blocked and Gemini will not transcribe lyrics)."""
    try:
        import requests as _rq
        for _params in ({"track_name": title, "artist_name": artist},
                        {"q": (title + " " + artist).strip()},
                        {"q": title}):
            _r = _rq.get("https://lrclib.net/api/search", params=_params, timeout=20)
            if _r.status_code != 200:
                continue
            for _it in _r.json() or []:
                _sync = (_it.get("syncedLyrics") or "").strip()
                if not _sync:
                    continue
                _d = _it.get("duration") or 0
                if dur and _d and abs(_d - dur) > 30:
                    continue
                _pts = []
                for _ln in _sync.splitlines():
                    _m = re.match(r"\[(\d{1,2}):(\d{2})(?:[.:](\d{1,3}))?\]\s*(.+)", _ln.strip())
                    if _m:
                        _s = int(_m.group(1)) * 60 + int(_m.group(2)) + int((_m.group(3) or "0").ljust(3, "0")) / 1000
                        _txt = _m.group(4).strip()
                        if _txt:
                            _pts.append((_s, _txt))
                if len(_pts) >= 3:
                    _pts.sort()
                    return [(_pts[i][0],
                             _pts[i + 1][0] if i + 1 < len(_pts) else _pts[i][0] + 4,
                             _pts[i][1]) for i in range(len(_pts))]
        return None
    except Exception as _e:
        print(f"[subs] lrclib synced failed: {str(_e)[:100]}", flush=True)
        return None


def _x_subs_from_gemini(url, duration):
    """Ask Gemini to watch the video and emit timed Arabic SRT cues."""
    prompt = ("شاهد هذا الفيديو واكتب ترجمة عربية متزامنة بصيغة SRT فقط، بدون أي نص خارجها. "
              "كل مقطع: رقم، ثم سطر التوقيت بصيغة HH:MM:SS,mmm --> HH:MM:SS,mmm، ثم النص العربي في سطر أو سطرين. "
              "اجعل المقاطع قصيرة (من ثانيتين إلى أربع ثوانٍ) ومتتابعة بدون فجوات كبيرة. "
              "الترجمة بالمعنى الطبيعي لا حرفية، مع الحفاظ على أسماء الشخصيات كما هي. "
              "ترجم الكلام المنطوق فقط؛ إذا لم يوجد كلام اكتب: NO_SPEECH")
    out = _x_gemini_call([{"text": prompt}, {"file_data": {"file_uri": url}}])
    if not out or "NO_SPEECH" in out:
        return None
    cues = []
    pattern = re.compile(
        r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*\n(.*?)(?=\n\s*\d+\s*\n|\n\s*\d{1,2}:\d{2}:\d{2}|\Z)",
        re.S)
    for m in pattern.finditer(out):
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000
        end = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000
        text = re.sub(r"\s+", " ", g[8]).strip()
        if text and start <= duration + 5:
            cues.append((start, min(end, duration + 2), text))
    cues.sort(key=lambda c: c[0])
    return cues if len(cues) >= 3 else None



def _x_parse_srt_cues(out, offset=0.0):
    cues = []
    pattern = re.compile(
        r"(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*-->\s*(\d{1,2}):(\d{2}):(\d{2})[,.](\d{3})\s*\n(.*?)(?=\n\s*\d+\s*\n|\n\s*\d{1,2}:\d{2}:\d{2}|\Z)",
        re.S)
    for m in pattern.finditer(out or ""):
        g = m.groups()
        start = int(g[0]) * 3600 + int(g[1]) * 60 + int(g[2]) + int(g[3]) / 1000 + offset
        end = int(g[4]) * 3600 + int(g[5]) * 60 + int(g[6]) + int(g[7]) / 1000 + offset
        text = re.sub(r"\s+", " ", g[8]).strip()
        if text and end > start:
            cues.append((start, end, text))
    cues.sort(key=lambda c: c[0])
    return cues


def _x_compute_onsets(video_path):
    """Audio onsets (vocal-phrase starts) for cue alignment.
    Split out so it can run in parallel with transcription."""
    try:
        ff = _x_ffmpeg()
        proc = subprocess.run(
            [ff, "-v", "error", "-i", video_path, "-vn", "-ac", "1",
             "-ar", "8000", "-f", "s16le", "-"],
            capture_output=True, timeout=300)
        raw = proc.stdout or b""
        if len(raw) < 64000:
            return []
        import array as _arr
        import math as _math
        a = _arr.array("h")
        a.frombytes(raw[: len(raw) // 2 * 2])
        hop = 400  # 50ms at 8kHz
        rms = []
        try:
            import numpy as _np
            x = _np.frombuffer(raw[: len(raw) // 2 * 2], dtype=_np.int16).astype(_np.float32)
            n = len(x) // hop
            rms = _np.sqrt(_np.mean(x[: n * hop].reshape(n, hop) ** 2, axis=1)).tolist()
        except Exception:
            for i in range(0, len(a) - hop, hop):
                s = 0
                for v in a[i:i + hop:2]:
                    s += v * v
                rms.append(_math.sqrt(s / (hop // 2)))
        _sorted_rms = sorted(rms)
        _p90 = _sorted_rms[int(len(_sorted_rms) * 0.9)] if _sorted_rms else 0
        onsets = []
        for i in range(2, len(rms) - 1):
            lo = max(0, i - 20)
            seg = rms[lo:i]
            prev = sum(seg) / len(seg) if seg else 0
            thr = max(prev * 2.0, _p90 * 0.15)
            if rms[i] > thr and rms[i - 1] <= thr:
                onsets.append(i * 0.05)
        return onsets
    except Exception:
        return []


def _x_align_cues(cues, video_path, onsets=None):
    """نور (2026-12-04): subs must land exactly on the vocals — not
    early, not late. Caption/LRCLIB timings drift late; snap every
    cue start to the nearest audio onset (global median shift
    first, then per-cue snap)."""
    try:
        import bisect as _bis
        if onsets is None:
            onsets = _x_compute_onsets(video_path)
        if not onsets:
            return cues

        def _nearest(t, lo, hi):
            j = _bis.bisect_left(onsets, t + lo)
            best = None
            while j < len(onsets) and onsets[j] <= t + hi:
                if best is None or abs(onsets[j] - t) < abs(best - t):
                    best = onsets[j]
                j += 1
            return best

        deltas = []
        for s, _e, _t in cues:
            o = _nearest(s, -0.5, 0.5)
            if o is not None:
                deltas.append(o - s)
        g = 0.0
        if len(deltas) >= 3:
            deltas.sort()
            g = max(-0.4, min(0.4, deltas[len(deltas) // 2]))
        out = []
        prev_end = 0.0
        for s, e, tx in cues:
            ns = s + g
            # Post-silence cues drift seconds (نور, 2026-12-05):
            # widen the snap window when speech restarts after
            # a long gap.
            _gap = ns - prev_end if prev_end else 0.0
            _win = 1.2 if _gap > 2.0 else 0.35
            o = _nearest(ns, -_win, _win)
            if o is not None and abs(o - ns) <= _win:
                ns = o
            ns = max(ns, prev_end + 0.05, 0.0)
            ne = max(e + g, ns + 0.8)
            out.append((ns, ne, tx))
            prev_end = ne
        fixed = []
        for i, (s, e, tx) in enumerate(out):
            if i + 1 < len(out) and out[i + 1][0] - 0.05 > s + 0.3:
                e = min(e, out[i + 1][0] - 0.05)
            fixed.append((s, max(e, s + 0.5), tx))
        print(f"[subs] aligned cues={len(fixed)} shift={g:.2f}", flush=True)
        return fixed
    except Exception as _ae:
        print(f"[subs] align failed: {str(_ae)[:100]}", flush=True)
        return cues


def _x_groq_transcribe(video, duration):
    """Whisper large-v3-turbo via Groq free tier. Returns cues or
    None (no key / rate-limited / error -> Gemini fallback)."""
    key = os.environ.get("GROQ_API_KEY", "").strip()
    if not key:
        return None
    try:
        import requests as _rq
        ff = _x_ffmpeg()
        # One request per <=10min chunk (25MB free-plan file cap;
        # 48kbps opus 10min ~= 3.6MB). verbose_json segments.
        cues = []
        off = 0.0
        while off < max(duration, 1):
            seg = min(600.0, max(1.0, duration - off))
            proc = subprocess.run(
                [ff, "-v", "error", "-ss", str(off), "-t", str(seg),
                 "-i", video, "-vn", "-ac", "1", "-ar", "48000",
                 "-c:a", "libopus", "-b:a", "48k", "-f", "ogg", "-"],
                capture_output=True, timeout=300)
            audio = proc.stdout or b""
            if len(audio) < 4000:
                off += seg
                continue
            r = _rq.post(
                "https://api.groq.com/openai/v1/audio/transcriptions",
                headers={"Authorization": f"Bearer {key}"},
                files={"file": ("audio.ogg", audio, "audio/ogg")},
                data={"model": "whisper-large-v3-turbo",
                      "response_format": "verbose_json",
                      "timestamp_granularities[]": ["word", "segment"]},
                timeout=300)
            if r.status_code != 200:
                globals()["_X_SUBS_LAST_ERROR"] = f"groq {r.status_code}: {r.text[:200]}"
                print(f"[subs] groq {r.status_code}", flush=True)
                return None
            _rj = r.json() or {}
            segs = _rj.get("segments") or []
            words = _rj.get("words") or []
            for sg in segs:
                t = (sg.get("text") or "").strip()
                if float(sg.get("no_speech_prob") or 0) > 0.6:
                    continue
                if t and any(ch.isalpha() for ch in t):
                    _ss = float(sg.get("start") or 0)
                    _se = float(sg.get("end") or 0)
                    _ws = [w for w in words
                           if _ss - 0.3 <= float(w.get("start") or 0) <= _se + 0.3]
                    if _ws:
                        _ss = float(_ws[0].get("start") or _ss)
                        _se = float(_ws[-1].get("end") or _se)
                    cues.append((_ss + off, _se + off, t))
            off += seg
        return cues or None
    except Exception as _ge:
        globals()["_X_SUBS_LAST_ERROR"] = f"groq: {str(_ge)[:200]}"
        print(f"[subs] groq failed: {str(_ge)[:100]}", flush=True)
        return None


def _x_subs_transcribe_pass(video, duration, prompt, offs, _one_unused=None):
    """One parallel transcription sweep with a custom prompt."""
    from concurrent.futures import ThreadPoolExecutor as _TPE
    ff = _x_ffmpeg()
    def _run(off):
        try:
            seg_len = min(90.0, max(1.0, duration - off))
            proc = subprocess.run(
                [ff, "-v", "error", "-ss", str(off), "-t", str(seg_len),
                 "-i", video, "-vn", "-ac", "1", "-ar", "48000",
                 "-c:a", "libopus", "-b:a", "48k", "-f", "ogg", "-"],
                capture_output=True, timeout=300)
            audio = proc.stdout or b""
            if len(audio) < 4000:
                return []
            import base64 as _b64mod
            b64 = _b64mod.b64encode(audio).decode()
            txt = _x_gemini_call([
                {"text": prompt},
                {"inline_data": {"mime_type": "audio/ogg", "data": b64}},
            ], timeout=180)
            if not txt:
                return []
            return [(s + off, e + off, t) for s, e, t in _x_parse_srt_cues(txt)]
        except Exception:
            return []
    out = []
    with _TPE(max_workers=5) as _ex:
        for _r in _ex.map(_run, offs):
            out.extend(_r)
    return out


def _x_subs_cues_from_audio(video, duration, progress=None):
    """Gemini listens to the audio in 4-minute chunks (in parallel)
    and returns timed Arabic SRT cues. Also the Quran/Arabic guard
    for arbitrary videos. Returns (cues, status)."""
    import base64 as _b64mod
    ff = _x_ffmpeg()
    chunk = 90.0
    offs = []
    _o = 0.0
    while _o < max(duration, 1):
        offs.append(_o)
        _o += chunk
    prompt = (
        "استمع لهذا المقطع الصوتي وفرّغ الكلام المنطوق كما هو بلغته الأصلية، حرفياً وبدقة. "
        "إذا كان تلاوة من القرآن الكريم اكتب: QURAN فقط. "
        "إذا كان الكلام المنطوق بالعربية اكتب: ARABIC فقط. "
        "إذا لم يوجد كلام منطوق أو غناء اكتب: NO_SPEECH فقط. "
        "غير ذلك اكتب التفريغ بصيغة SRT فقط بدون أي نص خارجها: "
        "كل مقطع رقم ثم سطر توقيت HH:MM:SS,mmm --> HH:MM:SS,mmm ثم النص الأصلي كما نُطق. "
        "التوقيتات تبدأ من 00:00:00,000 عند بداية هذا المقطع بالضبط، "
        "وكل مقطع يبدأ مع بدء الجملة المنطوقة بالضبط ولا تتجاوز مدته أربع ثوانٍ أبداً. "
        "فرّغ كل كلام منطوق في المقطع مهما كان قصيراً أو هادئاً أو متقطعاً، "
        "حتى الكلمة الواحدة والهمس والصراخ، ولا تترك أي حوار بدون تفريغ. "
        "يشمل ذلك كلمات الأغاني المغناة حتى مع الموسيقى الصاخبة والصراخ الغنائي. "
        "لا تخترع كلاماً غير موجود، واكتب ما سمعته فقط.")

    def _one(off):
        clip = video + f".sub{int(off)}.ogg"
        try:
            subprocess.run(
                [ff, "-y", "-v", "error", "-ss", str(off), "-i", video,
                 "-t", str(chunk), "-vn", "-ac", "1", "-ar", "48000",
                 "-c:a", "libopus", "-b:a", "48k", clip],
                capture_output=True, timeout=180)
            if not os.path.exists(clip):
                return off, None
            with open(clip, "rb") as _f:
                b64 = _b64mod.b64encode(_f.read()).decode()
        finally:
            try:
                os.remove(clip)
            except OSError:
                pass
        out = _x_gemini_call(
            [{"text": prompt},
             {"inline_data": {"mime_type": "audio/ogg", "data": b64}}],
            timeout=300)
        return off, out

    _gcues = _x_groq_transcribe(video, duration)
    if _gcues:
        print(f"[subs] groq cues={len(_gcues)}", flush=True)
        _gcues.sort(key=lambda c: c[0])
        # Quran/Arabic guard on the transcript text itself.
        _joined = " ".join(t for _s, _e, t in _gcues)
        if _x_is_quran_text(_joined):
            return None, "quran"
        _ar = sum(1 for ch in _joined if "\u0600" <= ch <= "\u06ff")
        if _joined and _ar / max(1, len(_joined)) > 0.5:
            return None, "arabic"
        translated = _x_translate_cues(_gcues)
        return (translated or _gcues), "ok"
    from concurrent.futures import ThreadPoolExecutor as _TPE
    results = {}
    with _TPE(max_workers=5) as _ex:
        for _off, _out in _ex.map(_one, offs):
            results[_off] = _out
            if progress:
                try:
                    progress(len(results), len(offs))
                except Exception:
                    pass
    cues = []
    _arabic_chunks = 0
    _answered = 0
    for off in offs:
        out = results.get(off)
        if not out:
            continue
        _answered += 1
        if "QURAN" in out:
            return None, "quran"
        if out.strip().startswith("ARABIC"):
            _arabic_chunks += 1
            continue
        if "NO_SPEECH" in out:
            continue
        cues += _x_parse_srt_cues(out, off)
    if not cues and _answered and _arabic_chunks >= max(1, (_answered + 1) // 2):
        return None, "arabic"
    cues.sort(key=lambda c: c[0])
    if not cues:
        _extra = _x_subs_transcribe_pass(video, duration, prompt, offs)
        if _extra:
            cues = sorted(_extra, key=lambda c: c[0])
    if not cues:
        return None, "nospeech"
    _cov = sum(max(0.0, e - s) for s, e, _t in cues)
    if duration and _cov < duration * 0.10:
        print(f"[subs] sparse cues={len(cues)} cov={_cov:.0f}s/{duration:.0f}s -> retry pass", flush=True)
        _retry_prompt = prompt.replace(
            "فرّغ كل كلام منطوق",
            "انتبه: هذا الفيديو فيه حوارات متقطعة قصيرة بين مقاطع موسيقية. فرّغ كل كلام منطوق")
        def _one2(off):
            return _one(off, _retry_prompt)
        # _one currently closes over `prompt`; run a focused second
        # sweep by temporarily swapping via a wrapper below.
        _extra = _x_subs_transcribe_pass(video, duration, _retry_prompt, offs, _one)
        if _extra:
            _have = [round(s) for s, _e, _t in cues]
            for _c in _extra:
                if all(abs(_c[0] - h) > 2 for h in _have):
                    cues.append(_c)
            cues.sort(key=lambda c: c[0])
    # Gap-fill: re-transcribe any long cue gap with a focused
    # singing/dialogue prompt so no stretch stays untranslated.
    try:
        _gaps = []
        _prev = 0.0
        for _s, _e, _t in cues:
            if _s - _prev > 15:
                _gaps.append((_prev, _s))
            _prev = max(_prev, _e)
        if duration and duration - _prev > 15:
            _gaps.append((_prev, duration))
        if _gaps:
            print(f"[subs] gap-fill gaps={len(_gaps)}", flush=True)
            _gap_prompt = (
                "استمع لهذا المقطع الصوتي وفرّغ كل صوت بشري فيه: حوار أو غناء أو صراخ، "
                "بلغته الأصلية حرفياً، حتى لو كان الغناء صاخباً أو بالإنجليزية. "
                "إذا كان تلاوة قرآن اكتب QURAN فقط، وإذا لم يوجد أي صوت بشري اكتب NO_SPEECH فقط. "
                "غير ذلك اكتب التفريغ بصيغة SRT فقط: مقاطع قصيرة لا تتجاوز أربع ثوانٍ، "
                "تبدأ من 00:00:00,000 عند بداية المقطع، وكل مقطع يبدأ مع بدء الصوت بالضبط.")
            _gap_offs = []
            for _gs, _ge in _gaps:
                _t0 = _gs
                while _t0 < _ge:
                    _gap_offs.append(_t0)
                    _t0 += 60.0
            _extra = _x_subs_transcribe_pass(video, duration, _gap_prompt, _gap_offs)
            if _extra:
                _have = [round(s) for s, _e, _t in cues]
                for _c in _extra:
                    if all(abs(_c[0] - h) > 2 for h in _have):
                        cues.append(_c)
                cues.sort(key=lambda c: c[0])
                print(f"[subs] gap-fill merged cues={len(cues)}", flush=True)
    except Exception as _ge2:
        print(f"[subs] gap-fill failed: {str(_ge2)[:100]}", flush=True)
    # Stage 2: translate the verified transcript by meaning.
    translated = _x_translate_cues(cues)
    if translated:
        return translated, "ok"
    return cues, "ok"


def _x_burn_subs(video_path, srt_text, seg_start=0.0, seg_dur=None):
    """Burn SRT into the video with libass + Arabic font. Returns output path."""
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    srt_path = video_path + ".ar.srt"
    out_path = video_path + ".subbed.mp4"
    with open(srt_path, "w", encoding="utf-8") as f:
        f.write(srt_text)
    font = _x_subs_font()
    # نور (2026-12-04): natural subtitle size — clear, not big.
    # Size relative to frame height (~4.2%) with 1:1 scaling.
    _w, _h = 1280, 720
    try:
        _pr = subprocess.run([ffmpeg, "-i", video_path], capture_output=True, timeout=60)
        _mm = re.search(rb"Video:.*?(\d{3,4})x(\d{3,4})", _pr.stderr or b"")
        if _mm:
            _w, _h = int(_mm.group(1)), int(_mm.group(2))
    except Exception:
        pass
    # Bitrate cap: land the burned file under ~44MB so no second
    # fit-encode is needed and muxing never chokes on disk.
    _dur = 0.0
    try:
        _dm = re.search(rb"Duration: (\d+):(\d+):(\d+)", _pr.stderr or b"")
        if _dm:
            _dur = int(_dm.group(1)) * 3600 + int(_dm.group(2)) * 60 + int(_dm.group(3))
    except Exception:
        pass
    _rate_args = []
    _eff_dur = seg_dur if seg_dur else _dur
    if _eff_dur > 60:
        _kbps = max(350, int(47 * 8 * 1024 / _eff_dur) - 96)
        _rate_args = ["-maxrate", f"{_kbps}k", "-bufsize", f"{_kbps * 2}k"]
    _fs = max(30, round(_h * 0.10))
    _mv = max(12, round(_h * 0.03))
    style = (f"FontSize={_fs},PrimaryColour=&HFFFFFF,OutlineColour=&H000000,"
             f"BorderStyle=1,Outline=3,Shadow=1,Alignment=2,MarginV={_mv},MarginL=24,MarginR=24")
    _esc = lambda p: p.replace("\\", "/").replace(":", "\\:").replace("'", "\\'")
    if font:
        style = "FontName=Amiri," + style
        vf = f"subtitles='{_esc(srt_path)}':fontsdir='{_esc(DOWNLOAD_DIR)}':original_size={_w}x{_h}:force_style='{style}'"
    else:
        vf = f"subtitles='{_esc(srt_path)}':original_size={_w}x{_h}:force_style='{style}'"
    try:
        _seg = (["-ss", str(seg_start)] + (["-t", str(seg_dur)] if seg_dur else [])) if seg_start or seg_dur else []
        proc = subprocess.run(
            [ffmpeg, "-y"] + _seg + ["-i", video_path, "-vf", vf,
             "-c:v", "libx264", "-preset", "superfast", "-tune", "animation", "-crf", "19"] + _rate_args + [
             "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out_path],
            capture_output=True, timeout=900)
        if proc.returncode != 0 or not os.path.exists(out_path):
            tail = (proc.stderr or b"").decode("utf-8", "replace")[-500:]
            globals()["_X_SUBS_LAST_ERROR"] = f"burn: {tail}"
            print(f"[subs] burn failed: {tail}", flush=True)
            # Retry without original_size but KEEP fontsdir —
            # dropping it made libass fall back to a font with
            # no Arabic glyphs (□ boxes, 2026-12-04 20:11 EET).
            vf2 = (f"subtitles='{srt_path}':fontsdir='{DOWNLOAD_DIR}'"
                   f":force_style='{style}'") if font else \
                  f"subtitles='{srt_path}':force_style='{style}'"
            proc2 = subprocess.run(
                [ffmpeg, "-y"] + _seg + ["-i", video_path, "-vf", vf2,
                 "-c:v", "libx264", "-preset", "superfast", "-tune", "animation", "-crf", "19"] + _rate_args + [
                 "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", out_path],
                capture_output=True, timeout=900)
            if proc2.returncode != 0 or not os.path.exists(out_path):
                tail2 = (proc2.stderr or b"").decode("utf-8", "replace")[-500:]
                globals()["_X_SUBS_LAST_ERROR"] = f"burn2: {tail2}"
                print(f"[subs] burn retry failed: {tail2}", flush=True)
                return None
        return out_path
    finally:
        try:
            os.remove(srt_path)
        except OSError:
            pass


def _x_disk_guard():
    """Keep >=200MB truthfully free on the 1GB quota: purge temp
    files progressively (state .json/.ttf always kept)."""
    try:
        for _age in (300, 60, 0):
            if _x_free_disk() > 200 * 1024 * 1024:
                return
            _x_clean_stale(max_age=_age)
        if _x_free_disk() <= 200 * 1024 * 1024 and _dl_log_top is not None:
            _dl_log_top("disk guard exhausted", directory=DOWNLOAD_DIR)
    except Exception:
        pass


def _x_clean_stale(max_age=1800):
    """Delete stale temp files AND dirs in DOWNLOAD_DIR (keeps
    fonts/state). Killed jobs skip their finally-cleanup; without
    this the 1GB disk fills and every download dies with ENOSPC.
    Round 3: dirs (race*/dl-*/gdl) count too — files-only cleaning
    left whole attempt dirs behind."""
    try:
        now = time.time()
        freed = 0
        for name in os.listdir(DOWNLOAD_DIR):
            if name.endswith((".ttf", ".json")) or name == "how-to-use.mp4":
                continue
            p = os.path.join(DOWNLOAD_DIR, name)
            if _dl_is_active(p):
                continue
            try:
                if now - os.path.getmtime(p) <= max_age:
                    continue
                if os.path.isdir(p):
                    freed += _tree_size(p)
                    shutil.rmtree(p, ignore_errors=True)
                elif os.path.isfile(p):
                    freed += os.path.getsize(p)
                    os.remove(p)
            except OSError:
                pass
        if freed:
            print(f"[clean] freed {freed // 1048576}MB stale temp", flush=True)
    except Exception:
        pass


def _x_subs_run(message, url, user_id=None):
    _x_disk_guard()
    """Download a YouTube video and deliver it with burned Arabic subs."""
    chat_id = message.chat.id
    uid = user_id or (message.from_user.id if message.from_user else 0)
    cap = _x_subs_cap(uid)
    notice = None
    files = []
    out_path = None
    try:
        info = _yt_info(url)
        duration = (info or {}).get("duration") or 0
        title = (info or {}).get("title") or "فيديو"
        # Quran guard (نور, 2026-12-04): no burned translation of
        # Quran recitation either — zero-error rule, all cases.
        if _x_is_quran_text(title + " " + ((info or {}).get("uploader") or "")):
            bot.reply_to(message, "القرآن ما بترجموش، عشان ما يحصلش أي خطأ في النص.")
            return
        if duration and duration > cap:
            bot.reply_to(message, f"الترجمة متاحة للفيديوهات لحد {cap // 60} دقايق بس، عشان التوكن والوقت. "
                                  "ابعت فيديو أقصر أو قصّ منه جزء بأدوات الفيديو ✂️")
            return
        _x_clean_stale(600)
        notice = bot.reply_to(message, "🌐 بجهز الترجمة العربية... الخطوات: تنزيل الفيديو، الترجمة، الدمج. استنى شوية ⏳")
        # Speed (نور, 2026-12-04): captions fetch runs in parallel
        # with the video download instead of after it.
        _cap_box = {}
        def _fetch_caps():
            try:
                _cap_box["r"] = _x_subs_from_captions(url)
            except Exception:
                _cap_box["r"] = (None, None)
        _cap_th = threading.Thread(target=_fetch_caps, daemon=True)
        _cap_th.start()
        files = None
        _last_de = None
        _vid_m = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url or "")
        if _vid_m:
            _ck = f"subs2:{_vid_m.group(1)}"
            if _file_id_cache_entry(_ck, "video"):
                print(f"[subs] output cache hit {_ck}", flush=True)
                send_file(chat_id, "subs.mp4", "فيديو مترجم", url=_ck)
                return
        _cache_p = os.path.join(DOWNLOAD_DIR, f"cache_{_vid_m.group(1)}.mp4") if _vid_m else None
        if _cache_p and os.path.exists(_cache_p) and os.path.getsize(_cache_p) > 100000:
            print(f"[subs] source cache hit {_cache_p}", flush=True)
            files = [_cache_p]
        for _att in range(3):
            if files:
                break
            try:
                files, _t = _yt_download_chosen(url, "v")
                if _cache_p and files:
                    try:
                        shutil.copyfile(files[0], _cache_p)
                        _caches = sorted(
                            (os.path.join(DOWNLOAD_DIR, _n) for _n in os.listdir(DOWNLOAD_DIR)
                             if _n.startswith("cache_") and _n.endswith(".mp4")),
                            key=os.path.getmtime)
                        for _old in _caches[:-2]:
                            os.remove(_old)
                    except Exception:
                        pass
                break
            except Exception as _de:
                _last_de = _de
                globals()["_X_SUBS_LAST_ERROR"] = f"download att{_att + 1}: {str(_de)[:300]}"
                print(f"[subs] download attempt {_att + 1} failed: {str(_de)[:120]}", flush=True)
                _x_clean_stale(0)
                try:
                    from warp import rotate_warp as _rw
                    _rw()
                except Exception:
                    pass
                time.sleep(8)
        if not files:
            raise _last_de or RuntimeError("download failed")
        video = files[0]
        # Audio-level Quran check for neutrally-titled recitations:
        # classify a 30s clip IN PARALLEL with cue fetching; the
        # verdict gates the burn below (guard unchanged).
        _q_box = {}
        def _qcheck():
            try:
                import base64 as _b64mod
                _ff = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
                _clip = video + ".qcheck.ogg"
                subprocess.run([_ff, "-y", "-i", video, "-t", "30", "-vn",
                                "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "48k", _clip],
                               capture_output=True, timeout=120)
                if os.path.exists(_clip):
                    with open(_clip, "rb") as _f:
                        _b64 = _b64mod.b64encode(_f.read()).decode()
                    os.remove(_clip)
                    _cls = _x_gemini_call([
                        {"text": "هل هذا المقطع الصوتي تلاوة من القرآن الكريم؟ أجب بكلمة واحدة فقط: نعم أو لا"},
                        {"inline_data": {"mime_type": "audio/ogg", "data": _b64}},
                    ], timeout=60)
                    _q_box["quran"] = bool(_cls and "نعم" in _cls)
            except Exception as _qe:
                print(f"[subs] quran audio check failed: {str(_qe)[:100]}", flush=True)
        _q_th = threading.Thread(target=_qcheck, daemon=True)
        _q_th.start()
        if not duration:
            duration = _x_probe_duration(video)
        if duration > cap:
            bot.reply_to(message, f"الفيديو أطول من {cap // 60} دقايق، الترجمة متاحة لحد {cap // 60} دقايق بس.")
            return
        _cap_th.join(timeout=120)
        cues, lang = _cap_box.get("r") or (None, None)
        source = "captions"
        if cues and lang != "ar":
            cues = _x_translate_cues(cues)
            source = "captions+gemini-translate"
        if not cues:
            # Songs: LRCLIB synced lyrics beat a Gemini transcription
            # (captions 429-blocked; Gemini declines verbatim lyrics).
            _artist = (info or {}).get("uploader") or (info or {}).get("artist") or ""
            _track = re.sub(r"\s*\(.*?(official|video|audio|lyrics).*?\)", "", title, flags=re.I).strip()
            _lc = _x_lrclib_synced_cues(_track, _artist, duration)
            if not _lc:
                _segs = [s.strip(" ⌈⌋‖|[]()") for s in re.split(r"[|‖]", _track) if s.strip()]
                for _seg in reversed(_segs):
                    if len(_seg) >= 3:
                        _lc = _x_lrclib_synced_cues(_seg, "", duration)
                        if _lc:
                            break
            if _lc:
                cues = _x_translate_cues(_lc) or _lc
                source = "lrclib"
        if not cues:
            cues = _x_subs_from_gemini(url, duration)
            source = "gemini"
        if not cues:
            def _prog2(done, total):
                try:
                    bot.edit_message_text(
                        f"🌐 بترجم الصوت... ({done}/{total}) ⏳",
                        chat_id, notice.message_id)
                except Exception:
                    pass
            cues, _st = _x_subs_cues_from_audio(video, duration, progress=_prog2)
            source = "gemini-audio"
            if _st == "quran":
                bot.reply_to(message, "القرآن ما بترجموش، عشان ما يحصلش أي خطأ في النص.")
                return
            if _st == "arabic":
                bot.reply_to(message, "الفيديو عربي أصلاً، مش محتاج ترجمة 🌐")
                return
        if not cues:
            print(f"[subs] no cues: captions={bool(lang)} gemini_err={_X_GEMINI_LAST_ERROR[:160]}", flush=True)
            bot.reply_to(message, "معرفتش أطلع ترجمة للفيديو ده (مفيش كلام واضح أو الترجمة مش متاحة). "
                                  "جرب فيديو فيه كلام منطوق.")
            return
        _q_th.join(timeout=90)
        if _q_box.get("quran"):
            bot.reply_to(message, "القرآن ما بترجموش، عشان ما يحصلش أي خطأ في النص.")
            return
        cues = _x_tidy_cues(_x_align_cues(cues, video))
        srt_text = _x_cues_to_srt(cues)
        _vid_m2 = re.search(r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url or "")
        _subs_key = f"subs2:{_vid_m2.group(1)}" if _vid_m2 else None
        if duration and duration > 240:
            # Progressive parts (نور, 2026-12-04 23:43 EET: don't
            # make me wait the whole time): burn+send ~3-min
            # parts in order; part 1 lands far sooner.
            _n = int(duration // 180.0) + (1 if duration % 180.0 else 0)
            _part_len = duration / _n
            _sent_parts = 0
            for _pi in range(_n):
                _ps = _pi * _part_len
                _pd = min(_part_len, duration - _ps)
                _pcues = [(max(0.0, s - _ps), min(_pd, e - _ps), t)
                          for s, e, t in cues if e > _ps and s < _ps + _pd]
                _pout = _x_burn_subs(video, _x_cues_to_srt(_pcues),
                                     seg_start=_ps, seg_dur=_pd)
                if not _pout:
                    continue
                send_file(chat_id, _pout, f"{title} (مترجم) — جزء {_pi + 1}/{_n}")
                _sent_parts += 1
                try:
                    os.remove(_pout)
                except OSError:
                    pass
            if not _sent_parts:
                bot.reply_to(message, "حصلت مشكلة في دمج الترجمة على الفيديو. جرب تاني بعد شوية.")
                return
            print(f"[subs] ok parts={_sent_parts}/{_n} cues={len(cues)} dur={duration}", flush=True)
            return
        out_path = _x_burn_subs(video, srt_text)
        if not out_path:
            bot.reply_to(message, "حصلت مشكلة في دمج الترجمة على الفيديو. جرب تاني بعد شوية.")
            return
        print(f"[subs] ok source={source} cues={len(cues)} dur={duration}", flush=True)
        send_file(chat_id, out_path, title + " (مترجم)", url=_subs_key)
    except Exception as e:
        import traceback as _tb
        globals()["_X_SUBS_LAST_ERROR"] = _tb.format_exc()[-900:]
        print(f"[subs] failed: {e}", flush=True)
        try:
            bot.reply_to(message, "معرفتش أترجم الفيديو ده. اتأكد إن الرابط يوتيوب وشغال، وجرب تاني.")
        except Exception:
            pass
    finally:
        for p in (files or []) + ([out_path] if out_path else []):
            if os.path.basename(p or "").startswith("cache_"):
                continue
            try:
                os.remove(p)
            except OSError:
                pass
        if notice:
            try:
                bot.delete_message(chat_id, notice.message_id)
            except Exception:
                pass



def _x_subs_run_any(message, source_kind, source, title="", user_id=None):
    _x_disk_guard()
    _x_clean_stale(600)
    """Burned Arabic subs for ANY non-Arabic video (نور, 2026-12-04):
    any platform link or a video file sent to the bot. YouTube
    links keep the captions/LRCLIB fast path in _x_subs_run."""
    chat_id = message.chat.id
    uid = user_id or (message.from_user.id if message.from_user else 0)
    cap = _x_subs_cap(uid)
    notice = None
    files = []
    out_path = None
    try:
        if source_kind == "url" and ("youtube.com" in source or "youtu.be" in source):
            _x_subs_run(message, source, uid)
            return
        if _x_is_quran_text(title or ""):
            bot.reply_to(message, "القرآن ما بترجموش، عشان ما يحصلش أي خطأ في النص.")
            return
        notice = bot.reply_to(message, "🌐 بجهز الترجمة العربية... الخطوات: تنزيل الفيديو، الترجمة، الدمج. استنى شوية ⏳")
        if source_kind == "url":
            result = download_any(source, output_dir=DOWNLOAD_DIR)
            files = [f for f in result.files if _media_kind(f) == "video"]
            if not files:
                bot.reply_to(message, "الرابط ده مش فيديو، الترجمة للفيديوهات بس.")
                return
            video = files[0]
        else:
            file_id, ext, size = source
            if size and size > _x_getfile_limit():
                bot.reply_to(message, f"الفيديو أكبر من {_x_getfile_limit() // 1048576} ميجا وتيليجرام مش بيسمحلي أنزّله. ابعت رابطه بدل كده.")
                return
            finfo = bot.get_file(file_id)
            video = os.path.join(DOWNLOAD_DIR, f"subsrc_{file_id[:12]}{ext or '.mp4'}")
            _x_fetch_tg_file_to(finfo.file_path, video)
            files = [video]
        duration = _x_probe_duration(video) or 0
        if duration > cap:
            bot.reply_to(message, f"الترجمة متاحة للفيديوهات لحد {cap // 60} دقايق بس. قصّ منه جزء بأدوات الفيديو ✂️")
            return
        def _prog(done, total):
            try:
                bot.edit_message_text(
                    f"🌐 بترجم الصوت... ({done}/{total}) ⏳",
                    chat_id, notice.message_id)
            except Exception:
                pass
        _onset_box = {}
        _oth = threading.Thread(
            target=lambda: _onset_box.__setitem__("o", _x_compute_onsets(video)),
            daemon=True)
        _oth.start()
        cues, status = _x_subs_cues_from_audio(video, duration, progress=_prog)
        _oth.join(timeout=60)
        try:
            bot.edit_message_text("🌐 بدمج الترجمة على الفيديو... ⏳",
                                  chat_id, notice.message_id)
        except Exception:
            pass
        if status == "quran":
            bot.reply_to(message, "القرآن ما بترجموش، عشان ما يحصلش أي خطأ في النص.")
            return
        if status == "arabic":
            bot.reply_to(message, "الفيديو عربي أصلاً، مش محتاج ترجمة 🌐")
            return
        if not cues:
            bot.reply_to(message, "معرفتش أطلع ترجمة للفيديو ده (مفيش كلام واضح). جرب فيديو فيه كلام منطوق.")
            return
        cues = _x_tidy_cues(_x_align_cues(cues, video, onsets=_onset_box.get("o")))
        out_path = _x_burn_subs(video, _x_cues_to_srt(cues))
        if not out_path:
            bot.reply_to(message, "حصلت مشكلة في دمج الترجمة على الفيديو. جرب تاني بعد شوية.")
            return
        print(f"[subs-any] ok cues={len(cues)} dur={duration}", flush=True)
        send_file(chat_id, out_path, (title or "فيديو") + " (مترجم)")
    except Exception as e:
        import traceback as _tb
        globals()["_X_SUBS_LAST_ERROR"] = _tb.format_exc()[-900:]
        print(f"[subs-any] failed: {e}", flush=True)
        try:
            bot.reply_to(message, "معرفتش أترجم الفيديو ده. اتأكد إن الرابط شغال وجرب تاني.")
        except Exception:
            pass
    finally:
        for p in files + ([out_path] if out_path else []):
            try:
                os.remove(p)
            except OSError:
                pass
        if notice:
            try:
                bot.delete_message(chat_id, notice.message_id)
            except Exception:
                pass


def _x_is_subs_request(text):
    t = (text or "").strip().lower()
    return bool(URL_RE.search(t)) and (t.startswith(("ترجم", "ترجمة")) or " ترجم " in t)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("subs:"))
def _x_subs_callback(call):
    # نور (2026-12-05): subs feature removed — old buttons answer so.
    try:
        bot.answer_callback_query(call.id, "الميزة دي اتشالت.")
    except Exception:
        pass


# ========== Voice translator ==========
# نور (2026-12-04): reply "ترجم" to a voice note (group or private) and
# get its translation. Target language = the language of the request
# itself, unless the request names one ("ترجم للإنجليزي").

_X_LANGS = {
    "عربي": "العربية", "العربية": "العربية", "arabic": "Arabic",
    "انجليزي": "الإنجليزية", "إنجليزي": "الإنجليزية", "english": "English",
    "فرنساوي": "الفرنسية", "فرنسي": "الفرنسية", "french": "French",
    "الماني": "الألمانية", "ألماني": "الألمانية", "german": "German",
    "اسباني": "الإسبانية", "إسباني": "الإسبانية", "spanish": "Spanish",
    "تركي": "التركية", "turkish": "Turkish",
    "هندي": "الهندية", "hindi": "Hindi",
    "روسي": "الروسية", "russian": "Russian",
    "ايطالي": "الإيطالية", "إيطالي": "الإيطالية", "italian": "Italian",
    "برتغالي": "البرتغالية", "portuguese": "Portuguese",
    "ياباني": "اليابانية", "japanese": "Japanese",
    "كوري": "الكورية", "korean": "Korean",
    "صيني": "الصينية", "chinese": "Chinese",
}


def _x_translate_target(text):
    t = (text or "").lower()
    for key, name in _X_LANGS.items():
        if key in t:
            return name
    return "العربية" if re.search(r"[\u0600-\u06FF]", t) else "English"


def _x_is_translate_request(message):
    text = (message.text or "").strip()
    if URL_RE.search(text):
        return False
    if not re.match(r"(?i)^(ترجم|ترجمة|translate|traduce|traduis)\b", text):
        return False
    reply = getattr(message, "reply_to_message", None)
    if reply is None:
        return False
    if any(getattr(reply, a, None) is not None
           for a in ("voice", "audio", "video_note", "video")):
        return True
    # Audio/video sent as a document counts too (audit
    # 2026-12-05: _x_media_file already supports it).
    doc = getattr(reply, "document", None)
    if doc is not None:
        mime = getattr(doc, "mime_type", "") or ""
        return mime.startswith(("audio/", "video/"))
    return False


_X_QURAN_RE = re.compile(
    r"سورة|قرآن|قران|تلاوة|المصحف|تراويح|قيام الليل|"
    r"الفاتحة|البقرة|الكهف|يس\b|الملك|الرحمن|الواقعة|مريم|يوسف|الأنبياء|الحج|النور|"
    r"العفاسي|المعيقلي|عبد الباسط|الحصري|المنشاوي|الشريم|السديس|الغامدي|العجمي|الدوسري|"
    r"surah|quran|qur'an|tilawat|recitation|"
    r"yassine|yasin|al-?kahf|al-?mulk|al-?fatiha|baqarah|al-?rahman|waqi|"
    r"alafasy|al-afasy|mishari|maher al|abdul ?basit|husary|minshawi|shuraim|sudais|ghamdi|ajmi|dosari",
    re.I)


def _x_is_quran_text(text):
    """نور's zero-error Quran rule: one shared detector for every
    feature that could translate/transcribe/summarize recitation."""
    return bool(text and _X_QURAN_RE.search(text))


_X_QURAN_REFUSAL = ("القرآن ما بترجموش، عشان ما يحصلش أي خطأ في النص. "
                    "لو عايز تعرف السورة والقارئ رد بـ «اسم الاغنيه» 🎵")


@bot.message_handler(func=_x_is_translate_request)
def _x_translate_handler(message):
    if _gate_blocks(message):
        return
    reply = message.reply_to_message
    file_id, ext, size, _hints = _x_media_file(reply)
    if not file_id:
        return
    # Quran guard first (نور, 2026-12-04): refuse before any size
    # or download step, so the answer is the Quran refusal itself.
    _htext = " ".join(str((_hints or {}).get(k) or "") for k in
                      ("title", "performer", "caption", "file_name")).lower()
    if _x_is_quran_text(_htext):
        bot.reply_to(message, _X_QURAN_REFUSAL)
        return
    if size and size > _x_getfile_limit():
        bot.reply_to(message, f"الملف أكبر من {_x_getfile_limit() // 1048576} ميجا، تيليغرام مش بيخليني أنزله. ابعت مقطع أقصر.")
        return
    target = _x_translate_target(message.text or "")
    threading.Thread(target=_x_translate_run, args=(message, file_id, ext, target), daemon=True).start()


def _x_lrclib_lyrics(title, artist, dur=0):
    """Official lyrics from LRCLIB (free, no key). Duration-matched
    when possible so a remix/live version does not win by accident."""
    try:
        import requests as _rq
        _best = None
        for _params in ({"track_name": title, "artist_name": artist},
                        {"q": (title + " " + artist).strip()},
                        {"q": title}):
            _r = _rq.get("https://lrclib.net/api/search", params=_params, timeout=20)
            if _r.status_code != 200:
                continue
            for _it in _r.json() or []:
                _ly = (_it.get("plainLyrics") or "").strip()
                if len(_ly) < 100:
                    continue
                _d = _it.get("duration") or 0
                if dur and _d and abs(_d - dur) <= 25:
                    return _ly
                if _best is None:
                    _best = _ly
            if _best:
                break
        return _best
    except Exception as _e:
        print(f"[translate] lrclib failed: {str(_e)[:100]}", flush=True)
        return None


def _x_translate_run(message, file_id, ext, target):
    import base64
    chat_id = message.chat.id
    src = None
    notice = None
    try:
        notice = bot.reply_to(message, "🌐 بترجم... ⏳")
        file_info = bot.get_file(file_id)
        src = os.path.join(DOWNLOAD_DIR, f"tr_{secrets.token_hex(4)}{ext or '.ogg'}")
        _x_fetch_tg_file_to(file_info.file_path, src)
        dur = _x_probe_duration(src)
        clip = src
        if dur > 180:
            clip = src + ".clip.ogg"
            ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
            subprocess.run([ffmpeg, "-y", "-i", src, "-t", "180", "-vn",
                            "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "48k", clip],
                           capture_output=True, timeout=120)
        with open(clip, "rb") as f:
            b64 = base64.b64encode(f.read()).decode()
        # Real mime by extension (audit 2026-12-05: mp4/m4a
        # clips were mislabeled audio/mpeg to Gemini).
        _ext = os.path.splitext(clip)[1].lower()
        mime = {".ogg": "audio/ogg", ".opus": "audio/ogg",
                ".mp3": "audio/mpeg", ".m4a": "audio/mp4",
                ".mp4": "video/mp4", ".wav": "audio/wav",
                ".flac": "audio/flac", ".aac": "audio/aac",
                }.get(_ext, "audio/mpeg")
        # Quran guard (نور, 2026-12-04: "القرآن غير مسموح فيه الخطأ"):
        # never translate/transcribe Quran recitation. Detect via
        # attached metadata first, then a one-word Gemini classify
        # when no song matched.
        _fid0, _e0, _s0, _hints0 = _x_media_file(message.reply_to_message)
        _htext = " ".join(str((_hints0 or {}).get(k) or "") for k in
                          ("title", "performer", "caption", "file_name")).lower()
        _is_quran = _x_is_quran_text(_htext)
        _shz0 = None
        if not _is_quran:
            _shz0 = _x_shazam_recognize(src, 5)
            if not _shz0 and dur > 60:
                _shz0 = _x_shazam_recognize(src, max(dur / 2 - 10, 0))
            if _shz0 and _x_is_quran_text(_shz0[0] + " " + (_shz0[1] or "")):
                # Shazam catalogs recitations as tracks (Yassine
                # pt.2) — a match does NOT clear the Quran guard.
                _is_quran = True
            if not _shz0:
                _cls = None
                for _attempt in (0, 1):
                    _cls = _x_gemini_call([
                        {"text": "هل هذا المقطع الصوتي تلاوة من القرآن الكريم؟ أجب بكلمة واحدة فقط: نعم أو لا"},
                        {"inline_data": {"mime_type": mime, "data": b64}},
                    ], timeout=60)
                    if _cls:
                        break
                if not _cls:
                    # Fail closed (audit 2026-12-05: classify
                    # outage used to transcribe anyway — the
                    # Quran zero-error rule forbids guessing).
                    bot.reply_to(message, "مش قادر أتأكد من نوع المقطع دلوقتي، جرب بعد شوية.")
                    return
                _is_quran = "نعم" in _cls
        if _is_quran:
            bot.reply_to(message, _X_QURAN_REFUSAL)
            return
        # Lyrics-first path (نور, 2026-12-04: raw transcription AND
        # YouTube auto-captions both garbled the words). Source
        # order: LRCLIB official lyrics (free API, duration-matched)
        # -> captions corrected by Gemini against the known song ->
        # plain transcription.
        _orig_text = None
        _orig_source = "heard"
        _song_q = ""
        _s_title = _s_artist = ""
        try:
            _fid, _e2, _s2, _hints = _x_media_file(message.reply_to_message)
            _ht = (_hints or {}).get("title") or ""
            _hp = (_hints or {}).get("performer") or ""
            if _ht:
                _s_title, _s_artist = _ht, _hp
            _shz = _shz0
            if _shz:
                _s_title, _s_artist = _shz[0], _shz[1]
            _song_q = (_s_title + " " + _s_artist).strip()
            if _s_title:
                _orig_text = _x_lrclib_lyrics(_s_title, _s_artist, dur)
                if _orig_text:
                    _orig_source = "lrclib"
            if not _orig_text and _song_q:
                _draft = None
                for _q in (_song_q + " كلمات", _song_q + " lyrics", _song_q):
                    _res = _x_search_youtube(_q, limit=3)
                    for _r in _res[:3]:
                        _cues, _lang = _x_subs_from_captions(
                            f"https://www.youtube.com/watch?v={_r['id']}")
                        if _cues:
                            _lines = []
                            for _c in _cues:
                                _t = _c[2].strip()
                                if _t and (not _lines or _lines[-1] != _t):
                                    _lines.append(_t)
                            _joined = "\n".join(_lines)
                            if len(_joined) >= 150:
                                _draft = _joined
                                break
                    if _draft:
                        break
                if _draft:
                    _fixed = _x_gemini_call([{"text":
                        f"هذه مسودة كلمات أغنية «{_s_title}» للمغني «{_s_artist}» مأخوذة من ترجمة تلقائية وفيها أخطاء سماع. "
                        "اكتب الكلمات الرسمية الصحيحة للأغنية كما تعرفها، سطراً بسطر، بدون أي شرح أو مقدمة:\n\n"
                        + _draft[:4000]}])
                    if _fixed and len(_fixed) >= 100:
                        _orig_text = _fixed.strip()
                        _orig_source = "corrected"
        except Exception as _le:
            print(f"[translate] lyrics lookup failed: {str(_le)[:120]}", flush=True)
        out = None
        if _orig_text:
            out = _x_gemini_call([{"text":
                f"ترجم كلمات الأغنية التالية إلى {target} ترجمة دقيقة سطراً بسطر، "
                "حافظ على ترتيب الأسطر وعددها قدر الإمكان، ولا تضف شرحاً.\n"
                "رد بهذا الشكل بالضبط:\nالنص الأصلي: <الكلمات كما هي>\nالترجمة: <الترجمة>\n\n"
                + _orig_text[:6000]}])
            if out and "النص الأصلي:" not in out:
                out = f"النص الأصلي: {_orig_text}\nالترجمة: {out}"
        if not out:
            out = _x_gemini_call([
                {"text": f"استمع إلى هذا المقطع الصوتي. اكتب النص المنطوق كما هو بلغته الأصلية، ثم ترجمه إلى {target}. "
                         "اكتب كل لغة بحروفها فقط ولا تخلط حروفاً من لغات أخرى أبداً. "
                         "راعِ اللهجة (المصرية إن كانت) وصحّح الكلمات المشهورة إن عرفت الأغنية. "
                         "رد بهذا الشكل بالضبط:\nالنص الأصلي: <النص>\nالترجمة: <الترجمة>\n"
                         "إذا لم يوجد كلام منطوق اكتب: NO_SPEECH"},
                {"inline_data": {"mime_type": mime, "data": b64}},
            ])
        if not out or "NO_SPEECH" in out:
            bot.reply_to(message, "مفيش كلام واضح في المقطع ده أترجمه.")
            return
        orig = re.search(r"النص الأصلي:\s*(.+?)(?=\nالترجمة:|\Z)", out, re.S)
        trans = re.search(r"الترجمة:\s*(.+)", out, re.S)
        # Script cleanup: model glitches leak foreign-script tokens
        # (e.g. Hebrew "יום") into Arabic lyrics (2026-12-04).
        def _clean_scripts(_s):
            return re.sub(r"[\u0590-\u05ff\u0400-\u04ff\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]+", "", _s or "")
        if orig:
            orig = re.search(r"(.+)", _clean_scripts(orig.group(1)), re.S)
        if trans:
            trans = re.search(r"(.+)", _clean_scripts(trans.group(1)), re.S)
        if trans:
            _tr = trans.group(1).strip()
            # Label honesty (2026-12-04 battery: Arabic lyrics came
            # back translated to English but headed "العربية"):
            # name the language actually produced.
            _label = target
            _letters = [c for c in _tr if c.isalpha()]
            _ar_ratio = (sum(1 for c in _letters if "\u0600" <= c <= "\u06ff")
                         / len(_letters)) if _letters else 0
            if target == "العربية" and _ar_ratio < 0.3:
                _label = "الإنجليزية"
            elif target == "الإنجليزية" and _ar_ratio > 0.5:
                _label = "العربية"
            text = f"🌐 الترجمة ({_label}):\n{_tr}"
            if orig:
                # Source honesty: only LRCLIB lyrics are presented as
                # the official original; heard text is labelled as
                # heard, never as verified data.
                _oh = {"lrclib": "📝 النص الأصلي (رسمي):",
                       "corrected": "📝 النص الأصلي:",
                       "heard": "📝 النص كما سمعته:"}.get(_orig_source, "📝 النص الأصلي:")
                text += f"\n\n{_oh}\n{orig.group(1).strip()}"
        else:
            text = out
        bot.reply_to(message, text[:4000])
    except Exception as e:
        print(f"[translate] failed: {e}", flush=True)
        try:
            bot.reply_to(message, "معرفتش أترجم المقطع ده. جرب تاني.")
        except Exception:
            pass
    finally:
        for p in (src, (src + ".clip.ogg") if src else None):
            if p:
                try:
                    os.remove(p)
                except OSError:
                    pass
        if notice:
            try:
                bot.delete_message(chat_id, notice.message_id)
            except Exception:
                pass


def _x_media_file(message):
    """(file_id, ext, size, hints) for voice/audio/video/animation/document.

    hints carries metadata already attached to the media (audio title /
    performer / file name / caption): identification must use it —
    نور, 2026-12-04: the artist was written in the replied audio's
    title while the bot answered "غير متأكد"."""
    hints = {}
    cap = (getattr(message, "caption", "") or "").strip()
    if cap:
        hints["caption"] = cap.split("\n")[0][:120]
    for attr, ext in (("voice", ".ogg"), ("audio", ".mp3"), ("video_note", ".mp4"),
                      ("video", ".mp4"), ("animation", ".mp4")):
        media = getattr(message, attr, None)
        if media is not None and getattr(media, "file_id", None):
            if attr == "audio":
                # Real container by mime (audit 2026-12-05:
                # m4a audio was labeled .mp3 downstream).
                ext = {"audio/mp4": ".m4a", "audio/mpeg": ".mp3",
                       "audio/ogg": ".ogg", "audio/opus": ".opus",
                       "audio/wav": ".wav", "audio/x-wav": ".wav",
                       "audio/flac": ".flac", "audio/aac": ".aac",
                       }.get(getattr(media, "mime_type", "") or "",
                             ext)
            if getattr(media, "title", None):
                hints["title"] = str(media.title)[:120]
            if getattr(media, "performer", None):
                hints["performer"] = str(media.performer)[:80]
            if getattr(media, "file_name", None):
                hints["file_name"] = str(media.file_name)[:120]
            return media.file_id, ext, getattr(media, "file_size", None), hints
    doc = getattr(message, "document", None)
    if doc is not None and getattr(doc, "file_id", None):
        mime = getattr(doc, "mime_type", "") or ""
        if mime.startswith(("video/", "audio/")):
            ext = os.path.splitext(getattr(doc, "file_name", "") or "")[1] or ".mp4"
            if getattr(doc, "file_name", None):
                hints["file_name"] = str(doc.file_name)[:120]
            return doc.file_id, ext, getattr(doc, "file_size", None), hints
    return None, None, None, hints


_SHAZAM_HTTP = None


def _shazam_http():
    global _SHAZAM_HTTP
    if _SHAZAM_HTTP is None:
        import requests as _rq
        _SHAZAM_HTTP = _rq.Session()
    return _SHAZAM_HTTP


def _x_shazam_native(src):
    """Plain shazamio recognize() on the file (its own decode and
    segment choice) — the exact path a typical Shazam bot uses.
    Returns (title, artist, skew) or None."""
    try:
        from shazamio import Shazam as _Shazam
    except Exception:
        return None
    import asyncio as _aio
    _wav = src + ".native.wav"
    try:
        _ff = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
        subprocess.run([_ff, "-y", "-v", "error", "-i", src,
                        "-ar", "44100", "-ac", "2", _wav],
                       capture_output=True, timeout=60)
        if not os.path.exists(_wav):
            return None
    except Exception:
        return None

    async def _run():
        return await _Shazam().recognize(_wav)

    try:
        _r = _aio.run(_run())
    except Exception as e:
        print(f"[shazam] native failed: {str(e)[:120]}", flush=True)
        return None
    try:
        os.remove(_wav)
    except Exception:
        pass
    _t = (_r or {}).get("track") or {}
    if not _t.get("title"):
        return None
    _m = (_r.get("matches") or [{}])[0]
    _skew = abs(float(_m.get("timeskew") or 0)) + abs(float(_m.get("frequencyskew") or 0))
    return (_t.get("title"), _t.get("subtitle") or "", _skew)


def _x_shazam_recognize(src, offset=5, tempo=1.0, clip_len=30, pitch=False):
    """Shazam fingerprint match (نور, 2026-12-04). Returns
    (title, artist, skew) or None. Fast path: ffmpeg pipes raw
    16 kHz samples straight into the signature generator and a
    keep-alive POST asks Shazam — no temp files, no second
    decode, no fresh TLS handshake per call. Falls back to
    shazamio's recognize() if the fast path fails."""
    import array as _array
    import uuid as _uuid

    def _load():
        try:
            from shazamio import Shazam
            return Shazam
        except Exception:
            pass
        try:
            import sys as _sys
            target = os.path.join(DOWNLOAD_DIR, "pylibs")
            subprocess.run([_sys.executable, "-m", "pip", "install", "--quiet",
                            "--target", target, "shazamio"],
                           capture_output=True, timeout=300)
            if target not in _sys.path:
                _sys.path.insert(0, target)
            from shazamio import Shazam
            return Shazam
        except Exception as e:
            print(f"[shazam] unavailable: {str(e)[:150]}", flush=True)
            return None

    Shazam = _load()
    if Shazam is None:
        return None
    ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
    if tempo == 1.0:
        _af = []
    elif pitch == "pure":
        _af = ["-filter:a",
               f"asetrate=44100*{tempo},aresample=44100,atempo={1.0 / tempo:.5f}"]
    elif pitch:
        _af = ["-filter:a", f"asetrate=44100*{tempo},aresample=44100"]
    else:
        _af = ["-filter:a", f"atempo={tempo}"]

    def _samples(off):
        p = subprocess.run([ffmpeg, "-v", "error", "-ss", str(off),
                            "-t", str(clip_len), "-i", src, "-vn", *_af,
                            "-ac", "1", "-ar", "16000", "-f", "s16le", "-"],
                           capture_output=True, timeout=60)
        return p.stdout or b""

    def _parse(out):
        track = (out or {}).get("track") or {}
        title = (track.get("title") or "").strip()
        artist = (track.get("subtitle") or "").strip()
        if not title:
            return None
        _skew = 9.9
        try:
            _ms = (out or {}).get("matches") or []
            if _ms:
                _skew = (abs(float(_ms[0].get("timeskew") or 0.0))
                         + abs(float(_ms[0].get("freqskew") or 0.0)))
                if _skew == 0.0:
                    _skew = abs(float(_ms[0].get("timeskew") or 9.9))
        except Exception:
            pass
        print(f"[shazam] match: {title} — {artist} skew={_skew}", flush=True)
        return title, artist, _skew

    try:
        raw = _samples(offset)
        if offset and len(raw) < 32000:
            raw = _samples(0)
        if len(raw) < 32000:
            return None
        # Fast path: signature + keep-alive POST (mirrors
        # shazamio's own request; verified against shazamio
        # 2026-12-04: Recognizer.recognize_bytes -> Signature
        # with signature.uri/samples, Converter.data_search
        # payload, amp.shazam.com discovery v5 URL).
        try:
            import asyncio as _asyncio2
            import struct as _struct
            from shazamio_core import Recognizer as _Recognizer
            _pcm = raw[: len(raw) - (len(raw) % 2)]
            _wav_bytes = (
                b"RIFF" + _struct.pack("<I", 36 + len(_pcm)) + b"WAVEfmt "
                + _struct.pack("<IHHIIHH", 16, 1, 1, 16000, 32000, 2, 16)
                + b"data" + _struct.pack("<I", len(_pcm)) + _pcm)
            async def _mk_sig():
                return await _Recognizer().recognize_bytes(value=_wav_bytes)

            _sig = _asyncio2.run(_mk_sig())
            _url = ("https://amp.shazam.com/discovery/v5/en/US/iphone/-/tag/"
                    f"{str(_uuid.uuid4()).upper()}/{str(_uuid.uuid4()).upper()}"
                    "?sync=true&webv3=true&sampling=true&connected="
                    "&shazamapiversion=v3&sharehub=true"
                    "&hubv5minorversion=v5.1&hidelb=true&video=v3")
            _payload = {
                "timezone": _sig.timezone,
                "signature": {"uri": _sig.signature.uri,
                              "samplems": _sig.signature.samples},
                "timestamp": _sig.timestamp,
                "context": {},
                "geolocation": {},
            }
            _r = _shazam_http().post(
                _url, json=_payload, timeout=10,
                headers={"X-Shazam-Platform": "IPHONE",
                         "X-Shazam-AppVersion": "14.1.0",
                         "Accept": "*/*",
                         "Accept-Language": "en",
                         "Accept-Encoding": "gzip, deflate",
                         "User-Agent": "Shazam/1103 CFNetwork/1240.0.4 Darwin/20.6.0"})
            if _r.status_code == 200:
                _hit = _parse(_r.json())
                if _hit:
                    return _hit
                print("[shazam] no match (fast)", flush=True)
                return None
            print(f"[shazam] fast HTTP {_r.status_code}, fallback", flush=True)
        except Exception as e:
            print(f"[shazam] fast path failed: {str(e)[:150]}, fallback", flush=True)
        # Fallback: shazamio recognize() on a temp WAV.
        import asyncio as _asyncio
        clip = src + f".shz{int(offset)}t{tempo}p{int(pitch)}l{clip_len}.wav"
        try:
            with open(clip, "wb") as _f:
                _f.write(raw)
            _wav = clip + ".wav"
            subprocess.run([ffmpeg, "-y", "-f", "s16le", "-ar", "16000", "-ac", "1",
                            "-i", clip, _wav], capture_output=True, timeout=60, check=True)

            async def _go():
                shazam = Shazam()
                fn = getattr(shazam, "recognize", None) or getattr(shazam, "recognize_song")
                return await _asyncio.wait_for(fn(_wav), timeout=12)

            _hit = _parse(_asyncio.run(_go()))
            if _hit:
                return _hit
            print("[shazam] no match", flush=True)
            return None
        finally:
            for _p in (clip, clip + ".wav"):
                try:
                    os.remove(_p)
                except OSError:
                    pass
    except Exception as e:
        print(f"[shazam] failed: {str(e)[:200]}", flush=True)
        return None


_X_ID_AUDIO_CACHE = {}


def _x_id_send_audio(chat_id, user_id, query, kb=None):
    """After an identify hit, send the song as an MP3 audio file
    immediately (نور, 2026-12-04 — Shazam-bot behavior)."""
    files = []
    try:
        if not _gate_allowed(user_id):
            return False
        _cached = _X_ID_AUDIO_CACHE.get(query)
        if _cached:
            _fid, _cap, _ttl, _prf = _cached
            _ckw = {"reply_markup": kb}
            if _cap:
                _ckw["caption"] = _cap
            if _ttl:
                _ckw["title"] = _ttl
            if _prf:
                _ckw["performer"] = _prf
            _sent = bot.send_audio(chat_id, _fid, **_ckw)
            if kb is None:
                try:
                    _x_attach_media_actions(chat_id, _sent, "audio")
                except Exception:
                    pass
            return True
        results = _x_search_youtube(query, limit=3)
        if not results:
            return False
        url = f"https://www.youtube.com/watch?v={results[0]['id']}"
        info = None
        try:
            info = _yt_info(url)
        except Exception:
            info = None
        if not info:
            info = {"title": results[0].get("title"), "artist": "", "duration": None}
        files, _t = _yt_download_chosen(url, "a")
        if not files or not os.path.exists(files[0]):
            return False
        if os.path.getsize(files[0]) > _x_send_cap():
            return False
        kwargs = {"caption": _media_caption(info.get("title"), info.get("artist"), info.get("duration"))}
        if info.get("title"):
            kwargs["title"] = info["title"][:200]
        if info.get("artist"):
            kwargs["performer"] = info["artist"][:200]
        if kb is not None:
            kwargs["reply_markup"] = kb
        _sent = _x_send_media_file(chat_id, "audio", files[0], **kwargs)
        try:
            if getattr(_sent, "audio", None) is not None:
                _X_ID_AUDIO_CACHE[query] = (_sent.audio.file_id,
                                            kwargs.get("caption"),
                                            kwargs.get("title"),
                                            kwargs.get("performer"))
        except Exception:
            pass
        if kb is None:
            try:
                _x_attach_media_actions(chat_id, _sent, "audio")
            except Exception:
                pass
        return True
    except Exception as e:
        print(f"[identify] auto-audio failed: {str(e)[:150]}", flush=True)
        return False
    finally:
        for _p in files:
            try:
                if _p and os.path.exists(_p):
                    os.remove(_p)
            except OSError:
                pass


def _deliver_id_result(chat_id, user_id, result, query, has_song, notice_box=None):
    kb = None
    if query and "غير متأكد" not in result.split("الأغنية:")[0]:
        token = secrets.token_hex(4)
        _X_ID_PENDING[token] = query
        kb = telebot.types.InlineKeyboardMarkup()
        kb.row(_x_btn("🔎 كل النتائج", f"idf:all:{token}"))
        for alt in re.findall(r"بديل:\s*(.+)", result)[:2]:
            alt_q = alt.strip().replace("—", " ").replace("-", " ")
            atok = secrets.token_hex(4)
            _X_ID_PENDING[atok] = alt_q
            kb.row(_x_btn(f"📥 {alt.strip()[:40]}", f"idf:dl:{atok}"))
        kb.row(_x_btn("🏠 القائمة · Menu", "menu:back"))
    # نور (2026-12-04): never DISPLAY the heard-lyrics line —
    # it is often wrong; it stays internal evidence only.
    _display = re.sub(r"\nكلمات سمعتها:.*", "", result)
    if has_song and query:
        def _send_song():
            try:
                if not _x_id_send_audio(chat_id, user_id, query, kb=kb):
                    bot.send_message(chat_id, f"🎵 نتيجة التعرف:\n\n{_display[:1500]}",
                                     reply_markup=kb)
            finally:
                if notice_box is not None and notice_box[0] is not None:
                    try:
                        bot.delete_message(chat_id, notice_box[0].message_id)
                    except Exception:
                        pass
                    notice_box[0] = None

        threading.Thread(target=_send_song, daemon=True).start()
        return
    bot.send_message(chat_id, f"🎵 نتيجة التعرف:\n\n{_display[:1500]}", reply_markup=kb)


_X_ID_CACHE = {}
_X_ID_INFLIGHT = set()
_X_ID_LAST = {}


def _x_identify(chat_id, user_id, file_id, ext, hints=None):
    """Identify a song or Quran recitation in a media file via Gemini."""
    import base64

    src = None
    clips = []
    _notice_box = [None]

    def _send_notice():
        try:
            _notice_box[0] = bot.send_message(chat_id, "🎧 بسمع المقطع... ⏳")
        except Exception:
            pass

    try:
        threading.Thread(target=_send_notice, daemon=True).start()
        _uniq = None
        try:
            try:
                info = bot.get_file(file_id)
            except Exception:
                time.sleep(1)
                info = bot.get_file(file_id)
            _uniq = getattr(info, "file_unique_id", None)
            _too_big = (info.file_size or 0) > _x_getfile_limit()
        except Exception:
            # Bot API getFile itself rejects >20MB files (proven
            # 2026-12-04: 31MB Kahf audio died as a generic failure).
            _too_big = True
            info = None
        _key = (chat_id, _uniq or file_id)
        if _key in _X_ID_INFLIGHT:
            return
        if _uniq and _uniq in _X_ID_CACHE:
            _last = _X_ID_LAST.get(_key, 0)
            if time.time() - _last < 600:
                bot.send_message(chat_id, "بعتها لك من شوية فوق 🎵")
                return
            _X_ID_LAST[_key] = time.time()
            _cr, _cq, _cs = _X_ID_CACHE[_uniq]
            _deliver_id_result(chat_id, user_id, _cr, _cq, _cs, _notice_box)
            return
        _X_ID_INFLIGHT.add(_key)
        if _too_big:
            # Oversize media cannot be downloaded by the Bot API at
            # all; answer from the attached metadata when present.
            _t = (hints or {}).get("title") or ""
            _p = (hints or {}).get("performer") or ""
            if _t or _p:
                if "سورة" in _t or "surah" in _t.lower():
                    # Titles often carry "سورة الكهف - الشيخ مشاري العفاسي"
                    # while performer metadata says something generic.
                    _surah, _reciter = _t, _p
                    if " - " in _t:
                        _surah, _reciter = [x.strip() for x in _t.split(" - ", 1)]
                    _res = (f"النوع: قرآن\nالسورة: {_surah}\nالقارئ: {_reciter or 'غير متأكد'}\n"
                            "ملحوظة: الملف أكبر من حد تيليجرام للاستماع المباشر، "
                            "فالنتيجة من بيانات الملف المرفقة.")
                    _q = (_t + " " + _p).strip()
                else:
                    _res = (f"النوع: أغنية\nالأغنية: {_t}\nالمغني: {_p or 'غير متأكد'}\n"
                            "ملحوظة: الملف أكبر من حد تيليجرام للاستماع المباشر، "
                            "فالنتيجة من بيانات الملف المرفقة.")
                    _q = (_t + " " + _p).strip()
                _tok = secrets.token_hex(4)
                _X_ID_PENDING[_tok] = _q
                _kb = telebot.types.InlineKeyboardMarkup()
                _kb.row(_x_btn("📥 نزّلها", f"idf:dl:{_tok}"),
                        _x_btn("🔎 كل النتائج", f"idf:all:{_tok}"))
                _kb.row(_x_btn("🏠 القائمة · Menu", "menu:back"))
                bot.send_message(chat_id, f"🎵 نتيجة التعرف:\n\n{_res}", reply_markup=_kb)
            else:
                bot.send_message(chat_id, "المقطع كبير أوي (أكتر من 20MB) وتيليجرام مش بيسمحلي أسمعه. ابعت جزء أقصر منه.")
            return
        os.makedirs(DOWNLOAD_DIR, exist_ok=True)
        stamp = f"{int(time.time())}_{secrets.token_hex(3)}"
        src = os.path.join(DOWNLOAD_DIR, f"x_id_{stamp}{ext or '.ogg'}")
        _x_fetch_tg_file_to(info.file_path, src)
        # Two clips (start + middle) at higher quality: remixes and
        # edited versions mislead a single short low-bitrate clip
        # (نور, 2026-12-04: a modified "Teri Meri" was misidentified).
        ffmpeg = _FFMPEG_LOCATION or shutil.which("ffmpeg") or "ffmpeg"
        _dur_box = [0.0]

        def _probe_dur():
            try:
                probe = subprocess.run([ffmpeg, "-i", src], capture_output=True, timeout=30)
                dm = re.search(r"Duration: (\d+):(\d+):([\d.]+)", (probe.stderr or b"").decode("utf-8", "ignore"))
                if dm:
                    _dur_box[0] = int(dm.group(1)) * 3600 + int(dm.group(2)) * 60 + float(dm.group(3))
            except Exception:
                pass

        _probe_thread = threading.Thread(target=_probe_dur, daemon=True)
        _probe_thread.start()
        _parts_cache = [None]
        def _get_parts():
            # Built lazily: the Shazam fast path answers most
            # identifies without touching Gemini at all
            # (نور, 2026-12-04: wants Shazam-bot speed).
            if _parts_cache[0] is not None:
                return _parts_cache[0]
            starts = [0.0]
            if dur > 100:
                starts.append(max(dur / 2 - 10, 0.0))
            if dur > 200:
                starts.append(max(dur - 50, 0.0))
            parts = []
            for i, st in enumerate(starts):
                # Opus only accepts 8/12/16/24/48 kHz; 22050 made libopus
                # fail with "Invalid argument" on the server (proven by
                # /selftest/identify, 2026-12-04). 48 kHz + MP3 fallback.
                cpath = os.path.join(DOWNLOAD_DIR, f"x_id_{stamp}_{i}.ogg")
                clips.append(cpath)
                proc = subprocess.run(
                    [ffmpeg, "-y", "-ss", str(st), "-t", "45", "-i", src, "-vn",
                     "-ac", "1", "-ar", "48000", "-c:a", "libopus", "-b:a", "48k", cpath],
                    capture_output=True, timeout=120,
                )
                mime = "audio/ogg"
                if proc.returncode != 0 or not os.path.exists(cpath):
                    cpath = os.path.join(DOWNLOAD_DIR, f"x_id_{stamp}_{i}.mp3")
                    clips.append(cpath)
                    subprocess.run(
                        [ffmpeg, "-y", "-ss", str(st), "-t", "45", "-i", src, "-vn",
                         "-ac", "1", "-ar", "22050", "-c:a", "libmp3lame", "-b:a", "64k", cpath],
                        capture_output=True, timeout=120, check=True,
                    )
                    mime = "audio/mpeg"
                with open(cpath, "rb") as f:
                    parts.append({"inline_data": {"mime_type": mime,
                                                  "data": base64.b64encode(f.read()).decode()}})
            _hint_txt = ""
            if hints:
                _bits = []
                if hints.get("title"):
                    _bits.append(f"العنوان: {hints['title']}")
                if hints.get("performer"):
                    _bits.append(f"المؤدي: {hints['performer']}")
                if hints.get("file_name"):
                    _bits.append(f"اسم الملف: {hints['file_name']}")
                if hints.get("caption"):
                    _bits.append(f"الكابشن: {hints['caption']}")
                if _bits:
                    _hint_txt = ("بيانات مرفقة بالمقطع (تحقق منها بالاستماع واستخدمها إن تطابقت مع الصوت، "
                                 "فهي غالباً اسم الأغنية والمغني): " + "، ".join(_bits) + "\n")
            parts.append({"text": "استمع إلى المقطع الصوتي (قد يكون مقاطع من نفس العمل) وحدّد ما هو بدقة. "
                                  "انتبه: قد يكون العمل نسخة معدّلة (ريمكس، مسرّعة، مبطّأة، كوفر، أو مقطع من أغنية) — "
                                  "في هذه الحالة اذكر الأغنية الأصلية ومغنيها الأصلي واذكر أنها نسخة معدّلة. "
                                  "حدّد لغة الغناء واللحن قبل الاسم، ولا تخمّن اسماً من لغة مختلفة عن لغة الغناء "
                                  "إذا كانت الموسيقى إلكترونية أو بدون غناء (فونك، ريمكس، إديت كورة): صِف النوع والإيقاع والأصوات المميزة، "
                                  "واذكر أقرب تراك معروف يطابق ما تسمعه (مثل أعمال Kordhell وDVRST وInterworld وغيرها من الفونك المشهور) "
                                  "مع بديلين محتملين، والثقة متوسطة كحد أقصى بدون كلمات.\n"
                                  + _hint_txt +
                                  "رد بالعربية بهذا الشكل بالضبط:\n"
                                  "النوع: أغنية أو قرآن أو كلام\n"
                                  "إذا كان أغنية:\nالأغنية: <اسم الأغنية الأصلية>\nالمغني: <المغني الأصلي>\n"
                                  "كلمات سمعتها: <سطر واحد من كلمات الغناء كما سمعته>\n"
                                  "الثقة: عالية أو متوسطة أو منخفضة\nملحوظة: <أصلية أو نسخة معدّلة>\n"
                                  "بديل: <أغنية أخرى محتملة — المغني> (حتى سطرين، فقط إذا لم تكن الثقة عالية)\n"
                                  "إذا كان قرآناً:\nالسورة: <الاسم>\nالآيات: <النطاق إن أمكن>\nالقارئ: <الاسم إن كان واضحاً وإلا: غير متأكد>\n"
                                  "إذا كان كلاماً آخر اكتب سطراً واحداً يلخصه.\n"
                                  "إذا لم تستطع التعرف اكتب: غير متأكد، ولا تخمّن اسماً."})
            _parts_cache[0] = parts
            return parts

        # Shazam first (exact fingerprint, free, no tokens); Gemini
        # covers what Shazam cannot: Quran, remixes, speech.
        # Accuracy guard (نور, 2026-12-04: Shazam returned a wrong
        # song with "عالية" for a remix): fingerprint several offsets;
        # agreement across segments is trusted, a lone match is
        # cross-checked against Gemini's lyric-anchored answer and
        # both candidates are shown when they disagree.
        result = None
        # Shazam-grade plan (نور, 2026-12-04: a slowed phonk edit
        # matched a wrong "ULTRA SLOWED" catalog entry with عالية
        # because three tempo variants of the SAME window agreed
        # with each other). Distinct windows first; speed/pitch
        # corrections when windows disagree, miss, or the match
        # itself looks like a slowed/sped catalog upload — a
        # correction match that differs from the natural match is
        # the likelier original (edits are shifted; slowed uploads
        # of other tracks share samples and steal fingerprints).
        def _norm(_s):
            return re.sub(r"[^0-9a-z\u0600-\u06ff]+", "", (_s or "").lower())

        def _same_song(_a, _b):
            _na, _nb = _norm(_a), _norm(_b)
            return bool(_na and _nb and (_na == _nb or _na in _nb or _nb in _na))

        _hint_title = (hints or {}).get("title") or ""

        def _fmt_result(_title, _artist, _conf, _extra=""):
            # Quran typing (2026-12-04 battery: Shazam catalogs
            # recitations as tracks, so سورة يس came back "أغنية").
            _hay = (_title + " " + (_artist or "") + " " + _hint_title).lower()
            _quran = _x_is_quran_text(_hay)
            if _quran:
                _surah = _hint_title or _title
                if " - " in _surah:
                    _surah = _surah.split(" - ", 1)[0].strip()
                return (f"النوع: قرآن\nالسورة: {_surah}\nالقارئ: {_artist or 'غير متأكد'}\n"
                        f"الثقة: {_conf}" + (f"\n{_extra}" if _extra else ""))
            return (f"النوع: أغنية\nالأغنية: {_title}\nالمغني: {_artist or 'غير متأكد'}\n"
                    f"الثقة: {_conf}" + (f"\n{_extra}" if _extra else ""))

        def _top_of(_lst):
            _t, _n = None, 0
            for _x in _lst:
                _c = sum(1 for _y in _lst if _same_song(_y[0], _x[0]))
                if _c > _n:
                    _t, _n = _x, _c
            return _t, _n

        def _shz_many(_jobs):
            # Parallel fingerprints (نور, 2026-12-04: wants Shazam
            # speed): each job is (offset, tempo, clip_len, pitch).
            from concurrent.futures import ThreadPoolExecutor as _TPE
            def _one(_j):
                _o, _t, _l, _p = _j
                _r = _x_shazam_recognize(src, _o, _t, clip_len=_l, pitch=_p)
                if not _r:
                    return None
                return (_o, _l, _r[0], _r[1], _r[2],
                        _r[3] if len(_r) > 3 else 0.0,
                        _r[4] if len(_r) > 4 else 0.0,
                        _t, str(_p))
            with _TPE(max_workers=3) as _ex:
                return [r for r in _ex.map(_one, _jobs) if r]

        # Window scan (نور, 2026-12-04): montagem/funk edits
        # share sample loops early and diverge later, so a
        # single early window matches look-alike tracks. Scan
        # 10s windows across the file plus one whole-file
        # signature; the correct track locks on with the
        # lowest combined skew (Shazam: wrong answers carry
        # larger skew). Every candidate is logged for tuning.
        _probe_thread.join(timeout=10)
        dur = _dur_box[0]
        _offs = [0.0]
        if dur > 14:
            _o = 4.0
            while _o <= dur - 8 and len(_offs) < 10:
                _offs.append(round(_o, 1))
                _o += 4.0
        _jobs = [(_o, 1.0, 10, False) for _o in _offs]
        if dur > 20:
            _jobs.append((0.0, 1.0, int(min(dur, 60)), False))
        _scan = []
        from concurrent.futures import ThreadPoolExecutor as _TPE2, as_completed
        with _TPE2(max_workers=4) as _ex:
            _futs = {_ex.submit(_x_shazam_recognize, src, _o, _t, _l, _p): (_o, _l)
                     for (_o, _t, _l, _p) in _jobs}
            for _f in as_completed(_futs):
                try:
                    _r = _f.result()
                except Exception:
                    _r = None
                if _r:
                    _scan.append((_futs[_f][0], _futs[_f][1], _r[0], _r[1], _r[2]))
        for _s in sorted(_scan):
            print(f"[idscan] off={_s[0]} len={_s[1]} skew={_s[4]:.4f} "
                  f"{_s[2]} — {_s[3]}", flush=True)
        globals()["_X_ID_LAST_SCAN"] = [
            {"off": _s[0], "len": _s[1], "title": _s[2],
             "artist": _s[3], "skew": round(_s[4], 4),
             "tskew": round(_s[5], 4) if len(_s) > 5 else None,
             "fskew": round(_s[6], 4) if len(_s) > 6 else None,
             "factor": _s[7] if len(_s) > 7 else 1.0,
             "mode": _s[8] if len(_s) > 8 else "False"}
            for _s in sorted(_scan)]
        _groups = []
        for _s in _scan:
            for _g in _groups:
                if _same_song(_s[2], _g[0][2]):
                    _g.append(_s)
                    break
            else:
                _groups.append([_s])
        _groups.sort(key=lambda _g: min(_x[4] for _x in _g))
        _nat = [(_s[2], _s[3], _s[4]) for _s in _scan]
        if _groups:
            _best = min(_groups[0], key=lambda _x: _x[4])
            _nat_top = (_best[2], _best[3], _best[4])
            _nat_n = 2 if (_best[4] < 0.02 or len(_groups[0]) >= 2) else 1
        else:
            _nat_top, _nat_n = None, 0
        _corr = []
        if not _nat_top or _nat_top[2] > 0.015:
            # Weak lock: slowed-funk edits share loops across
            # tracks, so a single window's skew cannot separate
            # them (prime: three tracks locked at skew <=0.0004
            # at different factors). Strategy: coarse factor
            # grid at one offset, refine the top-3 songs, then
            # verify each across several offsets — the true
            # source locks everywhere at one factor; look-alikes
            # lock only where the shared loop repeats.
            _mid = max(0.0, dur / 2 - 6)
            _jobs = [(_mid, _f, 12, True) for _f in (0.96, 1.04, 0.92, 1.08, 0.85, 1.18)]
            _jobs += [(_mid, _f, 12, False) for _f in (0.92, 1.08)]
            _jobs += [(_mid, _f, 12, "pure") for _f in (0.944, 1.059)]
            _corr = _shz_many(_jobs)
            _native = None
            try:
                _native = _x_shazam_native(src)
            except Exception:
                _native = None
            if _native:
                _corr.append((0.0, 10, _native[0], _native[1],
                              _native[2], 0.0, 0.0, 1.0, "shazamio"))
            def _pad(_s):
                _s = tuple(_s)
                return _s + (0.0, 0.0, 1.0, "False")[len(_s) - 5:] if len(_s) < 9 else _s

            _pool = [_pad(_s) for _s in list(_scan) + list(_corr)]
            _cands = {}
            for _s in _pool:
                _k = _s[2].lower()
                if _k not in _cands or _s[4] < _cands[_k][4]:
                    _cands[_k] = _s
            _top3 = sorted(_cands.values(), key=lambda _x: _x[4])[:3]
            _rjobs = []
            for _s in _top3:
                _mode = True if _s[8] == "True" else ("pure" if _s[8] == "pure" else False)
                if _s[8] == "shazamio":
                    continue
                for _d in (-0.02, -0.01, 0.01, 0.02):
                    _rjobs.append((_mid, round(_s[7] + _d, 4), 12, _mode))
            _corr = _corr + _shz_many(_rjobs)
            _pool = [_pad(_s) for _s in list(_scan) + list(_corr)]
            _cands = {}
            for _s in _pool:
                _k = _s[2].lower()
                if _k not in _cands or _s[4] < _cands[_k][4]:
                    _cands[_k] = _s
            _top3 = sorted(_cands.values(), key=lambda _x: _x[4])[:3]
            _voffs = [0.0, max(0.0, dur / 3 - 4), max(0.0, 2 * dur / 3 - 4)]
            _vjobs = []
            for _s in _top3:
                _mode = True if _s[8] == "True" else ("pure" if _s[8] == "pure" else False)
                if _s[8] == "shazamio":
                    continue
                for _vo in _voffs:
                    if abs(_vo - _mid) > 2:
                        _vjobs.append((_vo, _s[7], 12, _mode))
            _corr = _corr + _shz_many(_vjobs)
            _pool = [_pad(_s) for _s in list(_scan) + list(_corr)]
            _scores = {}
            for _s in _pool:
                _k = _s[2].lower()
                _sc = _scores.setdefault(_k, {"locks": 0, "skews": [], "best": _s})
                if _s[4] < 0.01:
                    _sc["locks"] += 1
                    _sc["skews"].append(_s[4])
                if _s[4] < _sc["best"][4]:
                    _sc["best"] = _s
            def _rank(_item):
                _k, _sc = _item
                _mean = (sum(_sc["skews"]) / len(_sc["skews"])) if _sc["skews"] else 9.9
                return (-_sc["locks"], _mean, _sc["best"][4])

            _ranked = sorted(_scores.items(), key=_rank)
            _winner = _ranked[0][1]["best"] if _ranked else None
            if _native and _native[2] <= 0.05:
                _nk = _native[0].lower()
                if _nk in _scores and _scores[_nk]["locks"] >= 2:
                    _winner = _scores[_nk]["best"]
            if _winner is not None:
                _wk = _winner[2].lower()
                _nat_top = (_winner[2], _winner[3], _winner[4])
                _nat_n = 2 if _scores[_wk]["locks"] >= 2 else 1
                _order = [_k for _k, _sc in _ranked]
                if _wk in _order:
                    _order.remove(_wk)
                _order.insert(0, _wk)
                _scan = _pool
                _groups = []
                for _k in _order:
                    _g = [_s for _s in _pool if _s[2].lower() == _k]
                    if _g:
                        _groups.append(_g)
                globals()["_X_ID_LAST_SCAN"] = [
                    {"off": _s[0], "len": _s[1], "title": _s[2],
                     "artist": _s[3], "skew": round(_s[4], 4),
                     "tskew": round(_s[5], 4) if len(_s) > 5 else None,
                     "fskew": round(_s[6], 4) if len(_s) > 6 else None,
                     "factor": _s[7] if len(_s) > 7 else 1.0,
                     "mode": _s[8] if len(_s) > 8 else "False"}
                    for _s in sorted(_scan)]
        _corr_top, _corr_n = None, 0
        if _corr:
            _cb = min(_corr, key=lambda _x: _x[4])
            _corr_top = (_cb[2], _cb[3], _cb[4])
            _corr_n = sum(1 for _x in _corr if _same_song(_x[2], _cb[2]))

        # Arbitration: segment agreement or a locked-on skew
        # earns عالية; disagreement shows the runner-up as بديل
        # (نور can hear both — phonk samples collide).
        _top, _top_n = _nat_top, _nat_n
        if _nat_top and (_nat_n >= 2 or _same_song(_nat_top[0], _hint_title)
                         or _nat_top[2] <= 0.05):
            result = _fmt_result(_nat_top[0], _nat_top[1], "عالية")
            _top_n = 2
            if len(_groups) >= 2:
                _alt = min(_groups[1], key=lambda _x: _x[4])
                result += f"\nبديل: {_alt[2]} — {_alt[3]}"
        elif _nat_top and len(_groups) >= 2:
            _alt = min(_groups[1], key=lambda _x: _x[4])
            result = _fmt_result(_nat_top[0], _nat_top[1], "متوسطة",
                                 f"بديل: {_alt[2]} — {_alt[3]}")
        elif _nat_top:
            _g = _x_gemini_call(_get_parts(), timeout=120)
            _gs = re.search(r"الأغنية:\s*(.+)", _g or "")
            _ga = re.search(r"المغني:\s*(.+)", _g or "")
            _gc = re.search(r"الثقة:\s*(.+)", _g or "")
            _gl = re.search(r"كلمات سمعتها:\s*(.+)", _g or "")
            if _gs and _same_song(_gs.group(1), _nat_top[0]):
                result = _fmt_result(_nat_top[0], _nat_top[1], "عالية")
                _top_n = 2
            elif _gs and _gc and "عالية" in _gc.group(1) and _gl:
                result = (f"النوع: أغنية\nالأغنية: {_gs.group(1).strip()}\n"
                          f"المغني: {(_ga.group(1).strip() if _ga else 'غير متأكد')}\n"
                          f"كلمات سمعتها: {_gl.group(1).strip()}\n"
                          "الثقة: متوسطة\n"
                          f"بديل: {_nat_top[0]} — {_nat_top[1]}")
            elif _g and "غير متأكد" not in (_g or "").split("الأغنية:")[0] and _gs:
                result = _g
            else:
                result = _fmt_result(_nat_top[0], _nat_top[1], "متوسطة",
                                     "ملحوظة: نتيجة شازام من مقطع واحد")
        elif _corr_top:
            result = _fmt_result(_corr_top[0], _corr_top[1], "متوسطة",
                                 "ملحوظة: نسخة معدّلة السرعة/النغمة — دي الأصلية الأقرب")
            _top = _corr_top
        if not result:
            result = _x_gemini_call(_get_parts(), timeout=120)
        if not result:
            bot.send_message(chat_id, "معرفتش أتعرف على المقطع. جرب مقطع أوضح أو أطول شوية.")
            return
        # Confidence honesty (نور, 2026-12-04: data must be 100%
        # right): "عالية" needs evidence — multi-clip Shazam
        # agreement, a metadata match, or heard lyrics anchoring a
        # Gemini answer. Anything else is downgraded to متوسطة.
        if "الثقة: عالية" in result:
            _lyr = re.search(r"كلمات سمعتها:\s*(.+)", result)
            _anchored = bool(_lyr and len(_lyr.group(1).split()) >= 3)
            _trusted = _top_n >= 2 or (_top and _same_song(_top[0], _hint_title))
            if not _anchored and not _trusted:
                result = result.replace("الثقة: عالية", "الثقة: متوسطة")
        query = ""
        song = re.search(r"الأغنية:\s*(.+)", result)
        artist = re.search(r"المغني:\s*(.+)", result)
        surah = re.search(r"السورة:\s*(.+)", result)
        reciter = re.search(r"القارئ:\s*(.+)", result)
        if song:
            query = (song.group(1).strip() + " " + (artist.group(1).strip() if artist else "")).strip()
        elif surah:
            rec = reciter.group(1).strip() if reciter else ""
            if "غير متأكد" in rec:
                rec = ""
            query = ("سورة " + surah.group(1).strip() + " " + rec).strip()
        # Metadata fallback: attached title/performer beats a shrug.
        if hints and song:
            _art = artist.group(1).strip() if artist else ""
            if (not _art or "غير متأكد" in _art) and hints.get("performer"):
                query = (song.group(1).strip() + " " + hints["performer"]).strip()
        if not query and hints and (hints.get("title") or hints.get("performer")):
            query = ((hints.get("title") or "") + " " + (hints.get("performer") or "")).strip()
        if _uniq:
            _X_ID_CACHE[_uniq] = (result, query, bool(song))
        _X_ID_LAST[(chat_id, _uniq or file_id)] = time.time()
        _deliver_id_result(chat_id, user_id, result, query, bool(song), _notice_box)
    except Exception as e:
        import traceback as _tb
        globals()["_X_ID_LAST_ERROR"] = _tb.format_exc()[-600:]
        print(f"[identify] failed: {e}", flush=True)
        bot.send_message(chat_id, "معرفتش أتعرف على المقطع. جرب تاني.")
    finally:
        _X_ID_INFLIGHT.discard((chat_id, locals().get("_uniq") or file_id))
        for p in [src] + clips:
            if p and os.path.exists(p):
                try:
                    os.remove(p)
                except OSError:
                    pass
        if _notice_box[0] is not None:
            try:
                bot.delete_message(chat_id, _notice_box[0].message_id)
            except Exception:
                pass


def _x_identify_async(chat_id, user_id, file_id, ext, hints=None):
    threading.Thread(target=_x_identify, args=(chat_id, user_id, file_id, ext, hints), daemon=True).start()


@bot.message_handler(content_types=["voice", "audio", "video_note"])
def _x_media_voice_hint(message):
    if getattr(message.chat, "type", "") != "private":
        return
    if _gate_blocks(message):
        return
    bot.reply_to(message, "وصل المقطع 🎧 رد عليه بـ «ترجم» لو عايز ترجمته.")


@bot.message_handler(content_types=["video", "animation", "document"])
def _x_media_video(message):
    if getattr(message.chat, "type", "") != "private":
        return
    if _gate_blocks(message):
        return
    file_id, ext, _size, _hints = _x_media_file(message)
    if not file_id:
        return
    kb = telebot.types.InlineKeyboardMarkup()
    kb.row(_x_btn("✂️ أدوات الفيديو", "menu:tools"))
    bot.reply_to(message, "🎬 وصل الفيديو. عايز تعمل ايه؟", reply_markup=kb)


def _x_is_identify_request(message):
    if getattr(message, "reply_to_message", None) is None:
        return False
    t = (message.text or "").strip().strip("؟?!۔.").strip()
    t = " ".join(t.split())
    if t in ("اي دي", "اي الأغنية دي", "اي الاغنيه دي", "اي الأغنيه دي",
             "اي السورة دي", "اي السوره دي", "تعرف", "ايه دي", "ايه الأغنية دي",
             "اسم الاغنيه", "اسم الأغنية", "اسم الاغنيه ايه", "اسم الأغنية ايه",
             "ايه اسم الاغنيه", "ايه اسم الأغنية", "الاغنيه دي اسمها ايه",
             "الأغنية دي اسمها ايه", "اغنيه ايه دي", "دي اغنيه ايه",
             "اسمها ايه", "ايه الاغنيه دي", "what song is this", "song name"):
        return True
    # نور's own phrasings (2026-12-04): "ايه الاغنيه دي" / "اسم الاغنيه"
    # as replies must trigger identify, not "ابعت لينك صحيح".
    return ("اسم الاغنيه" in t or "اسم الأغنية" in t
            or "ايه الاغنيه" in t or "ايه الأغنية" in t)


def _x_identify_reply(message):
    if _gate_blocks(message):
        return
    file_id, ext, _size, _hints = _x_media_file(message.reply_to_message)
    if not file_id:
        bot.reply_to(message, "رد على فويس أو فيديو فيه صوت.")
        return
    _x_identify_async(message.chat.id, message.from_user.id, file_id, ext, _hints)


@bot.callback_query_handler(func=lambda call: (call.data or "").startswith("idf:"))
def _x_identify_callback(call):
    # نور (2026-12-04): identify feature removed — old buttons
    # answer so (engine dormant for a from-scratch rebuild).
    try:
        bot.answer_callback_query(call.id, "الميزة دي اتشالت.", show_alert=True)
    except Exception:
        pass


# --- Download reactions (نور 2026-12-05): 👀 on the link message
# while a large/long download runs, ⚡ on delivery, 👎 on failure
# (only when 👀 was shown). Guarded: reaction API failures never
# break downloads; groups/channels fail silently without rights.
_X_REACT = {}
_X_REACT_LOCK = threading.Lock()
# نور 2026-12-10: reactions only for long jobs (videos over
# ~5 min) — short videos must never wait on or carry reaction
# 👀 fires only when a job is still running after 25s,
# and the final ⚡/👎 is set only when 👀 was shown.
# نور 2026-12-11: the gate is the VIDEO's length (>5 min),
# not job time — a 59s video took 4 min on a slow route and
# still got ⚡. Once duration is known ≤300s, reactions are
# suppressed entirely (timer cancelled, 👀 cleared).
_X_REACT_DELAY = 25.0
_X_REACT_MIN_DURATION = 300
_X_URL_MSG = {}
# Keys whose message actually carried 👀. The final ⚡/👎 may
# only replace a shown 👀 (نور 2026-12-11/12: a 10s Short got
# 👀 because duration was still unknown when the 25s timer
# fired — unknown duration must mean NO reaction, ever).
_X_REACT_EYES = set()


def _x_react_register_url(message, url):
    try:
        _X_URL_MSG[url] = (message.chat.id, message.message_id)
    except Exception:
        pass


def _x_react_note_duration_key(key, seconds):
    try:
        seconds = int(seconds or 0)
    except Exception:
        return
    if seconds <= 0:
        return
    clear = False
    show = False
    with _X_REACT_LOCK:
        st = _X_REACT.get(key)
        if st is None:
            return
        st["duration"] = seconds
        if seconds <= _X_REACT_MIN_DURATION:
            st["short"] = True
            timer = st.get("timer")
            if timer is not None:
                timer.cancel()
            clear = st["eyes"]
            st["eyes"] = False
            _X_REACT_EYES.discard(key)
        elif not st["eyes"] and st["count"] > 0 \
                and not st["delivered"] and not st["neutral"] \
                and time.monotonic() - st.get("started", 0) \
                >= _X_REACT_DELAY:
            # Duration arrived late but the job is already past
            # the delay: show 👀 now (long video, still running).
            st["eyes"] = True
            _X_REACT_EYES.add(key)
            show = True
    if clear:
        _x_react_set(key[0], key[1], None)
    elif show:
        _x_react_set(key[0], key[1], "👀")


def _x_react_note_duration_url(url, seconds):
    key = _X_URL_MSG.get(url)
    if key:
        _x_react_note_duration_key(key, seconds)


try:
    _set_duration_cb(_x_react_note_duration_url)
except Exception:
    pass


def _x_react_set(chat_id, message_id, emoji):
    try:
        from telebot.types import ReactionTypeEmoji
        bot.set_message_reaction(
            chat_id, message_id,
            reaction=[ReactionTypeEmoji(emoji)] if emoji else [])
        return True
    except Exception:
        return False


def _x_react_begin(message, delay=None):
    try:
        key = (message.chat.id, message.message_id)
    except Exception:
        return
    with _X_REACT_LOCK:
        st = _X_REACT.get(key)
        if st is None:
            st = {"count": 0, "eyes": False, "delivered": False,
                  "neutral": False, "timer": None,
                  "started": time.monotonic(), "duration": None}
            _X_REACT[key] = st
        st["count"] += 1
        if st["count"] == 1:
            def _fire():
                with _X_REACT_LOCK:
                    cur = _X_REACT.get(key)
                    if not cur or cur["count"] <= 0 \
                            or cur["delivered"] or cur["neutral"] \
                            or cur.get("short"):
                        return
                    # 👀 ONLY for a video KNOWN to be >5 min.
                    # Unknown duration (probe still running) =
                    # no reaction; note_duration shows 👀 later
                    # if the video turns out long.
                    if not (cur.get("duration")
                            and cur["duration"]
                            > _X_REACT_MIN_DURATION):
                        return
                    cur["eyes"] = True
                    _X_REACT_EYES.add(key)
                _x_react_set(key[0], key[1], "👀")

            timer = threading.Timer(
                _X_REACT_DELAY if delay is None else delay, _fire)
            timer.daemon = True
            timer.start()
            st["timer"] = timer


def _x_react_delivered(message):
    try:
        key = (message.chat.id, message.message_id)
    except Exception:
        return
    with _X_REACT_LOCK:
        st = _X_REACT.get(key)
        if st is not None:
            st["delivered"] = True


def _x_react_neutral(message):
    """Download paused for user choice (format card): clear 👀
    without a success/failure mark."""
    try:
        key = (message.chat.id, message.message_id)
    except Exception:
        return
    with _X_REACT_LOCK:
        st = _X_REACT.get(key)
        if st is not None:
            st["neutral"] = True


def _x_react_pending(message):
    """Work continues in the background (Instagram retry ladder):
    keep 👀 and defer the ⚡/👎 verdict to the ladder. نور
    2026-12-10: his message carried 👎 while the ladder was
    still working and then delivered the video."""
    try:
        key = (message.chat.id, message.message_id)
    except Exception:
        return
    with _X_REACT_LOCK:
        st = _X_REACT.get(key)
        if st is not None:
            st["pending"] = True


def _x_react_end(message):
    try:
        key = (message.chat.id, message.message_id)
    except Exception:
        return
    with _X_REACT_LOCK:
        st = _X_REACT.get(key)
        if st is None:
            return
        st["count"] -= 1
        if st["count"] > 0:
            return
        _X_REACT.pop(key, None)
        timer = st.get("timer")
        delivered = st["delivered"]
        eyes = st["eyes"]
        neutral = st["neutral"]
        pending = st.get("pending")
        short = st.get("short")
    if timer is not None:
        timer.cancel()
    if short:
        with _X_REACT_LOCK:
            _was_eyes = key in _X_REACT_EYES
            _X_REACT_EYES.discard(key)
        if _was_eyes or eyes:
            _x_react_set(key[0], key[1], None)
    elif delivered and eyes:
        with _X_REACT_LOCK:
            _X_REACT_EYES.discard(key)
        _x_react_set(key[0], key[1], "⚡")
    elif pending and eyes:
        # Ladder keeps the shown 👀; its verdict replaces it
        # via _x_react_verdict. No 👀 shown = no reaction.
        _x_react_set(key[0], key[1], "👀")
    elif eyes and neutral:
        with _X_REACT_LOCK:
            _X_REACT_EYES.discard(key)
        _x_react_set(key[0], key[1], None)
    elif eyes:
        with _X_REACT_LOCK:
            _X_REACT_EYES.discard(key)
        _x_react_set(key[0], key[1], "👎")


def _x_react_verdict(chat_id, message_id, emoji):
    """Final ⚡/👎 from background work (IG retry ladder):
    only when 👀 was actually shown on that message."""
    key = (chat_id, message_id)
    with _X_REACT_LOCK:
        if key not in _X_REACT_EYES:
            return
        _X_REACT_EYES.discard(key)
    _x_react_set(chat_id, message_id, emoji)


@bot.message_handler(func=lambda message: True)
def download_handler(message):
    _x_react_begin(message)
    try:
        _download_handler_inner(message)
    finally:
        _x_react_end(message)


def _download_handler_inner(message):
    # Inline-result messages (via_bot) are not download requests.
    if getattr(message, "via_bot", None) is not None:
        return
    if _gate_blocks(message):
        return
    _x_track_user(message.from_user.id)
    text = message.text or ""
    _urls_found = _x_extract_urls(text)
    match = _urls_found[0] if _urls_found else None
    # Menu state (نور, 2026-12-04): a tapped button may be waiting for
    # this message (publish-to-channel or summarize) instead of download.
    _mode = _x_state_get(message.from_user.id) if message.from_user else None
    if _mode in ("post", "summary", "schedule"):
        _x_state_clear(message.from_user.id)
        if _mode == "schedule":
            if match:
                _x_schedule_create(message, text)
            else:
                _x_state_set(message.from_user.id, "schedule")
                bot.reply_to(message, "🕐 ابعت الرابط + وقت النشر 👇")
            return
        if _mode == "post":
            if match:
                _x_post(message)
            else:
                _x_state_set(message.from_user.id, "post")
                bot.reply_to(message, "📤 ابعت رابط الفيديو اللي عايز تنشره 👇")
            return
        if match and ("youtube.com" in match or "youtu.be" in match):
            _x_summary_handler(message)
        else:
            _x_state_set(message.from_user.id, "summary")
            bot.reply_to(message, "📝 ابعت رابط يوتيوب 👇")
        return
    if not match:
        bot.reply_to(message, "ابعت لينك صحيح.")
        return
    url = match
    _x_react_register_url(message, url)

    # WitAnime (نور, 2026-12-06): season/movie downloads.
    if "witanime." in url:
        if _wa_handle(message, url):
            return
    _all_urls = URL_RE.findall(text)
    if len(_all_urls) > 1:
        _limit = _x_bulk_limit(message.from_user.id)
        if _limit > 1:
            _take = _all_urls[:_limit]
            _extra_note = (
                f" (والباقي {len(_all_urls) - len(_take)} اتجاهل)"
                if len(_all_urls) > len(_take) else "")
            bot.reply_to(message, f"📦 تحميل جماعي: هحمل {len(_take)} روابط دلوقتي...{_extra_note}")
            for _extra in _take[1:]:
                import copy as _copy
                _m = _copy.copy(message)
                _m.text = _extra
                threading.Thread(target=download_handler, args=(_m,), daemon=True).start()
        else:
            bot.reply_to(message, "🔒 التحميل الجماعي مقفول — ادعُ 3 أصحاب من «🎁 ادعُ أصحابك» في القائمة ويتفتح.\nهحمل أول رابط دلوقتي 👇")

    # YouTube Music links fail with 403 even with cookies; the same video
    # works on regular YouTube, so rewrite the host before downloading.
    was_music_host = "music.youtube.com" in url
    if "music.youtube.com" in url:
        url = url.replace("music.youtube.com", "www.youtube.com", 1)

    # Speed pass (2026-12-05): file_id cache pre-check BEFORE any
    # download work. The cache used to be consulted inside send_file
    # — after the file had already been re-downloaded — so repeat
    # links paid the full download for nothing. A hit now delivers
    # in ~1s with zero download.
    _cache_hit = _file_id_cache_entry(url)
    if _cache_hit:
        try:
            _cmsg = _send_by_file_id(
                message.chat.id, _cache_hit["kind"],
                _cache_hit["file_id"], _cache_hit.get("title", ""))
            print(f"[fileid] pre-check cache hit url={url}", flush=True)
            _x_react_delivered(message)
            try:
                _x_attach_media_actions(
                    message.chat.id, _cmsg, _cache_hit["kind"], None, url)
            except Exception:
                pass
            _health_record(_site_key(url), True, 0.0)
            return
        except Exception as _ce:
            if "wrong file identifier" in str(_ce).lower():
                print(f"[fileid] stale entry dropped url={url}",
                      flush=True)
                _file_id_cache_drop(url)
            # Any other error: fall through to a normal download.

    _reuse_notice = getattr(message, "_x_reuse_notice_id", None)
    if _reuse_notice:
        from types import SimpleNamespace as _NS
        notice = _NS(message_id=_reuse_notice, chat=message.chat)
    else:
        notice = bot.reply_to(message, "بحمل الفيديو... استنى شوية ⏳")
    # Format-choice card for songs/music on any YouTube domain: the card
    # replaces the status message above. The check uses the fast 2-client
    # fetch and the notice is already visible, so nothing feels stuck.
    if "youtube.com" in url or "youtu.be" in url:
        if _show_youtube_card(message, url, was_music_host, notice):
            _x_react_neutral(message)
            return
    # Threads/Kwai/Likee/Snapchat: dedicated resolvers (yt-dlp lacks
    # Threads/Kwai/Likee extractors; Snapchat's is flaky). Snapchat
    # and Likee fall through to the universal chain if the resolver
    # finds nothing; Threads/Kwai have no chain to fall back to.
    _plat_fn = None
    _plat_name = ""
    if "threads.net" in url or "threads.com" in url:
        _plat_fn, _plat_name = _x_threads_media, "threads"
    elif any(h in url for h in ("kwai.com", "kwai-video.com", "s.kw.ai", "k.kwai.com", "snackvideo.com", "kuaishou.com")):
        _plat_fn, _plat_name = _x_kwai_media, "kwai"
    elif "likee.video" in url or "l.likee.video" in url:
        _plat_fn, _plat_name = _x_likee_media, "likee"
    elif "snapchat.com" in url or "t.snapchat.com" in url:
        _plat_fn, _plat_name = _x_snapchat_media, "snapchat"
    if _plat_fn is not None:
        try:
            def _queued_note():
                try:
                    bot.edit_message_text(
                        "فيه ضغط دلوقتي، دورك قريب ⏳",
                        message.chat.id, notice.message_id)
                except Exception:
                    pass
            files, _title = _JOBMGR.submit(
                f"url:{url}", message.from_user.id, False,
                lambda: _plat_fn(url), on_queued=_queued_note)
        except Exception as _e:
            print(f"[{_plat_name}] failed: {_e}", flush=True)
            files = []
        if files:
            _deliver_dl_files(message, files, url, _title or None)
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
            return
        if _plat_name in ("threads", "kwai"):
            bot.reply_to(message, "معرفتش أحمل الرابط ده. اتأكد إنه منشور عام وشغال.")
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
            return
        # snapchat/likee: resolver empty -> universal chain below.
    # File hosts + direct file links (expansion 2026-12-05):
    # dedicated resolvers with admission/disk guards. A deliberate
    # USERMSG refusal (oversize, private link) is shown as-is; a
    # direct-extension guess that fails falls through to the
    # universal yt-dlp chain (generic extractor = "any link").
    _fh_kind = _x_filehost_kind(url)
    if _fh_kind or _x_looks_like_direct_file(url):
        _t_fh0 = time.monotonic()
        try:
            def _fh_queued():
                try:
                    bot.edit_message_text(
                        "فيه ضغط دلوقتي، دورك قريب ⏳",
                        message.chat.id, notice.message_id)
                except Exception:
                    pass
            _fh_files, _fh_title = _JOBMGR.submit(
                f"url:{url}", message.from_user.id, False,
                lambda: _x_filehost_media(url), on_queued=_fh_queued)
            _t_fh_dl = time.monotonic()
        except Exception as _fh_e:
            print(f"[filehost] failed: {url} -> {_fh_e}", flush=True)
            _fh_files = []
            if str(_fh_e).startswith("USERMSG:"):
                bot.reply_to(message, str(_fh_e)[len("USERMSG:"):].strip())
                try:
                    bot.delete_message(message.chat.id, notice.message_id)
                except Exception:
                    pass
                _health_record(_site_key(url), False, 0.0, str(_fh_e)[:80])
                return
            if _fh_kind:
                bot.reply_to(
                    message,
                    "معرفتش أحمل الملف ده. اتأكد إن الرابط عام وشغال.")
                try:
                    bot.delete_message(message.chat.id, notice.message_id)
                except Exception:
                    pass
                _health_record(_site_key(url), False, 0.0, str(_fh_e)[:80])
                return
            # direct-extension guess failed: universal chain below.
        if _fh_files:
            _deliver_dl_files(message, _fh_files, url,
                              _fh_title or None, limit=10)
            # Send-phase split (نور 2026-12-05: the 447MB
            # Pixeldrain delivery had no send/total line).
            print(f"[timing] filehost download="
                  f"{_t_fh_dl - _t_fh0:.1f}s send="
                  f"{time.monotonic() - _t_fh_dl:.1f}s total="
                  f"{time.monotonic() - _t_fh0:.1f}s url={url}",
                  flush=True)
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
            _health_record(_site_key(url), True,
                           time.monotonic() - _t_fh0)
            return
    _t0 = time.monotonic()  # timing: split download vs send (2026-11-28)
    is_youtube = "youtube.com" in url or "youtu.be" in url
    is_instagram = "instagram.com" in url
    # Cookie sets to try in order. YouTube tries both of its sets.
    # Instagram: use its own session cookies if configured, otherwise
    # fall back to the same cookie file the old working version passed
    # for every download (harmless - those cookies are for youtube.com
    # and are never sent to instagram.com).
    if is_youtube:
        cookie_files = [_p for _p in (_COOKIES_PATH, _COOKIES_PATH_2) if _p]
    elif is_instagram:
        cookie_files = [_p for _p in (_IG_COOKIES_PATH, _COOKIES_PATH) if _p]
    else:
        cookie_files = []
    if not cookie_files:
        cookie_files = [None]
    filename = None
    info = None
    cookie_dead = False
    _downloaded = []
    _job_box = {}

    def _produce():
        """The actual download (runs inside the job manager):
        returns (files, info) — every file the download produced.
        Runs in a PRIVATE output dir (audit 2026-12-05: collecting
        via a shared-dir snapshot diff cross-grabbed parallel
        jobs' files — bulk sends duplicated videos and one job's
        cleanup deleted another's file mid-send)."""
        _job_dir = os.path.join(
            DOWNLOAD_DIR,
            f"job-{int(time.time() * 1000) % 100000000}-"
            f"{secrets.token_hex(3)}")
        os.makedirs(_job_dir, exist_ok=True)
        _dl_register_active(_job_dir)
        _job_box["dir"] = _job_dir
        _fn = None
        _info = None
        # Speed pass (2026-12-05): the card probe already extracted
        # this video (≤60s, card declined) — download from that
        # extraction directly instead of probing again. Failure
        # falls through to cookiefree + the normal loop unchanged.
        # F11 (2026-12-05): Twitter photos fetch in parallel with
        # the video download (was +3.2s sequential after it).
        _tw_thread = None
        if "twitter.com" in url or "x.com" in url:
            def _tw_job():
                try:
                    _download_twitter_photos(url, _job_dir)
                except Exception:
                    pass
            _tw_thread = threading.Thread(target=_tw_job, daemon=True)
            _tw_thread.start()
        if is_youtube:
            _pre = _yt_info_cached(url)
            if _pre is not None:
                try:
                    _fn, _info = _download_with_ytdlp(
                        url, None, pre_info=_pre,
                        output_dir=_job_dir)
                except Exception as _pf_e:
                    print(f"[download] pre-info attempt failed: "
                          f"{str(_pf_e)[:120]}", flush=True)
                    _fn = None
                    _x_clean_job_dir(_job_dir)
        if not _fn and is_youtube and _YT_COOKIEFREE:
            try:
                _cf_files = download_youtube_cookiefree(url, output_dir=_job_dir, pre_info=_yt_info_cached(url))
                if _cf_files:
                    _fn = _cf_files[0]
                    _info = {"title": os.path.splitext(os.path.basename(_fn))[0]}
            except Exception as _cf_e:
                print(f"[download] cookiefree YouTube failed: {url} -> {_cf_e}", flush=True)
        if not _fn:
            for _idx, _cookie in enumerate(cookie_files):
                try:
                    _fn, _info = _download_with_ytdlp(
                        url, _cookie, output_dir=_job_dir)
                    break
                except Exception as e:
                    if is_youtube and _idx < len(cookie_files) - 1:
                        _x_clean_job_dir(_job_dir)
                        continue
                    raise
        if not _fn or not os.path.exists(_fn):
            raise RuntimeError("no file was produced")
        if _tw_thread is not None:
            _tw_thread.join(timeout=20)
        _files = _job_media_files(_job_dir)
        if _fn not in _files:
            _files = [_fn] + _files
        return _files, _info

    try:
        def _queued_note():
            try:
                bot.edit_message_text(
                    "فيه ضغط دلوقتي، دورك قريب ⏳",
                    message.chat.id, notice.message_id)
            except Exception:
                pass
        _downloaded, info = _JOBMGR.submit(
            f"url:{url}", message.from_user.id, False, _produce,
            on_queued=_queued_note)
        filename = _downloaded[0] if _downloaded else None
        if not filename or not os.path.exists(filename):
            if is_instagram:
                _x_ig_fail_or_retry(message, url)
            else:
                bot.reply_to(message, "معرفتش أحمل الفيديو. جرب لينك تاني.")
            return
        print(f"[timing] download took {time.monotonic() - _t0:.1f}s url={url}", flush=True)
        _sent = 0
        _send_lock = threading.Lock()

        def _send_one(_p):
            nonlocal _sent
            try:
                _st = time.monotonic()
                _psz = 0
                try:
                    _psz = os.path.getsize(_p)
                except OSError:
                    pass
                # file_id cache only for a single-file download (a photo
                # post / carousel must keep sending every file).
                _pm = {}
                try:
                    _pm = _yt_probe_meta(url) or {}
                except Exception:
                    _pm = {}
                send_file(message.chat.id, _p, (info or {}).get("title", "") or _pm.get("title", ""),
                          url if len(_downloaded) == 1 else None,
                          duration=(info or {}).get("duration") or _pm.get("duration") or 0,
                          meta_hint={"width": (info or {}).get("width") or (_yt_info_cached(url) or {}).get("width") or _pm.get("width"),
                                     "height": (info or {}).get("height") or (_yt_info_cached(url) or {}).get("height") or _pm.get("height"),
                                     "duration": (info or {}).get("duration") or (_yt_info_cached(url) or {}).get("duration") or _pm.get("duration"),
                                     "thumb_url": (info or {}).get("thumbnail") or (_yt_info_cached(url) or {}).get("thumbnail") or _pm.get("thumbnail"),
                                     "thumb_file": (info or {}).get("thumb_file"),
                                     "mt_file": (info or {}).get("mt_file"),
                                     "mt_thumb": (info or {}).get("mt_thumb")})
                # Count BEFORE logging: send_file renames the file
                # (title filename), so a getsize(_p) here raised
                # and a delivered video counted as unsent —
                # posting a false retry notice + duplicate send
                # (نور 2026-12-10, twice).
                with _send_lock:
                    _sent += 1
                print(f"[timing] send {os.path.basename(_p)} ({_psz // 1024}KB) took {time.monotonic() - _st:.1f}s", flush=True)
            except Exception as _se:
                # Never silent (نور 2026-12-12 OK.ru stall had
                # zero log lines to diagnose from).
                print(f"[send] FAILED {os.path.basename(_p)}: "
                      f"{str(_se)[:160]}", flush=True)

        # Multi-file posts send in parallel (نور 2026-12-10 speed
        # pass): the send lane already allows 8 in flight, so a
        # carousel no longer queues file after file.
        _send_threads = [
            threading.Thread(target=_send_one, args=(_p,), daemon=True)
            for _p in _downloaded[:10]]
        for _t in _send_threads:
            _t.start()
        for _t in _send_threads:
            _t.join()
        if _sent:
            # The file itself is the confirmation: no "تم ✅" reply.
            if is_instagram:
                _x_ig_mark_delivered(message.chat.id, url)
            _x_react_delivered(message)
            print(f"[timing] total {time.monotonic() - _t0:.1f}s sent={_sent} url={url}", flush=True)
            _health_record(_site_key(url), True, time.monotonic() - _t0)
            _note = _x_fh_note_pop(url)
            if _note:
                try:
                    bot.reply_to(message, _note)
                except Exception:
                    pass
        else:
            if is_instagram:
                _x_ig_fail_or_retry(message, url)
            else:
                bot.reply_to(message, "معرفتش أحمل الفيديو. جرب لينك تاني.")
            return
    except Exception as e:
        # Log the real error so the logs show what actually failed.
        print(f"[download] failed: {url} -> {e}", flush=True)
        print(f"[timing] failed after {time.monotonic() - _t0:.1f}s url={url}", flush=True)
        # Deliberate user-facing refusal (oversize file, private
        # link...): show the specific reason, skip generic fallbacks.
        if str(e).startswith("USERMSG:"):
            _health_record(_site_key(url), False, time.monotonic() - _t0,
                           str(e)[:80])
            bot.reply_to(message, str(e)[len("USERMSG:"):].strip())
            return
        # cobalt fallback removed 2026-11-28: every community instance
        # is dead and each attempt burned up to 30s, so a YouTube
        # failure waited minutes for nothing. Fail fast instead.
        if is_youtube:
            cookie_dead = _is_cookie_failure(e)
        else:
            # Twitter photo-only posts: yt-dlp raises "no video" because
            # the tweet has no video at all — but the wallpapers are
            # still there. Try them first (fast); gallery-dl's Twitter
            # path is slow and unreliable, so it stays as the last
            # resort below.
            if "twitter.com" in url or "x.com" in url:
                _tw_photos = _download_twitter_photos(
                    url, _job_box.get("dir") or DOWNLOAD_DIR)
                if _tw_photos:
                    _downloaded = list(_tw_photos)  # finally-block cleanup
                    for _p in _tw_photos:
                        try:
                            send_file(message.chat.id, _p, "", None)
                        except Exception:
                            continue
                    _health_record("twitter", True, time.monotonic() - _t0)
                    return
            # Direct-file fallback (expansion 2026-12-05): yt-dlp's
            # generic extractor failed, but the URL may still be a
            # plain file (no extension in the path). Probe once;
            # fetch only when it really looks like a file.
            try:
                _pf, _pt, _pn, _pc, _pr = _x_probe_url(url)
                if _pt > 0 and "text/html" not in (_pc or ""):
                    _df_files, _df_title = _x_filehost_media(url)
                    if _df_files:
                        _deliver_dl_files(message, _df_files, url,
                                          _df_title or None)
                        _health_record(_site_key(url), True,
                                       time.monotonic() - _t0)
                        return
            except Exception as _df_e:
                print(f"[filehost] direct fallback failed: {_df_e}",
                      flush=True)
            # Second tool: gallery-dl often succeeds where yt-dlp fails
            # (different extraction). Skip for Instagram (needs login).
            if not is_instagram:
                gdl = _download_with_gallery_dl(url)
                if gdl:
                    filename, title = gdl
                    try:
                        send_file(message.chat.id, filename, title, url)
                        return
                    except Exception:
                        bot.reply_to(message, "معرفتش أحمل الفيديو ده، جرب لينك تاني.")
                        return
        # F14 (2026-12-05): the direct/Shorts path gets the same
        # Invidious streaming-merge fallback the card path has —
        # a bot-checked Short used to dead-end after minutes of
        # client cycling.
        if is_youtube:
            try:
                _vm = re.search(
                    r"(?:v=|youtu\.be/|shorts/)([A-Za-z0-9_-]{6,})", url)
                _fb = (_x_yt_fallback_download(_vm.group(1), 0)
                       if _vm else None)
                if _fb and os.path.exists(_fb):
                    _downloaded = [_fb]
                    send_file(message.chat.id, _fb, "", url)
                    _health_record("youtube", True,
                                   time.monotonic() - _t0)
                    return
            except Exception as _fb_e:
                print(f"[download] yt fallback failed: {_fb_e}",
                      flush=True)
        if is_youtube and cookie_dead:
            _notify_admin("⚠️ تنبيه: تحميل اليوتيوب فشل على FadeHost (يوتيوب حاجب آي بي السيرفر).")
        _health_record(_site_key(url), False, time.monotonic() - _t0, str(e)[:80])
        _health_maybe_alert(_site_key(url), str(e))
        # Instagram failures are intermittent (2026-12-04) and
        # transient flakes used to dead-end here (2026-12-05
        # reel Ddo6QgMNsTE): ALWAYS queue the full
        # 15/30/60/120/240s WARP-rotating ladder; the final
        # failure message comes only after it exhausts.
        if is_instagram:
            _x_ig_fail_or_retry(message, url,
                                disk=_x_is_disk_full_error(e))
        elif _x_is_disk_full_error(e) and \
                _x_disk_retry_later(message, url):
            bot.reply_to(
                message,
                "مساحة السيرفر ممتلئة مؤقتًا ⏳ بنضّف دلوقتي "
                "وبعيد المحاولة تلقائيًا، وببعتلك الملف أول "
                "ما ينجح.")
        elif _x_is_disk_full_error(e):
            bot.reply_to(
                message,
                "مساحة السيرفر ممتلئة مؤقتًا. جرب بعد شوية.")
        else:
            bot.reply_to(message, "معرفتش أحمل الفيديو ده، جرب لينك تاني.")
    finally:
        # Delete the "downloading..." status message on every exit path
        # (success, failure, early return): the file itself, or the
        # error message, is the confirmation. Applies to every direct
        # download (Instagram, TikTok, Facebook, YouTube fallback).
        if notice is not None:
            try:
                bot.delete_message(message.chat.id, notice.message_id)
            except Exception:
                pass
        # Remove every file this download produced (and any partial
        # file), not the whole folder, so a simultaneous download is
        # never wiped.
        _to_remove = list(_downloaded)
        if filename and filename not in _to_remove:
            _to_remove.append(filename)
        if filename:
            _to_remove.append(filename + ".part")
        for _p in _to_remove:
            if _p and os.path.exists(_p):
                try:
                    os.remove(_p)
                except OSError:
                    pass
        # The job's private output dir: originals are removed by
        # the job manager's last linker; drop the empty dir here
        # (a non-empty dir means another waiter still holds
        # hardlinks — its handler removes the dir instead).
        _jd = _job_box.get("dir")
        if _jd:
            _dl_unregister_active(_jd)
            try:
                os.rmdir(_jd)
            except OSError:
                # Another waiter may not have linked yet; the
                # originals are hardlinked by every waiter at
                # submit-return, so a delayed rmtree is safe.
                def _jd_cleanup(_d=_jd):
                    time.sleep(120)
                    shutil.rmtree(_d, ignore_errors=True)
                threading.Thread(target=_jd_cleanup,
                                 daemon=True).start()


# --- Inline mode (additive, 2026-12-04) ---------------------------------
# Users type @Dmanager_app + a link in ANY chat. If that URL was
# downloaded before, its cached file_id is offered and the media is
# sent inline instantly. Otherwise an article with a deep-link button
# opens the bot, which downloads it (and caches the file_id, so the
# next inline use of the same link is instant). Picking the article
# also DMs the media when the user has started the bot before.
_INLINE_PENDING_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)), "inline_pending.json"
)
_inline_pending = {}


def _inline_load_pending():
    global _inline_pending
    try:
        with open(_INLINE_PENDING_PATH, encoding="utf-8") as _f:
            _data = json.load(_f)
        if isinstance(_data, dict):
            _inline_pending = {k: v for k, v in _data.items() if isinstance(v, str)}
    except Exception:
        _inline_pending = {}
    return _inline_pending


def _inline_save_pending():
    try:
        while len(_inline_pending) > 500:
            _inline_pending.pop(next(iter(_inline_pending)))
        with open(_INLINE_PENDING_PATH, "w", encoding="utf-8") as _f:
            json.dump(_inline_pending, _f)
    except Exception:
        pass


def _inline_token(url):
    import hashlib

    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def _inline_fake_message(chat_id, from_user, url, message_id,
                         reuse_notice=False):
    from types import SimpleNamespace

    fake = SimpleNamespace(
        text=url,
        chat=SimpleNamespace(id=chat_id),
        from_user=from_user,
        message_id=message_id,
        content_type="text",
    )
    if reuse_notice:
        # message_id is the bot's own DM progress notice:
        # the download handler reuses it as its status
        # message instead of sending a second one (audit
        # 2026-12-05: duplicate notices, one orphaned).
        fake._x_reuse_notice_id = message_id
    return fake


def _inline_start_download(message, token):
    _inline_load_pending()
    url = _inline_pending.get(token)
    if not url:
        bot.reply_to(message, "الرابط ده قديم. ابعته تاني هنا وأنا أحملهولك.")
        return
    fake = _inline_fake_message(message.chat.id, message.from_user, url, message.message_id)
    download_handler(fake)


@bot.inline_handler(func=lambda q: True)
def _inline_query(q):
    try:
        _inline_load_pending()
        # Gate (audit 2026-12-05): inline cached media + AI were
        # usable without joining @oh0on. Non-members get only
        # the gate article pointing into the bot.
        if not _gate_allowed(getattr(getattr(q, "from_user", None),
                                     "id", None)):
            _gkb = telebot.types.InlineKeyboardMarkup()
            _gkb.add(telebot.types.InlineKeyboardButton(
                "📥 افتح البوت واشترك", url="https://t.me/Dmanager_app?start=inline"))
            bot.answer_inline_query(
                q.id,
                [telebot.types.InlineQueryResultArticle(
                    id="gate",
                    title="🔒 اشترك في القناة الأول",
                    description="افتح البوت واشترك عشان التحميل يشتغل",
                    input_message_content=telebot.types.InputTextMessageContent(
                        "📥 بوت تحميل الكل — اشترك في القناة من البوت الأول: https://t.me/Dmanager_app"
                    ),
                    reply_markup=_gkb,
                )],
                cache_time=5,
                switch_pm_text="افتح البوت واشترك",
                switch_pm_parameter="inline",
            )
            return
        match = URL_RE.search(q.query or "")
        if not match:
            query_text = (q.query or "").strip()
            results = []
            if len(query_text) >= 3:
                # Inline AI: picking this article asks Gemini and the
                # answer replaces the placeholder in place. The inline
                # keyboard is REQUIRED: Telegram only sends
                # inline_message_id in chosen_inline_result when the
                # message carries a keyboard (proven 2026-12-04).
                _ai_kb = telebot.types.InlineKeyboardMarkup()
                _ai_kb.add(telebot.types.InlineKeyboardButton(
                    "📥 بوت تحميل الكل", url="https://t.me/Dmanager_app"))
                results.append(
                    telebot.types.InlineQueryResultArticle(
                        id="ai",
                        title="🤖 اسأل الذكاء الاصطناعي",
                        description=query_text[:80],
                        input_message_content=telebot.types.InputTextMessageContent(
                            f"🤖 سؤال: {query_text}\n\n⏳ بفكر في الإجابة..."
                        ),
                        reply_markup=_ai_kb,
                    )
                )
            results.append(
                telebot.types.InlineQueryResultArticle(
                    id="help",
                    title="الصق رابط فيديو أو صورة",
                    description="يوتيوب، إنستجرام، تيك توك، فيسبوك، X، ساوندكلاود",
                    input_message_content=telebot.types.InputTextMessageContent(
                        "📥 بوت تحميل الكل — ابعت أي رابط هنا: https://t.me/Dmanager_app"
                    ),
                )
            )
            bot.answer_inline_query(
                q.id, results, cache_time=5,
                switch_pm_text="افتح البوت", switch_pm_parameter="inline",
            )
            return
        url = match.group(0)
        token = _inline_token(url)
        _inline_pending[token] = url
        _inline_save_pending()
        entry = _file_id_cache_entry(url)
        results = []
        if entry:
            kind = entry.get("kind")
            fid = entry["file_id"]
            caption = _media_caption()
            if kind == "video":
                results.append(telebot.types.InlineQueryResultCachedVideo(
                    id=token, video_file_id=fid, title="📥 الفيديو جاهز", caption=caption))
            elif kind == "photo":
                results.append(telebot.types.InlineQueryResultCachedPhoto(
                    id=token, photo_file_id=fid, caption=caption))
            elif kind == "audio":
                results.append(telebot.types.InlineQueryResultCachedAudio(
                    id=token, audio_file_id=fid, caption=caption))
            elif kind == "animation":
                results.append(telebot.types.InlineQueryResultCachedGif(
                    id=token, gif_file_id=fid, caption=caption))
            else:
                results.append(telebot.types.InlineQueryResultCachedDocument(
                    id=token, document_file_id=fid, title="📥 الملف جاهز", caption=caption))
        else:
            kb = telebot.types.InlineKeyboardMarkup()
            kb.add(telebot.types.InlineKeyboardButton(
                "📥 حمّل دلوقتي",
                url=f"https://t.me/Dmanager_app?start=dl_{token}",
            ))
            results.append(telebot.types.InlineQueryResultArticle(
                id=token,
                title="📥 حمّل الرابط ده",
                description=url[:60],
                input_message_content=telebot.types.InputTextMessageContent(
                    f"📥 جارٍ تحميل الرابط:\n{url}"
                ),
                reply_markup=kb,
            ))
        bot.answer_inline_query(q.id, results, cache_time=5)
    except Exception as e:
        print(f"[inline] query failed: {e}", flush=True)


@bot.chosen_inline_handler(func=lambda r: True)
def _inline_chosen(r):
    try:
        # Gate re-check (audit 2026-12-05): a user who left the
        # channel between query and pick gets the gate, not the
        # download/AI answer.
        _uid = getattr(getattr(r, "from_user", None), "id", None)
        if not _gate_allowed(_uid):
            if r.result_id == "ai":
                _iid = getattr(r, "inline_message_id", None)
                if _iid:
                    _gkb = telebot.types.InlineKeyboardMarkup()
                    _gkb.add(telebot.types.InlineKeyboardButton(
                        "📥 افتح البوت واشترك", url="https://t.me/Dmanager_app?start=inline"))
                    try:
                        bot.edit_message_text(
                            "🔒 اشترك في القناة الأول من البوت عشان الخدمة تشتغل.",
                            inline_message_id=_iid, reply_markup=_gkb)
                    except Exception:
                        pass
            else:
                try:
                    _send_gate(r.from_user.id, r.from_user.id)
                except Exception:
                    pass
            return
        if r.result_id == "ai":
            question = (r.query or "").strip()
            inline_id = getattr(r, "inline_message_id", None)
            if not question or not inline_id:
                print(f"[inline-ai] missing inline_id q={question[:40]!r}", flush=True)
                return

            def _ai_job():
                # Quran guard: never translate or reproduce Quran
                # verses (نور's zero-error rule) — refuse up front
                # when the question asks for verse translation/text.
                if _x_is_quran_text(question) and re.search(
                        r"ترجم|معنى|تفسير|نص|اكتب|آية|اية", question):
                    answer = ("القرآن ما بترجموش ولا بنقل نصه، عشان ما يحصلش أي خطأ. "
                              "راجع المصحف أو تفسير موثوق.")
                else:
                    answer = _x_gemini_call([
                        {"text": "أجب بالعربية البسيطة وباختصار مفيد عن السؤال التالي. "
                                 "لو السؤال بلغة تانية، جاوب بنفس لغته. "
                                 "ممنوع ترجمة آيات القرآن أو نقل نصها حرفيًا؛ لو طُلب ذلك اعتذر ووجّه للمصحف.\n\n" + question}
                    ], timeout=90)
                text = (f"🤖 سؤال: {question}\n\n{answer[:3500]}" if answer
                        else f"🤖 سؤال: {question}\n\nمعرفتش أجاوب دلوقتي، جرب تاني بعد شوية.")
                _kb = telebot.types.InlineKeyboardMarkup()
                _kb.add(telebot.types.InlineKeyboardButton(
                    "📥 بوت تحميل الكل", url="https://t.me/Dmanager_app"))
                try:
                    bot.edit_message_text(text, inline_message_id=inline_id, reply_markup=_kb)
                except Exception as e:
                    print(f"[inline-ai] edit failed: {e}", flush=True)

            threading.Thread(target=_ai_job, daemon=True).start()
            return
        _inline_load_pending()
        url = _inline_pending.get(r.result_id)
        if not url:
            return
        # Already-cached media was sent inline directly; nothing to DM.
        # Stale send-version entries do not count: they must download
        # once through the current send path and be recached.
        if _file_id_cache_entry(url):
            return

        def _job():
            notice = None
            try:
                notice = bot.send_message(r.from_user.id, "بحمل الفيديو... استنى شوية ⏳")
                fake = _inline_fake_message(
                    r.from_user.id, r.from_user, url, notice.message_id,
                    reuse_notice=True
                )
                download_handler(fake)
            except Exception as e:
                # User may never have started the bot; the deep-link
                # button on the inline article covers that case.
                print(f"[inline] DM delivery failed: {e}", flush=True)
            finally:
                # The download handler deletes its own status
                # message; this DM notice is ours (audit
                # 2026-12-05: it was orphaned in the DM).
                if notice is not None:
                    try:
                        bot.delete_message(r.from_user.id,
                                           notice.message_id)
                    except Exception:
                        pass

        threading.Thread(target=_job, daemon=True).start()
    except Exception as e:
        print(f"[inline] chosen failed: {e}", flush=True)


def run_bot():
    # If polling dies (e.g. Telegram 409 Conflict when an old instance is
    # still shutting down during a redeploy), retry instead of leaving
    # Flask alive with a dead bot thread and no replies at all.
    while True:
        try:
            bot.infinity_polling(
                skip_pending=True,
                timeout=60,
                allowed_updates=telebot.util.update_types,
            )
        except Exception as e:
            print(f"Polling stopped: {e}, retrying in 5s...", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    # Startup deep-clean (round 3): downloads tree + legacy /tmp
    # leftovers + pip cache + *.part under home + __pycache__ +
    # stale botapi-data/tmp, with freed-MB per category and the
    # top quota consumers logged — clean state, measured.
    _x_deep_clean()
    if _dl_log_top is not None:
        _dl_log_top("startup", directory=DOWNLOAD_DIR)
    _tmp_free = _x_tmp_free_bytes()
    print(f"[disk] startup clean state: governing_free="
          f"{_x_free_disk() // (1024 * 1024)}MB (workspace quota, "
          f"downloads={DOWNLOAD_DIR}) tmp_free="
          f"{(_tmp_free // (1024 * 1024)) if _tmp_free is not None else '?'}MB",
          flush=True)
    # Permanent disk janitor: cleanup always running (2-min cycle),
    # plus admission control hooks it for instant runs.
    _dl_set_janitor_hook(_x_janitor_cycle)
    threading.Thread(target=_x_janitor_loop, daemon=True).start()
    threading.Thread(target=_x_mt_start, daemon=True).start()
    print("[janitor] permanent disk janitor started (120s cycle)",
          flush=True)
    threading.Thread(target=_x_watchdog_loop, daemon=True).start()
    print("[watchdog] watchdog started (60s cycle: getMe, WARP, RAM)",
          flush=True)
    # Local Bot API server (BOT_API_LOCAL=1): migrate + supervise the
    # self-hosted telegram-bot-api before polling starts. Any failure
    # leaves the bot on the cloud API with the 50MB cap.
    _bot_api_setup()
    threading.Thread(target=run_bot, daemon=True).start()
    # Warm up WARP in the background so the first YouTube/Instagram
    # download does not wait for the binary download + registration.
    # Best-effort only: any failure just means direct egress.
    if _ensure_warp is not None:
        threading.Thread(target=_ensure_warp, daemon=True).start()
    # Warm YouTube caches (visitor_data, player JS, node
    # n-solve) in the background so the first download after a
    # restart is as fast as a repeat (نور 2026-12-12: 12.0s
    # cold vs 4.2s warm). Best-effort, never blocks startup.
    if _dl_prewarm_yt is not None:
        try:
            _dl_prewarm_yt(DOWNLOAD_DIR)
        except Exception as _pw_e:
            print(f"[youtube] prewarm start failed: {_pw_e}",
                  flush=True)
    port = int(os.environ.get("PORT", "10000"))
    app.run(host="0.0.0.0", port=port)
