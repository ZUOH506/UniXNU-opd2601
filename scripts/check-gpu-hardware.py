#!/usr/bin/env python3
"""Verify the MT6991 Immortalis-G925 GPU reference inventory and stage-1 board GPU safety invariants.

Checks performed:
  1. soc/mt6991/dts/mt6991.dtsi compiles cleanly with dtc.
  2. GPU, GPU SMMUv3, GPUPMDA and GPUEB nodes match OPPO official mt6991.dts (reg, interrupts,
     interrupt-names, compatible, coherency / iommu cells).
  3. Every reference node remains status = "disabled" and has NO unixnu,adt-name, so the
     framework ADT generator cannot export GPU hardware to XNU yet.
  4. board.toml does not select Qualcomm Adreno740 / AdrenoMetal / NativeMetal or the SMMUv2-only
     ArmSmmu4K kit, and still boots the stage-1 text console.
"""
import argparse
import importlib.util
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

ROOT = Path(__file__).resolve().parents[1]
STAGE = Path(__file__).resolve().parent


def _load_sibling():
    spec = importlib.util.spec_from_file_location('opd_inspect_gpu_fdt', STAGE / 'inspect-gpu-fdt.py')
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def irq_cells(*spis):
    # MT6991 GICv3 uses 4 cells per specifier: <GIC_SPI(0) num IRQ_TYPE_LEVEL_HIGH(4) 0>
    return [v for spi in spis for v in (0, spi, 4, 0)]


EXPECTED = {
    'gpu': {
        'node_name': 'gpu@48000000',
        'official_node_name': 'mali@48000000',
        'compatible': ['mediatek,mali', 'arm,mali-valhall'],
        'reg': [[0x48000000, 0x480000]],
        'interrupts': irq_cells(606, 605, 604, 607, 608, 612),
        'interrupt_names': ['JOB', 'MMU', 'GPU', 'EVENT', 'PWR', 'GPUEB_MBOX1'],
        'system_coherency': 0,
    },
    'gpu_smmu': {
        'node_name': 'iommu@48600000',
        'official_node_name': 'iommu@48600000',
        'compatible': ['arm,smmu-v3', 'mtk,smmu-v700', 'mediatek,mt6991-gpu-smmu'],
        'reg': [[0x48600000, 0x1E0000], [0x487E0000, 0x10000]],
        'interrupts': irq_cells(616),
        'interrupt_names': ['combined'],
        'iommu_cells': 1,
    },
    'gpupdma': {
        'node_name': 'gpupdma@48540000',
        'official_node_name': 'gpupdma@48540000',
        'compatible': ['mediatek,gpupdma'],
        'reg': [[0x48540000, 0x2000], [0x4B800704, 0x4], [0x13F840, 0x28]],
    },
    'gpueb': {
        'node_name': 'gpueb@4b000000',
        'official_node_name': 'gpueb@4b000000',
        'compatible': ['mediatek,gpueb'],
        'reg': [
            [0x4B000000, 0xA0000], [0x4B09FD00, 0x80], [0x4B140100, 0x200],
            [0x4B120000, 0x100], [0x4B130000, 0x200], [0x4B09FD80, 0x280],
            [0x4B170008, 0x4], [0x4B170004, 0x4], [0x4B170074, 0x4],
            [0x4B170000, 0x4], [0x4B170078, 0x4], [0x4B800504, 0x4],
        ],
        'interrupts': irq_cells(608),
        'interrupt_names': ['mbox0'],
    },
}

FORBIDDEN_COMPONENTS = ('Adreno740', 'AdrenoMetal', 'NativeMetal', 'ArmSmmu4K')


class CheckFailure(RuntimeError):
    pass


def _dtc_compile(dtsi_path):
    if not shutil.which('dtc'):
        raise CheckFailure('dtc not found in PATH (install device-tree-compiler)')
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        wrapper = tmp_dir / 'wrapper.dts'
        wrapper.write_text(f'/dts-v1/;\n/include/ "{dtsi_path.name}"\n')
        dtb = tmp_dir / 'mt6991.dtb'
        p = subprocess.run(
            ['dtc', '-I', 'dts', '-O', 'dtb', '-i', str(dtsi_path.parent), '-o', str(dtb), str(wrapper)],
            capture_output=True, text=True,
        )
        if p.returncode != 0 or not dtb.is_file():
            raise CheckFailure(f'dtc failed on {dtsi_path}: {p.stderr.strip()}')
        return dtb.read_bytes()


def compare_summary(summary):
    results = []
    nodes = summary['nodes']
    for key, exp in EXPECTED.items():
        base_addr = exp['reg'][0][0]
        cands = [n for n in nodes if n.get('reg') and n['reg'][0][0] == base_addr]
        if not cands and key == 'gpu':
            cands = [n for n in nodes if 'mediatek,mali' in n['compatible'] and n.get('reg') and n['reg'][0][0] == base_addr]
        notes = []
        ok = True
        if not cands:
            results.append({'id': key, 'found': False, 'match': False, 'notes': [f'no node at {hex(base_addr)}']})
            continue
        n = cands[0]
        for field, prop_key in (('compatible', 'compatible'), ('reg', 'reg'), ('interrupts', 'interrupts'),
                               ('interrupt_names', 'interrupt_names'), ('system_coherency', 'system_coherency'),
                               ('iommu_cells', 'iommu_cells')):
            if field not in exp:
                continue
            got = n.get(prop_key)
            if got != exp[field]:
                ok = False
                notes.append(f'{field} differs: got {got!r}, expected {exp[field]!r}')
        if n['status'] not in ('okay', 'ok'):
            notes.append(f"live status={n['status']!r} (driver probe behavior differs from an enabled Android node)")
        results.append({'id': key, 'found': True, 'match': ok, 'notes': notes or ['reg/IRQ/compatible match official reference']})
    return results


def check_files(dtsi_path, board_path, live_fdt=None, strict_live=False):
    fdt_mod = _load_sibling()
    raw_dtb = _dtc_compile(dtsi_path)
    all_nodes = fdt_mod.parse_fdt(raw_dtb)
    by_name = {n['name']: n for n in all_nodes if n['path'].count('/') == 1}

    for key, exp in EXPECTED.items():
        node = by_name.get(exp['node_name'])
        if node is None:
            raise CheckFailure(f'DTSI missing root-level node {exp["node_name"]} ({key})')
        props = node['props']
        status = fdt_mod.decode_strings(props.get('status', b''))
        if status != ['disabled']:
            raise CheckFailure(f'{key} ({node["name"]}) must stay status = "disabled" until power/SMMU/CSF driver is verified')
        if 'unixnu,adt-name' in props:
            raise CheckFailure(f'{key} must not have unixnu,adt-name (would export GPU MMIO to XNU arm-io ADT)')
        for field in ('compatible', 'reg', 'interrupts', 'interrupt_names'):
            if field not in exp:
                continue
            prop_name = 'interrupt-names' if field == 'interrupt_names' else field
            prop = props.get(prop_name, b'')
            if field == 'compatible':
                got = fdt_mod.decode_strings(prop)
            elif field == 'interrupt_names':
                got = fdt_mod.decode_strings(prop)
            elif field == 'reg':
                raw_c = fdt_mod.decode_cells(prop)
                if len(raw_c) % 4 != 0:
                    raise CheckFailure(f'{key}: malformed reg encoding length {len(raw_c)}')
                got = []
                for i in range(0, len(raw_c), 4):
                    base = (raw_c[i] << 32) | raw_c[i + 1]
                    size = (raw_c[i + 2] << 32) | raw_c[i + 3]
                    got.append([base, size])
            else:
                got = fdt_mod.decode_cells(prop)
            if got != exp[field]:
                raise CheckFailure(f'{key}: {field} mismatch: got {got!r}, expected {exp[field]!r}')
        for field in ('system_coherency', 'iommu_cells'):
            if field in exp:
                prop_name = 'system-coherency' if field == 'system_coherency' else '#iommu-cells'
                got = fdt_mod.decode_cells(props.get(prop_name, b''))
                if got != [exp[field]]:
                    raise CheckFailure(f'{key}: {prop_name} mismatch: got {got}, expected [{exp[field]}]')

    board = tomllib.loads(board_path.read_text())
    include = board.get('components', {}).get('include', [])
    for bad in FORBIDDEN_COMPONENTS:
        if bad in include:
            raise CheckFailure(f'board.toml components.include must not contain {bad} on Immortalis-G925')
    kargs = board.get('payload', {}).get('kernel_args', [])
    if '-uketextconsole' not in kargs:
        raise CheckFailure('board.toml payload.kernel_args must keep -uketextconsole for stage-1 bring-up')

    live_report = None
    if live_fdt is not None:
        summary = fdt_mod.summarize_gpu(Path(live_fdt).read_bytes())
        live_report = compare_summary(summary)
        if strict_live and any(not item['match'] for item in live_report):
            raise CheckFailure(f'live FDT GPU nodes differ from reference: {[i["id"] for i in live_report if not i["match"]]}')

    return {'checked_nodes': list(EXPECTED), 'live': live_report}


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--root', type=Path, default=ROOT, help='device repo root (default: repository of this script)')
    ap.add_argument('--dtsi', type=Path, help='override SoC DTSI path (for tests)')
    ap.add_argument('--board', type=Path, help='override board.toml path (for tests)')
    ap.add_argument('--live-fdt', type=Path, help='optional live FDT blob to cross-check GPU facts against')
    ap.add_argument('--strict-live', action='store_true', help='fail if --live-fdt GPU nodes differ from reference')
    args = ap.parse_args()

    root = args.root.resolve()
    dtsi = args.dtsi or root / 'soc/mt6991/dts/mt6991.dtsi'
    board = args.board or root / 'board.toml'
    try:
        check_files(dtsi, board, args.live_fdt, args.strict_live)
    except (CheckFailure, OSError, ValueError) as exc:
        print(f'GPU HARDWARE INPUT CHECK FAIL: {exc}', file=sys.stderr)
        return 1
    print('GPU HARDWARE INPUT CHECK PASS: 4 disabled non-ADT reference nodes match official MT6991 reg/IRQ, '
          'no Adreno/SMMUv2 kits selected, -uketextconsole retained')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
