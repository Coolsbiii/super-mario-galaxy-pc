#!/usr/bin/env python3
"""Open a page in Chromium and report where it navigates and what it leaves on screen.

Built for ad-shortlink pages (indapk's link.indapk.com/<slug>): the page counts down and then
submits a hidden form, so the browser has to follow it. Logs every main-frame navigation,
every popup and the final URL.

    python scripts/ci/walk.py <url> [--seconds 30] [--click TEXT]

VIKING_HEADED=1 runs headed (under xvfb-run on CI).
"""

import argparse
import os
import sys
import time

UA = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140.0.0.0 Safari/537.36"


def log(*a):
    print(*a, flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("url")
    ap.add_argument("--seconds", type=float, default=30.0)
    ap.add_argument("--click", default="")
    ap.add_argument("--cf", action="store_true", help="try clicking a Cloudflare Turnstile box")
    args = ap.parse_args()
    from playwright.sync_api import sync_playwright

    headed = os.environ.get("VIKING_HEADED", "") == "1"
    engine = os.environ.get("WALK_ENGINE", "chromium").lower()
    with sync_playwright() as p:
        if engine == "webkit":
            browser = p.webkit.launch(headless=not headed)
        elif engine == "firefox":
            browser = p.firefox.launch(headless=not headed)
        else:
            browser = p.chromium.launch(headless=not headed, ignore_default_args=["--enable-automation"],
                                        args=["--no-sandbox", "--disable-dev-shm-usage",
                                              "--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
        page = ctx.new_page()
        log(f"launch: headed={headed} engine={engine}")
        seen = []

        def note(where, url):
            line = f"{where}: {url}"
            if line not in seen:
                seen.append(line)
                log(line)

        page.on("framenavigated", lambda f: note("nav", f.url) if f == page.main_frame else None)
        page.on("popup", lambda pop: note("popup", pop.url))
        page.on("response", lambda r: note("doc", f"{r.status} {r.url[:150]}")
                if r.request.resource_type == "document" else None)
        page.goto(args.url, wait_until="domcontentloaded", timeout=90000)
        start = time.time()
        clicked = False
        last = 0.0
        cf_clicks = 0
        last_cf = 0.0
        while time.time() - start < args.seconds:
            page.wait_for_timeout(1000)
            if args.cf and time.time() - start > 5 and cf_clicks < 4 and time.time() - last_cf > 10:
                for fr in page.frames:
                    if "challenges.cloudflare.com" in fr.url:
                        try:
                            el = fr.locator("input[type=checkbox], label").first
                            if el.count():
                                el.click(timeout=2000)
                                cf_clicks += 1
                                last_cf = time.time()
                                log(f"clicked the Cloudflare frame element ({cf_clicks})")
                                break
                        except Exception as e:  # noqa: BLE001
                            log("cf click:", str(e)[:120])
                            last_cf = time.time()
            if args.click and not clicked and time.time() - start > 3:
                try:
                    loc = page.get_by_text(args.click, exact=False).first
                    loc.click(timeout=3000)
                    clicked = True
                    log("clicked", args.click)
                except Exception:  # noqa: BLE001
                    pass
            if time.time() - last >= 5:
                last = time.time()
                try:
                    title = page.title()
                    url = page.url
                    links = page.evaluate(
                        """() => [...document.querySelectorAll('a[href]')].map(a => a.href)
                              .filter(h => /mediafire|drive\\.google|pixeldrain|mega\\.nz|1fichier|pixeldrain/i.test(h))"""
                    )
                    log(f"[{time.time() - start:5.1f}s] {title[:50]!r} {url[:120]} hits={links[:4]}")
                except Exception as e:  # noqa: BLE001
                    log(f"[{time.time() - start:5.1f}s] state error: {e}")
        log("final:", page.url)
        for line in seen[-12:]:
            log("  seen", line)
        browser.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
