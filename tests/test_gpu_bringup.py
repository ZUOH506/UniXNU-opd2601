#!/usr/bin/env python3
"""Host tests for MT6991 GPU bring-up topology planner and fail-closed safety model.

All tests run offline against dtc-compiled synthetic DTBs and a recording mock backend.
No hardware MMIO, /dev/mem, fastboot writes or firmware blobs are touched.
"""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PLAN_SCRIPT = ROOT / 'scripts/plan-gpu-bringup.py'
MODEL_SCRIPT = ROOT / 'scripts/gpu_bringup_model.py'


def load_module(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def fixture_dts():
    send_names = ', '.join(f'"IPI_{i}"' for i in range(4))
    recv_names = send_names
    return f'''
/dts-v1/;
/ {{
    model = "OPD2601";
    compatible = "mediatek,MT6991";
    #address-cells = <2>;
    #size-cells = <2>;
    interrupt-parent = <&gic>;

    gic: interrupt-controller@c400000 {{
        compatible = "arm,gic-v3";
        interrupt-controller;
        #interrupt-cells = <4>;
        reg = <0 0x0c400000 0 0x10000>;
    }};

    opp_table: opp-table0 {{
        compatible = "operating-points-v2";
        opp00 {{ opp-hz = /bits/ 64 <1508000000>; opp-microvolt = <850000>; }};
        opp01 {{ opp-hz = /bits/ 64 <1000000000>; opp-microvolt = <700000>; }};
        opp45 {{ opp-hz = /bits/ 64 <338000000>; opp-microvolt = <500000>; }};
        opp46 {{ opp-hz = /bits/ 64 <338000000>; opp-microvolt = <500000>; }};
        opp47 {{ opp-hz = /bits/ 64 <338000000>; opp-microvolt = <500000>; }};
    }};

    pma: protected-memory-allocator {{
        compatible = "arm,protected-memory-allocator";
        pma-version = <2>;
        gpr-id = <6>;
        protected-reserve-size = <0x200000>;
        disable-init-gpu-iommu = <0>;
        gpu-iommu {{ compatible = "mediatek,gpu-iommu"; iommus = <&gpu_smmu 1>; mtk,smmu-dma-mode = "disable"; }};
        gpu-iommu-protected {{ compatible = "mediatek,gpu-iommu"; iommus = <&gpu_smmu 2>; mtk,smmu-dma-mode = "disable"; }};
    }};

    gpufreq_wrap: gpufreq-wrapper {{
        compatible = "mediatek,gpufreq_wrapper";
        gpufreq-version = <2>;
        dual-buck = <1>;
        gpueb-support = <1>;
    }};

    ghpm: ghpm@4b800000 {{
        compatible = "mediatek,ghpm";
        reg = <0 0x4b800000 0 0x1000>, <0 0x4b860000 0 0x1000>;
        reg-names = "mfg_rpc", "mfg_vcore_ao_config";
    }};

    gpufreq: gpufreq@48500000 {{
        compatible = "mediatek,gpufreq";
        reg = <0 0x48500000 0 0x1000>;
        gpufreq-wrapper-supply = <&gpufreq_wrap>;
    }};

    gpupdma: gpupdma@48540000 {{
        compatible = "mediatek,gpupdma";
        reg = <0 0x48540000 0 0x2000>, <0 0x4b800704 0 0x4>, <0 0x13f840 0 0x28>;
        ringbuf-page-order = <3>;
        config-mode = <1>;
    }};

    mali: mali@48000000 {{
        compatible = "mediatek,mali", "arm,mali-valhall";
        reg = <0 0x48000000 0 0x480000>;
        interrupts = <0 606 4 0>, <0 605 4 0>, <0 604 4 0>, <0 607 4 0>, <0 608 4 0>, <0 612 4 0>;
        interrupt-names = "JOB", "MMU", "GPU", "EVENT", "PWR", "GPUEB_MBOX1";
        system-coherency = <0>;
        operating-points-v2 = <&opp_table>;
        protected-memory-allocator = <&pma>;
        status = "okay";
    }};

    gpueb: gpueb@4b000000 {{
        compatible = "mediatek,gpueb";
        mbox-count = <1>;
        mbox-size = <160>;
        slot-size = <4>;
        ts-mbox = <0>;
        send-table = <0 0 4>, <1 0 8>, <2 0 3>, <3 0 6>;
        send-name-table = {send_names};
        recv-table = <0 0 4 0 0>, <1 0 8 1 1>, <2 0 1 0 1>, <3 0 1 0 1>;
        recv-name-table = {recv_names};
        reg = <0 0x4b000000 0 0xa0000>, <0 0x4b09fd00 0 0x80>, <0 0x4b140100 0 0x200>,
              <0 0x4b120000 0 0x100>, <0 0x4b130000 0 0x200>, <0 0x4b09fd80 0 0x280>,
              <0 0x4b170008 0 0x4>, <0 0x4b170004 0 0x4>, <0 0x4b170074 0 0x4>,
              <0 0x4b170000 0 0x4>, <0 0x4b170078 0 0x4>, <0 0x4b800504 0 0x4>;
        reg-names = "gpueb_base", "gpueb_gpr_base", "gpueb_cfgreg_base", "gpueb_intc_base",
                    "gpueb_dma_base", "mbox0_base", "mbox0_init", "mbox0_set", "mbox0_clr",
                    "mbox0_send", "mbox0_recv", "mfg0_pwr_con";
        interrupts = <0 608 4 0>;
        interrupt-names = "mbox0";
        gpueb-mem-table = <0 0x4000>, <1 0x180000>;
        gpueb-mem-name-table = "MEM_ID_GPUFREQ", "MEM_ID_LOG";
        status = "okay";
    }};

    gpu_smmu: iommu@48600000 {{
        #iommu-cells = <1>;
        compatible = "arm,smmu-v3", "mtk,smmu-v700", "mediatek,mt6991-gpu-smmu";
        reg = <0 0x48600000 0 0x1e0000>, <0 0x487e0000 0 0x10000>;
        interrupts = <0 616 4 0>;
        interrupt-names = "combined";
        interrupt-disable = <1>;
        mtk,mpam-cfg = <1 5 0>, <2 5 0>;
        dma-coherent;
        status = "okay";
    }};

    mt6316_6: pmic@6 {{
        compatible = "mediatek,mt6316";
        reg = <0x6>;
        #address-cells = <1>;
        #size-cells = <0>;
        r1: vbuck1 {{ regulator-compatible = "vbuck1"; regulator-name = "6_vbuck1"; regulator-min-microvolt = <400000>; regulator-max-microvolt = <1275000>; regulator-always-on; }};
        r3: vbuck3 {{ regulator-compatible = "vbuck3"; regulator-name = "6_vbuck3"; regulator-min-microvolt = <400000>; regulator-max-microvolt = <1275000>; regulator-always-on; }};
        ldo: ldo1 {{ regulator-compatible = "ldo1"; regulator-name = "6_ldo1"; regulator-min-microvolt = <1800000>; regulator-max-microvolt = <3300000>; }};
    }};
}};
'''


def compile_fixture(tmp, dts_text=None):
    dts = Path(tmp) / 'gpu-live.dts'
    dtb = Path(tmp) / 'gpu-live.dtb'
    dts.write_text(fixture_dts() if dts_text is None else dts_text)
    p = subprocess.run(['dtc', '-I', 'dts', '-O', 'dtb', '-o', str(dtb), str(dts)],
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise AssertionError(f'dtc failed: {p.stderr}')
    return dtb


class RecordingBackend:
    """Mock backend recording every high-level intent and rollback."""

    def __init__(self, gpu_id=0xD8300015):
        self.events = []
        self.gpu_id = gpu_id

    def record(self, name, **kw):
        self.events.append((name, kw))

    def rollback(self, action):
        self.events.append(('rollback', {'action': action}))

    def ghpm_power_on(self):
        self.events.append(('ghpm_power_on', {}))

    def request_irq(self, spi, owner):
        self.events.append(('request_irq', {'spi': spi, 'owner': owner}))

    def smmu3_configure(self, sids, fault_polling):
        self.events.append(('smmu3_configure', {'sids': list(sids), 'fault_polling': fault_polling}))

    def cache_clean_for_device(self, words):
        self.events.append(('cache_clean', {'words': list(words)}))

    def cache_invalidate_for_cpu(self, words):
        self.events.append(('cache_invalidate', {'words': list(words)}))

    def mailbox_write(self, ipi_id, words):
        self.events.append(('mailbox_write', {'ipi_id': ipi_id, 'words': list(words)}))

    def mailbox_ring_doorbell(self, mbox):
        self.events.append(('mailbox_ring_doorbell', {'mbox': mbox}))

    def mali_read_gpu_id(self):
        self.events.append(('mali_read_gpu_id', {}))
        return self.gpu_id


def valid_vbuck_map():
    return {
        'dual_buck_confirmed': True,
        'vgpu': {'regulator_name': '6_vbuck1', 'microvolt': 700_000, 'confirmed_from': 'live-regulator-summary'},
        'vstack': {'regulator_name': '6_vbuck3', 'microvolt': 700_000, 'confirmed_from': 'live-regulator-summary'},
    }


@unittest.skipUnless(shutil.which('dtc'), 'dtc required')
class GpuBringupPlanTests(unittest.TestCase):
    def setUp(self):
        self.plan_mod = load_module(PLAN_SCRIPT, 'gpu_bringup_plan_test')

    def test_plan_extracts_topology_quirks_and_keeps_mmio_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            dtb = compile_fixture(tmp)
            plan = self.plan_mod.build_plan(dtb.read_bytes())
        self.assertFalse(plan['hardware_safe_to_enable_now'])
        self.assertFalse(plan['mmio_execution_performed'])
        self.assertTrue(plan['board_identity_ok'])
        # OPP: 5 entries, 3 unique Hz, official 338 MHz triple-entry quirk surfaced.
        self.assertEqual(plan['opp_entry_count'], 5)
        self.assertEqual(len(plan['opp_unique']), 3)
        self.assertEqual(plan['opp_duplicate_entries'],
                         [{'hz': 338000000, 'count': 3, 'microvolts': [500000]}])
        self.assertTrue(plan['opp_voltage_monotonic_ok'])
        self.assertEqual(plan['min_opp_microvolt'], 500000)
        self.assertEqual(plan['max_opp_microvolt'], 850000)
        # GPUEB tables, memory table and dummy mbox0_init register.
        self.assertEqual(plan['gpueb']['send_rows'], 4)
        self.assertEqual(plan['gpueb']['recv_rows'], 4)
        self.assertEqual(plan['gpueb_send_table']['1']['name'], 'IPI_1')
        self.assertEqual(plan['gpueb_send_table']['1']['send_size'], 8)
        dummy = [r for r in plan['gpueb']['registers'] if r.get('dummy_placeholder')]
        self.assertEqual(len(dummy), 1)
        self.assertEqual(dummy[0]['name'], 'mbox0_init')
        self.assertEqual(dummy[0]['base'], 0x4B170008)
        self.assertTrue(dummy[0]['do_not_touch_mmio'])
        self.assertEqual([m['name'] for m in plan['gpueb']['shared_memory_tables']],
                         ['MEM_ID_GPUFREQ', 'MEM_ID_LOG'])
        # SMMU interrupt-disable + PMA SIDs + MPAM.
        self.assertTrue(plan['smmu_interrupt_disabled'])
        self.assertTrue(plan['smmu']['fault_polling_required'])
        self.assertEqual(plan['smmu_sids'], [1, 2])
        self.assertEqual(plan['smmu']['mpam_cfg'][1], {'sid': 2, 'partid': 5, 'pmg': 0})
        self.assertEqual(plan['pma']['gpr_id'], 6)
        # IRQ 608 conflict across Mali PWR and GPUEB mbox0.
        self.assertIn('608', plan['irq_conflicts'])
        self.assertEqual(len(plan['irq_conflicts']['608']), 2)
        self.assertEqual(plan['irq_policy'], {'608': 'gpueb'})
        # Regulator candidates cover OPP voltage window but exclude LDO; mapping unresolved by default.
        names = [r['name'] for r in plan['regulator_summary']['vbuck_candidates_covering_opp_range']]
        self.assertEqual(names, ['6_vbuck1', '6_vbuck3'])
        self.assertFalse(plan['vbuck_map']['valid'])
        self.assertTrue(any('vgpu_vstack_regulator_mapping_unresolved' in b for b in plan['blockers']))
        self.assertTrue(any('no_native_xnu_csf_gpu_driver_or_metal_frontend' in b for b in plan['blockers']))

    def test_cli_and_explicit_vbuck_map_cross_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            dtb = compile_fixture(tmp)
            out_json = Path(tmp) / 'plan.json'
            p = subprocess.run([sys.executable, str(PLAN_SCRIPT), str(dtb), '--json', str(out_json)],
                               capture_output=True, text=True)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn('DO-NOT-TOUCH dummy placeholder: mbox0_init', p.stdout)
            p2 = subprocess.run([sys.executable, str(PLAN_SCRIPT), str(dtb), '--fail-on-blockers'],
                                capture_output=True, text=True)
            self.assertEqual(p2.returncode, 2)

            vmap = Path(tmp) / 'vbuck.json'
            vmap.write_text(json.dumps(valid_vbuck_map()))
            plan = self.plan_mod.build_plan(dtb.read_bytes(), vbuck_map=json.loads(vmap.read_text()))
            self.assertTrue(plan['vbuck_map']['valid'])
            self.assertFalse(any('vgpu_vstack_regulator_mapping_unresolved' in b for b in plan['blockers']))

            # Regulator absent from FDT is rejected.
            bad = valid_vbuck_map()
            bad['vgpu']['regulator_name'] = '9_does_not_exist'
            plan_bad = self.plan_mod.build_plan(dtb.read_bytes(), vbuck_map=bad)
            self.assertFalse(plan_bad['vbuck_map']['valid'])
            self.assertTrue(any('not found in FDT' in b for b in plan_bad['blockers']))

            # Same physical buck for both rails rejected.
            same = valid_vbuck_map()
            same['vstack']['regulator_name'] = '6_vbuck1'
            plan_same = self.plan_mod.build_plan(dtb.read_bytes(), vbuck_map=same)
            self.assertTrue(any('same_physical_regulator' in b for b in plan_same['blockers']))

    def test_table_stride_name_mismatch_and_opp_inversion_block(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad_dts = fixture_dts().replace('<1 0 8>', '<1 0 8 99>', 1)
            dtb = compile_fixture(tmp, bad_dts)
            plan = self.plan_mod.build_plan(dtb.read_bytes())
            self.assertTrue(any('gpueb_send_table_misaligned_cells' in b for b in plan['blockers']))

        with tempfile.TemporaryDirectory() as tmp:
            inv_dts = fixture_dts().replace('opp-microvolt = <700000>;', 'opp-microvolt = <900000>;', 1)
            dtb = compile_fixture(tmp, inv_dts)
            plan = self.plan_mod.build_plan(dtb.read_bytes())
            self.assertFalse(plan['opp_voltage_monotonic_ok'])
            self.assertIn('gpu_opp_voltage_monotonicity_check_failed', plan['blockers'])

        with tempfile.TemporaryDirectory() as tmp:
            ident_dts = fixture_dts().replace('model = "OPD2601";', 'model = "other-board";', 1).replace(
                'compatible = "mediatek,MT6991";', 'compatible = "mediatek,MT6893";', 1)
            dtb = compile_fixture(tmp, ident_dts)
            plan = self.plan_mod.build_plan(dtb.read_bytes())
            self.assertFalse(plan['board_identity_ok'])
            self.assertTrue(any('board_identity_not_confirmed' in b for b in plan['blockers']))

    def test_parent_address_cells_used_for_child_reg(self):
        # Root uses 2 address cells while child bus declares #address-cells=<1>: child reg must
        # still decode using its parent bus's 1-cell format, not root's 2-cell format.
        idx = self.plan_mod.FdtIndex([
            {'path': '/', 'name': '/', 'parent_path': '', 'address_cells': 2, 'size_cells': 2,
             'props': {}},
            {'path': '/bus', 'name': 'bus', 'parent_path': '/', 'address_cells': 1, 'size_cells': 1,
             'props': {'#address-cells': (1).to_bytes(4, 'big'), '#size-cells': (1).to_bytes(4, 'big')}},
            {'path': '/bus/dev@10', 'name': 'dev@10', 'parent_path': '/bus', 'address_cells': 1, 'size_cells': 1,
             'props': {'reg': b'\x00\x00\x00\x10\x00\x00\x00\x20'}},
        ])
        self.assertEqual(idx.reg_pairs(idx.by_path['/bus/dev@10']), [[0x10, 0x20]])


@unittest.skipUnless(shutil.which('dtc'), 'dtc required')
class GpuBringupStateMachineTests(unittest.TestCase):
    def setUp(self):
        self.plan_mod = load_module(PLAN_SCRIPT, 'gpu_bringup_plan_sm_test')
        self.model = load_module(MODEL_SCRIPT, 'gpu_bringup_model_sm_test')
        with tempfile.TemporaryDirectory() as tmp:
            self.fdt = compile_fixture(tmp).read_bytes()
        self.topology = self.plan_mod.build_plan(self.fdt)

    def _to_smmu_ready(self, backend):
        m = self.model.BringupStateMachine(backend, self.topology)
        m.verify_topology(self.fdt)
        m.prepare_rails(valid_vbuck_map())
        m.power_on_ghpm_and_boot_gpueb(gpueb_boot_ack=True)
        m.register_interrupts('polling')
        m.attach_smmu3([1, 2])
        return m

    def test_happy_path_zero_mali_mmio_until_all_gates_and_cache_order(self):
        backend = RecordingBackend()
        m = self._to_smmu_ready(backend)
        names = [e[0] for e in backend.events]
        self.assertNotIn('mali_read_gpu_id', names)
        self.assertIn('smmu3_configure', names)
        # Single IRQ claimant for SPI 608.
        irq_claims = [kw for name, kw in backend.events if name == 'request_irq']
        self.assertEqual(irq_claims, [{'spi': 608, 'owner': 'gpueb'}])

        # Non-coherent IPI send: clean -> write -> doorbell; receive: invalidate -> record.
        before = len(backend.events)
        m.gpueb_send_ipi(1, [0xAA, 0xBB])
        seq = [e[0] for e in backend.events[before:]]
        self.assertEqual(seq, ['cache_clean', 'mailbox_write', 'mailbox_ring_doorbell'])
        before = len(backend.events)
        m.gpueb_receive_ipi(1, [0x01])
        seq = [e[0] for e in backend.events[before:]]
        self.assertEqual(seq, ['cache_invalidate', 'mailbox_receive'])

        m.load_csf_firmware(csf_firmware_verified=True)
        gpu_id = m.read_gpu_id()
        self.assertEqual(gpu_id, 0xD8300015)
        self.assertEqual(m.state, 'GPU_IDENTIFIED')

    def test_unconfirmed_or_coupled_vbuck_blocks_before_power(self):
        # Missing provenance
        bad = valid_vbuck_map()
        del bad['vgpu']['confirmed_from']
        backend = RecordingBackend()
        m = self.model.BringupStateMachine(backend, self.topology)
        m.verify_topology(self.fdt)
        with self.assertRaises(self.model.GpuSafetyError):
            m.prepare_rails(bad)
        self.assertEqual(m.state, 'FAULT_LOCKED')
        # Rejected before rails were enabled, so no power rollback or GHPM access happened.
        self.assertNotIn('rails_enabled', [e[0] for e in backend.events])
        self.assertNotIn('ghpm_power_on', [e[0] for e in backend.events])

        # Same physical regulator for VGPU and VSTACK on dual-buck hardware
        coupled = valid_vbuck_map()
        coupled['vstack']['regulator_name'] = '6_vbuck1'
        m2 = self.model.BringupStateMachine(RecordingBackend(), self.topology)
        m2.verify_topology(self.fdt)
        with self.assertRaises(self.model.GpuSafetyError):
            m2.prepare_rails(coupled)
        self.assertEqual(m2.state, 'FAULT_LOCKED')
        self.assertIn('SAME physical regulator', m2.fault_reason)

    def test_gpueb_timeout_rolls_back_mailbox_power_and_rails(self):
        backend = RecordingBackend()
        m = self.model.BringupStateMachine(backend, self.topology)
        m.verify_topology(self.fdt)
        m.prepare_rails(valid_vbuck_map())
        with self.assertRaises(self.model.GpuSafetyError):
            m.power_on_ghpm_and_boot_gpueb(gpueb_boot_ack=False)
        self.assertEqual(m.state, 'FAULT_LOCKED')
        self.assertEqual(m.rollback_log, [
            'gpueb_assert_reset_and_mask_mbox', 'ghpm_power_gate_off', 'rails_disable'])
        # Even later rollback attempts or direct transitions cannot escape FAULT_LOCKED.
        with self.assertRaises(self.model.GpuSafetyError):
            m.load_csf_firmware()
        self.assertFalse(any(e[0] == 'mali_read_gpu_id' for e in backend.events))

    def test_out_of_order_mali_access_and_irq_violation_lock_fault(self):
        # Direct read before any power sequence.
        backend = RecordingBackend()
        m = self.model.BringupStateMachine(backend, self.topology)
        with self.assertRaises(self.model.GpuSafetyError):
            m.read_gpu_id()
        self.assertEqual(m.state, 'FAULT_LOCKED')
        self.assertFalse(any(e[0] == 'mali_read_gpu_id' for e in backend.events))

        # SPI 608 policy=gpueb but caller tries to claim Mali PWR IRQ.
        m2 = self.model.BringupStateMachine(RecordingBackend(), self.topology)
        m2.verify_topology(self.fdt)
        m2.prepare_rails(valid_vbuck_map())
        m2.power_on_ghpm_and_boot_gpueb()
        with self.assertRaises(self.model.GpuSafetyError):
            m2.register_interrupts('mali_pwr')
        self.assertEqual(m2.state, 'FAULT_LOCKED')

        # Policy=mali makes Mali sole claimant and GPUEB polled.
        topo_mali = dict(self.topology)
        topo_mali['irq_policy'] = {'608': 'mali'}
        m3 = self.model.BringupStateMachine(RecordingBackend(), topo_mali)
        m3.verify_topology(self.fdt)
        m3.prepare_rails(valid_vbuck_map())
        m3.power_on_ghpm_and_boot_gpueb()
        m3.register_interrupts('mali')
        self.assertEqual(m3.active_irq_owners, {608: 'mali_pwr'})

    def test_ipi_bounds_and_wrong_fdt_identity_fail_closed(self):
        m = self._to_smmu_ready(RecordingBackend())
        with self.assertRaises(self.model.GpuSafetyError):
            m.gpueb_send_ipi(1, list(range(9)))  # send-table id=1 limit is 8 words
        self.assertEqual(m.state, 'FAULT_LOCKED')

        # Non-MT6991 FDT bytes rejected by topology verifier.
        other_bytes = b'generic-dts-without-board-match'
        m2 = self.model.BringupStateMachine(RecordingBackend(), dict(self.topology, model='other', compatible=['mediatek,MT6893']))
        with self.assertRaises(self.model.GpuSafetyError):
            m2.verify_topology(other_bytes)
        self.assertEqual(m2.state, 'FAULT_LOCKED')

    def test_collect_script_readonly_and_planner_wired(self):
        text = (ROOT / 'scripts/collect-device-info.sh').read_text()
        p = subprocess.run(['bash', '-n', str(ROOT / 'scripts/collect-device-info.sh')], capture_output=True)
        self.assertEqual(p.returncode, 0)
        for bad in ('fastboot flash', 'fastboot boot', 'fastboot erase', 'dd if=', 'adb push ',
                    'setprop ', '/dev/mem', 'devmem '):
            self.assertNotIn(bad, text)
        for good in ('plan-gpu-bringup.py', 'regulator-summary.txt', 'proc-interrupts.txt', 'clk-summary.txt'):
            self.assertIn(good, text)


if __name__ == '__main__':
    unittest.main()
