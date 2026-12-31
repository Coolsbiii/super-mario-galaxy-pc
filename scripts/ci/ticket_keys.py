#!/usr/bin/env python3
"""Build title.keys entries from .tik tickets inside NSPs or lying in a directory.

Every NSP is read as a PFS0; its `.tik` members are common tickets whose encrypted title key
is decrypted with `titlekek_<keygen>` from prod.keys (keygen = last byte of the rights id).
The result is written in hactool's title.keys format (`<rights id> = <title key>`).

    python scripts/ci/ticket_keys.py --prod-keys prod.keys --out build/title.keys PATH [PATH...]
"""

import argparse
import os
import struct
import sys
from pathlib import Path

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

BODIES = {0x10000: 0x240, 0x10001: 0x140, 0x10002: 0x80, 0x10003: 0x240, 0x10004: 0x140, 0x10005: 0x80}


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


def pfs0_entries(path):
    """(name, offset, size) for each entry, plus the data base offset."""
    with open(path, 'rb') as f:
        head = f.read(16)
        if head[:4] != b'PFS0':
            return [], 0
        count, strings = struct.unpack_from('<II', head, 4)
        entries = []
        table = f.read(count * 24 + strings)
        names = table[count * 24:]
        for i in range(count):
            off, size, nameoff = struct.unpack_from('<QQI', table, i * 24)
            end = names.index(b'\0', nameoff)
            entries.append((names[nameoff:end].decode('utf-8', 'replace'), off, size))
        return entries, 16 + count * 24 + strings


def tickets_in_file(path, base):
    out = []
    with open(path, 'rb') as f:
        for name, off, size in base[0]:
            if name.lower().endswith('.tik'):
                f.seek(base[1] + off)
                out.append((name, f.read(size)))
    return out


def ticket_entry(name, data, keys):
    if len(data) < 4:
        return None, f'{name}: too short'
    sig = struct.unpack('<I', data[:4])[0]
    body = BODIES.get(sig)
    if body is None or len(data) < body + 0x180:
        return None, f'{name}: unrecognised signature type {sig:#x}'
    body_data = data[body:body + 0x180]
    if body_data[0x141] != 0:
        return None, f'{name}: personalized ticket, skipped'
    rights = body_data[0x160:0x170].hex()
    enc = body_data[0x40:0x50]
    keygen = int(rights[-2:], 16)
    titlekek = keys.get(f'titlekek_{keygen:02x}')
    if titlekek is None:
        return None, f'{name}: no titlekek_{keygen:02x} in prod.keys for {rights}'
    dec = Cipher(algorithms.AES(titlekek), modes.ECB()).decryptor()
    key = (dec.update(enc) + dec.finalize()).hex()
    return (rights, key, name), None


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('--prod-keys', type=Path, required=True)
    ap.add_argument('--out', type=Path, required=True)
    ap.add_argument('paths', nargs='+', type=Path)
    args = ap.parse_args()
    keys = load_keys(args.prod_keys)
    found = {}
    for root in args.paths:
        files = [root] if root.is_file() else [Path(os.path.join(d, n)) for d, _, ns in os.walk(root) for n in ns]
        for path in files:
            lower = path.name.lower()
            if lower.endswith('.tik'):
                with open(path, 'rb') as f:
                    data = f.read()
                got, msg = ticket_entry(path.name, data, keys)
                if msg:
                    print(msg)
                if got:
                    found.setdefault(got[0], got)
                continue
            if lower.endswith('.nsp'):
                entries, data_base = pfs0_entries(path)
                for name, data in tickets_in_file(path, (entries, data_base)):
                    got, msg = ticket_entry(name, data, keys)
                    if msg:
                        print(msg)
                    if got:
                        found.setdefault(got[0], got)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with args.out.open('w', encoding='utf-8') as f:
        for rights in sorted(found):
            _, key, name = found[rights]
            f.write(f'{rights} = {key}\n')
            print(f'title key for {rights} from {name}: {key[:6]}…{key[-2:]}')
    print(f'{len(found)} title key(s) written to {args.out}')
    return 0 if found else 1


if __name__ == '__main__':
    sys.exit(main())
