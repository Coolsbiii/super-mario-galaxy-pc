"""Probe the Super Mario Galaxy (Switch, 010099C022B96000) NSP on archive.org without storing it.

Reads only the PFS0 table and each NCA's 0xC00-byte header over HTTP range requests, decrypts the
headers with the header key from a prod.keys file, and prints what the package holds: entry names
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

# archive.org item holding the bundle: one zip with both games' NSPs. The Galaxy 1 NSP is the
# 1G+1U (base + update, v131072) package; the inner path is what the zip viewer links.
ITEM = '010099-c-022-b-96000-0100-fd-8022-daa-000'
ZIP = '[010099C022B96000] - [0100FD8022DAA000].zip'
INNER = ('[010099C022B96000] - [0100FD8022DAA000]/'
         '[010099C022B96000] [v131072] (1G+1U).nsp')
NSP_URL = ('https://archive.org/download/' + ITEM + '/'
           + urllib.parse.quote(ZIP) + '/' + urllib.parse.quote(INNER, safe=''))
KEYS_URL = 'https://raw.githubusercontent.com/AfterHrs/prodkeys/main/prod.keys'
USER_AGENT = 'smg1-dump-probe/1.0 (github.com/Coolsbiii/super-mario-galaxy-pc)'
CONTENT_TYPES = ('Program', 'Meta', 'Control', 'Manual', 'Data', 'Desc')
FS_TYPES = {b'\x01\x02': 'PFS0', b'\x03\x03': 'IVFC', b'\x04\x04': 'BKTR'}


def http_range(url, start, end, timeout=120):
    req = urllib.request.Request(url, headers={'Range': f'bytes={start}-{end}', 'User-Agent': USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, dict(r.headers), r.read(), r.geturl()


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
        # AES-XTS over the 0xC00-byte header: sector number i, little-endian 16 bytes in the
        # tweak, as hactool nca.c does (tweak = i as big-endian 128-bit counter bytes 8..15).
        ctx = Cipher(algorithms.AES(header_key), modes.XTS(i.to_bytes(16, 'big'))).decryptor()
        out += ctx.update(raw[i * 512:(i + 1) * 512]) + ctx.finalize()
    return out


def pfs0_entries(data):
    if data[:4] != b'PFS0':
        raise SystemExit(f'not PFS0: {data[:4]!r}')
    count, strings = struct.unpack_from('<II', data, 4)
    table = data[16:16 + count * 24]
    names = data[16 + count * 24:16 + count * 24 + strings]
    out = []
    for i in range(count):
        off, size, nameoff = struct.unpack_from('<QQI', table, i * 24)
        name = names[nameoff:names.index(b'\0', nameoff)].decode('utf-8', 'replace')
        out.append((name, off, size))
    return out, 16 + count * 24 + strings


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--url', default=NSP_URL)
    ap.add_argument('--keys', type=Path, required=True, help='prod.keys (fetched by the workflow)')
    args = ap.parse_args()

    keys = load_keys(args.keys)
    print('keys loaded:', len(keys))
    for family in ('header_key', 'titlekek_', 'key_area_key_application_', 'key_area_key_ocean_',
                   'key_area_key_system_'):
        have = sorted(k for k in keys if k.startswith(family))
        print(f'  {family}: {len(have)}' + (f' (up to {have[-1]})' if have and family != "header_key" else ''))

    status, headers, head, final_url = http_range(args.url, 0, 0)
    print('status', status, 'accept-ranges', headers.get('Accept-Ranges'), 'content-range',
          headers.get('Content-Range'), 'resolved', final_url[:120])

    head = http_range(args.url, 0, (1 << 20) - 1)[2]
    entries, base = pfs0_entries(head)
    print(f'PFS0: {len(entries)} entries, data starts at {base}')
    for name, off, size in entries:
        print(f'  {name}  offset={off}  size={size}')

    if 'header_key' not in keys:
        sys.exit('no header_key in prod.keys: cannot open NCA headers')
    for name, off, size in entries:
        if not name.lower().endswith('.nca'):
            continue
        raw = http_range(args.url, base + off, base + off + 0xc00 - 1)[2]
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
                                f'({"AES-CTR" if fs[4] == 3 else "plain?" if fs[4] == 1 else fs[4]})')
        kind = CONTENT_TYPES[content_type] if content_type < len(CONTENT_TYPES) else f'type{content_type}'
        print(f'NCA {name}: {magic.decode("latin1", "replace")} {kind} title={title_id:016X} '
              f'keygen={keygen:#x} rights={"yes" if rights != bytes(16) else "no"} '
              f'sections=[{" ".join(sections)}]')
        need = f'key_area_key_application_{keygen:02x}'
        if rights == bytes(16) and need not in keys:
            print(f'  MISSING {need} in prod.keys')


if __name__ == '__main__':
    main()
