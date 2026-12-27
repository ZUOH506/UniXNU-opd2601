#!/usr/bin/env python3
"""Offline MT6991 Immortalis-G925 topology extractor and bring-up dependency planner.

Reads a live FDT blob (/sys/firmware/fdt) or a compiled DTB, resolves phandle links,
and emits a JSON/text bring-up plan plus the topology dictionary consumed by
gpu_bringup_model.BringupStateMachine.

This script is strictly read-only and offline: it never opens /dev/mem, never touches
MMIO, and never authorizes enabling GPU MMIO on its own.
"""
import argparse
import importlib.util
import json
from pathlib import Path
import struct
import sys

STAGE = Path(__file__).resolve().parent


def _load_sibling(filename, modname):
    spec = importlib.util.spec_from_file_location(modname, STAGE / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


_fdt_mod = _load_sibling('inspect-gpu-fdt.py', '_plan_fdt_parser')
_model_mod = _load_sibling('gpu_bringup_model.py', '_plan_bringup_model')


class FdtIndex:
    def __init__(self, nodes):
        self.nodes = nodes
        self.by_path = {n['path']: n for n in nodes}
        self.root = self.by_path.get('/') or (nodes[0] if nodes else None)
        self.phandles = {}
        for n in nodes:
            for key in ('phandle', 'linux,phandle'):
                raw = n['props'].get(key)
                if raw and len(raw) == 4:
                    val = struct.unpack('>I', raw)[0]
                    if val:
                        self.phandles[val] = n

    def u32s(self, node, prop):
        raw = node['props'].get(prop)
        if not raw or len(raw) % 4:
            return []
        return list(struct.unpack(f'>{len(raw) // 4}I', raw))

    def u64s(self, node, prop):
        raw = node['props'].get(prop)
        if not raw or len(raw) % 8:
            return []
        return list(struct.unpack(f'>{len(raw) // 8}Q', raw))

    def strs(self, node, prop):
        raw = node['props'].get(prop)
        if not raw:
            return []
        return [s for s in raw.split(b'\0') if s for s in [s.decode('utf-8', errors='replace')]]

    def text(self, node, prop, default=''):
        vals = self.strs(node, prop)
        return vals[0] if vals else default

    def has(self, node, prop):
        return prop in node['props']

    def by_phandle(self, ph):
        return self.phandles.get(ph)

    def ref(self, node, prop):
        vals = self.u32s(node, prop)
        return self.by_phandle(vals[0]) if vals else None

    def reg_pairs(self, node):
        parent = self.by_path.get(node['parent_path'])
        ac = parent['address_cells'] if parent else node['address_cells']
        sc = parent['size_cells'] if parent else node['size_cells']
        cells = self.u32s(node, 'reg')
        step = ac + sc
        if not step or len(cells) % step:
            return []
        out = []
        for i in range(0, len(cells), step):
            base = 0
            for v in cells[i:i + ac]:
                base = (base << 32) | v
            size = 0
            for v in cells[i + ac:i + step]:
                size = (size << 32) | v
            out.append([base, size])
        return out

    def reg_named(self, node):
        regs = self.reg_pairs(node)
        names = self.strs(node, 'reg-names')
        out = []
        for idx, (base, size) in enumerate(regs):
            rname = names[idx] if idx < len(names) else f'reg[{idx}]'
            entry = {'index': idx, 'name': rname, 'base': base, 'size': size}
            if rname == 'mbox0_init':
                # Official mt6991.dts comment: "arbitrary addr to avoid error msg".
                entry['dummy_placeholder'] = True
                entry['do_not_touch_mmio'] = True
            out.append(entry)
        return out

    def interrupts(self, node):
        cells = self.u32s(node, 'interrupts')
        if not cells:
            return []
        parent = self.ref(node, 'interrupt-parent')
        icells = 4
        if parent is not None and self.u32s(parent, '#interrupt-cells'):
            icells = self.u32s(parent, '#interrupt-cells')[0]
        if icells not in (3, 4) or len(cells) % icells:
            icells = 4 if len(cells) % 4 == 0 else 3
        names = self.strs(node, 'interrupt-names')
        out = []
        for i in range(0, len(cells), icells):
            kind_cell, num = cells[i], cells[i + 1]
            flags = cells[i + 2] if icells >= 3 else None
            kind = 'SPI' if kind_cell == 0 else ('PPI' if kind_cell == 1 else f'type{kind_cell}')
            idx = i // icells
            out.append({
                'kind': kind,
                'number': num,
                'flags': flags,
                'name': names[idx] if idx < len(names) else f'irq[{idx}]',
            })
        return out

    def find_compat(self, token):
        return [n for n in self.nodes if any(token == c or token in c for c in self.strs(n, 'compatible'))]


def _first(nodes):
    return nodes[0] if nodes else None


def build_plan(fdt_bytes, vbuck_map=None, spi608_owner='gpueb'):
    nodes = _fdt_mod.parse_fdt(fdt_bytes)
    idx = FdtIndex(nodes)
    root = idx.root

    mali = _first([n for n in idx.nodes if 'mediatek,mali' in idx.strs(n, 'compatible')])
    if mali is None:
        mali = _first([n for n in idx.nodes if n['name'].startswith('mali@') and idx.reg_pairs(n)
                       and idx.reg_pairs(n)[0][0] == 0x48000000])
    gpueb = _first([n for n in idx.nodes if 'mediatek,gpueb' in idx.strs(n, 'compatible')])
    smmu = _first([n for n in idx.nodes if 'mediatek,mt6991-gpu-smmu' in idx.strs(n, 'compatible')])
    if smmu is None:
        smmu = _first([n for n in idx.nodes if idx.reg_pairs(n) and idx.reg_pairs(n)[0][0] == 0x48600000])
    ghpm = _first([n for n in idx.nodes if 'mediatek,ghpm' in idx.strs(n, 'compatible')])
    gpufreq = _first([n for n in idx.nodes if 'mediatek,gpufreq' in idx.strs(n, 'compatible')])
    gpufreq_wrap = _first([n for n in idx.nodes if 'mediatek,gpufreq_wrapper' in idx.strs(n, 'compatible')])
    gpupdma = _first([n for n in idx.nodes if 'mediatek,gpupdma' in idx.strs(n, 'compatible')])

    blockers = []
    missing = [name for name, n in (('mali', mali), ('gpueb', gpueb), ('gpu_smmu', smmu)) if n is None]
    for name in missing:
        blockers.append(f'missing_gpu_subsystem_node:{name}')
    if mali is None or gpueb is None:
        raise ValueError(f'input FDT lacks mandatory GPU nodes: {missing}')

    compat = idx.strs(root, 'compatible') if root else []
    model = idx.text(root, 'model', '') if root else ''
    identity_text = f'{model} {" ".join(compat)}'.lower()
    identity_ok = ('opd2601' in identity_text or 'mt6991' in identity_text)
    if not identity_ok:
        blockers.append(f'board_identity_not_confirmed_as_opd2601_or_mt6991: model={model!r} compatible={compat}')

    # ---------------- OPP table ----------------
    opp_node = idx.ref(mali, 'operating-points-v2')
    opp_entries = []
    if opp_node is not None:
        for n in idx.nodes:
            if n['parent_path'] != opp_node['path'] or 'opp-hz' not in n['props']:
                continue
            hz_vals = idx.u64s(n, 'opp-hz')
            if not hz_vals:
                continue
            uv_raw = idx.u32s(n, 'opp-microvolt')
            uv_target = uv_raw[1] if len(uv_raw) >= 3 else (uv_raw[0] if uv_raw else None)
            opp_entries.append({'node': n['name'], 'hz': hz_vals[0], 'microvolt': uv_target,
                                'microvolt_cells': uv_raw})
    else:
        # Fallback: direct child path search (dtc-compiled trees without phandle on opp ref).
        for n in idx.nodes:
            if not n['path'].startswith(mali['path'].rstrip('/') + '/'):
                continue
            hz_vals = idx.u64s(n, 'opp-hz')
            if hz_vals:
                uv_raw = idx.u32s(n, 'opp-microvolt')
                opp_entries.append({'node': n['name'], 'hz': hz_vals[0],
                                    'microvolt': uv_raw[0] if uv_raw else None})

    by_hz = {}
    for e in opp_entries:
        by_hz.setdefault(e['hz'], []).append(e['microvolt'])
    unique_hz = sorted(by_hz, reverse=True)
    unique_opps = [{'hz': hz, 'microvolts': sorted({uv for uv in by_hz[hz] if uv is not None})} for hz in unique_hz]
    duplicate_opp_entries = [{'hz': hz, 'count': len(by_hz[hz]), 'microvolts': sorted({u for u in by_hz[hz] if u})}
                             for hz in sorted(by_hz) if len(by_hz[hz]) > 1]
    monotonic_ok = True
    ordered_uv = []
    for u in unique_opps:
        if not u['microvolts']:
            monotonic_ok = False
        else:
            ordered_uv.append(max(u['microvolts']))
    for a, b in zip(ordered_uv, ordered_uv[1:]):
        if b > a:
            monotonic_ok = False
    if not unique_hz:
        blockers.append('gpu_opp_table_empty_or_unresolved')
    if not monotonic_ok:
        blockers.append('gpu_opp_voltage_monotonicity_check_failed')

    uv_all = [u for u in ordered_uv]
    min_uv = min(uv_all) if uv_all else 500_000
    max_uv = max(uv_all) if uv_all else 850_000

    # ---------------- GPUEB mailbox ----------------
    send_cells = idx.u32s(gpueb, 'send-table')
    recv_cells = idx.u32s(gpueb, 'recv-table')
    send_names = idx.strs(gpueb, 'send-name-table')
    recv_names = idx.strs(gpueb, 'recv-name-table')
    mbox_count = (idx.u32s(gpueb, 'mbox-count') or [1])[0]
    mbox_size = (idx.u32s(gpueb, 'mbox-size') or [160])[0]
    slot_size = (idx.u32s(gpueb, 'slot-size') or [4])[0]
    ts_mbox = (idx.u32s(gpueb, 'ts-mbox') or [0])[0]

    send_rows = []
    if len(send_cells) % 3:
        blockers.append(f'gpueb_send_table_misaligned_cells:{len(send_cells)}')
    else:
        for i in range(0, len(send_cells), 3):
            send_rows.append({'id': send_cells[i], 'mbox': send_cells[i + 1], 'send_size': send_cells[i + 2]})
    recv_rows = []
    if len(recv_cells) % 5:
        blockers.append(f'gpueb_recv_table_misaligned_cells:{len(recv_cells)}')
    else:
        for i in range(0, len(recv_cells), 5):
            recv_rows.append({'id': recv_cells[i], 'mbox': recv_cells[i + 1],
                              'recv_size': recv_cells[i + 2], 'recv_opt': recv_cells[i + 3],
                              'cb_ctx_opt': recv_cells[i + 4]})
    if send_names and len(send_names) != len(send_rows):
        blockers.append(f'gpueb_send_name_count_mismatch:{len(send_names)}_names_vs_{len(send_rows)}_rows')
    if recv_names and len(recv_names) != len(recv_rows):
        blockers.append(f'gpueb_recv_name_count_mismatch:{len(recv_names)}_names_vs_{len(recv_rows)}_rows')
    for label, rows in (('send', send_rows), ('recv', recv_rows)):
        for r in rows:
            if r['mbox'] >= mbox_count:
                blockers.append(f'gpueb_{label}_row_mbox_out_of_range:id={r["id"]},mbox={r["mbox"]}')
    if ts_mbox >= mbox_count:
        blockers.append(f'gpueb_ts_mbox_out_of_range:{ts_mbox}')

    send_dict = {}
    for i, r in enumerate(send_rows):
        send_dict[str(r['id'])] = dict(r, name=send_names[i] if i < len(send_names) else f'id{r["id"]}')
    recv_dict = {}
    for i, r in enumerate(recv_rows):
        recv_dict[str(r['id'])] = dict(r, name=recv_names[i] if i < len(recv_names) else f'id{r["id"]}')

    mem_cells = idx.u32s(gpueb, 'gpueb-mem-table')
    mem_names = idx.strs(gpueb, 'gpueb-mem-name-table')
    gpueb_mem = []
    if len(mem_cells) % 2:
        blockers.append(f'gpueb_mem_table_misaligned:{len(mem_cells)}')
    else:
        for i in range(0, len(mem_cells), 2):
            mid, msize = mem_cells[i], mem_cells[i + 1]
            gpueb_mem.append({'id': mid, 'size_bytes': msize,
                              'name': mem_names[i // 2] if i // 2 < len(mem_names) else f'mem{mid}'})

    gpueb_regs = idx.reg_named(gpueb)
    reg_names = idx.strs(gpueb, 'reg-names')
    if reg_names and len(reg_names) != len(gpueb_regs):
        blockers.append(f'gpueb_reg_names_count_mismatch:{len(reg_names)}_names_vs_{len(gpueb_regs)}_regs')

    # ---------------- SMMUv3 & protected memory ----------------
    smmu_icells = (idx.u32s(smmu, '#iommu-cells') or [1])[0]
    smmu_irq_disabled = bool((idx.u32s(smmu, 'interrupt-disable') or [0])[0])
    mpam_cfg = idx.u32s(smmu, 'mtk,mpam-cfg')
    mpam_triples = [{'sid': mpam_cfg[i], 'partid': mpam_cfg[i + 1], 'pmg': mpam_cfg[i + 2]}
                    for i in range(0, len(mpam_cfg) - len(mpam_cfg) % 3, 3)]
    pma_node = idx.ref(mali, 'protected-memory-allocator')
    pma = {}
    sids = set()
    if pma_node is not None:
        for key in ('pma-version', 'gpr-id', 'protected-reserve-size', 'disable-init-gpu-iommu'):
            vals = idx.u32s(pma_node, key)
            if vals:
                pma[key.replace('-', '_')] = vals[0]
        for child in idx.nodes:
            if child['parent_path'] == pma_node['path'] and 'iommus' in child['props']:
                iom = idx.u32s(child, 'iommus')
                for i in range(0, len(iom), max(1, smmu_icells + 1)):
                    sid_vals = iom[i + 1:i + 1 + smmu_icells]
                    for sv in sid_vals:
                        sids.add(sv)
    if not sids:
        sids = {1, 2}
    smmu_sids = sorted(sids)

    # ---------------- IRQ conflicts across entire FDT ----------------
    irq_owners = {}
    for n in nodes:
        for irq in idx.interrupts(n):
            if irq['kind'] == 'SPI':
                irq_owners.setdefault(irq['number'], []).append(
                    {'node': n['path'], 'name': irq['name'], 'flags': irq['flags']})
    conflicts = {}
    for spi, owners in sorted(irq_owners.items()):
        distinct_paths = {o['node'] for o in owners}
        if len(distinct_paths) > 1:
            conflicts[str(spi)] = owners
    if '608' in conflicts:
        irq_policy = {'608': spi608_owner}
    else:
        irq_policy = {}
    if spi608_owner not in ('gpueb', 'mali'):
        raise ValueError('spi608_owner must be gpueb or mali')

    # ---------------- Regulators & VGPU/VSTACK provenance ----------------
    regulators = []
    for n in nodes:
        if 'regulator-name' not in n['props']:
            continue
        regs = idx.reg_pairs(n)
        min_cell = idx.u32s(n, 'regulator-min-microvolt')
        max_cell = idx.u32s(n, 'regulator-max-microvolt')
        regulators.append({
            'name': idx.text(n, 'regulator-name'),
            'compatible_name': idx.text(n, 'regulator-compatible', ''),
            'path': n['path'],
            'min_uv': min_cell[0] if min_cell else None,
            'max_uv': max_cell[0] if max_cell else None,
            'always_on': idx.has(n, 'regulator-always-on'),
        })
    vbuck_candidates = [
        r for r in regulators
        if ('vbuck' in r['compatible_name'] or 'vbuck' in r['name'].lower())
        and r['min_uv'] is not None and r['max_uv'] is not None
        and r['min_uv'] <= min_uv and r['max_uv'] >= max_uv
    ]
    vbuck_candidates.sort(key=lambda r: r['name'])

    # Look for explicit per-rail supply phandles in live FDT (absent in generic mt6991.dts).
    explicit_rail_refs = {}
    for n in (mali, gpufreq, ghpm):
        if n is None:
            continue
        for prop in n['props']:
            if not prop.endswith('supply'):
                continue
            target = idx.ref(n, prop)
            tname = idx.text(target, 'regulator-name', target['path']) if target else None
            explicit_rail_refs[f'{n["name"]}.{prop}'] = tname

    vbuck_map_report = {'provided': vbuck_map is not None, 'valid': False, 'mapping': None}
    if vbuck_map is None:
        blockers.append('vgpu_vstack_regulator_mapping_unresolved: do not guess which mt6316 vbuck is VGPU/VSTACK; '
                        'confirm from live /sys/kernel/debug/regulator/regulator_summary and pass --vbuck-map')
    else:
        try:
            normalized = _model_mod.validate_vbuck_map(vbuck_map)
            for key, m in normalized.items():
                match = [r for r in regulators if r['name'] == m['regulator_name']]
                if not match:
                    raise _model_mod.GpuSafetyError(f'{key} regulator {m["regulator_name"]!r} not found in FDT')
                r = match[0]
                if r['min_uv'] is not None and m['microvolt'] < r['min_uv']:
                    raise _model_mod.GpuSafetyError(f'{key} voltage below {r["name"]} min {r["min_uv"]}')
                if r['max_uv'] is not None and m['microvolt'] > r['max_uv']:
                    raise _model_mod.GpuSafetyError(f'{key} voltage above {r["name"]} max {r["max_uv"]}')
            if normalized['vgpu']['regulator_name'] == normalized['vstack']['regulator_name']:
                blockers.append('vbuck_map_maps_vgpu_and_vstack_to_same_physical_regulator')
            else:
                vbuck_map_report = {'provided': True, 'valid': True, 'mapping': normalized,
                                   'dual_buck_confirmed': bool(vbuck_map.get('dual_buck_confirmed', False))}
        except _model_mod.GpuSafetyError as exc:
            blockers.append(f'vbuck_map_invalid:{exc}')

    dual_buck = bool((idx.u32s(gpufreq_wrap, 'dual-buck') or [1])[0]) if gpufreq_wrap is not None else True

    # Project-level facts are always blockers to "GPU usable in XNU now".
    blockers.append('no_native_xnu_csf_gpu_driver_or_metal_frontend: kernel currently only has GOP text console')

    steps = [
        {'id': 1, 'name': 'capture_live_topology_and_evidence', 'depends_on': [],
         'mmio_regions': [], 'description': 'Read live FDT, regulator_summary, clk_summary and /proc/interrupts over ADB.'},
        {'id': 2, 'name': 'confirm_vgpu_vstack_rails', 'depends_on': [1],
         'mmio_regions': [], 'description': 'Bind VGPU and VSTACK to two distinct verified physical regulator nodes; never guess.'},
        {'id': 3, 'name': 'program_rails_and_ghpm_power', 'depends_on': [2],
         'mmio_regions': ['GHPM/power controller (via regulator/SMPI abstraction, not raw Mali window)'],
         'description': 'Enable rails within OPP limits, then run GHPM power-domain sequence with SPM checks.'},
        {'id': 4, 'name': 'boot_gpueb_and_sync_mailbox_ipi', 'depends_on': [3],
         'mmio_regions': ['GPUEB control/mbox registers (excluding dummy mbox0_init)'],
         'description': 'Load verified GPUEB firmware, clean/invalidate non-coherent buffers, wait bounded IPI ACK; SPI 608 single owner.'},
        {'id': 5, 'name': 'configure_smmu3_sid_ste_cmdq', 'depends_on': [4],
         'mmio_regions': ['gpu_smmu@0x48600000+0x1e0000 and 0x487e0000+0x10000'],
         'description': 'Initialize SMMUv3 command/event queues and STEs for SIDs from PMA; use fault polling when interrupt-disable=1.'},
        {'id': 6, 'name': 'load_csf_firmware_and_probe_gpu_id', 'depends_on': [5],
         'mmio_regions': ['Mali 0x48000000 window — ONLY after steps 3-5 verified on hardware'],
         'description': 'Load CSF MCU firmware, verify handshake, perform first bounded GPU_ID read with timeout.'},
        {'id': 7, 'name': 'csf_queues_and_dma_memory', 'depends_on': [6],
         'mmio_regions': ['Mali GPU/MMIO + CSF doorbells'],
         'description': 'Bring up CSF group/user queues, non-coherent cache maintenance, and DMAMapping/IOMapper path.'},
        {'id': 8, 'name': 'userspace_api_bridge', 'depends_on': [7],
         'mmio_regions': [],
         'description': 'Expose a kbase-CSF compatible UAPI for Mesa PanVK (Vulkan) first; Metal frontend bridge is a later project.'},
    ]

    # Extra SoC context properties for the report.
    ghpm_regs = idx.reg_named(ghpm) if ghpm is not None else []
    gpufreq_wrap_info = None
    if gpufreq_wrap is not None:
        gpufreq_wrap_info = {
            'gpufreq_version': (idx.u32s(gpufreq_wrap, 'gpufreq-version') or [None])[0],
            'dual_buck': dual_buck,
            'gpueb_support': (idx.u32s(gpufreq_wrap, 'gpueb-support') or [0])[0],
        }

    return {
        'hardware_safe_to_enable_now': False,
        'mmio_execution_performed': False,
        'compatible': compat,
        'model': model,
        'board_identity_ok': identity_ok,
        'mali_present': mali is not None,
        'gpueb_present': gpueb is not None,
        'non_coherent': bool((idx.u32s(mali, 'system-coherency') or [0])[0] == 0),
        'dual_buck': dual_buck,
        'min_opp_microvolt': min_uv,
        'max_opp_microvolt': max_uv,
        'opp_unique': unique_opps,
        'opp_entry_count': len(opp_entries),
        'opp_duplicate_entries': duplicate_opp_entries,
        'opp_voltage_monotonic_ok': monotonic_ok,
        'gpueb': {
            'mbox_count': mbox_count, 'mbox_size_slots': mbox_size, 'slot_size_bytes': slot_size,
            'ts_mbox': ts_mbox, 'send_rows': len(send_rows), 'recv_rows': len(recv_rows),
            'registers': gpueb_regs, 'shared_memory_tables': gpueb_mem,
        },
        'gpueb_send_table': send_dict,
        'gpueb_recv_table': recv_dict,
        'ghpm_registers': ghpm_regs,
        'gpufreq_wrapper': gpufreq_wrap_info,
        'gpupdma': {
            'reg': idx.reg_pairs(gpupdma),
            'ringbuf_page_order': (idx.u32s(gpupdma, 'ringbuf-page-order') or [None])[0],
            'config_mode': (idx.u32s(gpupdma, 'config-mode') or [None])[0],
        } if gpupdma is not None else None,
        'smmu': {
            'reg': idx.reg_pairs(smmu), 'iommu_cells': smmu_icells,
            'interrupt_disable': smmu_irq_disabled, 'fault_polling_required': smmu_irq_disabled,
            'sids': smmu_sids, 'mpam_cfg': mpam_triples, 'dma_coherent': idx.has(smmu, 'dma-coherent'),
        },
        'smmu_interrupt_disabled': smmu_irq_disabled,
        'smmu_sids': smmu_sids,
        'pma': pma,
        'irq_conflicts': conflicts,
        'irq_policy': irq_policy,
        'regulator_summary': {
            'total_regulator_nodes': len(regulators),
            'vbuck_candidates_covering_opp_range': vbuck_candidates,
            'explicit_gpu_supply_phandles_resolved': explicit_rail_refs,
        },
        'vbuck_map': vbuck_map_report,
        'blockers': blockers,
        'steps': steps,
        'firmware_action_taken': False,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('fdt', type=Path, help='live FDT blob or DTB file')
    ap.add_argument('--json', type=Path, help='write full JSON plan to this path')
    ap.add_argument('--vbuck-map', type=Path, help='JSON file with confirmed vgpu/vstack regulator mapping')
    ap.add_argument('--spi608-owner', choices=('gpueb', 'mali'), default='gpueb',
                    help='single interrupt owner policy for overlapping SPI 608 (default: gpueb, Mali PWR polled/notified)')
    ap.add_argument('--fail-on-blockers', action='store_true',
                    help='exit with code 2 if any bring-up blockers remain')
    args = ap.parse_args()

    vbuck_map = None
    if args.vbuck_map:
        try:
            vbuck_map = json.loads(args.vbuck_map.read_text())
        except (OSError, ValueError) as exc:
            print(f'GPU BRINGUP PLAN ERROR: cannot read vbuck map: {exc}', file=sys.stderr)
            return 1

    try:
        plan = build_plan(args.fdt.read_bytes(), vbuck_map=vbuck_map, spi608_owner=args.spi608_owner)
    except (OSError, ValueError) as exc:
        print(f'GPU BRINGUP PLAN ERROR: {exc}', file=sys.stderr)
        return 1

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(plan, indent=2) + '\n')

    print(f'Board model={plan["model"]!r} compatible={plan["compatible"]} identity_ok={plan["board_identity_ok"]}')
    print(f'OPP entries={plan["opp_entry_count"]}, unique Hz={len(plan["opp_unique"])}, '
          f'range={plan["min_opp_microvolt"]}..{plan["max_opp_microvolt"]} uV, '
          f'duplicates={len(plan["opp_duplicate_entries"])}')
    if plan['opp_duplicate_entries']:
        for d in plan['opp_duplicate_entries']:
            print(f'  duplicate OPP hz={d["hz"]} count={d["count"]} microvolts={d["microvolts"]}')
    print(f'GPUEB: mbox={plan["gpueb"]["mbox_count"]}x{plan["gpueb"]["mbox_size_slots"]} slots '
          f'(slot={plan["gpueb"]["slot_size_bytes"]}B), send_rows={plan["gpueb"]["send_rows"]}, recv_rows={plan["gpueb"]["recv_rows"]}')
    dummy_regs = [r for r in plan['gpueb']['registers'] if r.get('dummy_placeholder')]
    for r in dummy_regs:
        print(f'  DO-NOT-TOUCH dummy placeholder: {r["name"]} at {hex(r["base"])} size {hex(r["size"])}')
    smmu = plan['smmu']
    print(f'SMMUv3: SIDs={plan["smmu_sids"]}, interrupt_disable={smmu["interrupt_disable"]} '
          f'(fault polling required={smmu["fault_polling_required"]})')
    print(f'Non-coherent Mali (cache sync required)={plan["non_coherent"]}, dual_buck={plan["dual_buck"]}')
    print('Shared SPIs across nodes (policy owner applied for 608):')
    for spi, owners in plan['irq_conflicts'].items():
        desc = ', '.join(f'{o["name"]}@{o["node"]}' for o in owners)
        print(f'  SPI {spi}: {desc} -> policy={plan["irq_policy"].get(spi, "(unassigned)")}')
    print(f'VBUCK candidates covering OPP range ({len(plan["regulator_summary"]["vbuck_candidates_covering_opp_range"])}): '
          + ', '.join(r['name'] for r in plan['regulator_summary']['vbuck_candidates_covering_opp_range'][:16]))
    print(f'VBUCK mapping valid={plan["vbuck_map"]["valid"]} (hardware_safe_to_enable_now={plan["hardware_safe_to_enable_now"]})')
    print('Bring-up steps (ordered):')
    for s in plan['steps']:
        print(f'  {s["id"]}. {s["name"]} depends_on={s["depends_on"]}')
    print('Blockers (must be resolved before hardware power-on / GPU use):')
    for b in plan['blockers']:
        print(f'  - {b}')
    if args.fail_on_blockers and plan['blockers']:
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
