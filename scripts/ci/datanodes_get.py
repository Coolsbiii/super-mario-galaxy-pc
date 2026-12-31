#!/usr/bin/env python3
"""Drive the datanodes.to free download flow in a headless browser and save the file.

datanodes.to builds its download link in JavaScript (and may run a Turnstile check), so the file
cannot be fetched with plain HTTP. This opens the page in Chromium, presses the free-download
buttons as they appear, and saves whatever download starts. Standard library + playwright.

    python scripts/ci/datanodes_get.py <url> <out file> [--wait 180]
"""

import argparse
import re
import sys
import time
from pathlib import Path

BUTTONS = ("Free download", "Start download", "Continue", "Download", "Get download link", "Skip")


def log(*a):
    print(*a, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("out", type=Path)
    ap.add_argument("--wait", type=float, default=240.0, help="seconds to keep pressing buttons")
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    args.out.parent.mkdir(parents=True, exist_ok=True)
    links = []
    saved = {"path": None}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        ctx = browser.new_context(viewport={"width": 1280, "height": 800}, accept_downloads=True)
        page = ctx.new_page()

        def on_response(resp):
            u = resp.url
            if re.search(r"\.(rar|zip|7z|xci|nsp)(\?|$)", u, re.I):
                links.append(u)
                log("response:", u)

        def on_download(dl):
            log("download started:", dl.suggested_filename)
            dl.save_as(str(args.out))
            saved["path"] = str(args.out)
            log("saved", args.out, args.out.stat().st_size if args.out.exists() else "?")

        page.on("response", on_response)
        page.on("download", on_download)
        log("opening", args.url)
        page.goto(args.url, wait_until="domcontentloaded", timeout=90000)
        started = time.time()
        last_click = 0.0
        last_text = ""
        while time.time() - started < args.wait and saved["path"] is None:
            page.wait_for_timeout(1500)
            try:
                text = page.inner_text("body")[:600].replace("\n", " | ")
            except Exception:  # noqa: BLE001 - the page can be mid-navigation
                continue
            if text != last_text:
                last_text = text
                log(f"[{time.time() - started:5.1f}s] page: {text[:300]}")
            if time.time() - last_click > 3.0:
                for label in BUTTONS:
                    try:
                        loc = page.get_by_text(label, exact=False)
                        if loc.count() > 0:
                            loc.first.click(timeout=1500)
                            last_click = time.time()
                            log(f"[{time.time() - started:5.1f}s] clicked: {label}")
                            break
                    except Exception:  # noqa: BLE001 - a missing or covered button is expected
                        continue
            if page.url and page.url != args.url and not page.url.startswith("https://datanodes.to"):
                log("moved to", page.url)
        if saved["path"] is None and links:
            import urllib.request
            url = links[-1]
            log("no download event; fetching", url)
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"},
            )
            with urllib.request.urlopen(req, timeout=120) as r, args.out.open("wb") as fh:
                while chunk := r.read(1 << 20):
                    fh.write(chunk)
            saved["path"] = str(args.out)
        browser.close()
    if saved["path"] is None:
        log("FAILED: no download started")
        return 1
    log("done:", args.out, args.out.stat().st_size, "bytes")
    return 0


if __name__ == "__main__":
    sys.exit(main())
