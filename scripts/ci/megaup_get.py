#!/usr/bin/env python3
"""Download a MegaUp file through its Cloudflare hop with a headed Chromium.

MegaUp's page holds a `download.megaup.net/?url=...` link whose page sits behind a Cloudflare
challenge. A headed Chromium without Playwright's automation switch passes it; this script
opens the page, follows the link, captures the file URL (download event or link), then fetches
the file with parallel Range requests using the browser's cookies.

    python scripts/ci/megaup_get.py <megaup page url> <out file>

VIKING_HEADED=1 runs headed (under xvfb-run on CI), the default is headless.
"""

import argparse
import os
import queue
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"


def log(*a):
    print(*a, flush=True)


def safe_url(url):
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def resolve(page_url, timeout_s=180.0):
    """Open MegaUp's page and its Cloudflare download page; return (file_url, cookies)."""
    from playwright.sync_api import sync_playwright

    headed = os.environ.get("VIKING_HEADED", "") == "1"
    with sync_playwright() as p:
        args = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"]
        browser = p.chromium.launch(headless=not headed, args=args, ignore_default_args=["--enable-automation"])
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US", accept_downloads=True)
        page = ctx.new_page()
        log(f"launch: headed={headed}")
        page.on("console", lambda m: log("console:", m.type, m.text[:300]) if m.type in ("error", "warning") else None)
        download_info = {}
        page.on("download", lambda d: log("download event:", safe_url(d.url)) or download_info.setdefault("url", d.url))
        page.on("response", lambda r: log("resp:", r.status, r.headers.get("content-type", "")[:30],
                                          safe_url(r.url), r.headers.get("content-disposition", "")[:60])
                if r.request.method == "GET" and any(k in r.url.lower() for k in (".rar", ".zip", ".nsp", ".xci", ".bin", "download"))
                else None)

        page.goto(page_url, wait_until="domcontentloaded", timeout=90000)
        log("opened", safe_url(page.url), "|", page.title())
        start = time.time()
        link = None
        while time.time() - start < 60:
            try:
                link = page.evaluate(
                    """() => {
                        const all = [...document.querySelectorAll('a[href*="download.megaup.net"]')];
                        const withToken = all.find(a => /[?&]url=/.test(a.href));
                        if (!withToken && all.length) console.log('placeholder href', all[0].href);
                        return withToken ? withToken.href : '';
                    }"""
                )
            except Exception:  # noqa: BLE001
                link = None
            if link:
                break
            page.wait_for_timeout(1000)
        if not link:
            log("no download.megaup.net link on the page")
            browser.close()
            return None, [], UA
        log("hop:", safe_url(link))
        page.goto(link, wait_until="domcontentloaded", timeout=90000)
        start = time.time()
        last = 0.0
        last_cf_click = -1e9
        cf_clicks = 0
        frames_logged = False
        while time.time() - start < timeout_s:
            page.wait_for_timeout(1000)
            title = ""
            try:
                title = page.title()
            except Exception:  # noqa: BLE001
                pass
            if download_info.get("url"):
                break
            if title and "moment" in title.lower() and time.time() - start > 4 and cf_clicks < 4 \
                    and time.time() - last_cf_click > 8:
                try:
                    if not frames_logged:
                        frames_logged = True
                        log("frames:", [f.url[:100] for f in page.frames])
                    for fr in page.frames:
                        if "challenges.cloudflare.com" in fr.url:
                            el = fr.locator("input[type=checkbox], label").first
                            if el.count():
                                el.click(timeout=2500)
                                cf_clicks += 1
                                last_cf_click = time.time()
                                log(f"clicked the Turnstile box ({cf_clicks})")
                                break
                except Exception as e:  # noqa: BLE001
                    log("turnstile click:", str(e)[:160])
                    last_cf_click = time.time()
            if title and "moment" not in title.lower():
                if time.time() - last >= 5:
                    last = time.time()
                    try:
                        info = page.evaluate(
                            """() => ({
                                title: document.title, text: document.body.innerText.slice(0, 300),
                                links: [...document.querySelectorAll('a[href]')].map(a => a.href)
                                       .filter(h => /\\.rar|\\.zip|\\.nsp|\\.xci|megaup|download|cdn/i.test(h)).slice(0, 8),
                                html: document.documentElement.innerHTML.length
                            })"""
                        )
                        log(f"[{time.time() - start:5.1f}s] title={info['title']!r} html={info['html']} "
                            f"links={[safe_url(h) for h in info['links']]} text={info['text'][:120]!r}")
                        for h in info["links"]:
                            if "/file" not in h and "download.megaup" not in h and "megaup.net/" not in h:
                                download_info.setdefault("url", h)
                                break
                    except Exception as e:  # noqa: BLE001
                        log(f"[{time.time() - start:5.1f}s] page state error: {e}")
            if time.time() - start > timeout_s:
                log("timed out waiting for the file link")
                break
        cookies = ctx.cookies()
        try:
            ua = page.evaluate("() => navigator.userAgent")
        except Exception:  # noqa: BLE001
            ua = UA
        browser.close()
    return download_info.get("url"), cookies, ua


def cookie_header(cookies):
    return "; ".join(f"{c['name']}={c['value']}" for c in cookies)


def get_range(url, start, end, headers, timeout=90):
    req = urllib.request.Request(url, headers={**headers, "Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 206:
            raise RuntimeError(f"range not honoured (HTTP {r.status})")
        return r.read(end - start + 1)


def download(url, out: Path, headers, connections=8, chunk=16 << 20):
    req = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=90) as r:
        status = r.status
        cr = r.headers.get("Content-Range", "")
        size = int(cr.rsplit("/", 1)[-1]) if "/" in cr else int(r.headers.get("Content-Length") or 0)
        log(f"probe: HTTP {status}, Content-Range {cr!r}, size {size}")
        if status != 206 or not size:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=120) as r2, out.open("wb") as fh:
                got, t0 = 0, time.time()
                while b := r2.read(1 << 20):
                    fh.write(b)
                    got += len(b)
                    if got % (128 << 20) < (1 << 20):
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
                if done[0] % (256 << 20) < chunk:
                    log(f"  {done[0] / 1e6:.0f}/{size / 1e6:.0f} MB at {done[0] / 1e6 / max(1e-9, time.time() - t0):.1f} MB/s")

    threads = [threading.Thread(target=worker, daemon=True) for _ in range(connections)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        log(f"download error after {done[0]} bytes: {errors[0]}")
    return out.stat().st_size


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    link, cookies, ua = resolve(args.url)
    if not link:
        return 1
    Path("build").mkdir(exist_ok=True)
    Path("build/megaup-link.txt").write_text(link + "\n", encoding="utf-8")
    headers = {"User-Agent": ua, "Cookie": cookie_header(cookies), "Referer": "https://megaup.net/"}
    size = download(link, args.out, headers)
    log("saved", args.out, size, "bytes")
    return 0 if size else 1


if __name__ == "__main__":
    sys.exit(main())
