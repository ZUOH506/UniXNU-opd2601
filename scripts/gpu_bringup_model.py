#!/usr/bin/env python3
"""Host-side, fail-closed safety model for MT6991 Immortalis-G925 GPU bring-up.

This module NEVER performs MMIO, never opens /dev/mem, and never talks to hardware.
It models the required ordering and hardware-safety invariants that any future XNU
IOKit GPUEB / SMMUv3 / CSF driver must obey, and verifies them against a mock backend.

Hard rules enforced by the state machine:
  1. Live FDT provenance (sha256) and board identity must be verified before any rail on.
  2. VGPU and VSTACK rails must come from an explicit, confirmed regulator mapping
     (never guessed from generic mt6316 vbuck node names).
  3. Mali register window (0x48000000) is untouched until rails + GHPM power + GPUEB
     boot ACK + SMMUv3 SID attach have all completed.
  4. GPUEB mailbox DMA is non-coherent: cache clean before doorbell, invalidate before
     reading receive buffer.
  5. Overlapping SPI 608 (Mali PWR vs GPUEB mbox0) has exactly ONE interrupt owner;
     the other side must use polling or firmware notifications.
  6. SMMU interrupt-disable=1 requires polling-based fault detection.
  7. Any timeout, out-of-order transition, or IRQ ownership violation enters sticky
     FAULT_LOCKED after executing reverse-order rollback.
"""
import hashlib

# Ordered lifecycle states (linear progression; FAULT_LOCKED is terminal).
STATES = (
    'UNINITIALIZED',
    'TOPOLOGY_VERIFIED',
    'RAILS_READY',
    'GHPM_POWERED',
    'GPUEB_BOOTED',
    'SMMU3_READY',
    'CSF_FIRMWARE_READY',
    'GPU_IDENTIFIED',
    'FAULT_LOCKED',
)

MALI_MMIO_BASE = 0x48000000
GPUEB_IRQ_SPI = 608
SMMU_IRQ_SPI = 616


class GpuSafetyError(RuntimeError):
    """Raised when a bring-up safety invariant is violated."""


def validate_vbuck_map(vbuck_map):
    """Validate an explicit {vgpu: {regulator_name, microvolt}, vstack: {...}} mapping."""
    if not isinstance(vbuck_map, dict):
        raise GpuSafetyError('vbuck_map must be an object with vgpu and vstack entries')
    out = {}
    for key in ('vgpu', 'vstack'):
        entry = vbuck_map.get(key)
        if not isinstance(entry, dict):
            raise GpuSafetyError(f'{key} rail mapping missing or not an object')
        name = entry.get('regulator_name')
        uv = entry.get('microvolt')
        if not isinstance(name, str) or not name.strip():
            raise GpuSafetyError(f'{key}.regulator_name must be a non-empty string')
        if not isinstance(uv, int) or not (400_000 <= uv <= 1_275_000):
            # MT6316 vbuck hardware bounds observed in official mt6991.dts (400mV..1.275V).
            raise GpuSafetyError(f'{key}.microvolt {uv!r} outside MT6316 safe 400000..1275000 uV bounds')
        if entry.get('confirmed_from') not in ('live-regulator-summary', 'live-fdt', 'board-schematic'):
            raise GpuSafetyError(
                f'{key} mapping must state provenance (confirmed_from in live-regulator-summary / '
                'live-fdt / board-schematic), not a guess from generic BSP node names')
        out[key] = {'regulator_name': name, 'microvolt': uv, 'confirmed_from': entry['confirmed_from']}
    return out


class BringupStateMachine:
    """Deterministic safety-gate machine. `backend` is a mock/driver-intent sink."""

    def __init__(self, backend, topology, expected_board_tokens=('OPD2601', 'MT6991')):
        self.backend = backend
        self.topology = topology
        self.expected_board_tokens = tuple(expected_board_tokens)
        self.state = 'UNINITIALIZED'
        self.fault_reason = None
        self.rollback_log = []
        self.active_irq_owners = {}   # spi -> owner string
        self.powered = False
        self.gpueb_booted = False
        self.smmu_attached = False
        self.non_coherent = True
        self.smmu_irq_disabled = True

    # ------------------------------------------------------------------ helpers
    def _advance(self, expected, target):
        if self.state == 'FAULT_LOCKED':
            raise GpuSafetyError(f'machine is FAULT_LOCKED ({self.fault_reason}); all transitions rejected')
        if self.state != expected:
            reason = f'expected state {expected}, currently {self.state}'
            self._fail_and_lock(reason, rollback_from=self.state)
            raise GpuSafetyError(reason)
        self.state = target

    def _rollback(self, from_state):
        # Rank-based milestone cleanup so a partial GPUEB boot attempt from GHPM_POWERED
        # still asserts reset / masks mailbox interrupts before gating power.
        linear = [s for s in STATES if s != 'FAULT_LOCKED']
        rank = linear.index(from_state) if from_state in linear else 0
        actions = []
        if rank >= linear.index('GPU_IDENTIFIED'):
            actions.append('csf_firmware_unload')
        if rank >= linear.index('CSF_FIRMWARE_READY'):
            actions.append('gpu_clock_gate')
        if rank >= linear.index('SMMU3_READY'):
            actions.append('smmu3_detach_and_disable')
        if rank >= linear.index('GHPM_POWERED'):
            # GPUEB firmware load / mailbox start may already have been attempted here.
            actions.append('gpueb_assert_reset_and_mask_mbox')
            actions.append('ghpm_power_gate_off')
        if rank >= linear.index('RAILS_READY'):
            actions.append('rails_disable')
        for action in actions:
            self.backend.rollback(action)
            self.rollback_log.append(action)
        self.powered = False
        self.gpueb_booted = False
        self.smmu_attached = False

    def _fail_and_lock(self, reason, rollback_from=None):
        self.fault_reason = reason
        self._rollback(rollback_from or self.state)
        self.state = 'FAULT_LOCKED'
        self.backend.record('state_fault_locked', reason=reason)

    # ---------------------------------------------------------------- transitions
    def verify_topology(self, fdt_bytes):
        if self.state == 'FAULT_LOCKED':
            raise GpuSafetyError('cannot verify topology while FAULT_LOCKED')
        digest = hashlib.sha256(fdt_bytes).hexdigest()
        compat = ' '.join(self.topology.get('compatible', []))
        model = self.topology.get('model', '')
        identity_text = f'{compat} {model}'
        if not any(tok.lower() in identity_text.lower() for tok in self.expected_board_tokens):
            self._fail_and_lock(f'board identity not recognized as MT6991/OPD2601: {identity_text!r}')
            raise GpuSafetyError(self.fault_reason)
        if not self.topology.get('mali_present') or not self.topology.get('gpueb_present'):
            self._fail_and_lock('topology missing Mali or GPUEB node')
            raise GpuSafetyError(self.fault_reason)

        # Enforce single-owner policy for every shared SPI at the source of truth.
        conflicts = self.topology.get('irq_conflicts', {})
        policy = self.topology.get('irq_policy', {})
        for spi_str in conflicts:
            spi = int(spi_str)
            owner = policy.get(str(spi))
            if owner not in ('gpueb', 'mali'):
                self._fail_and_lock(f'IRQ SPI {spi} is shared but irq_policy has no gpueb/mali single owner')
                raise GpuSafetyError(self.fault_reason)

        self.non_coherent = bool(self.topology.get('non_coherent', True))
        self.smmu_irq_disabled = bool(self.topology.get('smmu_interrupt_disabled', True))
        self.topology_sha256 = digest
        self.backend.record('verify_topology', fdt_sha256=digest, identity=identity_text)
        self._advance('UNINITIALIZED', 'TOPOLOGY_VERIFIED')

    def prepare_rails(self, vbuck_map):
        self._require_state('TOPOLOGY_VERIFIED')
        try:
            mapping = validate_vbuck_map(vbuck_map)
        except GpuSafetyError as exc:
            self._fail_and_lock(str(exc))
            raise
        # Official gpufreq-wrapper declares dual-buck = <1>: VGPU and VSTACK are separate rails.
        # Mapping both to the same physical buck would couple DVFS changes and risk over/undervolt.
        if self.topology.get('dual_buck', True):
            if vbuck_map.get('dual_buck_confirmed') is not True:
                self._fail_and_lock('dual-buck hardware requires explicit dual_buck_confirmed=true in vbuck_map')
                raise GpuSafetyError(self.fault_reason)
            if mapping['vgpu']['regulator_name'] == mapping['vstack']['regulator_name']:
                self._fail_and_lock('VGPU and VSTACK mapped to the SAME physical regulator despite dual-buck=1')
                raise GpuSafetyError(self.fault_reason)
        min_opp = self.topology.get('min_opp_microvolt', 500_000)
        max_opp = self.topology.get('max_opp_microvolt', 850_000)
        for key, m in mapping.items():
            if not (min_opp <= m['microvolt'] <= max_opp):
                self._fail_and_lock(f'{key} voltage {m["microvolt"]} outside GPU OPP table range {min_opp}..{max_opp} uV')
                raise GpuSafetyError(self.fault_reason)
        self.backend.record('rails_set', rails=mapping)
        self.backend.record('rails_enabled', rails=list(mapping))
        self.powered = True
        self.state = 'RAILS_READY'

    def power_on_ghpm_and_boot_gpueb(self, gpueb_boot_ack=True):
        self._require_state('RAILS_READY')
        try:
            self.backend.ghpm_power_on()
            self.powered = True
            self.state = 'GHPM_POWERED'
            self.backend.record('gpueb_firmware_load')
            self.backend.record('gpueb_mailbox_start', poll_timeout_ms=100)
            if not gpueb_boot_ack:
                self._fail_and_lock('GPUEB boot ACK timeout after 100 ms (rollback instead of blind Mali MMIO)')
                raise GpuSafetyError(self.fault_reason)
            self.gpueb_booted = True
            self.state = 'GPUEB_BOOTED'
            self.backend.record('gpueb_boot_ack_ok')
        except GpuSafetyError:
            raise
        except Exception as exc:  # simulated backend failure still rolls back
            self._fail_and_lock(f'GHPM/GPUEB power-on backend failure: {exc}')
            raise GpuSafetyError(str(exc)) from exc

    def register_interrupts(self, mali_pwr_handler_owner):
        """Register IRQs obeying single-owner policy. Must be called before SMMU attach."""
        self._check_not_locked()
        if self.state != 'GPUEB_BOOTED':
            self._fail_and_lock(f'register_interrupts out of order in state {self.state}')
            raise GpuSafetyError(self.fault_reason)
        policy = self.topology.get('irq_policy', {})
        owner_608 = policy.get(str(GPUEB_IRQ_SPI))
        if owner_608 == 'gpueb':
            if mali_pwr_handler_owner not in ('none', 'polling'):
                self._fail_and_lock(f'SPI {GPUEB_IRQ_SPI} owned by gpueb policy; Mali PWR must use polling/notifications')
                raise GpuSafetyError(self.fault_reason)
            claims = [('gpueb', GPUEB_IRQ_SPI)]
        elif owner_608 == 'mali':
            if mali_pwr_handler_owner not in ('mali', 'mali_pwr'):
                self._fail_and_lock('SPI 608 owner mismatch with policy (Mali must be the sole IRQ claimant)')
                raise GpuSafetyError(self.fault_reason)
            # GPUEB mbox0 falls back to polling in this policy, so no gpueb IRQ is requested.
            claims = [('mali_pwr', GPUEB_IRQ_SPI)]
        else:
            self._fail_and_lock('irq_policy missing valid owner for SPI 608')
            raise GpuSafetyError(self.fault_reason)
        for owner, spi in claims:
            if spi in self.active_irq_owners and self.active_irq_owners[spi] != owner:
                self._fail_and_lock(f'SPI {spi} already claimed by {self.active_irq_owners[spi]}')
                raise GpuSafetyError(self.fault_reason)
            self.backend.request_irq(spi, owner)
            self.active_irq_owners[spi] = owner
        self.backend.record('interrupt_policy_applied', spi_608_owner=owner_608)

    def attach_smmu3(self, sids=(1, 2)):
        self._require_state('GPUEB_BOOTED')
        policy = self.topology.get('irq_policy', {})
        if policy.get(str(GPUEB_IRQ_SPI)) not in ('gpueb', 'mali') or not self.active_irq_owners:
            self._fail_and_lock('interrupts not registered through policy before SMMU attach')
            raise GpuSafetyError(self.fault_reason)
        expected_sids = tuple(self.topology.get('smmu_sids', [1, 2]))
        if tuple(sids) != expected_sids:
            self._fail_and_lock(f'SMMU SID set {tuple(sids)} differs from live topology {expected_sids}')
            raise GpuSafetyError(self.fault_reason)
        self.backend.smmu3_configure(sids=list(sids), fault_polling=self.smmu_irq_disabled)
        self.smmu_attached = True
        self.state = 'SMMU3_READY'
        self.backend.record('smmu3_ready', fault_polling=self.smmu_irq_disabled)

    def load_csf_firmware(self, csf_firmware_verified=True):
        self._require_state('SMMU3_READY')
        if not csf_firmware_verified:
            self._fail_and_lock('CSF firmware hash/size/signature metadata not verified')
            raise GpuSafetyError(self.fault_reason)
        self.backend.record('csf_firmware_load')
        self.state = 'CSF_FIRMWARE_READY'

    def read_gpu_id(self):
        """Model the FIRST Mali 0x48000000 access; legal only in CSF_FIRMWARE_READY."""
        self._require_state('CSF_FIRMWARE_READY')
        # Explicitly record that power + GPUEB + SMMU gates were satisfied prior to this call.
        self.backend.record('mali_mmio_gate_opened', base=MALI_MMIO_BASE)
        gpu_id = self.backend.mali_read_gpu_id()
        self.state = 'GPU_IDENTIFIED'
        return gpu_id

    def gpueb_send_ipi(self, ipi_id, payload_words):
        """Simulate a non-coherent GPUEB IPI send with cache maintenance and table bounds."""
        if self.state not in ('GPUEB_BOOTED', 'SMMU3_READY', 'CSF_FIRMWARE_READY', 'GPU_IDENTIFIED'):
            self._fail_and_lock(f'IPI send attempted in state {self.state} before GPUEB boot')
            raise GpuSafetyError(self.fault_reason)
        entry = self.topology.get('gpueb_send_table', {}).get(str(ipi_id))
        if entry is None:
            self._fail_and_lock(f'IPI id {ipi_id} not present in live send-table')
            raise GpuSafetyError(self.fault_reason)
        limit = entry['send_size']
        if len(payload_words) > limit:
            self._fail_and_lock(f'IPI id {ipi_id} payload {len(payload_words)} words exceeds send-table limit {limit}')
            raise GpuSafetyError(self.fault_reason)
        if self.non_coherent:
            self.backend.cache_clean_for_device(payload_words)
        self.backend.mailbox_write(ipi_id, payload_words)
        self.backend.mailbox_ring_doorbell(entry['mbox'])
        return True

    def gpueb_receive_ipi(self, ipi_id, payload_words):
        if self.state not in ('GPUEB_BOOTED', 'SMMU3_READY', 'CSF_FIRMWARE_READY', 'GPU_IDENTIFIED'):
            raise GpuSafetyError('IPI receive before GPUEB boot')
        entry = self.topology.get('gpueb_recv_table', {}).get(str(ipi_id))
        if entry is None:
            raise GpuSafetyError(f'IPI id {ipi_id} not present in recv-table')
        if len(payload_words) > entry['recv_size']:
            raise GpuSafetyError(f'received IPI words exceed recv-table size {entry["recv_size"]}')
        if self.non_coherent:
            self.backend.cache_invalidate_for_cpu(payload_words)
        self.backend.record('mailbox_receive', ipi_id=ipi_id, words=len(payload_words))
        return True

    def _require_state(self, expected):
        if self.state == 'FAULT_LOCKED':
            raise GpuSafetyError(f'machine FAULT_LOCKED ({self.fault_reason})')
        if self.state != expected:
            self._fail_and_lock(f'required state {expected}, got {self.state}')
            raise GpuSafetyError(self.fault_reason)

    def _check_not_locked(self):
        if self.state == 'FAULT_LOCKED':
            raise GpuSafetyError(f'machine FAULT_LOCKED ({self.fault_reason})')
