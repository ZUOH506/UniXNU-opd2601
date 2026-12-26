#!/usr/bin/env python3
"""Parse a flattened device tree blob (/sys/firmware/fdt) in pure Python and summarize MT6991 GPU nodes.

Read-only, stdlib-only, works on macOS and Linux without dtc. Never touches device MMIO.
"""
import argparse
import json
from pathlib import Path
import struct
import sys

FDT_MAGIC = 0xD00DFEED
FDT_BEGIN_NODE = 1
FDT_END_NODE = 2
FDT_PROP = 3
FDT_NOP = 4
FDT_END = 9

GPU_COMPAT_TOKENS = ('mali', 'mediatek,gpueb', 'mediatek,gpupdma', 'mt6991-gpu-smmu', 'mt6991-mfgpll')


class FdtError(ValueError):
    pass


def _u32(data, offset):
    if offset < 0 or offset + 4 > len(data):
        raise FdtError('FDT offset out of range')
    return struct.unpack_from('>I', data, offset)[0]


def decode_strings(raw):
    if not raw:
        return []
    parts = [p for p in raw.split(b'\0') if p]
    return [p.decode('utf-8', errors='replace') for p in parts]


def decode_cells(raw):
    if len(raw) % 4:
        raise FdtError(f'cell property byte length {len(raw)} is not a multiple of 4')
    return list(struct.unpack(f'>{len(raw) // 4}I', raw))


def parse_fdt(data):
    """Return a list of dicts: {path, name, props, address_cells, size_cells, children_names}."""
    if len(data) < 40 or struct.unpack_from('>I', data, 0)[0] != FDT_MAGIC:
        raise FdtError('not a valid flattened device tree blob (bad magic or <40 bytes)')
    totalsize = _u32(data, 4)
    off_struct = _u32(data, 8)
    off_strings = _u32(data, 12)
    size_strings = _u32(data, 32)
    size_struct = _u32(data, 36)
    if totalsize > len(data):
        raise FdtError(f'FDT totalsize {totalsize} exceeds blob length {len(data)}')
    if off_struct + size_struct > totalsize or off_strings + size_strings > totalsize:
        raise FdtError('FDT structure or strings block lies outside totalsize')

    strings_base = off_strings
    pos = off_struct
    end_struct = off_struct + size_struct
    stack = []          # list of mutable node dicts
    all_nodes = []

    def props_of(node):
        return node['props']

    while pos < end_struct:
        token = _u32(data, pos)
        pos += 4
        if token == FDT_NOP:
            continue
        if token == FDT_BEGIN_NODE:
            nul = data.find(b'\0', pos, end_struct)
            if nul < 0:
                raise FdtError('unterminated node name in FDT_BEGIN_NODE')
            name = data[pos:nul].decode('utf-8', errors='replace')
            pos = (nul + 4) & ~3
            parent_path = stack[-1]['path'] if stack else ''
            if not stack:
                path = '/' if not name else '/' + name
            else:
                path = parent_path.rstrip('/') + '/' + (name or '<unnamed>')
            addr_cells = size_cells = 2
            if stack:
                addr_cells = stack[-1]['address_cells']
                size_cells = stack[-1]['size_cells']
            node = {
                'path': path,
                'name': name or '/',
                'props': {},
                'address_cells': addr_cells,
                'size_cells': size_cells,
                'parent_path': parent_path,
            }
            all_nodes.append(node)
            if stack:
                stack[-1].setdefault('child_names', []).append(node['name'])
            stack.append(node)
        elif token == FDT_END_NODE:
            if not stack:
                raise FdtError('FDT_END_NODE without matching FDT_BEGIN_NODE')
            node = stack.pop()
            props = props_of(node)
            ac = decode_cells(props['#address-cells'])[0] if '#address-cells' in props else node['address_cells']
            sc = decode_cells(props['#size-cells'])[0] if '#size-cells' in props else node['size_cells']
            node['address_cells'] = ac
            node['size_cells'] = sc
        elif token == FDT_PROP:
            if not stack:
                raise FdtError('FDT_PROP outside any node')
            length = _u32(data, pos)
            nameoff = _u32(data, pos + 4)
            pos += 8
            if pos + length > end_struct or nameoff >= size_strings:
                raise FdtError('FDT_PROP length or nameoff out of range')
            nul = data.find(b'\0', strings_base + nameoff, strings_base + size_strings)
            if nul < 0:
                raise FdtError('unterminated property name')
            pname = data[strings_base + nameoff:nul].decode('utf-8', errors='replace')
            stack[-1]['props'][pname] = bytes(data[pos:pos + length])
            pos = (pos + length + 3) & ~3
        elif token == FDT_END:
            if stack:
                raise FdtError('FDT_END reached before all nodes closed')
            return all_nodes
        else:
            raise FdtError(f'unknown FDT structure token {token} at {pos - 4}')
    raise FdtError('FDT structure block ended without FDT_END')


def summarize_gpu(data):
    nodes = parse_fdt(data)
    matched = []
    for n in nodes:
        props = n['props']
        comp = decode_strings(props.get('compatible', b''))
        joined = ' '.join(comp).lower()
        if any(tok in joined for tok in GPU_COMPAT_TOKENS) or n['name'].startswith(('mali@', 'gpu@')):
            entry = {
                'path': n['path'],
                'name': n['name'],
                'compatible': comp,
                'status': decode_strings(props.get('status', b'\0okay\0'))[0] or 'okay',
            }
            if 'reg' in props:
                raw_cells = decode_cells(props['reg'])
                ac, sc = n['address_cells'], n['size_cells']
                step = ac + sc
                regs = []
                if step and len(raw_cells) % step == 0:
                    for i in range(0, len(raw_cells), step):
                        addr_vals = raw_cells[i:i + ac]
                        size_vals = raw_cells[i + ac:i + ac + sc]
                        base = 0
                        size = 0
                        for v in addr_vals:
                            base = (base << 32) | v
                        for v in size_vals:
                            size = (size << 32) | v
                        regs.append([base, size])
                entry['reg'] = regs
            if 'interrupts' in props:
                raw_irq = decode_cells(props['interrupts'])
                entry['interrupts'] = raw_irq
                entry['interrupt_spis'] = [raw_irq[i + 1] for i in range(0, len(raw_irq), 4) if i + 3 < len(raw_irq) and raw_irq[i] == 0]
            if 'interrupt-names' in props:
                entry['interrupt_names'] = decode_strings(props['interrupt-names'])
            if 'system-coherency' in props:
                entry['system_coherency'] = decode_cells(props['system-coherency'])[0]
            if '#iommu-cells' in props:
                entry['iommu_cells'] = decode_cells(props['#iommu-cells'])[0]
            # Count child OPP nodes (opp-hz u64) when present under an opp-table child.
            child_prefix = n['path'].rstrip('/') + '/'
            opp_hz = []
            for cand in nodes:
                if cand['path'].startswith(child_prefix) and 'opp-hz' in cand['props'] and len(cand['props']['opp-hz']) == 8:
                    val = struct.unpack('>Q', cand['props']['opp-hz'])[0]
                    # Only direct children of an opp-table child, not deep unrelated tables.
                    rest = cand['path'][len(child_prefix):]
                    if rest.count('/') == 1:
                        opp_hz.append(val)
            if opp_hz:
                entry['opp_hz'] = sorted(set(opp_hz), reverse=True)
            matched.append(entry)

    mali = [m for m in matched if any('mali' in c for c in m['compatible'])]
    return {
        'total_nodes': len(nodes),
        'matched_count': len(matched),
        'mali_present': bool(mali),
        'nodes': matched,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('fdt', type=Path, help='raw FDT blob (e.g. evidence/live-fdt.bin from /sys/firmware/fdt)')
    ap.add_argument('--json', type=Path, help='also write machine-readable JSON summary to this path')
    ap.add_argument('--no-compare', action='store_true', help='skip comparison with the official MT6991 reference')
    ap.add_argument('--strict', action='store_true', help='exit 2 if live FDT differs from official GPU reference')
    args = ap.parse_args()

    try:
        summary = summarize_gpu(args.fdt.read_bytes())
    except (OSError, FdtError) as exc:
        print(f'INSPECT GPU FDT ERROR: {exc}', file=sys.stderr)
        return 1

    comparison = None
    if not args.no_compare:
        sys.path.insert(0, str(Path(__file__).resolve().parent))
        import importlib.util
        spec = importlib.util.spec_from_file_location('_opd_gpu_check', Path(__file__).resolve().parent / 'check-gpu-hardware.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        comparison = mod.compare_summary(summary)

    report = dict(summary)
    if comparison is not None:
        report['comparison'] = comparison
    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, indent=2) + '\n')

    print(f'FDT nodes: {summary["total_nodes"]}, GPU-related nodes matched: {summary["matched_count"]}, Mali GPU present: {summary["mali_present"]}')
    for node in summary['nodes']:
        regs = ', '.join(f'{hex(b)}+{hex(s)}' for b, s in node.get('reg', [])) or '(no reg)'
        print(f"  - {node['path']} status={node['status']} compatible={node['compatible']} reg=[{regs}]")
        if 'interrupt_spis' in node:
            print(f"      IRQ SPIs={node['interrupt_spis']} names={node.get('interrupt_names', [])}")
        if 'opp_hz' in node:
            print(f"      OPPs: {len(node['opp_hz'])} entries, top={node['opp_hz'][0] if node['opp_hz'] else 0} Hz")

    mismatch = False
    if comparison is not None:
        print('Comparison against official MT6991 reference (comparison only, never writes hardware):')
        for item in comparison:
            state = 'MATCH' if item['match'] else 'DIFF/MISSING'
            print(f"  [{state}] {item['id']}: found={item['found']} {'; '.join(item['notes'])}")
            if not item['match']:
                mismatch = True
    if args.strict and mismatch:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
