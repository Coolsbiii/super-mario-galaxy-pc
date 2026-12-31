#!/usr/bin/env python3
"""Download a VikingFile link through its Cap proof-of-work check with headless Chromium.

VikingFile hides the download link behind a Cap widget (a small JS proof-of-work captcha
provided by the page itself); the page's own script posts the solved token to the page URL
and receives the download link. Playwright loads the page, lets the widget solve (clicking
it if it waits for a press), reads the link the page puts in #download-link, and saves the
file -- in parallel range chunks when the server takes Range.

    python scripts/ci/vikingfile_get.py <page url> <out file>
"""

import argparse
import os
import queue
import sys
import threading
import time
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def log(*a):
    print(*a, flush=True)


def resolve(url, timeout_s=180.0):
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, user_agent=UA, locale="en-US")
        page = ctx.new_page()
        page.on("console", lambda m: log("console:", m.type, m.text[:160]) if m.type in ("error", "warning") else None)
        page.on("request", lambda r: log("req:", r.method, r.url[:150]) if ("cap." in r.url or r.method == "POST") else None)
        page.on("response", lambda r: log("resp:", r.status, r.url[:150]) if ("cap." in r.url or r.request.method == "POST") else None)
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        log("opened", page.url)
        start = time.time()
        clicked = 0
        link = None
        described = False
        while time.time() - start < timeout_s:
            page.wait_for_timeout(1500)
            try:
                link = page.eval_on_selector("#download-link", "el => el.getAttribute('href') || ''")
            except Exception:  # noqa: BLE001 - the element can be absent mid-load
                link = None
            if link:
                break
            widgets = page.locator("cap-widget").count()
            if not described and widgets:
                described = True
                info = page.evaluate(
                    """() => {
                        const w = document.querySelector('cap-widget');
                        if (!w) return 'no widget';
                        const r = w.getBoundingClientRect();
                        const sr = w.shadowRoot;
                        return JSON.stringify({
                            rect: [r.x, r.y, r.width, r.height],
                            hasShadow: !!sr,
                            shadow: sr ? sr.innerHTML.slice(0, 600) : '',
                            light: w.innerHTML.slice(0, 200),
                        });
                    }"""
                )
                log("widget:", info)
            if widgets and time.time() - start > clicked * 2.5:
                clicked += 1
                done = page.evaluate(
                    """() => {
                        const w = document.querySelector('cap-widget');
                        if (!w) return 'no widget';
                        w.scrollIntoView({block: 'center'});
                        const root = w.shadowRoot || w;
                        const el = root.querySelector('button, [role=button], .captcha, input[type=checkbox], label, div[tabindex]') || root.querySelector('*');
                        if (!el) return 'no inner element';
                        for (const t of ['pointerdown','mousedown','pointerup','mouseup','click']) {
                            try { el.dispatchEvent(new MouseEvent(t, {bubbles: true, composed: true, cancelable: true, view: window})); } catch (e) {}
                        }
                        try { el.click(); } catch (e) {}
                        return 'dispatched on ' + el.tagName + '.' + (el.className || '');
                    }"""
                )
                log(f"[{time.time() - start:5.1f}s] click {clicked}: {done}")
            if clicked and int(time.time() - start) % 8 == 0:
                try:
                    txt = page.inner_text("body")[:160].replace("\n", " ")
                    log(f"[{time.time() - start:5.1f}s] page: {txt}")
                except Exception:  # noqa: BLE001
                    pass
        cookies = ctx.cookies()
        browser.close()
    if not link:
        log("no download link appeared")
        return None, cookies
    log("link:", link)
    return link, cookies


def get_range(url, start, end, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 206:
            raise RuntimeError(f"range not honoured (HTTP {r.status})")
        return r.read(end - start + 1)


def download(url, out: Path, connections=8, chunk=16 << 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Range": "bytes=0-0"})
    with urllib.request.urlopen(req, timeout=60) as r:
        status = r.status
        cr = r.headers.get("Content-Range", "")
        size = int(cr.rsplit("/", 1)[-1]) if "/" in cr else int(r.headers.get("Content-Length") or 0)
        log(f"probe: HTTP {status}, Content-Range {cr!r}, size {size}")
        if status != 206 or not size:
            # plain stream
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as r2, out.open("wb") as fh:
                got = 0
                t0 = time.time()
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
    errors = []
    done = [0]
    lock = threading.Lock()
    t0 = time.time()

    def worker():
        while True:
            try:
                a, b = q.get_nowait()
            except queue.Empty:
                return
            try:
                data = get_range(url, a, b)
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
    link, _cookies = resolve(args.url)
    if not link:
        return 1
    Path("build").mkdir(exist_ok=True)
    Path("build/link.txt").write_text(link + "\n", encoding="utf-8")
    size = download(link, args.out)
    log("saved", args.out, size, "bytes")
    return 0 if size else 1


if __name__ == "__main__":
    sys.exit(main())
