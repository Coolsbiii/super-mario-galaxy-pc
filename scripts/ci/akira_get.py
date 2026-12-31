#!/usr/bin/env python3
"""Download an AkiraBox file through its JSON API (no Cloudflare on the API).

The file page calls POST /api/files/<id>/download with {captcha: <turnstile token>} once its
short countdown is over, and receives {url} with the file's signed URL. When the limits say no
captcha is required, the call goes through with an empty body; this script tries that first,
then fetches the file with parallel Range requests.

    python scripts/ci/akira_get.py <file id> <out file> [--page-url URL]
"""

import argparse
import json
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"
BASE = "https://akirabox.to"


def log(*a):
    print(*a, flush=True)


def api(path, data=None, cookie=""):
    headers = {"User-Agent": UA, "Accept": "application/json", "Referer": f"{BASE}/", "Origin": BASE}
    if cookie:
        headers["Cookie"] = cookie
    body = None
    if data is not None:
        body = json.dumps(data).encode()
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=body, headers=headers,
                                 method="POST" if data is not None else "GET")
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.status, r.headers, r.read()


def resolve(file_id):
    """(url, cookie) for the file, using the API's captcha-free path when it allows it."""
    st, hd, raw = api("/api/limits")
    limits = json.loads(raw or b"{}")
    cur = limits.get("current", {})
    wait = int(cur.get("downloadWaitingTime") or 0)
    captcha = bool(cur.get("downloadCaptcha"))
    log(f"limits: waiting {wait}s, captcha {captcha}")
    cookie = "; ".join(c.split(";", 1)[0] for c in hd.get_all("Set-Cookie") or [])
    time.sleep(min(wait, 15))
    st, hd, raw = api(f"/api/files/{file_id}/download", {}, cookie)
    data = json.loads(raw or b"{}")
    log(f"download api: HTTP {st} keys={sorted(data.keys())}")
    if data.get("url"):
        return data["url"], cookie
    if data.get("captcha"):
        log("captcha required:", json.dumps(data)[:200])
    else:
        log("no url:", json.dumps(data)[:300])
    return None, cookie


def cookie_header(cookies):
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies)


def get_range(url, start, end, headers, timeout=120):
    req = urllib.request.Request(url, headers={**headers, "Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 206:
            raise RuntimeError(f"range not honoured (HTTP {r.status})")
        return r.read(end - start + 1)


def download(url, out: Path, headers, connections=8, chunk=16 << 20):
    probe = None
    for attempt in range(1, 4):
        try:
            req = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                cr = r.headers.get("Content-Range", "")
                size = int(cr.rsplit("/", 1)[-1]) if "/" in cr else int(r.headers.get("Content-Length") or 0)
                probe = (r.status, cr, size)
                log(f"probe: HTTP {r.status}, Content-Range {cr!r}, size {size}")
            break
        except Exception as e:  # noqa: BLE001
            log(f"probe {attempt}: {str(e)[:200]}")
            time.sleep(3 * attempt)
    if not probe:
        return 0
    status, cr, size = probe
    if status != 206 or not size:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=120) as r2, out.open("wb") as fh:
            got, t0 = 0, time.time()
            while b := r2.read(1 << 20):
                fh.write(b)
                got += len(b)
                if got % (64 << 20) < (1 << 20):
                    log(f"  {got / 1e6:.0f} MB at {got / 1e6 / max(1e-9, time.time() - t0):.1f} MB/s")
        return out.stat().st_size
    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_RDWR | os.O_CREAT, 0o644)
    os.ftruncate(fd, size)
    os.close(fd)
    q: queue.Queue = queue.Queue()
    for s in range(0, size, chunk):
        q.put((s, min(s + chunk, size) - 1))
    errors, done, lock, t0 = [], [0], threading.Lock(), time.time()

    def worker():
        while True:
            try:
                a, b = q.get_nowait()
            except queue.Empty:
                return
            try:
                data = get_range(url, a, b, headers)
            except Exception as e:  # noqa: BLE001
                with lock:
                    errors.append(e)
                return
            with open(out, "r+b") as fh:
                fh.seek(a)
                fh.write(data)
            with lock:
                done[0] += len(data)
                if done[0] % (64 << 20) < chunk:
                    log(f"  {done[0] / 1e6:.0f}/{size / 1e6:.0f} MB at {done[0] / 1e6 / max(1e-9, time.time() - t0):.1f} MB/s")

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(connections)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        log(f"download errors: {len(errors)} first: {str(errors[0])[:200]}")
    return out.stat().st_size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file_id")
    ap.add_argument("out", type=Path)
    ap.add_argument("--url", help="use this signed download URL instead of asking the API")
    args = ap.parse_args()
    if args.url:
        link, cookie = args.url, ""
        log("using the given download url")
    else:
        link, cookie = resolve(args.file_id)
    if not link:
        return 1
    parts = urllib.parse.urlsplit(link)
    log("file url:", f"{parts.scheme}://{parts.netloc}{parts.path}")
    Path("build").mkdir(exist_ok=True)
    Path("build/akira-link.txt").write_text(link + "\n", encoding="utf-8")
    headers = {"User-Agent": UA, "Referer": f"{BASE}/"}
    if cookie:
        headers["Cookie"] = cookie
    size = download(link, args.out, headers)
    log("saved", args.out, size, "bytes")
    return 0 if size else 1


if __name__ == "__main__":
    sys.exit(main())
