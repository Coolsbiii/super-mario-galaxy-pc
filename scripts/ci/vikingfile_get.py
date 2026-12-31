#!/usr/bin/env python3
"""Download a VikingFile link through its Cap proof-of-work check with Chromium.

VikingFile hides the download link behind a Cap widget (a small JS proof-of-work captcha
provided by the page itself); the page's own script posts the solved token to the page URL
and receives the download link. Playwright loads the page, lets the widget solve (clicking
it if it waits for a press), reads the link the page puts in #download-link, and saves the
file -- in parallel range chunks when the server takes Range.

    python scripts/ci/vikingfile_get.py <page url> <out file>

VIKING_HEADED=1 runs a headed Chromium (under xvfb-run on CI): Cap's instrumentation frame
checks the browser for automation, and headless Chromium is what it is looking for.
"""

import argparse
import os
import queue
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"


def log(*a):
    print(*a, flush=True)


def safe_url(url):
    """The link without its query string (the token stays out of the report)."""
    parts = urllib.parse.urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}{parts.path}"


def resolve(url, timeout_s=240.0):
    from playwright.sync_api import sync_playwright

    headed = os.environ.get("VIKING_HEADED", "") == "1"
    with sync_playwright() as p:
        args = ["--no-sandbox", "--disable-dev-shm-usage", "--disable-blink-features=AutomationControlled"]
        browser = p.chromium.launch(headless=not headed, args=args, ignore_default_args=["--enable-automation"])
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
        ctx.add_init_script(
            """
            window.addEventListener('message', (e) => {
                try {
                    const d = e.data;
                    if (d && typeof d === 'object' && String(d.type || '').startsWith('cap:')) {
                        console.log('CAPMSG ' + JSON.stringify(d).slice(0, 1600));
                    }
                } catch (_) {}
            });
            """
        )
        page = ctx.new_page()
        log(f"launch: headed={headed}")
        page.on("console",
                lambda m: log("console:", m.type, m.text[:1600]) if (m.type in ("error", "warning") or "CAPMSG" in m.text) else None)
        page.on("request", lambda r: log("req:", r.method, r.url[:150]) if ("cap." in r.url or r.method == "POST") else None)

        def on_response(r):
            if "cap." not in r.url and r.request.method != "POST":
                return
            body = ""
            try:
                body = r.text()[:500].replace("\n", " ")
            except Exception:  # noqa: BLE001 - a redirect or aborted body has no text
                body = "(no body)"
            log("resp:", r.status, r.url[:150], "|", body)

        page.on("response", on_response)
        page.goto(url, wait_until="domcontentloaded", timeout=90000)
        log("opened", page.url)
        start = time.time()
        link = None
        clicks = 0
        last_click = -1e9
        last_state = 0.0
        while time.time() - start < timeout_s:
            page.wait_for_timeout(1000)
            try:
                link = page.eval_on_selector("#download-link", "el => el.getAttribute('href') || ''")
            except Exception:  # noqa: BLE001 - the element can be absent mid-load
                link = None
            if link:
                break
            if page.locator("cap-widget").count():
                try:
                    state = page.evaluate(
                        """() => {
                            const w = document.querySelector('cap-widget');
                            const tok = w ? (w.querySelector('input[name="cap-token"]') || {}).value : '';
                            const trig = w && w.shadowRoot ? w.shadowRoot.querySelector('.captcha-trigger') : null;
                            const d = document.querySelector('#download-link');
                            return { tok: (tok || '').slice(0, 24), btn: trig ? trig.textContent.trim().slice(0, 50) : '',
                                     linkText: d ? d.textContent.trim().slice(0, 40) : '' };
                        }"""
                    )
                except Exception:  # noqa: BLE001
                    state = None
                if state:
                    label = state["btn"] or ""
                    retry = any(w in label.lower() for w in ("retry", "erneut", "error", "fehler", "schief"))
                    ready = any(w in label.lower() for w in ("human", "mensch", "verify", "bestätigen"))
                    if (ready or retry) and clicks < 4 and time.time() - last_click > 3:
                        box = page.locator("cap-widget").bounding_box()
                        if box:
                            clicks += 1
                            last_click = time.time()
                            log(f"[{time.time() - start:5.1f}s] mouse click {clicks} ({label}) at widget centre "
                                f"{box['x'] + box['width'] / 2:.0f},{box['y'] + box['height'] / 2:.0f}")
                            page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                    if time.time() - last_state >= 5:
                        last_state = time.time()
                        log(f"[{time.time() - start:5.1f}s] token={state['tok']} btn={label!r} link={state['linkText']!r}")
        cookies = ctx.cookies()
        browser.close()
    if not link:
        log("no download link appeared")
        return None, cookies
    log("link:", safe_url(link))
    return link, cookies


def get_range(url, start, end, headers, timeout=60):
    req = urllib.request.Request(url, headers={**headers, "Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 206:
            raise RuntimeError(f"range not honoured (HTTP {r.status})")
        return r.read(end - start + 1)


def download(url, out: Path, cookies=None, connections=8, chunk=16 << 20):
    headers = {"User-Agent": UA, "Referer": "https://vik1ngf1le.online/"}
    if cookies:
        headers["Cookie"] = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    probe = None
    for attempt in range(1, 5):
        try:
            req = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-0"})
            with urllib.request.urlopen(req, timeout=60) as r:
                cr = r.headers.get("Content-Range", "")
                size = int(cr.rsplit("/", 1)[-1]) if "/" in cr else int(r.headers.get("Content-Length") or 0)
                probe = (r.status, cr, size)
                log(f"probe: HTTP {r.status}, Content-Range {cr!r}, size {size}")
            break
        except urllib.error.HTTPError as e:
            body = e.read()[:300]
            log(f"probe {attempt}: HTTP {e.code} {dict((k, v) for k, v in e.headers.items() if k.lower() in ('server', 'content-type', 'cf-mitigated', 'retry-after', 'content-length'))} {body!r}")
            time.sleep(5 * attempt)
        except Exception as e:  # noqa: BLE001
            log(f"probe {attempt}: {e}")
            time.sleep(5 * attempt)
    if not probe:
        return 0
    status, cr, size = probe
    if status != 206 or not size:
        # plain stream
        req = urllib.request.Request(url, headers=headers)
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
    link, cookies = resolve(args.url)
    if not link:
        return 1
    Path("build").mkdir(exist_ok=True)
    Path("build/link.txt").write_text(link + "\n", encoding="utf-8")
    size = download(link, args.out, cookies=cookies)
    log("saved", args.out, size, "bytes")
    return 0 if size else 1


if __name__ == "__main__":
    sys.exit(main())
