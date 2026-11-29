#!/usr/bin/env python3
"""Download the imageio-ffmpeg wheel in small HTTP Range chunks.

Why: Altare's egress network cuts any single download at ~52 MB, so pip
can never fetch the 68 MB imageio-ffmpeg wheel -- it stalls at
51.6/68.0 MB from files.pythonhosted.org and at 52.4/68.0 MB from the
Tsinghua mirror, even with 20 resume retries. Each chunk here is 8 MB,
far below the wall. Stdlib only.

Exits 0 only when the wheel is downloaded, size-verified and installed
(via pip --prefix .local, same as the startup command). Exits 1 on
failure, so a failed fetch is loud in the console instead of silently
letting the requirements install retry the same doomed download.
"""
import os
import subprocess
import sys
import urllib.request

WHEEL = "imageio_ffmpeg-0.8.1-py3-none-manylinux_2_28_x86_64.whl"
HASH_PATH = "de/0f/49292fbef69ee10ebcf97bb741602521caafcc6966d5fa1a2b868cc15655"
URLS = [
    f"https://files.pythonhosted.org/packages/{HASH_PATH}/{WHEEL}",
    f"https://pypi.tuna.tsinghua.edu.cn/packages/{HASH_PATH}/{WHEEL}",
]
CHUNK = 8 * 1024 * 1024
MAX_RETRIES = 5


def _total_size(url):
    # HEAD first; fall back to a 1-byte Range GET (Content-Range total).
    try:
        req = urllib.request.Request(url, method="HEAD")
        with urllib.request.urlopen(req, timeout=30) as resp:
            return int(resp.headers["Content-Length"])
    except Exception:
        pass
    req = urllib.request.Request(url, headers={"Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        if resp.status != 206:
            raise RuntimeError(f"size probe got HTTP {resp.status}")
        total = resp.headers["Content-Range"].rsplit("/", 1)[1]
        return int(total)


def _fetch_chunk(url, start, end):
    req = urllib.request.Request(url, headers={"Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        if resp.status != 206:
            raise RuntimeError(f"server ignored Range (HTTP {resp.status})")
        data = resp.read()
    if len(data) != end - start + 1:
        raise RuntimeError(f"short chunk: got {len(data)} want {end - start + 1}")
    return data


def download(url, dest):
    total = _total_size(url)
    print(f"[fetch] {url} size={total}", flush=True)
    tmp = dest + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    with open(tmp, "wb") as f:
        pos = 0
        while pos < total:
            end = min(pos + CHUNK - 1, total - 1)
            for attempt in range(MAX_RETRIES):
                try:
                    data = _fetch_chunk(url, pos, end)
                    break
                except Exception as e:
                    print(f"[fetch] chunk {pos}-{end} try {attempt + 1} failed: {e}", flush=True)
                    if attempt == MAX_RETRIES - 1:
                        raise
            f.write(data)
            pos = end + 1
            print(f"[fetch] {pos}/{total}", flush=True)
    if os.path.getsize(tmp) != total:
        raise RuntimeError("size mismatch after download")
    os.replace(tmp, dest)
    return total


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    dest = os.path.join(here, WHEEL)
    if os.path.exists(dest):
        print("[fetch] wheel already present, skipping download", flush=True)
    else:
        last = None
        for url in URLS:
            try:
                download(url, dest)
                break
            except Exception as e:
                last = e
                print(f"[fetch] {url} failed: {e}", flush=True)
        else:
            print(f"[fetch] FAILED: {last}", flush=True)
            return 1
    print("[fetch] installing wheel", flush=True)
    r = subprocess.run(
        [sys.executable, "-m", "pip", "install", "-U", "--prefix", ".local", dest]
    )
    if r.returncode != 0:
        print("[fetch] pip install failed", flush=True)
        return 1
    print("[fetch] OK imageio-ffmpeg installed", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
