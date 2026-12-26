#!/usr/bin/env python3
"""Build libOpd2601Stubs.a using the XNU build's own clang compile record.

Same approach as UniXNU-tb375fc / UniXNU-uke build-boot-log.py: reuses startup.o's
compiler arguments (Apple clang, arm64e, -mgeneral-regs-only, kernel flags) so the
stub archive always matches the exact XNU compile context. Sources live in package/
(the build tree is the assembled UniXNU tree, which receives package/ from device tree
assembly; UNIXNU_DEVICE also points at the original device repository).
"""
import json
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / 'build/opd2601-stubs'
OUT.mkdir(parents=True, exist_ok=True)
RECORD = 'build/xnu/ios-obj/DEVELOPMENT_ARM64_BCM2837/osfmk/DEVELOPMENT/startup.o.json'
CANDIDATE_SRC = [ROOT / 'package', Path(os.environ.get('UNIXNU_DEVICE', str(ROOT))) / 'package']
SOURCES = ['Opd2601Stubs.c', 'Opd2601UfsProbe.c']

src_dir = next((p for p in CANDIDATE_SRC if (p / SOURCES[0]).is_file()), None)
if src_dir is None:
    raise SystemExit(f'Opd2601Stubs.c not found in {CANDIDATE_SRC}')
record_path = Path(RECORD)
if not record_path.is_file():
    raise SystemExit(f'compile record missing: {record_path} (bootstrap pass must run first)')

record = json.loads(record_path.read_text().strip().rstrip(','))
objects = []
for name in SOURCES:
    source = src_dir / name
    obj = OUT / (source.stem + '.o')
    command, args, i = [], record['arguments'], 0
    while i < len(args):
        arg = args[i]
        if arg == record['file']:
            command.append(str(source))
        elif arg in ('-o', '-MF', '-MT', '-MJ'):
            if arg == '-o':
                command += ['-o', str(obj)]
            i += 1
        elif arg == '-Xclang' and i + 1 < len(args) and args[i + 1].startswith('-W'):
            i += 1
        elif not arg.startswith('-W'):
            command.append(arg)
        i += 1
    command += ['-I', str(src_dir), '-mgeneral-regs-only', '-Wall', '-Wextra', '-Werror']
    subprocess.run(command, cwd=record['directory'], check=True, timeout=120)
    objects.append(str(obj))

archive = OUT / 'libOpd2601Stubs.a'
archive.unlink(missing_ok=True)
try:
    subprocess.run(['xcrun', 'ar', 'rcs', str(archive), *objects], check=True, timeout=30)
except FileNotFoundError:
    subprocess.run(['llvm-ar', 'rcs', str(archive), *objects], check=True, timeout=30)
print('PASS: libOpd2601Stubs.a', ' '.join(SOURCES))
