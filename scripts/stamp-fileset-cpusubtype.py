#!/usr/bin/env python3
"""Normalize the com.apple.kernel child cpusubtype to its MH_FILESET container.

DarwinBoot (ParseKernel, commit 3c75734014cdab0acd9541e88057b7606ee7ae08) refuses a
fileset collection unless the `com.apple.kernel` child has:
  * filetype == MH_EXECUTE (2)
  * cpusubtype == the outer collection's cpusubtype
  * MH_DYLIB_IN_CACHE (0x80000000) set in flags

Upstream clang's MachObjectWriter promotes arm64e objects to
CPU_SUBTYPE_ARM64E_WITH_PTRAUTH_VERSION (0x80000002) instead of the kernel form,
and ld64 can adopt that value for the child header. This tool only rewrites the
4-byte cpusubtype field of `com.apple.kernel` when --apply is given; it never
touches code, sizes, offsets or flags. Native MH_EXECUTE kernels (from
`--skip-prelink`) are left unchanged because DarwinBoot loads them directly.

Usage:
    python3 scripts/stamp-fileset-cpusubtype.py kernel.macho           # verify only
    python3 scripts/stamp-fileset-cpusubtype.py kernel.macho --apply   # fix in place
"""
import argparse
import json
import os
from pathlib import Path
import struct
import sys
import tempfile

MH_MAGIC_64 = 0xFEEDFACF
CPU_TYPE_ARM64 = 0x0100000C
CPU_SUBTYPE_ARM64E = 2
MH_EXECUTE = 2
MH_FILESET = 12
MH_DYLIB_IN_CACHE = 0x80000000
LC_SEGMENT_64 = 0x19
LC_UNIXTHREAD = 0x5
LC_FILESET_ENTRY = 0x80000035
KERNEL_ENTRY = b"com.apple.kernel"
WINDOW_SIZE = 256 * 1024 * 1024
MAX_SEGMENTS = 64


class StampError(Exception):
    pass


def read_header(data: bytes, offset: int) -> dict:
    if offset < 0 or offset + 32 > len(data):
        raise StampError(f"header at 0x{offset:x} exceeds file bounds")
    magic, cpu, subtype, filetype, ncmds, sizeofcmds, flags, _reserved = struct.unpack_from("<8I", data, offset)
    if magic != MH_MAGIC_64:
        raise StampError(f"header at 0x{offset:x} has bad magic {magic:#x}")
    if cpu != CPU_TYPE_ARM64:
        raise StampError(f"header at 0x{offset:x} cpu {cpu:#x} is not ARM64")
    end = offset + 32 + sizeofcmds
    if end > len(data):
        raise StampError(f"load commands at 0x{offset:x} exceed file bounds")
    return {"offset": offset, "subtype": subtype, "filetype": filetype, "ncmds": ncmds,
            "sizeofcmds": sizeofcmds, "flags": flags, "lc_end": end}


def iter_commands(data: bytes, header: dict):
    at = header["offset"] + 32
    for _ in range(header["ncmds"]):
        if at + 8 > header["lc_end"]:
            raise StampError("load command header crosses sizeofcmds")
        cmd, size = struct.unpack_from("<II", data, at)
        if size < 8 or (size & 7) or at + size > header["lc_end"]:
            raise StampError(f"invalid load command size {size} at 0x{at:x}")
        yield cmd, size, at
        at += size
    if at != header["lc_end"]:
        raise StampError(f"load command cursor 0x{at:x} != end 0x{header['lc_end']:x}")


def fileset_entries(data: bytes, outer: dict) -> list:
    found = []
    for cmd, size, at in iter_commands(data, outer):
        if cmd != LC_FILESET_ENTRY:
            continue
        if size < 40:
            raise StampError(f"LC_FILESET_ENTRY too small ({size}) at 0x{at:x}")
        vmaddr, fileoff, entry_id = struct.unpack_from("<QQI", data, at + 8)
        if entry_id < 32 or entry_id >= size:
            raise StampError(f"entry_id {entry_id} outside command at 0x{at:x} (DarwinBoot requires >= 32)")
        name_at = at + entry_id
        zero = data.find(b"\0", name_at, min(name_at + 256, at + size))
        if zero < 0:
            raise StampError(f"unterminated entry name at 0x{name_at:x}")
        name = bytes(data[name_at:zero])
        if fileoff + 32 > len(data) or (fileoff & 7):
            raise StampError(f"child header offset {fileoff:#x} out of bounds or unaligned")
        found.append((name, fileoff, vmaddr))
    return found


def inspect(data: bytes) -> dict:
    outer = read_header(data, 0)
    if outer["filetype"] == MH_EXECUTE:
        return {"mode": "native-execute", "changed": False, "filetype": MH_EXECUTE,
                "outer_subtype": outer["subtype"], "child_subtype": outer["subtype"]}
    if outer["filetype"] != MH_FILESET:
        raise StampError(f"filetype {outer['filetype']} is neither MH_EXECUTE nor MH_FILESET")
    matches = [(off, vmaddr) for name, off, vmaddr in fileset_entries(data, outer) if name == KERNEL_ENTRY]
    if len(matches) != 1:
        raise StampError(f"expected exactly one {KERNEL_ENTRY.decode()} entry, found {len(matches)}")
    child_off = matches[0][0]
    inner = read_header(data, child_off)
    if inner["filetype"] != MH_EXECUTE:
        raise StampError(f"com.apple.kernel child filetype is {inner['filetype']}, not MH_EXECUTE")
    if not (inner["flags"] & MH_DYLIB_IN_CACHE):
        raise StampError("com.apple.kernel child lacks MH_DYLIB_IN_CACHE flag")
    return {"mode": "fileset", "changed": inner["subtype"] != outer["subtype"],
            "filetype": MH_FILESET, "offset": child_off + 8,
            "outer_subtype": outer["subtype"], "child_subtype": inner["subtype"]}


def parse_loader_header(data: bytes, offset: int) -> dict:
    """Mirror DarwinBoot ParseKernelHeader (commit 3c757340) for host-side loader checks."""
    if offset + 32 > len(data):
        raise StampError(f"loader header at 0x{offset:x} out of bounds")
    magic, cpu, subtype, filetype, ncmds, sizeofcmds, flags, _ = struct.unpack_from("<8I", data, offset)
    if magic != MH_MAGIC_64 or cpu != CPU_TYPE_ARM64:
        raise StampError(f"loader header at 0x{offset:x} is not ARM64 MH_MAGIC_64")
    if (subtype & 0xFFFFFF) not in (0, 2):
        raise StampError(f"loader header at 0x{offset:x} subtype {subtype:#x} low 24 bits not 0 or 2")
    if filetype != MH_EXECUTE and not (offset == 0 and filetype == MH_FILESET):
        raise StampError(f"loader header at 0x{offset:x} filetype {filetype} rejected by DarwinBoot")
    end = offset + 32 + sizeofcmds
    if end > len(data):
        raise StampError("load commands exceed file size")
    at = offset + 32
    segments = []
    entry = None
    for _ in range(ncmds):
        if end - at < 8:
            raise StampError("load command crosses end of commands")
        cmd, length = struct.unpack_from("<II", data, at)
        if length < 8 or (length & 7) or length > end - at:
            raise StampError(f"invalid load command size {length} at 0x{at:x}")
        if cmd == LC_SEGMENT_64:
            if length < 72 or len(segments) == MAX_SEGMENTS:
                raise StampError("LC_SEGMENT_64 too small or exceeds MAX_SEGMENTS")
            vmaddr, vmsize, fileoff, filesize = struct.unpack_from("<4Q", data, at + 24)
            nsects = struct.unpack_from("<I", data, at + 64)[0]
            prot = struct.unpack_from("<I", data, at + 60)[0]
            if nsects > (length - 72) // 80:
                raise StampError("LC_SEGMENT_64 nsects exceeds command size")
            if vmsize != 0:
                if (vmsize > WINDOW_SIZE or vmaddr > 0xFFFFFFFFFFFFFFFF - vmsize
                        or filesize > vmsize or fileoff > len(data) or filesize > len(data) - fileoff):
                    raise StampError("segment file/vm bounds rejected by DarwinBoot")
                segments.append((vmaddr, vmsize, fileoff, filesize, prot))
        elif cmd == LC_UNIXTHREAD:
            if entry is not None or length != 288 or struct.unpack_from("<II", data, at + 8) != (6, 68):
                raise StampError("LC_UNIXTHREAD duplicate or wrong flavor/count/size")
            entry = struct.unpack_from("<Q", data, at + 272)[0]
        at += length
    if at != end or entry is None or not segments:
        raise StampError("missing LC_UNIXTHREAD or non-zero segments")
    base = min(s[0] for s in segments)
    top = max(s[0] + s[1] for s in segments)
    executable = any(s[0] <= entry and entry - s[0] < s[3] and (s[4] & 4) for s in segments)
    for i, s in enumerate(segments):
        for other in segments[:i]:
            if s[0] < other[0] + other[1] and other[0] < s[0] + s[1]:
                raise StampError("overlapping segments rejected by DarwinBoot")
    if not executable or (entry & 3) or (base & 0xFFF) or base > 0xFFFFFFFFFFFFFFFF - WINDOW_SIZE or top - base > WINDOW_SIZE - 0x200000:
        raise StampError("entry/base/window geometry rejected by DarwinBoot")
    return {"entry": entry, "base": base, "end": top, "segments": segments}


def check_darwinboot_loader(data: bytes) -> None:
    """Mirror DarwinBoot ParseKernel fileset containment rules (host-side preflight)."""
    outer = parse_loader_header(data, 0)
    if outer_filetype(data) == MH_EXECUTE:
        return
    for cmd, size, at in iter_commands(data, read_header(data, 0)):
        if cmd != LC_FILESET_ENTRY:
            continue
        if size < 40:
            raise StampError("LC_FILESET_ENTRY too small for DarwinBoot")
        vmaddr, child_off = struct.unpack_from("<QQ", data, at + 8)
        name_off = struct.unpack_from("<I", data, at + 24)[0]
        if name_off < 32 or name_off >= size:
            raise StampError("LC_FILESET_ENTRY entry_id rejected by DarwinBoot")
        if (child_off > len(data) or len(data) - child_off < 32 or (child_off & 7)):
            raise StampError("fileset child header offset rejected by DarwinBoot")
        covered = any(
            p[2] <= child_off and child_off - p[2] <= p[3]
            and 32 <= p[3] - (child_off - p[2])
            and vmaddr == p[0] + (child_off - p[2])
            for p in outer["segments"]
        )
        if not covered:
            raise StampError(f"fileset entry at file offset {child_off:#x} not covered by parent segment")
        end_name = at + name_off + len(KERNEL_ENTRY)
        if data[at + name_off:end_name] == KERNEL_ENTRY and data[end_name] == 0:
            child = parse_loader_header(data, child_off)
            if child["entry"] != outer["entry"]:
                raise StampError(f"child entry {child['entry']:#x} != outer entry {outer['entry']:#x}")
            for c in child["segments"]:
                ok = False
                for p in outer["segments"]:
                    delta = c[0] - p[0]
                    if (c[0] >= p[0] and delta <= p[1] and c[1] <= p[1] - delta
                            and (c[4] & ~p[4]) == 0
                            and (c[3] == 0 or (delta <= p[3] and c[3] <= p[3] - delta
                                               and c[2] == p[2] + delta))):
                        ok = True
                        break
                if not ok:
                    raise StampError("child segment is not covered by a parent segment with compatible protection/offset")


def outer_filetype(data: bytes) -> int:
    return struct.unpack_from("<I", data, 12)[0]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("kernel", type=Path, help="prelinked kernel.macho")
    parser.add_argument("--apply", action="store_true", help="write corrected child cpusubtype in place")
    parser.add_argument("--strict-loader", action="store_true",
                        help="also enforce full DarwinBoot ParseKernelHeader/ParseKernel geometry and coverage")
    parser.add_argument("--json", action="store_true", help="print JSON report")
    args = parser.parse_args(argv)

    data = bytearray(args.kernel.read_bytes())
    try:
        report = inspect(data)
    except StampError as exc:
        print(f"stamp-fileset-cpusubtype: ERROR: {exc}", file=sys.stderr)
        return 1

    applied = False
    if report["mode"] == "fileset" and report["changed"]:
        if args.apply:
            struct.pack_into("<I", data, report["offset"], report["outer_subtype"])
            fd, tmp_name = tempfile.mkstemp(dir=args.kernel.parent, prefix=".cpusubtype-", suffix=".macho")
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.chmod(tmp_name, args.kernel.stat().st_mode & 0o777)
                os.replace(tmp_name, args.kernel)
            finally:
                if os.path.exists(tmp_name):
                    os.unlink(tmp_name)
            applied = True
        else:
            print("stamp-fileset-cpusubtype: child cpusubtype differs from container; rerun with --apply",
                  file=sys.stderr)
            if args.json:
                print(json.dumps({**report, "applied": False}))
            return 2

    if args.strict_loader:
        try:
            check_darwinboot_loader(bytes(data))
        except StampError as exc:
            print(f"stamp-fileset-cpusubtype: STRICT LOADER ERROR: {exc}", file=sys.stderr)
            return 1
        report["strict_loader"] = True

    report = {**report, "applied": applied, "bytes": len(data)}
    if args.json:
        print(json.dumps(report))
    else:
        print(f"stamp-fileset-cpusubtype: OK mode={report['mode']} subtype={report['outer_subtype']:#x} "
              f"applied={applied} bytes={len(data)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
