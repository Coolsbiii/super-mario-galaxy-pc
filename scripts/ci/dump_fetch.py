"""Fetch the Galaxy 1 NSP from the archive.org zip and extract its ExeFS and RomFS with hactool.

The archive.org item holds one stored zip with both games' NSPs. This reads the zip's central
directory over HTTP range requests, streams the Galaxy 1 NSP out of it to build/dump/smg1.nsp,
then runs hactool on the base and update Program NCAs the NSP holds:

    hactool -t nca --exefsdir=<out>/exefs <update>.nca
    hactool -t nca --basenca=<base>.nca --romfsdir=<out>/romfs <update>.nca

Keys are read from --prod-keys (a file the workflow fetches; never committed). Tickets are read
from the NSP's own entries if it has any; --title-keys gives extra title.keys entries. No key
value is printed.

    python scripts/ci/dump_fetch.py --out build/dump --hactool build/hactool/hactool \
        --prod-keys build/keys/prod.keys
"""
import argparse
import concurrent.futures
import json
import os
import shutil
import struct
import subprocess
import sys
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

ITEM = '010099-c-022-b-96000-0100-fd-8022-daa-000'
ZIP = '[010099C022B96000] - [0100FD8022DAA000].zip'
NSP_NAME = '[010099C022B96000] [v131072] (1G+1U).nsp'
ZIP_URL = 'https://archive.org/download/' + ITEM + '/' + urllib.parse.quote(ZIP)
OTHER_HOSTS = ('ia601906.us.archive.org', 'ia801906.us.archive.org')
USER_AGENT = 'smg1-dump-fetch/1.0 (github.com/Coolsbiii/super-mario-galaxy-pc)'
BLOCK = 16 << 20
WORKERS = 8
RETRIES = 6
FS_TYPES = {b'\x01\x02': 'PFS0', b'\x00\x03': 'IVFC', b'\x04\x04': 'BKTR'}


def http_range(url, start, end, timeout=180):
    want = end - start + 1
    req = urllib.request.Request(url, headers={'Range': f'bytes={start}-{end}', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = r.read(want)
        status = r.status
    if len(data) != want:
        raise IOError(f'range {start}-{end}: got {len(data)} of {want} (status {status})')
    return data


def resolve_hosts(url):
    """The URL after archive.org's redirect, plus the item's other storage node."""
    req = urllib.request.Request(url, headers={'Range': 'bytes=0-0', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        r.read(1)
        resolved = r.geturl()
    hosts = [resolved]
    path = urllib.parse.urlsplit(resolved).path
    for host in OTHER_HOSTS:
        cand = f'https://{host}{path}'
        if cand not in hosts:
            hosts.append(cand)
    return hosts


def zip_directory(url):
    total = None
    req = urllib.request.Request(url, headers={'Range': 'bytes=0-0', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        cr = r.headers.get('Content-Range', '')
        r.read(1)
        total = int(cr.split('/')[1]) if '/' in cr else int(r.headers.get('Content-Length', 0))
    if not total:
        raise SystemExit('server gave no total size for the zip')
    tail_len = min(total, 1 << 20)
    tail = http_range(url, total - tail_len, total - 1)
    eocd = tail.rfind(b'PK\x05\x06')
    if eocd < 0:
        raise SystemExit('no EOCD in the zip tail')
    (_, _, _, n_disk, n_total, cd_size, cd_off, _) = struct.unpack_from('<4sHHHHIIH', tail, eocd)
    if n_disk == 0xFFFF or cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        loc = tail.rfind(b'PK\x06\x07', 0, eocd)
        z64_off = struct.unpack_from('<Q', tail, loc + 8)[0]
        z64 = http_range(url, z64_off, z64_off + 56 - 1)
        n_total, cd_size, cd_off = struct.unpack_from('<QQQ', z64, 32)
    cd = http_range(url, cd_off, cd_off + cd_size - 1)
    entries, p = [], 0
    for _ in range(n_total):
        if cd[p:p + 4] != b'PK\x01\x02':
            raise SystemExit(f'bad central directory record at +{p}')
        (_, _, flags, method, _, _, crc, csize, size, name_len, extra_len,
         comment_len, _, _, _, local_off) = struct.unpack_from('<HHHHHHIIIHHHHHII', cd, p + 4)
        name = cd[p + 46:p + 46 + name_len].decode('utf-8', 'replace')
        extra = cd[p + 46 + name_len:p + 46 + name_len + extra_len]
        q = 0
        while q + 4 <= len(extra):
            tag, sz = struct.unpack_from('<HH', extra, q)
            body = extra[q + 4:q + 4 + sz]
            if tag == 0x0001:
                r = 0
                if size == 0xFFFFFFFF:
                    size = struct.unpack_from('<Q', body, r)[0]; r += 8
                if csize == 0xFFFFFFFF:
                    csize = struct.unpack_from('<Q', body, r)[0]; r += 8
                if local_off == 0xFFFFFFFF:
                    local_off = struct.unpack_from('<Q', body, r)[0]; r += 8
            q += 4 + sz
        entries.append((name, method, csize, size, local_off, flags))
        p += 46 + name_len + extra_len + comment_len
    return total, entries


def data_offset(url, local_off):
    lh = http_range(url, local_off, local_off + 30 - 1)
    if lh[:4] != b'PK\x03\x04':
        raise SystemExit(f'bad local header at {local_off}')
    name_len, extra_len = struct.unpack_from('<HH', lh, 26)
    return local_off + 30 + name_len + extra_len


def download_nsp(url, start, size, dest, hosts):
    """The zip entry at byte start, size bytes, into dest; 8 workers, 16 MiB blocks, retries."""
    if dest.is_file() and dest.stat().st_size == size and dest.open('rb').read(4) == b'PFS0':
        print(f'{dest} already complete ({size} bytes)', flush=True)
        return
    blocks = (size + BLOCK - 1) // BLOCK
    print(f'downloading {size} bytes in {blocks} blocks of {BLOCK >> 20} MiB from {len(hosts)} servers', flush=True)
    with open(dest, 'wb') as f:
        f.truncate(size)
    buf = threading.Lock()
    done = {'n': 0, 'bytes': 0, 't0': time.monotonic()}

    def fetch(index):
        lo = start + index * BLOCK
        hi = min(start + size, lo + BLOCK) - 1
        want = hi - lo + 1
        last = None
        for attempt in range(RETRIES):
            host = hosts[(index + attempt) % len(hosts)]
            try:
                data = http_range(host, lo, hi)
                with open(dest, 'r+b') as f:
                    f.seek(index * BLOCK)
                    f.write(data)
                with buf:
                    done['n'] += 1
                    done['bytes'] += len(data)
                    if done['n'] % 16 == 0 or done['n'] == blocks:
                        dt = time.monotonic() - done['t0']
                        print(f'  {done["n"]}/{blocks} blocks, {done["bytes"] / 2**20:.0f} MiB, '
                              f'{done["bytes"] / 2**20 / max(dt, 0.001):.1f} MiB/s', flush=True)
                return
            except Exception as e:  # noqa: BLE001
                last = e
                time.sleep(min(30, 2 ** attempt))
        raise IOError(f'block {index} ({want} bytes) failed: {last}')

    with concurrent.futures.ThreadPoolExecutor(max_workers=WORKERS) as pool:
        list(pool.map(fetch, range(blocks)))
    if dest.stat().st_size != size:
        raise SystemExit('download size mismatch')
    with dest.open('rb') as f:
        if f.read(4) != b'PFS0':
            raise SystemExit('downloaded NSP does not start with PFS0')


def load_keys(path):
    keys = {}
    for line in Path(path).read_text().splitlines():
        body = line.split('#', 1)[0]
        if '=' in body:
            name, value = (p.strip() for p in body.split('=', 1))
            try:
                keys[name.lower()] = bytes.fromhex(value)
            except ValueError:
                pass
    return keys


def decrypt_header(raw, header_key):
    out = b''
    for i in range(6):
        ctx = Cipher(algorithms.AES(header_key), modes.XTS(i.to_bytes(16, 'big'))).decryptor()
        out += ctx.update(raw[i * 512:(i + 1) * 512]) + ctx.finalize()
    return out


def pfs0_entries(data):
    count, strings = struct.unpack_from('<II', data, 4)
    names = data[16 + count * 24:16 + count * 24 + strings]
    out = []
    for i in range(count):
        off, size, nameoff = struct.unpack_from('<QQI', data, 16 + i * 24)
        name = names[nameoff:names.index(b'\0', nameoff)].decode('utf-8', 'replace')
        out.append((name, off, size))
    return out, 16 + count * 24 + strings


def nca_summary(hdr):
    """(content_type, title_id, keygen, rights_hex, sections) from a decrypted NCA header."""
    parts = []
    for i in range(4):
        fs = hdr[0x400 + 512 * i:0x600 + 512 * i]
        start, end = struct.unpack_from('<II', hdr, 0x240 + 16 * i)
        if start or end:
            parts.append((i, fs[2:4], fs[4], start, end))
    return hdr[0x205], struct.unpack_from('<Q', hdr, 0x210)[0], max(hdr[0x206], hdr[0x220]) - 1, hdr[0x230:0x240].hex(), parts


def common_ticket_keys(nsp_path, keys):
    """{rights_id: decrypted titlekey} from any .tik entries the NSP holds (common tickets only)."""
    with open(nsp_path, 'rb') as f:
        head = f.read(1 << 20)
    entries, base = pfs0_entries(head)
    bodies = {0x10000: 0x240, 0x10001: 0x140, 0x10002: 0x80, 0x10003: 0x240, 0x10004: 0x140, 0x10005: 0x80}
    found = {}
    with open(nsp_path, 'rb') as f:
        for name, off, size in entries:
            if not name.lower().endswith('.tik'):
                continue
            f.seek(base + off)
            data = f.read(size)
            sig = struct.unpack('<I', data[:4])[0]
            body = bodies.get(sig)
            if body is None or len(data) < body + 0x180:
                print(f'ticket {name}: unrecognised signature type {sig:#x}')
                continue
            body_data = data[body:body + 0x180]
            if body_data[0x141] != 0:
                print(f'ticket {name}: personalized ticket, skipped')
                continue
            rights = body_data[0x160:0x170].hex()
            enc = body_data[0x40:0x50]
            keygen = int(rights[-2:], 16)
            titlekek = keys.get(f'titlekek_{keygen:02x}')
            if titlekek is None:
                print(f'ticket {name}: no titlekek_{keygen:02x} in prod.keys for rights id {rights}')
                continue
            dec = Cipher(algorithms.AES(titlekek), modes.ECB()).decryptor()
            found[rights] = (dec.update(enc) + dec.finalize()).hex()
            print(f'ticket {name}: common ticket for rights id {rights}', flush=True)
    return found


def run(cmd, env, log):
    print('$', ' '.join(str(c) for c in cmd), flush=True)
    p = subprocess.run([str(c) for c in cmd], env=env, capture_output=True, text=True)
    text = p.stdout + p.stderr
    log.write(text)
    log.flush()
    tail = [l for l in text.splitlines() if l.strip()]
    print('\n'.join(tail[-12:]), flush=True)
    if p.returncode:
        print(f'  exit {p.returncode}', flush=True)
    return p.returncode, text


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--out', type=Path, default=Path('build/dump'))
    ap.add_argument('--hactool', type=Path, required=True)
    ap.add_argument('--prod-keys', type=Path, required=True)
    ap.add_argument('--title-keys', type=Path, help='extra title.keys entries')
    ap.add_argument('--skip-download', action='store_true')
    args = ap.parse_args()

    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    keys = load_keys(args.prod_keys)
    nsp = out / 'smg1.nsp'

    if not args.skip_download:
        total, entries = zip_directory(ZIP_URL)
        print(f'zip {total} bytes, {len(entries)} entries', flush=True)
        target = next((e for e in entries if e[0].rsplit('/', 1)[-1] == NSP_NAME), None)
        if target is None:
            raise SystemExit(f'{NSP_NAME} not in the zip')
        name, method, csize, size, local_off, flags = target
        if method != 0:
            raise SystemExit('NSP entry is compressed; this reader needs it stored')
        start = data_offset(ZIP_URL, local_off)
        hosts = resolve_hosts(ZIP_URL)
        print('hosts:', ' '.join(h.split('/')[2] for h in hosts), flush=True)
        download_nsp(ZIP_URL, start, size, nsp, hosts)

    # --- NSP table, NCA headers, ticket keys ------------------------------------------------
    with open(nsp, 'rb') as f:
        head = f.read(1 << 20)
    entries, base = pfs0_entries(head)
    print(f'NSP: {len(entries)} entries', flush=True)
    programs = {}
    rights_needed = []
    with open(nsp, 'rb') as f:
        for name, off, size in entries:
            if not name.lower().endswith('.nca'):
                print(f'  {name} (not an NCA, skipped)', flush=True)
                continue
            f.seek(base + off)
            raw = f.read(0xc00)
            hdr = decrypt_header(raw, keys['header_key'])
            content_type, title_id, keygen, rights_hex, parts = nca_summary(hdr)
            sect = ' '.join(f'{i}:{FS_TYPES.get(t, t.hex())}/crypt{c}' for i, t, c, _, _ in parts)
            print(f'  {name} type={content_type} title={title_id:016X} keygen={keygen:#x} '
                  f'rights={rights_hex} [{sect}]', flush=True)
            if content_type == 0:
                bktr = any(c == 4 for _, _, c, _, _ in parts)
                programs['update' if bktr else 'base'] = (name, off, size)
                if rights_hex != '0' * 32:
                    rights_needed.append(rights_hex)

    # --- hactool home with title.keys -------------------------------------------------------
    home = out / 'keys'
    (home / '.switch').mkdir(parents=True, exist_ok=True)
    shutil.copy2(args.prod_keys, home / '.switch' / 'prod.keys')
    tickets = common_ticket_keys(nsp, keys)
    if args.title_keys and args.title_keys.is_file():
        for line in args.title_keys.read_text().splitlines():
            body = line.split('#', 1)[0]
            if '=' in body:
                k, v = (p.strip().lower() for p in body.split('=', 1))
                tickets.setdefault(k, v)
    if tickets:
        with open(home / '.switch' / 'title.keys', 'w') as f:
            for k, v in sorted(tickets.items()):
                f.write(f'{k} = {v}\n')
        print(f'title.keys: {len(tickets)} entries', flush=True)
    missing = [r for r in rights_needed if r not in tickets]
    if missing:
        print('TITLE KEY NEEDED for rights ids: ' + ', '.join(missing), flush=True)

    # --- NCA files for the two Program NCAs -------------------------------------------------
    files = {}
    for kind, (name, off, size) in programs.items():
        dst = out / f'{kind}.nca'
        if not dst.is_file() or dst.stat().st_size != size:
            with open(nsp, 'rb') as src, open(dst, 'wb') as f:
                src.seek(base + off)
                remaining = size
                while remaining:
                    chunk = src.read(min(remaining, 8 << 20))
                    f.write(chunk)
                    remaining -= len(chunk)
        files[kind] = dst
        print(f'{kind} program NCA: {name} ({size} bytes) -> {dst}', flush=True)
    if 'base' not in files or 'update' not in files:
        raise SystemExit('expected one base and one update Program NCA')

    env = dict(os.environ, HOME=str(home))
    log_path = out / 'hactool.log'
    with log_path.open('w') as log:
        exefs = out / 'exefs'
        romfs = out / 'romfs'
        if exefs.is_dir():
            shutil.rmtree(exefs)
        exefs.mkdir()
        code, text = run([args.hactool, '-x', '-t', 'nca', '-k', home / '.switch' / 'prod.keys',
                          '--disablekeywarns', '--exefsdir', exefs, files['update']], env, log)
        got = sorted(p.name for p in exefs.iterdir())
        print('exefs files:', ', '.join(got), flush=True)
        if 'main.npdm' not in got:
            print('hactool exefs from the update NCA produced no main.npdm; trying the base NCA', flush=True)
            run([args.hactool, '-x', '-t', 'nca', '-k', home / '.switch' / 'prod.keys',
                 '--disablekeywarns', '--exefsdir', exefs, files['base']], env, log)
            got = sorted(p.name for p in exefs.iterdir())
            print('exefs files (base):', ', '.join(got), flush=True)
        if 'main.npdm' not in got:
            print('NO EXEFS: the Program NCAs could not be decrypted (title key)', flush=True)
            sys.exit(1)
        if romfs.is_dir():
            shutil.rmtree(romfs)
        romfs.mkdir()
        code, text = run([args.hactool, '-x', '-y', '-t', 'nca', '-k', home / '.switch' / 'prod.keys',
                          '--disablekeywarns', '--suppresskeys', f'--basenca={files["base"]}',
                          '--romfsdir', romfs, files['update']], env, log)
        count = sum(1 for _ in romfs.rglob('*'))
        print(f'romfs entries: {count}, hagi.config: {(romfs / "hagi.config").is_file()}', flush=True)
        if count < 1000:
            print('ROMFS FAILED', flush=True)
            sys.exit(1)

    # --- expected-<target>.json: ExeFS hashes + RomFS summary, via the repo's own tool ---------
    target = 'smg1v131072'
    res = subprocess.run([sys.executable, 'tools/game_expected.py', '--exefs', str(exefs),
                          '--name', target, '--display', '1.2.0'], capture_output=True, text=True)
    print(res.stdout + res.stderr, flush=True)
    exp_path = Path('tools/data') / f'expected-{target}.json'
    if exp_path.is_file():
        data = json.loads(exp_path.read_text())
        files_list = sorted((p.relative_to(romfs).as_posix(), p.stat().st_size)
                            for p in romfs.rglob('*') if p.is_file())
        import hashlib
        h = hashlib.sha256()
        for rel, size in files_list:
            with open(romfs / rel, 'rb') as f:
                for chunk in iter(lambda: f.read(1 << 20), b''):
                    h.update(chunk)
        data['romfs_file_count'] = len(files_list)
        data['romfs_sha256'] = h.hexdigest()
        exp_path.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
        print('EXPECTED_JSON_BEGIN')
        print(exp_path.read_text())
        print('EXPECTED_JSON_END', flush=True)
    size = sum(p.stat().st_size for p in romfs.rglob('*') if p.is_file())
    print(f'DONE: exefs {len(list(exefs.iterdir()))} files, romfs {count} entries {size / 2**30:.2f} GiB', flush=True)


if __name__ == '__main__':
    main()
