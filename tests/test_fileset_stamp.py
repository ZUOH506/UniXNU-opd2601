import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/stamp-fileset-cpusubtype.py"


def lc_segment(vmaddr, vmsize, fileoff, filesize):
    # cmd=LC_SEGMENT_64(0x19), cmdsize=72, segname='', vmaddr, vmsize, fileoff, filesize,
    # maxprot=7, initprot=5, nsects=0, flags=0
    return struct.pack("<2I16sQQQQIIII", 0x19, 72, b"", vmaddr, vmsize, fileoff, filesize, 7, 5, 0, 0)


def lc_unixthread(entry):
    cmd = bytearray(struct.pack("<II", 5, 288) + bytes(280))
    struct.pack_into("<II", cmd, 8, 6, 68)  # ARM_THREAD_STATE64 flavor=6, count=68 (DarwinBoot exact check)
    struct.pack_into("<Q", cmd, 272, entry)
    return bytes(cmd)


def make_header(filetype, subtype, flags, commands):
    body = b"".join(commands)
    return struct.pack("<8I", 0xFEEDFACF, 0x100000C, subtype, filetype, len(commands), len(body), flags, 0) + body


def make_fixture(child_subtype=0x80000002, outer_subtype=0xC0000002, child_flags=0x80000000, entries=1):
    # Outer: header + 1 LC_SEGMENT_64 + N LC_FILESET_ENTRY, child header stored after load commands.
    lc_seg_off = 32
    entries_off = 32 + 72
    # Each fileset entry command is 40 bytes: cmd,cmdsize,vmaddr(8),fileoff(8),entry_id(4),name(8 incl NUL) + pad4 -> 40
    # name 'com.apple.kernel' is 16 bytes + NUL = 17; build command dynamically with alignment 8.
    name_field = b"com.apple.kernel\0"
    entry_cmd_len = (32 + len(name_field) + 7) & ~7  # 56 bytes; name at offset 32 (DarwinBoot requires >= 32)
    entry_size = entry_cmd_len * entries
    lc_total = 72 + entry_size
    header_size = 32 + lc_total
    child_off = (header_size + 7) & ~7
    outer_cmds = [lc_segment(0xFFFFFE0007000000, 0x200000, 0, child_off + 0x1000)]
    for i in range(entries):
        cmd_head = struct.pack("<IIQQI", 0x80000035, entry_cmd_len, 0xFFFFFE0007000000, child_off, 32)
        pad_len = entry_cmd_len - 32 - len(name_field)
        outer_cmds.append(cmd_head + b"\0" * 4 + name_field + b"\0" * pad_len)
    outer = make_header(12, outer_subtype, 0x80000000, outer_cmds)
    # Inner has one segment and LC_UNIXTHREAD so ParseKernelHeader-style shape is present.
    inner_cmds = [lc_segment(0xFFFFFE0007000000, 0x1000, child_off, 0x1000), lc_unixthread(0xFFFFFE0007000100)]
    inner = make_header(2, child_subtype, child_flags, inner_cmds)
    pad = b"\0" * (child_off - len(outer))
    data = bytearray(outer + pad + inner)
    return data, child_off + 8, outer_subtype, child_subtype


def make_strict_fixture(child_subtype=0x80000002, child_entry_delta=0x0, child_prot=5):
    base = 0xFFFFFE0007000000
    child_off = 0x1000
    entry = base + 0x1800
    name_field = b"com.apple.kernel\0"
    entry_cmd_len = 56
    outer_cmds = [
        lc_segment(base, 0x4000, 0, 0x4000),
        struct.pack("<IIQQI", 0x80000035, entry_cmd_len, base + 0x1000, child_off, 32)
        + b"\0" * 4 + name_field + b"\0" * (entry_cmd_len - 32 - len(name_field)),
        lc_unixthread(entry),
    ]
    outer = make_header(12, 0xC0000002, 0x80000000, outer_cmds)
    inner_cmds = [
        lc_segment(base + 0x1000, 0x2000, 0x1000, 0x2000),
        lc_unixthread(entry + child_entry_delta),
    ]
    # Patch initprot of inner segment (offset 32 + 56 inside header)
    inner = bytearray(make_header(2, child_subtype, 0x80000000, inner_cmds))
    struct.pack_into("<I", inner, 32 + 60, child_prot)
    data = bytearray(outer + b"\0" * (child_off - len(outer)) + inner)
    data += b"\0" * (0x4000 - len(data))
    return data


class FilesetStampTests(unittest.TestCase):
    def run_tool(self, data, apply=False, strict=False):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "kernel.macho"
            p.write_bytes(data)
            cmd = [sys.executable, str(SCRIPT), str(p), "--json"]
            if apply:
                cmd.append("--apply")
            if strict:
                cmd.append("--strict-loader")
            proc = subprocess.run(cmd, capture_output=True, text=True)
            return proc, p.read_bytes()

    def test_matching_subtype_is_untouched(self):
        data, _, _, _ = make_fixture(child_subtype=0xC0000002)
        proc, out = self.run_tool(data, apply=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out, data)

    def test_mismatched_subtype_verify_fails_apply_fixes_only_four_bytes(self):
        data, subtype_at, outer_sub, child_sub = make_fixture()
        proc, out = self.run_tool(data, apply=False)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        self.assertEqual(out, data)
        proc, out = self.run_tool(data, apply=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        expected = bytearray(data)
        struct.pack_into("<I", expected, subtype_at, outer_sub)
        self.assertEqual(out, expected)
        self.assertEqual(struct.unpack_from("<I", out, subtype_at)[0], outer_sub)
        self.assertNotEqual(child_sub, outer_sub)

    def test_missing_mh_dylib_in_cache_rejected(self):
        data, _, _, _ = make_fixture(child_flags=0)
        proc, out = self.run_tool(data, apply=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("MH_DYLIB_IN_CACHE", proc.stderr)
        self.assertEqual(out, data)

    def test_truncated_file_rejected(self):
        data, _, _, _ = make_fixture()
        proc, _ = self.run_tool(bytes(data[:40]), apply=True)
        self.assertEqual(proc.returncode, 1)

    def test_native_mh_execute_passes_without_modification(self):
        native = bytearray(make_header(2, 0xC0000002, 0, [lc_segment(0x100000, 0x4000, 0, 0x1000), lc_unixthread(0x100100)]))
        proc, out = self.run_tool(native, apply=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(out, native)

    def test_strict_loader_passes_after_stamp(self):
        proc, out = self.run_tool(make_strict_fixture(), apply=True, strict=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(__import__("json").loads(proc.stdout)["strict_loader"])
        proc2, out2 = self.run_tool(out, apply=False, strict=True)
        self.assertEqual(proc2.returncode, 0, proc2.stderr)
        self.assertEqual(out2, out)

    def test_strict_loader_rejects_entry_mismatch_and_uncovered_vmaddr(self):
        proc, _ = self.run_tool(make_strict_fixture(child_entry_delta=0x40), apply=True, strict=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("child entry", proc.stderr)
        # Outer vmaddr must equal parent->Address + (child_off - parent->FileOffset).
        bad = bytearray(make_strict_fixture())
        struct.pack_into("<Q", bad, 32 + 72 + 8, 0xDEADBEEF0000)
        proc2, _ = self.run_tool(bad, apply=True, strict=True)
        self.assertEqual(proc2.returncode, 1)
        self.assertIn("not covered by parent segment", proc2.stderr)

    def test_strict_loader_rejects_child_protection_escalation_and_missing_unixthread(self):
        proc, _ = self.run_tool(make_strict_fixture(child_prot=7), apply=True, strict=True)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("child segment is not covered", proc.stderr)
        # Native kernel without LC_UNIXTHREAD fails strict loader checks.
        native = bytearray(make_header(2, 0xC0000002, 0, [lc_segment(0x100000, 0x4000, 0, 0x4000)]))
        native += b"\0" * (0x4000 - len(native))
        proc2, _ = self.run_tool(native, apply=False, strict=True)
        self.assertEqual(proc2.returncode, 1)
        self.assertIn("LC_UNIXTHREAD", proc2.stderr)


if __name__ == "__main__":
    unittest.main()
