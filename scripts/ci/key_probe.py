#!/usr/bin/env python3
"""Probe public sources for a Super Mario Galaxy (Switch) ticket / title key.

The NSP cached on the `smg1-dump` release is ticketless, so its Program NCAs stay
title-key encrypted until a ticket (or the per-title key) turns up. This script
only reads public pages and prints what it finds; no keys are written to the repo.
"""

import json
import os
import re
import struct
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
    for line in lines[:200]:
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


TAIL = 1 << 20
CD_ENTRY = struct.Struct("<4sHHHHHHIIIHHHHHII")   # central directory header through the local header offset


def central_directory(url, size):
    """{name: entry} from a remote ZIP's central directory over Range (ZIP64 records included)."""
    tail = range_get(url, max(0, size - TAIL), size - 1)
    at = tail.rfind(b"PK\x05\x06")
    if at < 0 or at + 22 > len(tail):
        raise RuntimeError("no end-of-central-directory record in the tail")
    cd_size, cd_off = struct.unpack_from("<II", tail, at + 12)
    loc = tail.rfind(b"PK\x06\x07", 0, at)
    if loc >= 0:
        zip64_off = struct.unpack_from("<Q", tail, loc + 8)[0]
        head = range_get(url, zip64_off, zip64_off + 55)
        if head[:4] != b"PK\x06\x06":
            raise RuntimeError("ZIP64 record missing where its locator points")
        cd_size = struct.unpack_from("<Q", head, 40)[0]
        cd_off = struct.unpack_from("<Q", head, 48)[0]
    if not cd_size or not cd_off or cd_off + cd_size > size:
        raise RuntimeError(f"bad central directory offset {cd_off} size {cd_size}")
    cd = range_get(url, cd_off, cd_off + cd_size - 1)
    entries, p = {}, 0
    while p + CD_ENTRY.size <= len(cd) and cd[p:p + 4] == b"PK\x01\x02":
        (_, _, _, _, method, _, _, _, csize, usize, nlen, elen, clen, _, _, _, loff) = CD_ENTRY.unpack_from(cd, p)
        name = cd[p + CD_ENTRY.size:p + CD_ENTRY.size + nlen].decode("utf-8", errors="replace")
        extra = cd[p + CD_ENTRY.size + nlen:p + CD_ENTRY.size + nlen + elen]
        q = 0
        while q + 4 <= len(extra):
            tag, n = struct.unpack_from("<HH", extra, q)
            if tag == 1:
                vals = extra[q + 4:q + 4 + n]
                k = 0
                if usize == 0xFFFFFFFF:
                    usize = struct.unpack_from("<Q", vals, k)[0]
                    k += 8
                if csize == 0xFFFFFFFF:
                    csize = struct.unpack_from("<Q", vals, k)[0]
                    k += 8
                if loff == 0xFFFFFFFF:
                    loff = struct.unpack_from("<Q", vals, k)[0]
            q += 4 + n
        entries[name] = dict(name=name, method=method, csize=csize, usize=usize, offset=loff)
        p += CD_ENTRY.size + nlen + elen + clen
    return entries


def pfs0_listing(label, zip_url, member_substr, want=65536):
    """Read the first bytes of a stored NSP inside a remote zip and print its PFS0 entries."""
    try:
        head = urllib.request.urlopen(urllib.request.Request(zip_url, headers=UA, method="HEAD"), timeout=60)
        size = int(head.headers.get("Content-Length") or 0)
        entries = central_directory(zip_url, size)
        matches = [e for e in entries.values() if member_substr.lower() in e["name"].lower()]
        if len(matches) != 1:
            show(f"pfs0 {label}", [f"{len(matches)} members match {member_substr!r}: {[e['name'] for e in entries.values()]}"])
            return
        entry = matches[0]
        if entry["method"] != 0:
            show(f"pfs0 {label}", [f"{entry['name']} is deflated (method {entry['method']})"])
            return
        local = range_get(zip_url, entry["offset"], entry["offset"] + 29)
        nlen, elen = struct.unpack_from("<HH", local, 26)
        data = entry["offset"] + 30 + nlen + elen
        blob = range_get(zip_url, data, data + min(want, entry["usize"]) - 1)
        if blob[:4] != b"PFS0":
            show(f"pfs0 {label}", [f"not PFS0: {blob[:16]!r}"])
            return
        count = int.from_bytes(blob[4:8], "little")
        names = []
        for i in range(min(count, 2000)):
            off = 16 + i * 24
            if off + 24 > len(blob):
                break
            fsize = int.from_bytes(blob[off + 8:off + 16], "little")
            name_off = int.from_bytes(blob[off + 16:off + 20], "little")
            start = 16 + count * 24 + name_off
            end = blob.find(b"\0", start)
            name = blob[start:end].decode("utf-8", "replace") if end > 0 else "?"
            names.append(f"  {fsize:>12}  {name}{'  <== TICKET' if name.lower().endswith(('.tik', '.cert')) else ''}")
        show(f"pfs0 {label} [{entry['name']}] {entry['usize']} B, {count} entries", names[:200])
    except Exception as e:  # noqa: BLE001
        show(f"pfs0 {label}", [f"error: {e}"])


def datanodes_probe():
    url = "https://datanodes.to/axcutt6zfbu7/Super-Mario-Galaxy-Switch-XCI-Base-Game.rar"
    try:
        final, raw = get(url, limit=1_500_000, timeout=40)
        text = raw.decode("utf-8", "replace")
        out = [f"landed {final} ({len(text)} B)"]
        scripts = re.findall(r"<script([^>]*)>(.*?)</script>", text, re.S)
        out.append(f"scripts: {len(scripts)}")
        for i, (attrs, body) in enumerate(scripts):
            if "src=" in attrs:
                out.append(f"script[{i}] src {attrs.strip()[:80]}")
            else:
                out.append(f"script[{i}] ({len(body)} B): {body.strip()[:600]!r}")
        show("datanodes inline", out[:24])
    except Exception as e:  # noqa: BLE001
        show("datanodes probe", [f"error: {e}"])


def hosts_probe():
    try:
        _, raw = get("https://vik1ngf1le.online/assets/custom-lpEyLXy.js", limit=600_000, timeout=40)
        js = raw.decode("utf-8", "replace")
        i = js.find("xhr.send(")
        show("vikingfile callback", [js[max(0, i - 500):i + 1200].replace("\n", " ")])
    except Exception as e:  # noqa: BLE001
        show("vikingfile callback", [f"error: {e}"])
    try:
        _, raw = get("https://cdn.jsdelivr.net/npm/@cap.js/widget@0.1.71/cap.min.js", limit=600_000, timeout=40)
        js = raw.decode("utf-8", "replace")
        out = [f"({len(js)} B)"]
        for kw in ("challenge", "redeem", "solutions"):
            for m in list(re.finditer(re.escape(kw), js))[:2]:
                a = max(0, m.start() - 160)
                out.append(f"[{kw}] …{js[a:m.start() + 300]}…".replace("\n", " "))
        show("cap.min.js", out[:10])
    except Exception as e:  # noqa: BLE001
        show("cap.min.js", [f"error: {e}"])


def fetch(url, headers=None, limit=2_000_000, timeout=40):
    req = urllib.request.Request(url, headers={**UA, **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.headers, r.geturl(), r.read(limit)
    except Exception as e:  # noqa: BLE001 - an HTTP error still carries headers and a body
        if hasattr(e, "read"):
            return getattr(e, "code", 0), getattr(e, "headers", {}), url, e.read(limit)
        return 0, {}, url, str(e).encode()


MEGAUP_PAGE = (
    "https://megaup.net/33e647b924372dc03fd76e57b7d1277e/"
    "Super_Mario_Galaxy_%5B010099C022B96000%5D%5Bv0%5D%5Btaodung.com%5D_(2).rar"
)


def megaup_probe():
    """MegaUp: page -> download.megaup.net/?url=token -> real file? Print what each hop answers."""
    out = []
    st, hd, final, raw = fetch(MEGAUP_PAGE)
    text = raw.decode("utf-8", "replace")
    out.append(f"page HTTP {st} ({len(text)} B)")
    m = re.search(r"https://download\.megaup\.net/\?url=[^'\"]+", text)
    if not m:
        show("megaup probe", out + ["no download.megaup link in the page"])
        return
    dl = m.group(0)
    out.append(f"token link {dl[:90]}… ({len(dl)} B)")
    for label, url in (("encoded +", dl.replace("+", "%2B")), ("literal +", dl)):
        st2, hd2, final2, raw2 = fetch(url, {"Referer": MEGAUP_PAGE, "Accept": "text/html,application/xhtml+xml"})
        body = raw2.decode("utf-8", "replace")
        keys = ("location", "content-type", "content-length", "content-disposition", "cf-mitigated", "server")
        hs = {k: v for k, v in hd2.items() if k.lower() in keys}
        out.append(f"[{label}] HTTP {st2} {final2[:90]} {hs} {len(body)} B")
        out.append("  body: " + body[:700].replace("\n", " "))
        if st2 == 200:
            urls = re.findall(r"https?://[^\"'\s<>\\]+", body)
            keep = sorted(set(u for u in urls if any(x in u for x in ("megaup", ".rar", "download", "cloudflare", "gstatic"))))
            out.append("  urls: " + " | ".join(u[:140] for u in keep[:12]))
    show("megaup probe", out)


def sendnow_probe():
    """Send.now: where does the page's Download button point, and what does that answer?"""
    page = "https://send.now/jniwb4w0jipm"
    out = []
    st, hd, final, raw = fetch(page)
    text = raw.decode("utf-8", "replace")
    out.append(f"page HTTP {st} ({len(text)} B) {final}")
    srcs = re.findall(r'<script[^>]+src="([^"]+)"', text)
    out.append("scripts: " + " ".join(srcs[:10]))
    for pat in (r"/api/[A-Za-z0-9_/\-]+", r"https?://[a-z0-9.\-]*send\.now[^\"'\s<>]*"):
        hits = sorted(set(re.findall(pat, text)))
        out.append(f"{pat}: " + " | ".join(hits[:14]))
    inline = re.findall(r"<script[^>]*>(.*?)</script>", text, re.S)
    for i, body in enumerate(inline[:6]):
        if body.strip():
            out.append(f"inline[{i}]: {body.strip()[:600]!r}")
    for cand in ("https://send.now/api/file/jniwb4w0jipm", "https://send.now/api/files/jniwb4w0jipm",
                 "https://send.now/api/download/jniwb4w0jipm", "https://send.now/download/jniwb4w0jipm",
                 "https://send.now/jniwb4w0jipm/download"):
        s2, h2, f2, b2 = fetch(cand, limit=20000)
        keys = {k: v for k, v in h2.items() if k.lower() in ("content-type", "content-length", "location", "content-range")}
        out.append(f"{cand}: HTTP {s2} {keys} {len(b2)} B {b2[:200]!r}")
    show("send.now probe", out)


def zip_member_bytes(url, entry, limit=8 << 20):
    """Fetch one member of a remote zip by Range and inflate it (method 0 stored, 8 deflate)."""
    import zlib
    local = range_get(url, entry["offset"], entry["offset"] + 29)
    nlen, elen = struct.unpack_from("<HH", local, 26)
    data_at = entry["offset"] + 30 + nlen + elen
    blob = range_get(url, data_at, data_at + min(entry["csize"], limit) - 1)
    if entry["method"] == 0:
        return blob
    if entry["method"] == 8:
        return zlib.decompressobj(-15).decompress(blob)
    return b""


def eden_zip_probe():
    """edenstorage_202612 (uploaded 2026-12-30): its zip's title.keys member."""
    ident, name = "edenstorage_202612", "miscellaneous.zip"
    url = f"https://archive.org/download/{ident}/{name}"
    try:
        head = urllib.request.urlopen(urllib.request.Request(url, headers=UA, method="HEAD"), timeout=60)
        size = int(head.headers.get("Content-Length") or 0)
        entries = central_directory(url, size)
        names = sorted(entries.keys())
        show(f"zip {ident}/{name} ({size} B, {len(entries)} members)", names)
        want = [e for e in entries.values()
                if re.search(r"(?i)(\.keys?$|key|firmware|22\.1|prod|title)", e["name"])]
        out = []
        for e in want:
            if e["usize"] > 4 << 20:
                out.append(f"{e['name']}: {e['usize']} B, skipped (too big)")
                continue
            try:
                data = zip_member_bytes(url, e).decode("utf-8", "replace")
            except Exception as exc:  # noqa: BLE001
                out.append(f"{e['name']}: read error {exc}")
                continue
            lines = [l for l in data.splitlines() if "=" in l]
            hits, ids = [], []
            for line in lines:
                low = line.lower()
                if "010099c022b96" in low:
                    k, _, v = line.partition("=")
                    v = v.strip()
                    hits.append(f"MATCH {k.strip()} = {v[:6]}… ({len(v)} hex chars)")
                elif re.match(r"^[0-9a-fA-F]{16}\s*=", line.strip()):
                    ids.append(line.split("=")[0].strip()[:16])
            out.append(f"{e['name']}: {e['usize']} B, {len(data.splitlines())} lines, {len(lines)} with '=', "
                       f"{len(ids)} title ids, {len(hits)} match(es)")
            if hits:
                out.extend("  " + h for h in hits)
            if ids:
                out.append("  ids: " + ", ".join(sorted(set(ids))[:30]))
        show("edenstorage title.keys probe", out)
    except Exception as e:  # noqa: BLE001
        show("edenstorage zip probe", [f"error: {e}"])


def taodung_keys_probe():
    """taodung's prodkeys/firmware/tools page: does it offer a title.keys (with the 2025 games)?"""
    import base64
    page = "https://taodung.com/nintendo-switch-prodkeys-firmware-eden-emulator/"
    st, hd, final, raw = fetch(page)
    text = raw.decode("utf-8", "replace")
    out = [f"page HTTP {st} ({len(text)} B) {final}"]
    for m in re.finditer(r"(?i)(title[._ ]?keys?|prod\.keys|prodkeys|titlekeys)", text):
        a = max(0, m.start() - 80)
        out.append("ctx: " + text[a:m.start() + 120].replace("\n", " "))
    links = []
    for m in re.finditer(r'data-tt-b64="([^"]+)"[^>]*>([^<]*)<', text):
        b = m.group(1).replace("-", "+").replace("_", "/")
        b += "=" * (-len(b) % 4)
        try:
            url = base64.b64decode(b)[::-1].decode("utf-8", "replace").replace("&amp;", "&")
        except Exception:  # noqa: BLE001
            url = "?"
        links.append(f"{m.group(2).strip()[:24]} -> {url[:150]}")
    out += links[:60]
    show("taodung prodkeys page", out[:80])


def release_echo():
    """Print the latest fetch.txt / report.txt the smg1-xci lane left on the probe release."""
    tok = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    try:
        import urllib.request as u
        h = {"User-Agent": "key-probe", "Accept": "application/vnd.github+json"}
        if tok:
            h["Authorization"] = f"Bearer {tok}"
        req = u.Request("https://api.github.com/repos/Coolsbiii/super-mario-galaxy-pc/releases/tags/probe", headers=h)
        with u.urlopen(req, timeout=40) as r:
            rel = json.loads(r.read())
        rel_assets = {a["name"]: a for a in rel.get("assets", [])}
        show("release assets", [f"{a['name']} {a['size']} B {a.get('updated_at')}" for a in rel.get("assets", [])])
        for name in ("fetch.txt", "megaup-fetch.txt"):
            asset = rel_assets.get(name)
            if not asset:
                continue
            req = u.Request(asset["url"], headers={**h, "Accept": "application/octet-stream"})
            with u.urlopen(req, timeout=60) as r:
                body = r.read(300_000).decode("utf-8", "replace")
            lines = body.splitlines()
            keep = []
            keys = ("link:", "opened", "launch:", "hop:", "mouse click", "token=", "CAPMSG", "no download",
                    "req: POST", "resp: 200 https://cap.", "resp: 403", "resp: 200 https://cdn.jsdelivr",
                    "saved", "probe:", "download error", "download event:", "title=", "text=",
                    "Traceback", "HTTPError", "Error", "error")
            for line in lines:
                if any(k in line for k in keys):
                    keep.append(line[:200])
            tail = keep[-30:]
            show(f"release asset {asset['name']} ({asset['size']} B, {asset.get('updated_at')}; {len(lines)} lines)",
                 tail[:30])
    except Exception as e:  # noqa: BLE001
        show("release echo", [f"error: {e}"])


def cap_instr_probe():
    """Ask Cap for a challenge and decode the instrumentation script it hands out."""
    import base64
    import zlib
    out = []
    try:
        req = urllib.request.Request(
            "https://cap.vikingfile.com/c117c2301f/challenge", data=b"",
            headers={**UA, "Content-Type": "application/json", "Origin": "https://vik1ngf1le.online",
                     "Referer": "https://vik1ngf1le.online/"}, method="POST")
        with urllib.request.urlopen(req, timeout=40) as r:
            body = json.loads(r.read())
        out.append(f"keys: {sorted(body.keys())} format={body.get('format')}")
        ch = body.get("challenges")
        if ch is None and "challenge" in body:
            out.append(f"format1 challenge: {json.dumps(body)[:400]}")
            ch = []
        for c in ch or []:
            proto = c.get("protocol")
            payload = c.get("payload") or {}
            out.append(f"protocol {proto}: payload keys {sorted(payload.keys())} "
                       f"{ {k: (str(v)[:60] if not isinstance(v, str) or len(v) < 80 else str(v)[:60] + '…') for k, v in payload.items()} }")
            blob = c.get("payload", {}).get("blob")
            if isinstance(blob, str):
                try:
                    js = zlib.decompressobj(-15).decompress(base64.b64decode(blob)).decode("utf-8", "replace")
                    out.append(f"instrumentation script ({len(js)} chars)")
                    for kw in ("automated_browser", "natives_tampered", "webdriver", "a_stealth_descriptors",
                               "a_probe_incomplete", "a_software_renderer", "a_signals_tamper", "fnToString",
                               "toStringProxy", "headless"):
                        for m in list(re.finditer(re.escape(kw), js))[:2]:
                            a = max(0, m.start() - 300)
                            out.append(f"[{kw} @{m.start()}] …{js[a:m.start() + 500]}…")
                except Exception as exc:  # noqa: BLE001
                    out.append(f"blob decode failed: {exc}")
    except Exception as e:  # noqa: BLE001
        out.append(f"error: {e}")
    show("cap instrumentation probe", out)


def indapk_shortlink_probe():
    """The indapk 5-second link page: where does its script send the browser?"""
    out = []
    for slug in ("UpYQ", "edkh", "vln2EQi"):
        url = f"https://link.indapk.com/{slug}"
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=30) as r:
                body = r.read(300000).decode("utf-8", "replace")
            out.append(f"== {slug} HTTP {r.status} {r.geturl()} ({len(body)} B)")
            srcs = re.findall(r"<script[^>]+src=[\"']([^\"']+)[\"']", body)
            out.append("  scripts: " + " ".join(srcs[:10]))
            inline = re.findall(r"<script[^>]*>(.*?)</script>", body, re.S)
            for i, code in enumerate(inline):
                code = code.strip()
                if not code:
                    continue
                if "app_vars" in code or re.search(r"location|href|setTimeout|setInterval|atob|eval|redirect|window\.open|refresh", code, re.I):
                    out.append(f"  inline[{i}] ({len(code)} B): {code[:1500]}")
            for m in re.finditer(r"(?i)(?:data-[a-z-]*(?:url|href|link)[a-z-]*|id=[\"']?(?:go|btn|link)[^ >]*)[^>]{0,200}", body):
                out.append("  attr: " + m.group(0)[:200])
            for m in re.finditer(r"(?i)(mediafire|drive\.google|pixeldrain|mega\.nz|1fichier)[^\s\"'<>]{0,120}", body):
                out.append("  link: " + m.group(0)[:180])
        except Exception as e:  # noqa: BLE001
            out.append(f"== {slug}: error {e}")
    show("indapk shortlink pages", out)


def akira_probe():
    """AkiraBox is not behind Cloudflare: look for the API endpoints its download page calls."""
    page = "https://akirabox.to/qPez4Bog5mOY/file"
    out = []
    st, hd, final, raw = fetch(page)
    text = raw.decode("utf-8", "replace")
    out.append(f"page HTTP {st} ({len(text)} B) {final}")
    out.append("apis on page: " + " | ".join(sorted(set(re.findall(r"/api/[A-Za-z0-9_/\-]+", text)))[:20]))
    srcs = re.findall(r'src="([^"]+\.js[^"]*)"', text)
    out.append(f"scripts: {len(srcs)}")
    seen = set()
    for src in srcs[:40]:
        url = src if src.startswith("http") else "https://akirabox.to" + src
        if url in seen:
            continue
        seen.add(url)
        try:
            s2, h2, f2, body = fetch(url, limit=1_500_000)
            js = body.decode("utf-8", "replace")
            hits = sorted(set(re.findall(r"/api/[A-Za-z0-9_/\-\.]+", js)))
            if hits:
                out.append(f"{url.rsplit('/', 1)[-1]} ({len(js)} B): " + " ".join(hits[:30]))
            for kw in ("download_url", "downloadUrl", "get-download", "file_url", "direct-link"):
                if kw in js:
                    out.append(f"  {url.rsplit('/', 1)[-1]} mentions {kw}")
        except Exception as e:  # noqa: BLE001
            out.append(f"{url}: err {str(e)[:80]}")
    show("akirabox probe", out)


def prodkeys_io_probe():
    """prodkeys.io's keys zips: read their title.keys and look for the Galaxy 1 rights ids."""
    import io
    import zipfile
    urls = [
        "https://prodkeys.io/wp-content/uploads/2026/12/ProdKeys_23.5.0.zip",
        "https://prodkeys.io/wp-content/uploads/2026/11/prod-keys-23.0.1.zip",
        "https://prodkeys.io/wp-content/uploads/2026/09/ProdKeys.-v22.5.0.zip",
        "https://prodkeys.io/wp-content/uploads/2026/04/ProdKeys-v22.1.0.zip",
        "https://prodkeys.io/wp-content/uploads/2026/02/ProdKeys.io-21.2.0.zip",
        "https://prodkeys.io/wp-content/uploads/2025/11/Prodkeys.io_v21-0-0.zip",
        "https://prodkeys.io/wp-content/uploads/2025/11/Prodkeys.io_v20.5.0.zip",
    ]
    out = []
    for url in urls:
        try:
            st, hd, final, blob = fetch(url, limit=4_000_000)
            zf = zipfile.ZipFile(io.BytesIO(blob))
            names = zf.namelist()
            hits, info = [], []
            for name in names:
                if not name.lower().endswith("title.keys"):
                    continue
                text = zf.read(name).decode("utf-8", "replace")
                lines = [l for l in text.splitlines() if "=" in l]
                for line in lines:
                    low = line.lower()
                    if "010099c022" in low:
                        k, _, v = line.partition("=")
                        hits.append(f"MATCH {k.strip()} = {v.strip()[:6]}… ({len(v.strip())} hex)")
                info.append(f"{name}: {len(lines)} entries")
            out.append(f"{url.rsplit('/', 1)[-1]}: HTTP {st} zip {names[:6]} " + "; ".join(info) +
                       ((" || " + " | ".join(hits)) if hits else " (no 010099c022)"))
        except Exception as e:  # noqa: BLE001
            out.append(f"{url.rsplit('/', 1)[-1]}: {str(e)[:120]}")
    show("prodkeys.io keys zips", out)


def megaup_api_probe():
    """MegaUp's own scripts: is there an API or endpoint that gives the file link without the CF hop?"""
    page = ("https://megaup.net/a4fa21222329c5284483a14c346a4736/"
            "Super_Mario_Galaxy_%5B010099C022B96800%5D%5Bv327680%5D%5Btaodung.com%5D.rar")
    out = []
    try:
        st, hd, final, raw = fetch(page)
        text = raw.decode("utf-8", "replace")
        out.append(f"page HTTP {st} ({len(text)} B)")
        srcs = re.findall(r'src="([^"]+\.js[^"]*)"', text)
        out.append(f"scripts: {len(srcs)}")
        for s in srcs[:12]:
            url = s if s.startswith("http") else "https://megaup.net" + ("" if s.startswith("/") else "/") + s
            try:
                s2, h2, f2, body = fetch(url, limit=1_500_000)
                js = body.decode("utf-8", "replace")
                hits = sorted(set(re.findall(r'["\'](/[a-z0-9_\-/]*(?:api|dl|download|link|file)[a-z0-9_\-/]*)["\']', js, re.I)))
                out.append(f"{url.rsplit('/', 1)[-1]} ({len(js)} B): " + " ".join(hits[:20]))
            except Exception as e:  # noqa: BLE001
                out.append(f"{url}: err {str(e)[:80]}")
        inline = re.findall(r"<script[^>]*>(.*?)</script>", text, re.S)
        for i, code in enumerate(inline):
            if re.search(r"download|megaup|ajax|fetch", code, re.I):
                out.append(f"inline[{i}]: {code.strip()[:400]!r}")
    except Exception as e:  # noqa: BLE001
        out.append(f"error {e}")
    show("megaup api probe", out[:60])


if __name__ == "__main__":
    megaup_api_probe()
    sys.exit(0)
