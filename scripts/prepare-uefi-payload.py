#!/usr/bin/env python3
"""Firmware preflight hook invoked by UniXNU firmware.py before EDK2 build.

Copies the framework-built payload FAT volume into $UNIXNU_UEFI/out/opd2601-payload.img,
which Platforms/OPPO/opd2601Pkg/opd2601.fdf embeds as a read-only RAW section inside
the UEFI FV. Also refuses placeholder DRAM configuration and out-of-bounds payload.
"""
import os
from pathlib import Path
import shutil
import sys
import tomllib


def main():
    uefi_env = os.environ.get('UNIXNU_UEFI')
    if not uefi_env:
        raise SystemExit('UNIXNU_UEFI is not set; pass --uefi DIR to unixnu')
    uefi = Path(uefi_env).resolve()
    device = Path(os.environ.get('UNIXNU_DEVICE', Path(__file__).resolve().parents[1])).resolve()
    board = tomllib.loads((device / 'board.toml').read_text())

    # Fail closed if the board DTS still carries the disabled placeholder memory node.
    dts = (device / 'dts/opd2601.dts').read_text()
    if 'status = "disabled";' in dts.split('memory@')[1].split('};')[0]:
        raise SystemExit('refusing firmware build: dts/opd2601.dts memory is still the disabled '
                         'placeholder; run scripts/apply-board-fdt.py from a live FDT first')

    candidates = []
    if os.environ.get('UNIXNU_PAYLOAD_IMAGE'):
        candidates.append(Path(os.environ['UNIXNU_PAYLOAD_IMAGE']))
    # firmware.py runs preflight with cwd = ctx.tree (= ctx.work / 'tree').
    candidates.append(Path.cwd().resolve().parent / 'payload/payload.img')
    candidates.extend(sorted(Path(device).glob('build/**/payload.img'), key=lambda p: p.stat().st_mtime, reverse=True))
    payload = next((p for p in candidates if p.is_file()), None)
    if payload is None:
        raise SystemExit('payload.img not found; run "unixnu build payload" before firmware')
    data = payload.read_bytes()
    size_mib = int(board.get('payload', {}).get('size_mib', 64))
    max_bytes = min(size_mib * 1024 * 1024, 128 * 1024 * 1024)
    if len(data) < 512 or len(data) > max_bytes or len(data) % 512 or data[510:512] != b'\x55\xaa':
        raise SystemExit(f'payload FAT invalid or too large for embedded RAW section: {len(data)} bytes (max {max_bytes})')

    dest_dir = uefi / 'out'
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / 'opd2601-payload.img'
    shutil.copyfile(payload, dest)
    print(f'OPD2601 preflight: copied {payload} -> {dest} ({len(data)} bytes)')


if __name__ == '__main__':
    main()
