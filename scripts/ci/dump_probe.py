"""Probe the Super Mario Galaxy (Switch, 010099C022B96000) package on archive.org without storing it.

The archive.org item holds one zip (both games' NSPs). This reads the zip's central directory over
HTTP range requests, finds the Galaxy 1 NSP entry, and if the entry is stored (uncompressed) reads
the NSP's PFS0 table and each NCA's 0xC00-byte header straight out of the zip. Prints entry names
and sizes, each NCA's content type, title id, key generation and section file-system types.
No game data is written and no key value is printed.

    python scripts/ci/dump_probe.py --keys build/keys/prod.keys
"""
import argparse
import struct
import sys
import urllib.parse
import urllib.request
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

ITEM = '010099-c-022-b-96000-0100-fd-8022-daa-000'
ZIP = '[010099C022B96000] - [0100FD8022DAA000].zip'
NSP_NAME = '[010099C022B96000] [v131072] (1G+1U).nsp'
ZIP_URL = 'https://archive.org/download/' + ITEM + '/' + urllib.parse.quote(ZIP)
USER_AGENT = 'smg1-dump-probe/1.1 (github.com/Coolsbiii/super-mario-galaxy-pc)'
CONTENT_TYPES = ('Program', 'Meta', 'Control', 'Manual', 'Data', 'PublicData')
FS_TYPES = {b'\x01\x02': 'PFS0', b'\x03\x03': 'IVFC', b'\x04\x04': 'BKTR'}


def http_range(url, start, end, timeout=180):
    """The bytes start..end inclusive from url; never reads past want even if Range is ignored."""
    want = end - start + 1
    req = urllib.request.Request(url, headers={'Range': f'bytes={start}-{end}', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        status = r.status
        headers = dict(r.headers)
        data = r.read(want)
        url_final = r.geturl()
    if len(data) != want:
        raise IOError(f'range {start}-{end}: got {len(data)} of {want} bytes (status {status})')
    if status == 206:
        cr = headers.get('Content-Range', '')
        got = cr.split(' ')[1].split('/')[0] if ' ' in cr else ''
        if got and got != f'{start}-{end}':
            raise IOError(f'range {start}-{end}: server sent {cr}')
    return status, headers, data, url_final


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


def zip_directory(url):
    """[(name, method, compressed_size, size, local_header_offset, flags)] from the zip's central directory."""
    st, hd, _, _ = http_range(url, 0, 0)
    total = int(hd['Content-Range'].split('/')[1]) if st == 206 else int(hd.get('Content-Length', 0))
    if not total:
        raise SystemExit('server gave no total size for the zip')
    tail_len = min(total, 1 << 20)
    _, _, tail, _ = http_range(url, total - tail_len, total - 1)
    eocd = tail.rfind(b'PK\x05\x06')
    if eocd < 0:
        raise SystemExit('no EOCD in the last 1 MiB of the zip')
    (_, _, _, n_disk, n_total, cd_size, cd_off, _) = struct.unpack_from('<4sHHHHIIH', tail, eocd)
    if n_disk == 0xFFFF or cd_off == 0xFFFFFFFF or cd_size == 0xFFFFFFFF:
        # ZIP64: the locator sits just before the classic EOCD record.
        loc = tail.rfind(b'PK\x06\x07', 0, eocd)
        if loc < 0:
            raise SystemExit('zip64 EOCD locator missing')
        z64_off = struct.unpack_from('<Q', tail, loc + 8)[0]
        _, _, z64, _ = http_range(url, z64_off, z64_off + 56 - 1)
        n_total, cd_size, cd_off = struct.unpack_from('<QQQ', z64, 32)
        print(f'zip64: {n_total} entries, central directory at {cd_off} ({cd_size} bytes)')
    else:
        print(f'zip: {n_total} entries, central directory at {cd_off} ({cd_size} bytes)')
    _, _, cd, _ = http_range(url, cd_off, cd_off + cd_size - 1)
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
            if tag == 0x0001:      # zip64 extended information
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
    """Start of an entry's data after its local header."""
    _, _, lh, _ = http_range(url, local_off, local_off + 30 - 1)
    if lh[:4] != b'PK\x03\x04':
        raise SystemExit(f'bad local header at {local_off}')
    name_len, extra_len = struct.unpack_from('<HH', lh, 26)
    return local_off + 30 + name_len + extra_len


def pfs0_entries(data):
    if data[:4] != b'PFS0':
        raise SystemExit(f'not PFS0: {data[:4]!r}')
    count, strings = struct.unpack_from('<II', data, 4)
    names = data[16 + count * 24:16 + count * 24 + strings]
    out = []
    for i in range(count):
        off, size, nameoff = struct.unpack_from('<QQI', data, 16 + i * 24)
        name = names[nameoff:names.index(b'\0', nameoff)].decode('utf-8', 'replace')
        out.append((name, off, size))
    return out, 16 + count * 24 + strings


def aes_ecb_dec(key, data):
    c = Cipher(algorithms.AES(key), modes.ECB()).decryptor()
    return c.update(data) + c.finalize()


def aes_ctr_dec(key, iv, data):
    c = Cipher(algorithms.AES(key), modes.CTR(iv)).decryptor()
    return c.update(data) + c.finalize()


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--url', default=ZIP_URL)
    ap.add_argument('--nsp', default=NSP_NAME)
    ap.add_argument('--keys', type=Path, required=True, help='prod.keys (fetched by the workflow)')
    args = ap.parse_args()

    keys = load_keys(args.keys)
    print('keys loaded:', len(keys))
    for family in ('header_key', 'titlekek_', 'key_area_key_application_', 'key_area_key_ocean_',
                   'key_area_key_system_'):
        have = sorted(k for k in keys if k.startswith(family))
        print(f'  {family}: {len(have)}' + (f' (through {have[-1]})' if have and family != 'header_key' else ''))

    total, entries = zip_directory(args.url)
    print(f'zip total {total} bytes')
    target = None
    for name, method, csize, size, local_off, flags in entries:
        print(f'  {name!r} method={method} csize={csize} size={size} off={local_off} flags={flags:#x}')
        if name.rsplit('/', 1)[-1] == args.nsp:
            target = (name, method, csize, size, local_off)
        if name.lower().endswith('.nsp') and method == 0:
            try:
                st = data_offset(args.url, local_off)
                head = http_range(args.url, st, st + (64 << 10) - 1)[2]
                sub, _ = pfs0_entries(head)
                print(f'  PFS0 of {name.rsplit("/", 1)[-1]}: {len(sub)} entries')
                for sn, so, ss in sub:
                    print(f'    {sn} size={ss}')
            except Exception as e:  # noqa: BLE001
                print(f'  (could not read PFS0 of {name}: {e})')
    if target is None:
        sys.exit(f'{args.nsp} not found in the zip')
    _, method, csize, size, local_off = target
    nsp_start = data_offset(args.url, local_off)
    print(f'NSP data starts at zip byte {nsp_start} ({size} bytes), method {method}'
          + (' (stored: random access)' if method == 0 else ' (compressed: sequential only)'))
    if method != 0:
        sys.exit('NSP entry is compressed; a streaming extractor is needed')

    def nsp_read(off, ln):
        return http_range(args.url, nsp_start + off, nsp_start + off + ln - 1)[2]

    head = nsp_read(0, 1 << 20)
    pfs_entries, base = pfs0_entries(head)
    print(f'PFS0: {len(pfs_entries)} entries, data starts at {base}')
    for name, off, sz in pfs_entries:
        print(f'  {name}  offset={off}  size={sz}')

    for name, off, sz in pfs_entries:
        if name.lower().endswith('.cnmt.xml'):
            raw = nsp_read(base + off, sz)
            print(f'--- {name}\n{raw.decode("utf-8", "replace")[:1400]}')
    for name, off, sz in pfs_entries:
        if not name.lower().endswith('.nca'):
            continue
        raw = nsp_read(base + off, 0xc00)
        hdr = decrypt_header(raw, keys['header_key'])
        magic = hdr[0x200:0x204]
        content_type = hdr[0x205]
        keygen = max(hdr[0x206], hdr[0x220]) - 1
        title_id = struct.unpack_from('<Q', hdr, 0x210)[0]
        rights = hdr[0x230:0x240]
        sections = []
        for i in range(4):
            fs = hdr[0x400 + 512 * i:0x600 + 512 * i]
            start, end = struct.unpack_from('<II', hdr, 0x240 + 16 * i)
            if start or end:
                sections.append(f'{i}:{FS_TYPES.get(fs[2:4], fs[2:4].hex())}'
                                f'({"CTR" if fs[4] == 3 else "plain" if fs[4] == 1 else fs[4]})'
                                f'@{start},{end}')
        kind = CONTENT_TYPES[content_type] if content_type < len(CONTENT_TYPES) else f'type{content_type}'
        print(f'NCA {name}: {magic.decode("latin1", "replace")} {kind} title={title_id:016X} '
              f'keygen={keygen:#x} kaek={hdr[0x207]} rights={rights.hex()} '
              f'sections=[{" ".join(sections)}]')
        need = f'key_area_key_application_{keygen:02x}'
        if rights == bytes(16) and need not in keys:
            print(f'  MISSING {need} in prod.keys')
        if sections and 'plain' not in sections[0]:
            # Sweep the key-area keys on a PFS0 section, to see if the package is standard crypto
            # (key area) under a rights id, or really title-key encrypted. The PFS0 image starts at
            # the superblock's pfs0_offset inside the section (fs header +0x40).
            start = struct.unpack_from('<I', hdr, 0x240)[0]
            fs = hdr[0x400:0x600]
            if start and sections[0].split('(')[0].endswith('PFS0'):
                ctr_hi = fs[0x140:0x148]
                pfs_off = struct.unpack_from('<Q', fs, 0x40)[0]
                if pfs_off < 0x10000:
                    abs_off = start * 0x200 + pfs_off
                    data = nsp_read(base + off + abs_off, 64)
                    print(f'  pfs0_offset={pfs_off:#x} first bytes {data[:8].hex()}')
                    layouts = {
                        'revctr_be': ctr_hi[::-1] + (abs_off >> 4).to_bytes(8, 'big'),
                        'rawctr_be': ctr_hi + (abs_off >> 4).to_bytes(8, 'big'),
                    }
                    hits = []
                    for ki in range(0x00, 0x14):
                        name_k = f'key_area_key_application_{ki:02x}'
                        if name_k not in keys:
                            continue
                        ka = aes_ecb_dec(keys[name_k], hdr[0x300:0x340])
                        content = ka[32:48]
                        for lname, iv in layouts.items():
                            if aes_ctr_dec(content, iv, data)[:4] == b'PFS0':
                                hits.append(f'{name_k}/{lname}')
                    print(f'  PFS0 sweep: {" ".join(hits) if hits else "no key-area key decrypts section 0"}')


if __name__ == '__main__':
    main()
