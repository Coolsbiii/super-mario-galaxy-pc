#!/usr/bin/env python3
"""AkiraBox when its API wants a captcha: open the page in Chromium and capture the JSON reply.

The page calls POST /api/files/<id>/download itself once its countdown and Turnstile are done;
this script watches that reply for the signed {url}, then downloads the file with parallel
ranges exactly like akira_get.py.

    python scripts/ci/akira_browser_get.py <file id> <out file>

VIKING_HEADED=1 runs headed (under xvfb-run on CI).
"""

import argparse
import os
import sys
import time
from pathlib import Path

import akira_get


def log(*a):
    print(*a, flush=True)


def resolve_browser(file_id, timeout_s=150):
    try:
        from patchright.sync_api import sync_playwright
        engine = "patchright"
    except Exception:  # noqa: BLE001
        from playwright.sync_api import sync_playwright
        engine = "playwright"

    headed = os.environ.get("VIKING_HEADED", "") == "1"
    with sync_playwright() as p:
        ctx = None
        try:
            profile = Path("build/akira-profile")
            profile.mkdir(parents=True, exist_ok=True)
            ctx = p.chromium.launch_persistent_context(
                str(profile), headless=not headed, locale="en-US",
                viewport={"width": 1280, "height": 900},
                args=["--no-sandbox", "--disable-dev-shm-usage"],
            )
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
        except Exception as e:  # noqa: BLE001
            log(f"persistent launch failed ({str(e)[:120]}); plain launch")
            browser = p.chromium.launch(headless=not headed, ignore_default_args=["--enable-automation"],
                                        args=["--no-sandbox", "--disable-dev-shm-usage",
                                              "--disable-blink-features=AutomationControlled"])
            ctx = browser.new_context(viewport={"width": 1280, "height": 900}, locale="en-US")
            page = ctx.new_page()
        log(f"launch: headed={headed} engine={engine}")
        page.on("console", lambda m: log("console:", m.type, m.text[:200]) if m.type in ("error", "warning") else None)
        found = {}

        def on_resp(r):
            if f"/api/files/{file_id}/download" in r.url and r.request.method == "POST":
                try:
                    data = r.json()
                except Exception:  # noqa: BLE001
                    try:
                        data = {"raw": r.text()[:200]}
                    except Exception as e2:  # noqa: BLE001
                        log("download reply unreadable:", str(e2)[:120])
                        return
                found["json"] = data
                log("download reply:", r.status, sorted(data.keys()), str(data.get("url", data))[:120])

        page.on("response", on_resp)
        page.goto(f"https://akirabox.to/{file_id}/file", wait_until="domcontentloaded", timeout=90000)
        start = time.time()
        clicks = 0
        last = 0.0
        last_click = 0.0
        frames_logged = False
        while time.time() - start < timeout_s:
            page.wait_for_timeout(1000)
            if (found.get("json") or {}).get("url"):
                break
            if not frames_logged and time.time() - start > 4:
                frames_logged = True
                log("frames:", [f.url[:100] for f in page.frames])
                try:
                    info = page.evaluate(
                        """() => [...document.querySelectorAll('iframe')].map(i => {
                            const r = i.getBoundingClientRect();
                            return { src: (i.src || '').slice(0, 70), x: r.x, y: r.y, w: r.width, h: r.height };
                        })"""
                    )
                    log("iframes:", str(info)[:500])
                except Exception as e:  # noqa: BLE001
                    log("iframe info:", str(e)[:120])
            if time.time() - start > 6 and clicks < 3 and time.time() - last_click > 20:
                last_click = time.time()
                try:
                    box = None
                    try:
                        loc = page.locator('iframe[src*="challenges.cloudflare.com"]')
                        if loc.count():
                            bb = loc.first.bounding_box()
                            if bb:
                                box = {"x": bb["x"], "y": bb["y"], "w": bb["width"], "h": bb["height"]}
                    except Exception:  # noqa: BLE001
                        box = None
                    if not box:
                        box = page.evaluate(
                            """() => {
                                let f = [...document.querySelectorAll('iframe')]
                                    .find(i => (i.src || '').includes('challenges.cloudflare.com'));
                                if (!f) f = [...document.querySelectorAll('iframe')]
                                    .find(i => i.getBoundingClientRect().width > 50);
                                if (!f) return null;
                                const r = f.getBoundingClientRect();
                                return { x: r.x, y: r.y, w: r.width, h: r.height };
                            }"""
                        )
                    if box and box["w"] > 0:
                        clicks += 1
                        log(f"clicking the Turnstile widget at {box['x'] + 24:.0f},{box['y'] + box['h'] / 2:.0f} ({clicks})")
                        page.mouse.click(box["x"] + 24, box["y"] + box["h"] / 2)
                    else:
                        for fr in page.frames:
                            if "challenges.cloudflare.com" in fr.url:
                                clicks += 1
                                log(f"frame click fallback ({clicks})")
                                fr.locator("body").click(position={"x": 30, "y": 32}, force=True)
                                break
                except Exception as e:  # noqa: BLE001
                    log("turnstile click:", str(e)[:140])
            if time.time() - last >= 6:
                last = time.time()
                try:
                    txt = page.evaluate("() => document.querySelector('#download')?.textContent?.trim() || ''")
                    log(f"[{time.time() - start:5.1f}s] button={txt!r}")
                except Exception:  # noqa: BLE001
                    pass
        cookies = ctx.cookies()
        try:
            ua = page.evaluate("() => navigator.userAgent")
        except Exception:  # noqa: BLE001
            ua = akira_get.UA
        try:
            ctx.close()
        except Exception:  # noqa: BLE001
            pass
    return (found.get("json") or {}).get("url"), cookies, ua


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file_id")
    ap.add_argument("out", type=Path)
    args = ap.parse_args()
    link, cookies, ua = resolve_browser(args.file_id)
    if not link:
        log("no signed url captured")
        return 1
    Path("build").mkdir(exist_ok=True)
    Path("build/akira-link.txt").write_text(link + "\n", encoding="utf-8")
    headers = {"User-Agent": ua, "Referer": "https://akirabox.to/"}
    cookie = "; ".join(f"{c['name']}={c['value']}" for c in cookies)
    if cookie:
        headers["Cookie"] = cookie
    size = akira_get.download(link, args.out, headers)
    log("saved", args.out, size, "bytes")
    return 0 if size else 1


if __name__ == "__main__":
    sys.exit(main())
