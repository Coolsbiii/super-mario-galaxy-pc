#!/usr/bin/env python3
"""Probe public sources for a Super Mario Galaxy (Switch) ticket / title key.

The NSP cached on the `smg1-dump` release is ticketless, so its Program NCAs stay
title-key encrypted until a ticket (or the per-title key) turns up. This script
only reads public pages and prints what it finds; no keys are written to the repo.
"""

import json
import os
import re
import sys
import urllib.parse
import urllib.request

UA = {"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Safari/537.36"}
WANT = re.compile(r"(?i)(mario|010099|title\.keys|\.tik$|ticket)")


def get(url, limit=6_000_000, timeout=40):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(limit)
        return r.geturl(), data


def show(title, lines):
    print(f"\n== {title} ==")
    if not lines:
        print("  (nothing)")
    for line in lines[:60]:
        print(" ", line)


def archive_metadata(ident):
    try:
        _, raw = get(f"https://archive.org/metadata/{ident}")
        meta = json.loads(raw)
    except Exception as e:  # noqa: BLE001 - a failed public probe is data, not fatal
        show(f"archive.org {ident}", [f"error: {e}"])
        return
    files = [f.get("name", "") for f in meta.get("files", [])]
    hits = [f"{n}  {next((x.get('size') for x in meta['files'] if x.get('name') == n), '?')}" for n in files if WANT.search(n)]
    show(f"archive.org {ident} ({len(files)} files)", hits or [f"no matching names; sample: {', '.join(files[:8])}"])


def archive_search(q):
    try:
        _, raw = get(
            "https://archive.org/advancedsearch.php?q="
            + urllib.parse.quote(q)
            + "&fl%5B%5D=identifier&fl%5B%5D=title&rows=25&output=json",
            limit=200_000,
        )
        docs = json.loads(raw)["response"]["docs"]
    except Exception as e:  # noqa: BLE001
        show(f"archive.org search {q!r}", [f"error: {e}"])
        return
    show(f"archive.org search {q!r}", [f"{d.get('identifier')} | {d.get('title')}" for d in docs])


def switchromsz_chain():
    """Follow the ROM page's download buttons and print where each hop points."""
    try:
        url, raw = get("https://switchromsz.com/download/super-mario-galaxy-switch/0/")
    except Exception as e:  # noqa: BLE001
        show("switchromsz SMG page", [f"error: {e}"])
        return
    html = raw.decode("utf-8", "replace")
    links = re.findall(r'https?://[^"\'\s<>]+', html)
    interesting = [l for l in links if any(k in l for k in ("findingsolutionsetup", "click", "download", "dl.", "mediafire", "mega", "1fich", "drive.google", "dropbox", "gofile", "pixeldrain", "workupload", "swisstransfer"))]
    show("switchromsz SMG download page", sorted(set(interesting)))
    for hop in sorted(set(l for l in interesting if "findingsolutionsetup" in l))[:2]:
        try:
            final, body = get(hop, limit=200_000)
            text = body.decode("utf-8", "replace")
            found = re.findall(r'https?://[^"\'\s<>\\]+', text)
            keep = [u for u in found if any(k in u for k in ("mediafire", "mega", "1fich", "drive.google", "gofile", "pixeldrain", "download", ".nsp", ".zip"))]
            show(f"redirector {hop}", [f"landed: {final}"] + sorted(set(keep))[:20] + [f"html_len={len(text)} sample={text[:160]!r}"])
        except Exception as e:  # noqa: BLE001
            show(f"redirector {hop}", [f"error: {e}"])


def telegram_preview():
    for query in ("Super Mario Galaxy", "010099C022B96800"):
        try:
            url, raw = get("https://t.me/s/nintendo_switch_game_1?q=" + urllib.parse.quote(query), limit=900_000)
            text = raw.decode("utf-8", "replace")
            msgs = re.findall(r'data-post="nintendo_switch_game_1/(\d+)".*?tgme_widget_message_text[^>]*>(.*?)</div>', text, re.S)
            links = re.findall(r'https?://[^"\'\s<>]+', text)
            keep = [l for l in links if any(k in l for k in ("mediafire", "mega", "1fich", "drive.google", "gofile", "pixeldrain", "workupload", "uploadhaven", "swisstransfer", "qiwi", "cloud", ".nsp"))]
            out = [f"{i}: {re.sub('<[^>]+>', ' ', m).strip()[:140]}" for i, m in msgs[:10]]
            show(f"telegram preview {query!r}", [f"landed: {url}"] + out + sorted(set(keep))[:20])
        except Exception as e:  # noqa: BLE001
            show(f"telegram preview {query!r}", [f"error: {e}"])


def github_file(repo, path, needle):
    try:
        _, raw = get(f"https://raw.githubusercontent.com/{repo}/main/{path}", limit=3_000_000)
        lines = [l for l in raw.decode("utf-8", "replace").splitlines() if needle.lower() in l.lower()]
        show(f"github {repo}/{path} contains {needle!r}", lines[:30])
    except Exception as e:  # noqa: BLE001
        show(f"github {repo}/{path}", [f"error: {e}"])


def sevenz_keys():
    """Pull the small 7z keys bundle from archive.org and look for our title ids."""
    import subprocess
    import tempfile
    url = "https://archive.org/download/nintendo-switch-prodinfo-aes-prod-dev-title-keys/Nintendo%20-%20Switch%20-%20PRODINFO%20-%20AES%20Prod%20-%20Dev%20-%20Title%20Keys.7z"
    try:
        _, blob = get(url, limit=4_000_000)
        with tempfile.TemporaryDirectory() as d:
            archive = f"{d}/keys.7z"
            with open(archive, "wb") as fh:
                fh.write(blob)
            subprocess.run(["7z", "x", "-y", f"-o{d}/out", archive], check=True, stdout=subprocess.DEVNULL)
            out = []
            for root, _, names in os.walk(f"{d}/out"):
                for name in names:
                    path = os.path.join(root, name)
                    out.append(f"file: {os.path.relpath(path, d + '/out')} ({os.path.getsize(path)} B)")
                    try:
                        text = open(path, "r", errors="replace").read()
                    except Exception:  # noqa: BLE001 - binary members are listed, not read
                        continue
                    for line in text.splitlines():
                        low = line.lower()
                        if "010099c022b96000" in low or "010099c022b96800" in low:
                            out.append(f"MATCH {name}: {line.strip()}")
            show("nintendo-switch-prodinfo keys 7z", out)
    except Exception as e:  # noqa: BLE001
        show("nintendo-switch-prodinfo keys 7z", [f"error: {e}"])


def range_get(url, start, end, timeout=60):
    req = urllib.request.Request(url, headers={**UA, "Range": f"bytes={start}-{end}"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        if r.status != 206:
            raise RuntimeError(f"range not honoured: HTTP {r.status}")
        return r.read(end - start + 1)


def zip_listing(ident, name):
    """Read the tail of a ZIP over Range and list what its central directory holds."""
    url = f"https://archive.org/download/{ident}/{urllib.parse.quote(name)}"
    try:
        head = urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD"), timeout=60)
        size = int(head.headers.get("Content-Length") or 0)
        tail_len = min(size, 6_000_000)
        blob = range_get(url, size - tail_len, size - 1)
        names = []
        for m in re.finditer(rb"PK\x01\x02", blob):
            off = m.start()
            nlen = int.from_bytes(blob[off + 28:off + 30], "little")
            raw = blob[off + 46:off + 46 + nlen]
            names.append(raw.decode("cp437", "replace"))
        prefixes = {}
        for n in names:
            key = "/".join(n.split("/")[:3])
            prefixes[key] = prefixes.get(key, 0) + 1
        top = sorted(prefixes.items(), key=lambda kv: -kv[1])[:18]
        hits = [n for n in names if re.search(r"(?i)(\.exe$|\.nsp$|\.tik$|\.npdm$|/main$|/sdk$|subsdk|exefs|romfs|hagi|010099|\.dll$)", n)]
        show(
            f"zip {ident}/{name} ({size} B, {len(names)} names in tail)",
            [f"sample: {', '.join(names[:6])}"]
            + [f"{k}  x{v}" for k, v in top]
            + sorted(hits)[:60],
        )
    except Exception as e:  # noqa: BLE001
        show(f"zip {ident}/{name}", [f"error: {e}"])


def shortlinks():
    """Resolve the indapk SMG page's sfl.gl / link.indapk.com buttons to their landing URLs."""
    urls = [f"https://sfl.gl/{s}" for s in ("W9ECbt", "JXcQ3", "Ljhy", "xwlehxnl", "gT0M3n24", "l9s4wC")]
    urls += [f"http://link.indapk.com/{s}" for s in ("vln2EQi", "UpYQ", "R03Ug", "edkh", "15Ox", "W93X9", "PK31f", "teRhuwy", "3ptO", "5PRH")]
    out = []
    for u in urls:
        try:
            final, body = get(u, limit=80_000, timeout=25)
            text = body.decode("utf-8", "replace")
            targets = re.findall(r'https?://[^"\'\s<>\\]+', text)
            keep = [t for t in targets if re.search(r"(?i)(drive\.google|mediafire|mega\.nz|pixeldrain|1fichier|gofile|dropbox|terabox|workupload|sfl\.gl|link\.indapk|indapk)", t)]
            out.append(f"{u} -> {final} | {sorted(set(keep))[:4]}")
        except Exception as e:  # noqa: BLE001
            out.append(f"{u} -> error {e}")
    show("indapk shortlinks", out)


def pfs0_listing(label, url, want=65536):
    """Read the start of an NSP (PFS0) and print every entry name, marking ticket/cert ones."""
    try:
        req = urllib.request.Request(url, headers=UA)
        with urllib.request.urlopen(req, timeout=90) as r:
            head = r.read(want)
        if head[:4] != b"PFS0":
            show(f"pfs0 {label}", [f"not PFS0: {head[:16]!r}"])
            return
        count = int.from_bytes(head[4:8], "little")
        strtab = int.from_bytes(head[8:12], "little")
        entries = []
        for i in range(min(count, 2000)):
            off = 16 + i * 24
            if off + 24 > len(head):
                break
            size = int.from_bytes(head[off + 8:off + 16], "little")
            name_off = int.from_bytes(head[off + 16:off + 20], "little")
            name_start = 16 + count * 24 + name_off
            name_end = head.find(b"\0", name_start)
            name = head[name_start:name_end].decode("utf-8", "replace") if name_end > 0 else "?"
            entries.append((name, int.from_bytes(head[off:off + 8], "little"), size))
        lines = [f"{c} entries, {len(entries)} listed"]
        for name, _o, size in entries:
            mark = " <== TICKET" if name.lower().endswith((".tik", ".cert")) else ""
            lines.append(f"  {name}  {size}{mark}")
        show(f"pfs0 {label}", lines[:220])
    except Exception as e:  # noqa: BLE001
        show(f"pfs0 {label}", [f"error: {e}"])


if __name__ == "__main__":
    base = "https://archive.org/download/010099-c-022-b-96000-0100-fd-8022-daa-000/%5B010099C022B96000%5D%20-%20%5B0100FD8022DAA000%5D.zip/"
    pfs0_listing("galaxy2 nsp", base + "%5B0100FD8022DAA000%5D%20%5Bv131072%5D%20%281G%2B1U%29.nsp")
    pfs0_listing("galaxy1 nsp", base + "%5B010099C022B96000%5D%20%5Bv131072%5D%20%281G%2B1U%29.nsp")
    sys.exit(0)
