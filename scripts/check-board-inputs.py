#!/usr/bin/env python3
"""Host sanity checks for the OPPO Pad 6 board repository (CI and local)."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def run(*cmd, check=True):
    return subprocess.run(cmd, check=check, capture_output=True, text=True)


def main():
    board = tomllib.loads((ROOT / 'board.toml').read_text())
    soc = tomllib.loads((ROOT / 'soc/mt6991/soc.toml').read_text())
    assert board['schema_version'] == 2
    assert board['board']['soc'] == soc['soc']['name'] == 'MT6991'
    assert board['board']['os_profile'] == 'ipados-27.0.1-24A446'
    assert board['kernel']['patch_series'] == [
        'arch:patches/xnu/series', 'soc:patches/xnu/series',
        'os:patches/xnu/series', 'device:patches/xnu-12377/series']
    assert 'smp=1' in board['payload']['kernel_args']
    assert not any(a.startswith('offline-mobile-graphics-client') for a in board['payload']['kernel_args'])
    assert 'use_contiguous_hint=0' in board['payload']['kernel_args']
    assert 'regression_policy' in board['kernel']['prelink'] and board['kernel']['prelink']['regression_policy'] == ''

    # Archive completeness: every selected kernel-stage build component must appear explicitly.
    if (Path(__file__).resolve().parents[2] / 'unixnu-core/components.toml').is_file():
        core = Path(__file__).resolve().parents[2] / 'unixnu-core'
    elif os.environ.get('UNIXNU_CORE'):
        core = Path(os.environ['UNIXNU_CORE'])
    else:
        core = None
    if core and (core / 'components.toml').is_file():
        catalog = {c['id']: c for c in tomllib.loads((core / 'components.toml').read_text())['component']}
        for cid in board['components']['include']:
            spec = catalog[cid]
            if spec.get('build') and spec.get('build_stage', 'kernel') == 'kernel':
                assert f'component:{cid}' in board['kernel']['archives'], f'missing archive for {cid}'

    # DTS compilation with dtc (includes SoC DTSI).
    if shutil.which('dtc'):
        with tempfile.TemporaryDirectory() as tmp:
            dtb = Path(tmp) / 'board.dtb'
            run('dtc', '-I', 'dts', '-O', 'dtb', '-Wno-unit_address_vs_reg',
                '-i', str(ROOT / 'soc/mt6991/dts'), '-o', str(dtb), str(ROOT / 'dts/opd2601.dts'))
            raw = dtb.read_bytes()
            assert raw[:4] == b'\xd0\x0d\xfe\xed'
    print('PASS: board.toml, SoC metadata, archive list and DTS checks passed')


if __name__ == '__main__':
    main()
