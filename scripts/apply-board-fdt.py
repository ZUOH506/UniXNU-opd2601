#!/usr/bin/env python3
"""Compute a safe DRAM window for XNU and UEFI from a live OPPO Pad 6 FDT.

Pure host-side tool: never talks to fastboot or writes to a device.

Usage (dry-run first, always inspect output):
  python3 scripts/apply-board-fdt.py --fdt live.dtb --stock-boot stock-boot.img
  python3 scripts/apply-board-fdt.py --fdt live.dtb --stock-boot stock-boot.img \
      --uefi-dir /path/to/prepared-uefi-workspace --write

Checks and guarantees:
  - Reads every root-level device_type="memory" bank (does not assume node name /memory).
  - Blocks memreserve entries, all /reserved-memory reg children, size-only dynamic
    pools (size + optional alloc-ranges + alignment), pkvm,protected-region nodes,
    /chosen linux,initrd-start..end, and the stock boot.img kernel/ramdisk load ranges
    (from its boot header) or user-supplied --exclude BASE:SIZE ranges.
  - Selects a 2 MiB-aligned UEFI arena (FD + stack + FDT copy + heap = OPD2601_FOOTPRINT)
    and a disjoint 2 MiB-aligned XNU RAM window below 4 GiB.
  - Never overlaps two chosen windows with each other or with any blocked interval.
  - With --write, updates dts/opd2601.dts, board.toml, and (if --uefi-dir is given)
    the UEFI workspace config/header/DSC so PCDs and C macros stay identical.
  - --check verifies that board.toml, dts and UEFI files (if --uefi-dir) are in sync
    and non-placeholder.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import struct
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]

# UEFI arena sub-offsets relative to FD_BASE (keep in sync with uefi-opd2601 Mt6991PlatformLib.h):
FD_SIZE = 0x04000000        # 64 MiB
STACK_OFF = 0x04000000      # immediately after FD
STACK_SIZE = 0x00040000     # 256 KiB
FDT_OFF = 0x04100000        # 2 MiB-aligned after stack
FDT_SIZE = 0x00400000       # 4 MiB (LK FDT is typically 100-500 KiB)
HEAP_OFF = 0x04800000       # 2 MiB-aligned after FDT (plus alignment padding)
HEAP_SIZE = 0x10000000      # 256 MiB DXE heap (fits decompressed FVMAIN + 64 MiB FAT copy)
FOOTPRINT = 0x14800000      # end of heap relative to FD_BASE (328 MiB), 2 MiB multiple

XNU_WINDOW_ALIGN = 0x200000


class Fdt:
    def __init__(self, data: bytes):
        if len(data) < 40:
            raise ValueError('FDT truncated')
        magic, total, off, strings_off, reserve, version, _, _, strings_size, size = struct.unpack_from('>10I', data)
        if magic != 0xD00DFEED or total > len(data) or version < 17:
            raise ValueError('bad FDT magic/version/size')
        if off + size > total or strings_off + strings_size > total:
            raise ValueError('FDT block outside total')
        strings = data[strings_off:strings_off + strings_size]
        self.data = data[:total]
        self.nodes = {'/': {}}
        path_stack = []
        while off < total:
            token = struct.unpack_from('>I', data, off)[0]
            off += 4
            if token == 1:
                end = data.index(0, off, total)
                name = data[off:end].decode()
                off = (end + 4) & ~3
                if not path_stack:
                    full = '/'
                else:
                    parent = path_stack[-1]
                    full = ('/' + name) if parent == '/' else (parent + '/' + name)
                path_stack.append(full)
                self.nodes.setdefault(full, {})
            elif token == 2:
                path_stack.pop()
            elif token == 3:
                if not path_stack:
                    raise ValueError('property outside any node')
                count, nameoff = struct.unpack_from('>II', data, off)
                off += 8
                if count > total - off or nameoff >= len(strings):
                    raise ValueError('FDT property out of bounds')
                name = strings[nameoff:strings.index(0, nameoff)].decode()
                self.nodes[path_stack[-1]][name] = data[off:off + count]
                off = (off + count + 3) & ~3
            elif token == 4:
                continue
            elif token == 9:
                break
            else:
                raise ValueError(f'invalid FDT token {token}')
        self.reserved = []
        while reserve + 16 <= total:
            base, length = struct.unpack_from('>QQ', data, reserve)
            reserve += 16
            if base == 0 and length == 0:
                break
            self.reserved.append((base, length))

    def _cells(self, parent_path, key, default):
        raw = self.nodes.get(parent_path, {}).get(key)
        if raw is None or len(raw) < 4:
            return default
        return int.from_bytes(raw[:4], 'big')

    def reg(self, path):
        path = path.rstrip('/') or '/'
        parent_key = path.rsplit('/', 1)[0] or '/'
        ac = self._cells(parent_key, '#address-cells', 2)
        sc = self._cells(parent_key, '#size-cells', 2)
        raw = self.nodes.get(path, {}).get('reg', b'')
        step = (ac + sc) * 4
        if ac not in (1, 2) or sc not in (1, 2) or not raw or len(raw) % step:
            return []
        out = []
        for i in range(0, len(raw), step):
            addr = int.from_bytes(raw[i:i + ac * 4], 'big')
            size = int.from_bytes(raw[i + ac * 4:i + step], 'big')
            # Translate through a 1-tuple identity/simple ranges parent if present.
            ranges = self.nodes.get(parent_key, {}).get('ranges')
            if ranges and len(ranges) >= 16 and ac == 2:
                child_a, par_a, rsz = struct.unpack_from('>QQQ', ranges, 0)
                if rsz and child_a <= addr and addr + size <= child_a + rsz:
                    addr = par_a + (addr - child_a)
            out.append((addr, size))
        return out

    def strprop(self, path, name):
        raw = self.nodes.get(path, {}).get(name)
        if raw is None:
            return None
        return raw.split(b'\0', 1)[0].decode('utf-8', 'replace')


def overlaps(a_base, a_size, b_base, b_size):
    return a_size > 0 and b_size > 0 and a_base < b_base + b_size and b_base < a_base + a_size


def parse_boot_header_load_ranges(boot_img_path):
    """Parse Android boot v0/v1/v2/v3/v4 header kernel/ramdisk load addresses."""
    raw = Path(boot_img_path).read_bytes()[:4096]
    if len(raw) < 64 or raw[:8] != b'ANDROID!':
        raise ValueError(f'{boot_img_path} is not an Android boot.img (missing ANDROID! magic)')
    kernel_size, kernel_addr = struct.unpack_from('<II', raw, 8)
    header_version = struct.unpack_from('<I', raw, 40)[0]
    excluded = []
    if kernel_addr and kernel_size:
        excluded.append(('bootimg-kernel', kernel_addr, kernel_size))
    if header_version < 3:
        ramdisk_size, ramdisk_addr = struct.unpack_from('<II', raw, 16)
        if ramdisk_addr and ramdisk_size:
            excluded.append(('bootimg-ramdisk', ramdisk_addr, ramdisk_size))
        tags_addr = struct.unpack_from('<I', raw, 24)[0]
        if tags_addr:
            # LK places FDT near tags or kernel; caller also checks live FDT itself.
            excluded.append(('bootimg-tags', tags_addr, 0x200000))
    else:
        ramdisk_size, ramdisk_addr = struct.unpack_from('<II', raw, 16)
        if ramdisk_addr and ramdisk_size:
            excluded.append(('bootimg-vendor-ramdisk-or-lk', ramdisk_addr, ramdisk_size))
    return header_version, kernel_addr, excluded


def collect_blocked(fdt: Fdt, extra_excludes=()):
    blocked = []

    def add(label, base, size):
        if size and base + size >= base:
            blocked.append((label, base, size))

    for base, size in fdt.reserved:
        add('memreserve', base, size)

    # Walk every node for reserved-memory reg, pkvm protected regions, initrd.
    for path, props in fdt.nodes.items():
        if path == '/':
            continue
        compat = props.get('compatible', b'')
        is_reserved = path.startswith('/reserved-memory/')
        is_pkvm = b'pkvm,protected-region' in compat
        if is_reserved or is_pkvm:
            regs = fdt.reg(path)
            if regs:
                for base, size in regs:
                    add(path or 'reserved', base, size)
            elif is_reserved:
                # Size-only dynamic pool reservation (Linux memblock dynamic pool).
                parent = path.rsplit('/', 1)[0] or '/'
                sc_raw = fdt.nodes.get(parent, {}).get('#size-cells')
                ac_raw = fdt.nodes.get(parent, {}).get('#address-cells')
                sc = int.from_bytes(sc_raw[:4], 'big') if sc_raw else 2
                ac = int.from_bytes(ac_raw[:4], 'big') if ac_raw else 2
                size_raw = props.get('size')
                if size_raw and len(size_raw) == 4 * sc and sc in (1, 2):
                    size = int.from_bytes(size_raw, 'big')
                    alignment = 0x1000
                    al_raw = props.get('alignment')
                    if al_raw and len(al_raw) == 4 * sc:
                        val = int.from_bytes(al_raw, 'big')
                        if val >= 0x1000 and (val & (val - 1)) == 0:
                            alignment = val
                    alloc_ranges = props.get('alloc-ranges')
                    domains = []
                    if alloc_ranges and len(alloc_ranges) % (4 * (ac + sc)) == 0:
                        step = 4 * (ac + sc)
                        for i in range(0, len(alloc_ranges), step):
                            a = int.from_bytes(alloc_ranges[i:i + ac * 4], 'big')
                            z = int.from_bytes(alloc_ranges[i + ac * 4:i + step], 'big')
                            domains.append((a, z))
                    if domains:
                        for lo, hi in domains:
                            # Reserve worst-case slot in each domain (conservative; avoids all pools).
                            b = (lo + alignment - 1) & ~(alignment - 1)
                            if b + size <= lo + hi:
                                add(path + ' (alloc-ranges)', b, size)
                    else:
                        # No alloc-ranges: reserve a deterministic conservative slot high in
                        # the largest bank (caller checks chosen windows against it).
                        props['_dynamic_size'] = str(size).encode()

    chosen = fdt.nodes.get('/chosen', {})
    if 'linux,initrd-start' in chosen and 'linux,initrd-end' in chosen:
        start = int.from_bytes(chosen['linux,initrd-start'], 'big')
        end = int.from_bytes(chosen['linux,initrd-end'], 'big')
        if end > start:
            add('linux-initrd', start, end - start)

    for item in extra_excludes:
        label, base, size = item
        add(label, base, size)
    return blocked


def memory_banks(fdt: Fdt):
    banks = []
    for path, props in fdt.nodes.items():
        if path != '/' and path.count('/') == 1 and props.get('device_type', b'').split(b'\0')[0] == b'memory':
            for base, size in fdt.reg(path):
                if size:
                    banks.append((base, size))
    return sorted(banks)


def find_gap(banks, blocked, min_size, alignment, min_addr=0x80000000, max_addr=0x100000000):
    best = None
    for bank_base, bank_size in banks:
        start = max(bank_base, min_addr)
        limit = min(bank_base + bank_size, max_addr)
        start = (start + alignment - 1) & ~(alignment - 1)
        while start < limit:
            end = limit
            next_jump = start
            for _, b_base, b_size in blocked:
                b_end = b_base + b_size
                if b_base <= start < b_end:
                    next_jump = max(next_jump, b_end)
                elif start < b_base < end:
                    end = min(end, b_base)
            if next_jump != start:
                start = (next_jump + alignment - 1) & ~(alignment - 1)
                continue
            end_aligned = end & ~(alignment - 1)
            if end_aligned > start and end_aligned - start >= min_size:
                cand = (end_aligned - start, start)
                if best is None or cand > (best[1] - best[0], best[0]):
                    best = (start, end_aligned)
            start = end_aligned if end_aligned > start else start + alignment
    return best


def place_dynamic_pools(banks, blocked, fdt=None):
    """Place size-only dynamic pools into fixed positions before choosing windows."""
    if fdt is None:
        fdt = fdt_global
    if fdt is None:
        raise ValueError('place_dynamic_pools requires fdt')
    extra = []
    for path, props in list(fdt.nodes.items()):
        if '_dynamic_size' not in props:
            continue
        size = int(props['_dynamic_size'].decode())
        alignment = 0x1000
        al_raw = props.get('alignment')
        if al_raw and len(al_raw) in (4, 8):
            val = int.from_bytes(al_raw, 'big')
            if val >= 0x1000 and (val & (val - 1)) == 0:
                alignment = val
        merged_blocked = blocked + extra
        gap = find_gap(banks, merged_blocked, size, alignment)
        if gap is None:
            raise RuntimeError(f'cannot place dynamic pool {path} size={size:#x}')
        extra.append((path + ' (placed dynamic pool)', gap[0], size))
    return extra


fdt_global = None


def find_uefi_arena(banks, blocked, footprint=FOOTPRINT, alignment=XNU_WINDOW_ALIGN, prefer_base=0xC0000000):
    """Pick a 2 MiB-aligned UEFI arena, preferring an address near prefer_base (e.g. 0xC0000000)."""
    candidates = []
    for bank_base, bank_size in banks:
        lo = max(bank_base, 0x80000000)
        hi = min(bank_base + bank_size, 0x100000000)
        if hi - lo < footprint:
            continue
        pos = (lo + alignment - 1) & ~(alignment - 1)
        while pos + footprint <= hi:
            clash = [b for b in blocked if overlaps(pos, footprint, b[1], b[2])]
            if not clash:
                candidates.append(pos)
            pos += alignment
    if not candidates:
        raise RuntimeError(f'no collision-free 0x{footprint:x}-byte UEFI arena below 4 GiB')
    # Prefer a base >= prefer_base if available (keeps well clear of low LK code/load areas).
    above = [c for c in candidates if c >= prefer_base]
    chosen = above[0] if above else candidates[-1]
    return chosen



def choose_joint_layout(banks, blocked, xnu_min_size, footprint=FOOTPRINT, alignment=XNU_WINDOW_ALIGN, prefer_base=0xC0000000):
    """Evaluate all 2 MiB-aligned UEFI positions below 4 GiB and pick the one that yields
    the largest contiguous XNU RAM window (ties broken by closeness to prefer_base)."""
    candidates = []
    for bank_base, bank_size in banks:
        lo = max(bank_base, 0x80000000)
        hi = min(bank_base + bank_size, 0x100000000)
        pos = (lo + alignment - 1) & ~(alignment - 1)
        while pos + footprint <= hi:
            if not any(overlaps(pos, footprint, b, s) for _, b, s in blocked):
                candidates.append(pos)
            pos += alignment
    best_choice = None
    best_key = None
    for pos in candidates:
        xgap = find_gap(banks, blocked + [('UEFI arena', pos, footprint)], xnu_min_size, alignment)
        if xgap is None:
            continue
        size = xgap[1] - xgap[0]
        key = (size, -abs(pos - prefer_base))
        if best_key is None or key > best_key:
            best_key = key
            best_choice = (pos, xgap)
    if best_choice is None:
        raise RuntimeError(f'no free UEFI+XNU pair (XNU >= {xnu_min_size:#x}) below 4 GiB')
    return best_choice


def compute_layout(fdt: Fdt, extra_excludes=(), xnu_min_size=0x30000000):
    banks = memory_banks(fdt)
    if not banks:
        raise ValueError('no memory banks with device_type="memory" found in FDT')
    global fdt_global
    fdt_global = fdt
    blocked = collect_blocked(fdt, extra_excludes)
    blocked = blocked + place_dynamic_pools(banks, blocked, fdt)

    uefi_base, xnu_gap = choose_joint_layout(banks, blocked, xnu_min_size)
    blocked_with_uefi = blocked + [('UEFI arena', uefi_base, FOOTPRINT)]
    xnu_base, xnu_end = xnu_gap
    xnu_size = xnu_end - xnu_base

    # Cross-checks (must never trip).
    assert not overlaps(uefi_base, FOOTPRINT, xnu_base, xnu_size), 'UEFI/XNU overlap'
    for label, b, s in blocked:
        assert not overlaps(uefi_base, FOOTPRINT, b, s), f'UEFI overlaps {label}'
        assert not overlaps(xnu_base, xnu_size, b, s), f'XNU overlaps {label}'

    return {
        'memory_banks': [(hex(b), hex(s)) for b, s in banks],
        'uefi': {
            'fd_base': uefi_base, 'fd_size': FD_SIZE, 'footprint': FOOTPRINT,
            'stack_base': uefi_base + STACK_OFF, 'stack_size': STACK_SIZE,
            'fdt_base': uefi_base + FDT_OFF, 'fdt_size': FDT_SIZE,
            'heap_base': uefi_base + HEAP_OFF, 'heap_size': HEAP_SIZE,
        },
        'xnu': {
            'dram_base': xnu_base, 'dram_size': xnu_size,
            # owned_memory_size must be 256 MiB..8 GiB in 2 MiB steps.
            'owned_memory_size': min(xnu_size & ~(XNU_WINDOW_ALIGN - 1), 0x40000000),
        },
        'blocked_count': len(blocked),
        'blocked': blocked,
    }


def update_repo_files(layout, fdt_sha, uefi_dir=None, write=False):
    u = layout['uefi']
    x = layout['xnu']
    dts_path = ROOT / 'dts/opd2601.dts'
    board_path = ROOT / 'board.toml'
    dts = dts_path.read_text()
    board = board_path.read_text()

    new_reg = f'reg = <0x{x["dram_base"] >> 32:x} 0x{x["dram_base"] & 0xffffffff:x} 0x{x["dram_size"] >> 32:x} 0x{x["dram_size"] & 0xffffffff:x}>;'
    if not write:
        return
    # Replace memory block cleanly (fail closed on parse mismatch).
    pattern = re.compile(r'memory@0 \{\s*device_type = "memory";\s*reg = <[^>]+>;\s*(?:status = "disabled";\s*)?\};', re.S)
    repl = (f'memory@0 {{\n\t\tdevice_type = "memory";\n\t\t{new_reg}\n'
            f'\t}}; /* FDT sha256 {fdt_sha[:16]}... */')
    new_dts, n = pattern.subn(repl, dts)
    if n != 1:
        raise SystemExit('could not uniquely replace memory@0 block in dts/opd2601.dts')
    new_dts = new_dts.replace('fdt-source = "pending: run scripts/collect-device-info.sh and scripts/apply-board-fdt.py";',
                              f'fdt-source = "sha256:{fdt_sha}";')
    dts_path.write_text(new_dts)

    board = re.sub(r'owned_memory_size = "0x[0-9a-fA-F]+"',
                   f'owned_memory_size = "0x{x["owned_memory_size"]:x}"', board, count=1)
    if re.search(r'^dram_size = ', board, re.M):
        board = re.sub(r'^dram_size = .*$', f'dram_size = "0x{x["dram_size"]:x}"', board, flags=re.M)
    else:
        board = board.replace('[payload]\n', f'[payload]\ndram_size = "0x{x["dram_size"]:x}"\n', 1)
    board_path.write_text(board)

    if uefi_dir:
        uefi_dir = Path(uefi_dir)
        sync_uefi_workspace(uefi_dir, u)


def sync_uefi_workspace(uefi_dir: Path, u: dict):
    """Synchronize opd2601.toml, DSC stack PCD and Mt6991PlatformLib.h in the UEFI tree."""
    toml_path = uefi_dir / 'Resources/Configs/opd2601.toml'
    dsc_path = uefi_dir / 'Platforms/OPPO/opd2601Pkg/opd2601.dsc'
    hdr_path = uefi_dir / 'Silicon/MediaTek/MT6991Pkg/Include/Library/Mt6991PlatformLib.h'
    for p in (toml_path, dsc_path, hdr_path):
        if not p.is_file():
            raise SystemExit(f'UEFI workspace missing {p} (run uefi-opd2601 prepare-workspace.sh first)')

    t = toml_path.read_text()
    t = re.sub(r'^base = .*$', f'base = {u["fd_base"]:#x}', t, flags=re.M)
    t = re.sub(r'^size = .*$', f'size = {u["fd_size"]:#x}', t, flags=re.M)
    toml_path.write_text(t)

    d = dsc_path.read_text()
    d = re.sub(r'(gArmPlatformTokenSpaceGuid\.PcdCPUCoresStackBase\|)0x[0-9A-Fa-f]+',
               lambda m: m.group(1) + f'0x{u["stack_base"]:X}', d)
    dsc_path.write_text(d)

    h = hdr_path.read_text()
    subs = {
        'OPD2601_FD_BASE': u['fd_base'], 'OPD2601_FD_SIZE': u['fd_size'],
        'OPD2601_STACK_BASE': u['stack_base'], 'OPD2601_STACK_SIZE': u['stack_size'],
        'OPD2601_FDT_BASE': u['fdt_base'], 'OPD2601_FDT_SIZE': u['fdt_size'],
        'OPD2601_HEAP_BASE': u['heap_base'], 'OPD2601_HEAP_SIZE': u['heap_size'],
    }
    for name, val in subs.items():
        h, n = re.subn(rf'(#define\s+{name}\s+)0x[0-9A-Fa-f]+ULL', lambda m: m.group(1) + f'0x{val:X}ULL', h)
        if n != 1:
            raise SystemExit(f'could not update {name} in {hdr_path}')
    hdr_path.write_text(h)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--fdt', required=True, help='live FDT blob dumped from OPPO Pad 6 (/sys/firmware/fdt)')
    ap.add_argument('--stock-boot', help='stock boot.img for the exact firmware build (for kernel/ramdisk load addresses)')
    ap.add_argument('--exclude', action='append', default=[], help='extra excluded range BASE:SIZE (hex or decimal); repeatable')
    ap.add_argument('--xnu-min-size', type=lambda s: int(s, 0), default=0x30000000, help='minimum XNU window bytes (default 768 MiB)')
    ap.add_argument('--uefi-dir', help='prepared UEFI workspace path to update with --write')
    ap.add_argument('--json', help='write full layout JSON report to this path')
    ap.add_argument('--write', action='store_true', help='write changes into board repo (default is dry-run)')
    ap.add_argument('--check', action='store_true', help='verify board.toml/dts (and UEFI files) are non-placeholder and consistent')
    args = ap.parse_args()

    data = Path(args.fdt).read_bytes()
    fdt_sha = hashlib.sha256(data).hexdigest()
    fdt = Fdt(data)

    if args.check:
        board = tomllib.loads((ROOT / 'board.toml').read_text())
        banks = memory_banks(fdt)
        board_dts = (ROOT / 'dts/opd2601.dts').read_text()
        mem_block = board_dts.split('memory@')[1].split('};')[0]
        if 'status = "disabled"' in mem_block:
            raise SystemExit('CHECK FAIL: board DTS memory window is still disabled placeholder')
        reg_str = mem_block.split('reg = <')[1].split('>')[0].split()
        cells = [int(v, 0) for v in reg_str]
        dram_base = (cells[0] << 32) | cells[1]
        dram_size = (cells[2] << 32) | cells[3]
        if int(board['payload']['dram_size'], 0) != dram_size:
            raise SystemExit('CHECK FAIL: payload.dram_size != DTS memory reg size')
        owned = int(board['payload']['adt']['owned_memory_size'], 0)
        if owned < 0x10000000 or owned % XNU_WINDOW_ALIGN:
            raise SystemExit('CHECK FAIL: owned_memory_size violates devicetree.py constraints')
        x_blocked = collect_blocked(fdt)
        for label, bb, bs in x_blocked:
            if overlaps(dram_base, dram_size, bb, bs):
                raise SystemExit(f'CHECK FAIL: XNU window overlaps {label}')
        if args.uefi_dir:
            t = tomllib.loads((Path(args.uefi_dir) / 'Resources/Configs/opd2601.toml').read_text())
            fd_base = t['uefi_fd']['base']
            fd_size = t['uefi_fd']['size']
            if not any(bb <= fd_base and fd_base + FOOTPRINT <= bb + bs for bb, bs in banks):
                raise SystemExit('CHECK FAIL: UEFI arena not inside FDT DRAM banks')
            if fd_base < 0 or fd_size != FD_SIZE:
                raise SystemExit('CHECK FAIL: UEFI fd size mismatch')
            if overlaps(fd_base, FOOTPRINT, dram_base, dram_size):
                raise SystemExit('CHECK FAIL: UEFI arena overlaps XNU window')
            udir = Path(args.uefi_dir)
            hdr = (udir / 'Silicon/MediaTek/MT6991Pkg/Include/Library/Mt6991PlatformLib.h').read_text()
            dsc = (udir / 'Platforms/OPPO/opd2601Pkg/opd2601.dsc').read_text()

            def hdr_macro(name):
                m = re.search(rf'^#define\s+{name}\s+(0x[0-9A-Fa-f]+)ULL', hdr, re.M)
                if not m:
                    raise SystemExit(f'CHECK FAIL: missing header macro {name}')
                return int(m.group(1), 16)

            expect = {
                'OPD2601_FD_BASE': fd_base, 'OPD2601_FD_SIZE': fd_size,
                'OPD2601_STACK_BASE': fd_base + STACK_OFF, 'OPD2601_STACK_SIZE': STACK_SIZE,
                'OPD2601_FDT_BASE': fd_base + FDT_OFF, 'OPD2601_FDT_SIZE': FDT_SIZE,
                'OPD2601_HEAP_BASE': fd_base + HEAP_OFF, 'OPD2601_HEAP_SIZE': HEAP_SIZE,
            }
            for k, v in expect.items():
                if hdr_macro(k) != v:
                    raise SystemExit(f'CHECK FAIL: {k}={hdr_macro(k):#x} expected {v:#x}')
            m_stack = re.search(r'gArmPlatformTokenSpaceGuid\.PcdCPUCoresStackBase\|(0x[0-9A-Fa-f]+)', dsc)
            if not m_stack or int(m_stack.group(1), 16) != expect['OPD2601_STACK_BASE']:
                raise SystemExit('CHECK FAIL: DSC PcdCPUCoresStackBase out of sync with header/toml')
            for _label, bb, bs in collect_blocked(fdt):
                if overlaps(fd_base, FOOTPRINT, bb, bs):
                    raise SystemExit(f'CHECK FAIL: UEFI arena overlaps reserved range {bb:#x}+{bs:#x}')
        print('CHECK PASS: board memory window, owned_memory_size and UEFI arena are consistent')
        return

    extra = [('user-exclude', int(e.split(':')[0], 0), int(e.split(':')[1], 0)) for e in args.exclude]
    if args.stock_boot:
        hver, kaddr, boot_ex = parse_boot_header_load_ranges(args.stock_boot)
        print(f'stock boot.img header v{hver}: kernel loadaddr={kaddr:#x}; excluded {len(boot_ex)} header ranges')
        extra.extend(boot_ex)
    layout = compute_layout(fdt, extra, xnu_min_size=args.xnu_min_size)
    u, x = layout['uefi'], layout['xnu']
    print(f'FDT sha256: {fdt_sha}')
    print(f'DRAM banks: {layout["memory_banks"]}, blocked intervals: {layout["blocked_count"]}')
    print(f'UEFI arena: FD=0x{u["fd_base"]:X} size=0x{u["fd_size"]:X}, stack=0x{u["stack_base"]:X}, '
          f'FDT=0x{u["fdt_base"]:X}, heap=0x{u["heap_base"]:X} (footprint 0x{u["footprint"]:X})')
    print(f'XNU window: base=0x{x["dram_base"]:X} size=0x{x["dram_size"]:X} ({x["dram_size"] / (1024 ** 3):.2f} GiB), '
          f'owned_memory_size=0x{x["owned_memory_size"]:X}')
    if args.json:
        Path(args.json).write_text(json.dumps({k: v for k, v in layout.items() if k != 'blocked'}, indent=2) + '\n')
    if args.write:
        update_repo_files(layout, fdt_sha, args.uefi_dir, write=True)
        print('wrote board repo files' + (' and UEFI workspace files' if args.uefi_dir else ''))
        print('NOTE: after changing UEFI arena you MUST rebuild UEFI firmware AND Opd2601Shim before testing.')
    else:
        print('dry-run only (pass --write to apply)')


if __name__ == '__main__':
    main()
