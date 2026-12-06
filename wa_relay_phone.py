#!/usr/bin/env python3
"""WitAnime phone relay: resolves one episode to a host URL.
Runs on نور's phone (residential IP passes witanime.site checks).
GET /?slug=<slug>&ep=<n> -> {"host": ..., "quality": "HD"}
Stdlib only. Run: python3 wa_relay.py  (listens on 127.0.0.1:8791)
"""
import http.cookiejar
import json
import re
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

BASE = "https://witanime.site"
UA = ("Mozilla/5.0 (Linux; Android 16; V2427) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36")


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None


def _opener(no_redirect=False):
    cj = http.cookiejar.CookieJar()
    handlers = [urllib.request.HTTPCookieProcessor(cj)]
    if no_redirect:
        handlers.append(_NoRedirect)
    return urllib.request.build_opener(*handlers)


def _get(op, url, referer=None):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA, "Accept-Language": "ar,en;q=0.8",
        **({"Referer": referer} if referer else {})})
    try:
        with op.open(req, timeout=25) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")
    except Exception:
        return 0, {}, ""


def _post(op, url, csrf, referer, no_redirect=False):
    req = urllib.request.Request(url, data=b"", method="POST", headers={
        "User-Agent": UA, "Accept": "application/json",
        "X-CSRF-TOKEN": csrf, "Referer": referer})
    try:
        with op.open(req, timeout=25) as r:
            return r.status, r.headers, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read().decode("utf-8", "replace")
    except Exception:
        return 0, {}, ""


def resolve(slug, ep):
    watch = f"{BASE}/watch/{slug}/{ep}"
    op = _opener()
    st, _h, html = _get(op, watch, BASE + "/")
    m = re.search(r'name="csrf-token" content="([^"]+)"', html)
    csrf = m.group(1) if m else ""
    st2, _h, body = _post(op, f"{watch}/sources", csrf, watch)
    if st2 != 200:
        return {"host": None, "watch": st, "sources": st2}
    data = json.loads(body)
    token = quality = None
    kind = "download-source"
    for q in ("HD", "FHD", "SD", "4K"):
        for src, k in ((data.get("downloads") or {}, "download-source"),
                       (data.get("players") or {}, "stream-source")):
            for e in src.get(q) or []:
                if e and e.get("token"):
                    token, quality, kind = e["token"], q, k
                    break
            if token:
                break
        if token:
            break
    if not token:
        return {"host": None, "sources": 200, "error": "no token"}
    op2 = _opener(no_redirect=True)
    # share cookies with op by reusing its jar via handler swap
    op2.handlers = op.handlers + [_NoRedirect()]
    st3, h3, b3 = _post(op2, f"{BASE}/watch/{kind}/{token}", csrf, watch,
                         no_redirect=True)
    gate = h3.get("Location") or ""
    if not gate:
        try:
            gate = json.loads(b3).get("url") or ""
        except Exception:
            pass
    if not gate:
        return {"host": None, "error": "no gate", "gate_status": st3}
    if gate.startswith("/"):
        gate = BASE + gate
    st4, h4, _b = _get(op2, gate, watch)
    return {"host": h4.get("Location") or gate, "quality": quality}


class H(BaseHTTPRequestHandler):
    def do_GET(self):
        q = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        slug = (q.get("slug") or [""])[0]
        ep = (q.get("ep") or ["1"])[0]
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", slug) or not ep.isdigit():
            out = {"host": None, "error": "bad params"}
        else:
            try:
                out = resolve(slug, ep)
            except Exception as e:
                out = {"host": None, "error": str(e)[:120]}
        body = json.dumps(out).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("127.0.0.1", 8791), H).serve_forever()
