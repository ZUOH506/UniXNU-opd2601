# Immortalis-G925 GPU status and bring-up roadmap (OPD2601)

See the full technical write-up in **[GPU-G925.zh-CN.md](GPU-G925.zh-CN.md)**. This file summarizes the key facts for English-speaking contributors.

## Why GPU acceleration is unavailable (and is not a config toggle)

UniXNU's working GPU stack on Xiaomi Pad 6S (`sheng`) is specific to Qualcomm Adreno 740: an in-kernel `Adreno740` driver (GMU/PM4), `ArmSmmu4K` (an **SMMUv2** kit), and the `AdrenoMetal` Metal frontend which lowers Apple AIR through metal2vulkan into SPIR-V and compiles it with Mesa **Turnip** (IR3). Turnip cannot emit Arm Immortalis instructions, and PM4/GMU commands cannot drive a CSF GPU.

On OPPO Pad 6 (`OPD2601`, MT6991Z), the GPU is an **Arm Immortalis-G925 MC12** (5th-generation CSF architecture, Panfrost v13). Bringing it up under XNU requires new work at every layer:

1. **Power / DVFS before MMIO**: per official `mt6991.dts`, the Mali block at `0x48000000` is paired with a `gpueb` mailbox MCU (`0x4b000000`), `mfgpll` syscons (`0x4b810000` etc.), `gpupdma` (`0x48540000`) and `dual-buck = <1>` (separate VGPU/VSTACK rails). Reading GPU MMIO while its power domain is gated causes an ARM64 SError/panic.
2. **SMMUv3, not SMMUv2**: GPU DMA goes through `gpu_smmu` at `0x48600000` (`arm,smmu-v3`, `mtk,smmu-v700`, SIDs 1 and 2), which `ArmSmmu4K` (SMMUv2) cannot program.
3. **Non-coherent DMA**: the Mali node specifies `system-coherency = <0>`; an XNU driver must explicitly maintain CPU/GPU caches.
4. **Compiler / Vulkan backend**: Mesa **PanVK** (which gained G925 support in Mesa 25.1) is the realistic Vulkan compiler. Because MediaTek's Android stack uses `mali_kbase` CSF (`/dev/mali0`) rather than DRM `panthor` render nodes, public efforts such as [`Alhkxsj/mesa`](https://github.com/Alhkxsj/mesa) and [`JimVulkan/mali-panvk`](https://github.com/JimVulkan/mali-panvk) provide a `kbase` CSF backend for PanVK. `MrClone22/PanVK-Mali` documents G925 MC12 work specifically on MT6991.
5. **Display, rootfs and Metal runtime**: a compositor path also needs `GopFramebuffer` (MobileFramebuffer/IOSurface for `ipados-27.0.1-24A446`), a persistent Data APFS seed via `[payload.runtime]`, a matching trust cache, a `GpuAddon` bundle (framework `runtime.py`/`payload.py` already handle handoff when built), and a Metal frontend that routes Vulkan work to PanVK instead of Turnip. XNU arm64e compilation and Metal plugin linking require macOS + Xcode.

## Verified official MT6991 register/IRQ inventory

| Block | Official node | Reg (base / size) | Interrupts (GIC SPI, level-high=4) |
| --- | --- | --- | --- |
| Mali GPU | `mali@48000000` | `0x48000000` / `0x480000` | `606` (JOB), `605` (MMU), `604` (GPU), `607` (EVENT), `608` (PWR), `612` (GPUEB_MBOX1) in exact array order |
| GPU SMMUv3 | `iommu@48600000` | `0x48600000`/`0x1e0000`, `0x487e0000`/`0x10000` | `616` (`combined`) |
| GPUPMDA | `gpupdma@48540000` | `0x48540000`/`0x2000`, `0x4b800704`/`0x4`, `0x13f840`/`0x28` | none in node |
| GPUEB MCU | `gpueb@4b000000` | 12 regions, first `0x4b000000`/`0xa0000` | `608` (`mbox0`) — **SPI 608 also appears as Mali's PWR IRQ in vendor DTS; treat as unresolved overlap, never claim blindly** |

Board-level voltage rails (PMIC channels or external bucks) must come from the device's **live** FDT, not generic `k62v1` reference DTS files.

## What is in this repository now

- `soc/mt6991/dts/mt6991.dtsi`: the four GPU-subsystem reference nodes with official `reg`/`interrupts`, **all `status = "disabled"` and none carrying `unixnu,adt-name`**. Host tests run the framework's `devicetree.generate` and verify that no GPU node is exported and the `arm-io` MMIO window is unchanged.
- `scripts/check-gpu-hardware.py`: compiles the DTSI and enforces exact register/IRQ facts, `disabled`/non-ADT status, absence of Adreno/SMMUv2 components in `board.toml`, and `-uketextconsole`. Optional `--live-fdt FILE [--strict-live]` compares a dumped live FDT.
- `scripts/inspect-gpu-fdt.py`: stdlib-only FDT parser and GPU node summarizer (writes JSON with `--json`).
- `scripts/collect-device-info.sh`: collects read-only GPU diagnostics into `<out>/gpu/` (FDT summary, properties, modules, `mali_kbase` module parameters, devfreq state, platform runtime status, vendor Vulkan/firmware **filenames only** — never pulls or commits proprietary blobs).
- `tests/test_gpu_hardware.py`: six unit tests covering the checker, FDT parser drift/strict behavior, script safety, and framework ADT isolation. Wired into `.github/workflows/host-check.yml`.
- `scripts/plan-gpu-bringup.py`: offline phandle-aware live-FDT planner that extracts OPP tables (including the official three duplicate 338 MHz / 500 mV entries and voltage monotonicity checks), GPUEB 3-cell send / 5-cell recv tables vs name arrays, the dummy `mbox0_init` placeholder register (`reg[6]`, official comment "arbitrary addr to avoid error msg" — never touched as MMIO), GPUEB shared-memory tables, GHPM/GPUPMDA named registers, PMA SIDs 1/2 and SMMUv3 MPAM config, and `interrupt-disable = <1>` on GPU SMMU (meaning fault detection must poll instead of relying on IRQ 616). It cross-checks a user-supplied `--vbuck-map` JSON against FDT regulator existence, min/max bounds and OPP voltage range, and refuses to guess which `mt6316` external `vbuck` is VGPU vs VSTACK. Output is a pure dependency-ordered 8-step plan with blockers; `hardware_safe_to_enable_now` is always `false` and no hardware command is emitted.
- `scripts/gpu_bringup_model.py`: host-side fail-closed bring-up state-machine model (no MMIO, mock backend only). Enforces live FDT sha256/board identity, explicit `vbuck` provenance and dual-buck rail separation (rejects mapping VGPU and VSTACK to the same physical regulator), zero Mali `0x48000000` register access before rails + GHPM + GPUEB boot ACK + SMMUv3 SID attach, non-coherent cache clean/invalidate ordering around mailbox IPIs, IPI table size bounds, and a single interrupt owner policy for SPI 608. Any out-of-order transition, ACK timeout or IRQ double-claim locks into sticky `FAULT_LOCKED` after milestone reverse-order rollback (including partial GPUEB mailbox reset/masking).
- `tests/test_gpu_bringup.py`: ten additional unit tests (compiled with `dtc`) covering topology extraction quirks, malformed tables, vbuck cross-checks, happy-path ordering, timeout rollback, IRQ conflicts and sticky fault lock. Also wired into `.github/workflows/host-check.yml`.
- `scripts/collect-device-info.sh` additionally saves read-only `proc-interrupts.txt`, `regulator-summary.txt` (for confirming VGPU/VSTACK physical buck mapping), `clk-summary.txt` and a GPU-filtered `dmesg-gpu.txt` into `<out>/gpu/`, and runs the offline planner automatically when `live-fdt.bin` is available.

Never enable `Adreno740`, `AdrenoMetal`, `NativeMetal` or `ArmSmmu4K` on this board.
