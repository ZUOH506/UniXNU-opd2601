#!/usr/bin/env python3
"""Host unit tests for MT6991 Immortalis-G925 reference inventory, FDT inspection and ADT isolation."""
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
CHECK_SCRIPT = ROOT / 'scripts/check-gpu-hardware.py'
INSPECT_SCRIPT = ROOT / 'scripts/inspect-gpu-fdt.py'


def load_checker_module():
    spec = importlib.util.spec_from_file_location('opd_gpu_check_mod', CHECK_SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def parse_adt_node(buf, off=0):
    nprops, nchildren = struct.unpack_from('<II', buf, off)
    off += 8
    props = {}
    for _ in range(nprops):
        raw_key, plen = struct.unpack_from('<32sI', buf, off)
        off += 36
        key = raw_key.split(b'\0', 1)[0].decode()
        props[key] = buf[off:off + plen]
        off += plen + (-plen % 4)
    name = props.get('name', b'').split(b'\0', 1)[0].decode()
    children = []
    for _ in range(nchildren):
        child, off = parse_adt_node(buf, off)
        children.append(child)
    return {'name': name, 'props': props, 'children': children}, off


def run_cmd(*args):
    return subprocess.run([str(a) for a in args], capture_output=True, text=True)


def build_live_dts_from_expected():
    mod = load_checker_module()
    lines = [
        '/dts-v1/;',
        '/ {',
        '  compatible = "mediatek,MT6991";',
        '  #address-cells = <2>;',
        '  #size-cells = <2>;',
        '  interrupt-parent = <&intc>;',
        '  intc: interrupt-controller@c400000 { compatible = "arm,gic-v3"; interrupt-controller; #interrupt-cells = <4>; reg = <0 0x0c400000 0 0x1000>; };',
    ]
    for key, exp in mod.EXPECTED.items():
        lines.append(f'  test_{key}: {exp["official_node_name"]} {{')
        comps = ', '.join(f'"{c}"' for c in exp['compatible'])
        lines.append(f'    compatible = {comps};')
        # All expected bases/sizes fit in 32 bits; emit standard 64-bit (addr, size) cell pairs.
        reg_cells = []
        for base, size in exp['reg']:
            reg_cells.append(f'0 0x{base:x} 0 0x{size:x}')
        lines.append(f'    reg = <{" ".join(reg_cells)}>;')
        if 'interrupts' in exp:
            v = exp['interrupts']
            irq_items = ', '.join(f'<{v[i]} {v[i + 1]} {v[i + 2]} {v[i + 3]}>' for i in range(0, len(v), 4))
            lines.append(f'    interrupts = {irq_items};')
        names = ', '.join(f'"{n}"' for n in exp.get('interrupt_names', []))
        if names:
            lines.append(f'    interrupt-names = {names};')
        if 'system_coherency' in exp:
            lines.append(f'    system-coherency = <{exp["system_coherency"]}>;')
        if 'iommu_cells' in exp:
            lines.append(f'    #iommu-cells = <{exp["iommu_cells"]}>;')
        lines.append('    status = "okay";')
        lines.append('  };')
    lines.append('};')
    return '\n'.join(lines) + '\n'


@unittest.skipUnless(shutil.which('dtc'), 'dtc is required')
class GpuHardwareTests(unittest.TestCase):
    def test_static_inventory_passes(self):
        p = run_cmd(sys.executable, CHECK_SCRIPT)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn('GPU HARDWARE INPUT CHECK PASS', p.stdout)

    def test_mutated_mmio_status_and_adt_name_rejected(self):
        orig = (ROOT / 'soc/mt6991/dts/mt6991.dtsi').read_text()
        board = ROOT / 'board.toml'
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            # (a) Wrong MMIO base
            bad_mmio = orig.replace('reg = <0x0 0x48000000 0x0 0x480000>;', 'reg = <0x0 0x48001000 0x0 0x480000>;', 1)
            self.assertNotEqual(bad_mmio, orig)
            dtsi = tmp / 'mt6991.dtsi'
            dtsi.write_text(bad_mmio)
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--dtsi', dtsi, '--board', board)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('reg mismatch', p.stderr)

            # (b) Enabled status on GPU inventory node
            m = re.search(r'(gpu: gpu@48000000 \{.*?status = )"disabled"(;)', orig, re.S)
            self.assertIsNotNone(m)
            enabled = orig[:m.start()] + m.group(1) + '"okay"' + m.group(2) + orig[m.end():]
            dtsi.write_text(enabled)
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--dtsi', dtsi, '--board', board)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('must stay status = "disabled"', p.stderr)

            # (c) unixnu,adt-name would export the node to XNU ADT
            m2 = re.search(r'(gpu: gpu@48000000 \{)', orig)
            adt_leak = orig[:m2.end(1)] + '\n\t\tunixnu,adt-name = "gpu";' + orig[m2.end(1):]
            dtsi.write_text(adt_leak)
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--dtsi', dtsi, '--board', board)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('must not have unixnu,adt-name', p.stderr)

    def test_board_adreno_or_missing_textconsole_rejected(self):
        orig_board = (ROOT / 'board.toml').read_text()
        with tempfile.TemporaryDirectory() as tmp:
            bpath = Path(tmp) / 'board.toml'
            adreno = orig_board.replace('include = ["ArmDTPlatform", "ArmCpu", "XnuPrelink", "DarwinBoot"]',
                                        'include = ["ArmDTPlatform", "ArmCpu", "XnuPrelink", "DarwinBoot", "Adreno740"]')
            self.assertNotEqual(adreno, orig_board)
            bpath.write_text(adreno)
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--board', bpath)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('Adreno740', p.stderr)

            bpath.write_text(orig_board.replace('"-uketextconsole"', '"-v"'))
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--board', bpath)
            self.assertNotEqual(p.returncode, 0)
            self.assertIn('-uketextconsole', p.stderr)

    def test_inspect_fdt_matches_drift_and_strict_mode(self):
        mod = load_checker_module()
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            dts = tmp / 'live.dts'
            dtb = tmp / 'live.dtb'
            dts.write_text(build_live_dts_from_expected())
            c = run_cmd('dtc', '-I', 'dts', '-O', 'dtb', '-o', dtb, dts)
            self.assertEqual(c.returncode, 0, c.stderr)

            out_json = tmp / 'summary.json'
            p = run_cmd(sys.executable, INSPECT_SCRIPT, '--json', out_json, dtb)
            self.assertEqual(p.returncode, 0, p.stderr)
            summary = json.loads(out_json.read_text())
            self.assertTrue(summary['mali_present'])
            self.assertTrue(all(item['match'] for item in summary['comparison']))
            p = run_cmd(sys.executable, INSPECT_SCRIPT, '--strict', dtb)
            self.assertEqual(p.returncode, 0, p.stderr)

            # Checker integration with live FDT cross-check (strict mode passes on exact facts).
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--live-fdt', dtb, '--strict-live')
            self.assertEqual(p.returncode, 0, p.stderr)

            # Drift: change one IRQ SPI from 606 to 999 in the DTS and recompile.
            drift_dts = tmp / 'drift.dts'
            drift_dtb = tmp / 'drift.dtb'
            drift_dts.write_text(dts.read_text().replace('<0 606 4 0>', '<0 999 4 0>'))
            self.assertEqual(run_cmd('dtc', '-I', 'dts', '-O', 'dtb', '-o', drift_dtb, drift_dts).returncode, 0)
            p = run_cmd(sys.executable, INSPECT_SCRIPT, drift_dtb)
            self.assertEqual(p.returncode, 0, p.stderr)  # non-strict reports without failing collection
            self.assertIn('DIFF/MISSING', p.stdout)
            p = run_cmd(sys.executable, INSPECT_SCRIPT, '--strict', drift_dtb)
            self.assertEqual(p.returncode, 2)
            p = run_cmd(sys.executable, CHECK_SCRIPT, '--live-fdt', drift_dtb, '--strict-live')
            self.assertNotEqual(p.returncode, 0)

            # Malformed blob rejected cleanly.
            bad = tmp / 'bad.bin'
            bad.write_bytes(b'not-an-fdt')
            p = run_cmd(sys.executable, INSPECT_SCRIPT, bad)
            self.assertEqual(p.returncode, 1)
            self.assertIn('INSPECT GPU FDT ERROR', p.stderr)
            self.assertTrue(callable(load_checker_module().compare_summary))

    def test_collect_script_is_syntax_valid_and_readonly(self):
        script = ROOT / 'scripts/collect-device-info.sh'
        p = run_cmd('bash', '-n', script)
        self.assertEqual(p.returncode, 0, p.stderr)
        text = script.read_text()
        for bad in ('fastboot flash', 'fastboot erase', 'adb push ', 'setprop ', 'dd if='):
            self.assertNotIn(bad, text)
        self.assertIn('inspect-gpu-fdt.py', text)
        self.assertIn('check-gpu-hardware.py', text)

    def test_framework_adt_does_not_export_gpu_or_stretch_arm_io(self):
        candidates = []
        if os.environ.get('UNIXNU_CORE'):
            candidates.append(Path(os.environ['UNIXNU_CORE']))
        candidates.append(ROOT.parent / 'unixnu-core')
        candidates.append(ROOT.parent / 'framework')
        core = next((c for c in candidates if (c / 'scripts/unixnu/devicetree.py').is_file()), None)
        if core is None:
            self.skipTest('UniXNU framework checkout not found (set UNIXNU_CORE to run ADT integration test)')

        sys.path.insert(0, str(core / 'scripts'))
        from unixnu import devicetree  # noqa: E402

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            src = (ROOT / 'dts/opd2601.dts').read_text()
            pattern = re.compile(r'memory@0\s*\{.*?status = "disabled";\s*\};', re.S)
            self.assertIsNotNone(pattern.search(src))
            src = pattern.sub('memory@0 {\n\t\tdevice_type = "memory";\n\t\treg = <0x0 0x80000000 0x0 0x40000000>;\n\t};', src)
            dts_path = tmp / 'opd2601-enabled.dts'
            dts_path.write_text(src)
            dtb = tmp / 'hw.dtb'
            p = run_cmd('dtc', '-I', 'dts', '-O', 'dtb', '-Wno-unit_address_vs_reg',
                        '-i', str(ROOT / 'soc/mt6991/dts'), '-o', dtb, dts_path)
            self.assertEqual(p.returncode, 0, p.stderr)

            board = tomllib.loads((ROOT / 'board.toml').read_text())
            adt = devicetree.generate(dtb, board, unique_chip_id='0123456789abcdef')
            root_node, _ = parse_adt_node(adt)
            arm_io = next(c for c in root_node['children'] if c['name'] == 'arm-io')
            child_names = [c['name'] for c in arm_io['children']]
            self.assertIn('timer', child_names)
            self.assertIn('intc', child_names)
            for bad in ('gpu', 'mali', 'smmu', 'gpueb', 'gpupdma'):
                self.assertFalse(any(bad in n.lower() for n in child_names), f'{bad} leaked into ADT: {child_names}')
            _child_off, cpu_base, _size = struct.unpack('<QQQ', arm_io['props']['ranges'])
            self.assertGreater(cpu_base, 0)
            self.assertLess(cpu_base + _size, 0x48000000, 'GPU node stretched the arm-io MMIO window')


if __name__ == '__main__':
    unittest.main()
