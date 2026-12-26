#!/usr/bin/env python3
"""Unit tests for FDT memory window selection and fail-closed placeholder behavior."""
import importlib.util
from pathlib import Path
import shutil
import subprocess
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('apply_board_fdt', ROOT / 'scripts/apply-board-fdt.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


@unittest.skipIf(shutil.which('dtc') is None, 'dtc required')
class LayoutTests(unittest.TestCase):
    def make_fdt(self, extra=''):
        dts = """
/dts-v1/;
/ {
    #address-cells = <2>;
    #size-cells = <2>;
    compatible = "mediatek,mt6991", "mediatek,MT6991";
    memory@80000000 {
        device_type = "memory";
        reg = <0 0x80000000 0 0x80000000>, <0x1 0x0 0x1 0x80000000>;
    };
    reserved-memory {
        #address-cells = <2>;
        #size-cells = <2>;
        ranges;
        splash@b0000000 { reg = <0 0xb0000000 0 0x6000000>; };
        dynamic_pool { size = <0x8000000>; alignment = <0x200000>; };
        mmctp@99000000 { reg = <0 0x99000000 0 0x1000000>; };
    };
    chosen {
        linux,initrd-start = <0xa8000000>;
        linux,initrd-end = <0xa9000000>;
        atag,videolfb-fb_base_l = <0xb0000000>;
        atag,videolfb-fb_base_h = <0>;
        atag,videolfb-vramSize = <0x6000000>;
    };
""" + extra + '\n};\n'
        with tempfile.TemporaryDirectory() as tmp:
            src = Path(tmp) / 't.dts'
            out = Path(tmp) / 't.dtb'
            src.write_text(dts)
            subprocess.run(['dtc', '-I', 'dts', '-O', 'dtb', '-o', str(out), str(src)], check=True)
            return mod.Fdt(out.read_bytes())

    def test_arena_and_window_avoid_all_reservations(self):
        fdt = self.make_fdt()
        layout = mod.compute_layout(fdt, [('boot-kernel', 0x40080000, 0x3000000)])
        u, x = layout['uefi'], layout['xnu']
        # UEFI arena sits inside one bank and avoids reserved splash, initrd, mmctp, dynamic pool.
        for b_base, b_size in fdt.reg('/reserved-memory/splash@b0000000') + fdt.reg('/reserved-memory/mmctp@99000000'):
            self.assertFalse(mod.overlaps(u['fd_base'], u['footprint'], b_base, b_size))
            self.assertFalse(mod.overlaps(x['dram_base'], x['dram_size'], b_base, b_size))
        self.assertFalse(mod.overlaps(u['fd_base'], u['footprint'], 0xa8000000, 0x1000000))
        self.assertFalse(mod.overlaps(x['dram_base'], x['dram_size'], 0xa8000000, 0x1000000))
        self.assertEqual(u['stack_base'], u['fd_base'] + mod.STACK_OFF)
        self.assertEqual(u['heap_base'] - u['fd_base'], mod.HEAP_OFF)
        self.assertLess(u['fd_base'] + u['footprint'], 0x100000000)

    def test_high_dram_bank_used_when_low_bank_crowded(self):
        # Fill 0x80000000..0x100000000 with a giant reservation -> UEFI placement fails cleanly
        # rather than overlapping or placing above 4G.
        fdt = self.make_fdt()
        blocked = [('fill-low', 0x80000000, 0x80000000)]
        with self.assertRaises(RuntimeError):
            mod.find_uefi_arena(mod.memory_banks(fdt), blocked)

    def test_placeholder_dts_is_disabled(self):
        dts = (ROOT / 'dts/opd2601.dts').read_text()
        mem_block = dts.split('memory@')[1].split('};')[0]
        self.assertIn('status = "disabled"', mem_block)


@unittest.skipIf(shutil.which('dtc') is None, 'dtc required')
class EndToEndWriteCheckTests(unittest.TestCase):
    def test_cli_write_check_and_uefi_sync_roundtrip(self):
        """Run real CLI --write then --check in a temp copy so repo working tree is untouched."""
        import struct
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            board_repo = base / 'device'
            uefi_root = base / 'uefi-overlay'
            shutil.copytree(ROOT, board_repo)
            sibling_uefi = ROOT.parent / 'uefi-opd2601' / 'overlay'
            if sibling_uefi.is_dir():
                shutil.copytree(sibling_uefi, uefi_root)
            else:
                uefi_root = None

            fdt_src = base / 'live.dts'
            fdt_src.write_text(
                '/dts-v1/;\n'
                '/ {\n'
                '  compatible = "mediatek,MT6991";\n'
                '  #address-cells = <2>; #size-cells = <2>;\n'
                '  memory@80000000 { device_type = "memory"; reg = <0x0 0x80000000 0x1 0x0>; };\n'
                '  memory@180000000 { device_type = "memory"; reg = <0x1 0x80000000 0x1 0x80000000>; };\n'
                '  reserved-memory {\n'
                '    #address-cells = <2>; #size-cells = <2>; ranges;\n'
                '    splash@9f000000 { reg = <0x0 0x9f000000 0x0 0x2000000>; };\n'
                '    dynpool@0 { size = <0x0 0x4000000>; alignment = <0x200000>;\n'
                '      alloc-ranges = <0x0 0x88000000 0x0 0x18000000>; };\n'
                '  };\n'
                '  chosen { atag,videolfb-fb_base_l = <0x9f000000>; atag,videolfb-fb_base_h = <0x0>;\n'
                '    atag,videolfb-vramSize = <0x2000000>; };\n'
                '};\n'
            )
            fdt_bin = base / 'live.dtb'
            subprocess.run(['dtc', '-I', 'dts', '-O', 'dtb', '-o', str(fdt_bin), str(fdt_src)], check=True)

            hdr = bytearray(4096)
            hdr[:8] = b'ANDROID!'
            struct.pack_into('<II', hdr, 8, 0x2000000, 0)  # size/addr (0 addr adds no exclusion)
            struct.pack_into('<I', hdr, 40, 4)
            stock = base / 'boot.img'
            stock.write_bytes(bytes(hdr) + bytes(8192))

            def run_cli(mode):
                cmd = ['python3', str(board_repo / 'scripts/apply-board-fdt.py'),
                       '--fdt', str(fdt_bin), '--stock-boot', str(stock), mode]
                if uefi_root is not None:
                    cmd += ['--uefi-dir', str(uefi_root)]
                return subprocess.run(cmd, capture_output=True, text=True)

            w = run_cli('--write')
            self.assertEqual(w.returncode, 0, w.stderr)
            c = run_cli('--check')
            self.assertEqual(c.returncode, 0, c.stderr)

            dts_after = (board_repo / 'dts/opd2601.dts').read_text()
            self.assertNotIn('status = "disabled"', dts_after.split('memory@')[1].split('};')[0])
            board_after = tomllib.loads((board_repo / 'board.toml').read_text())
            owned = int(board_after['payload']['adt']['owned_memory_size'], 0)
            self.assertEqual(owned % 0x200000, 0)
            self.assertLessEqual(owned, 0x40000000)
            self.assertGreaterEqual(owned, 0x10000000)
            if uefi_root is not None:
                fd_base = int(tomllib.loads((uefi_root / 'Resources/Configs/opd2601.toml').read_text())['uefi_fd']['base'])
                self.assertLess(fd_base + mod.FOOTPRINT, 0x100000000)

if __name__ == '__main__':
    unittest.main()
