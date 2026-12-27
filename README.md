# UniXNU-opd2601

Format-2 UniXNU device repository for **OPPO Pad 6 (OPD2601, MediaTek MT6991Z / Dimensity 9500s)**.

- Base reference: Xiaomi Pad 6S Pro (`UniXNU-sheng`), ported across SoC families to MediaTek MT6991.
- OS target: iPadOS 27.0.1 (`ipados-27.0.1-24A446`, XNU `12377.121.6`, arm64e, 4 KiB pages).
- UEFI firmware overlay: companion repository `uefi-opd2601` (derived from `localhosts-A/UEFI-Dali`).

## Status (honest boundary)

- **Done and host-verified**: Format-2 configuration, embedded MT6991 SoC layer (CPU `0x0..0x700`, GICv3, 13 MHz timer, PSCI SMC, UART0), 78-patch XNU series verified with `git apply` on `xnu` commit `ac9718fb1af618d5ce8678d0dc6e8a58f252216f`, fail-closed FDT memory-window tooling, read-only UFSHCI register probe (opt-in only), CI workflows, and 13-area `porting.toml` (passes framework `porting-record.py check`).
- **Build milestones beyond static checks**:
  - Full EDK II `CLANGPDB` compile/AutoGen/link in `uefi-opd2601` produced a `67108864`-byte `SILICIUM_UEFI.fd` (FV header at `0x0`, `_FVH` signature at `0x28`) with BaseTools built. It embedded a **synthetic test FAT** via `--skip-preflight` at default `FD_BASE`, so it is **not bootable or flashable**; firmware preflight correctly rejects the checked-in disabled `memory@0` placeholder.
  - Linux `arm64e` cross build support is captured in `patches/framework/linux-arm64e-build.patch` (profile `arch`/`ios_version` triple, `__ARM_ARCH_8_2__..8_5__` CAS selection, host `libstdc++` path, `libcc_kext` arch fix, non-LTO `ld64` compatible archive step), plus `patches/llvm/llvm-ptrauth-null-values.patch` for Apple's 4-argument `__ptrauth` syntax.
  - `scripts/stamp-fileset-cpusubtype.py` normalizes the `com.apple.kernel` child `cpusubtype` and `--strict-loader` mirrors DarwinBoot `ParseKernelHeader`/`ParseKernel` geometry and segment coverage checks (8 unit tests pass).
- **Host pipeline milestone**: the local Linux cross pipeline ran end-to-end (`./unixnu build kernel` exit 0: 7 archives, native DEVELOPMENT `ld64` link, prelink against the official 24A446 kernelcache fetched via HTTP Range, and `stamp-fileset-cpusubtype.py --strict-loader` after `--apply` fixed the child `cpusubtype` `0x80000002 -> 0xC0000002`). Cloud `uefi-opd2601` `fd-host-build.yml` also passed full 64 MiB FD linking with fail-closed `memory@0` preflight assertion. Both remain non-bootable test outputs: the local kernel used the temporary 3-arg header downgrade and has `mapping_complete=false` (479 unresolved closure references under the official OS profile `--allow-missing`; XnuPrelink hardcodes `loadable=false`/`runtime_qualified=false` for all outputs until hardware qualification), and the FD embeds a synthetic FAT.
- **ABI-correct CI kernel milestone**: `macOS arm64e kernel build` run `52055182308` (Apple clang, Xcode 26.6, native 4-arg `__ptrauth`) passed `kernel` + prelink and `stamp-fileset-cpusubtype.py --strict-loader` with `changed=false` (`cpusubtype=0xC0000002`), producing a 95,813,632-byte `MH_FILESET` `kernel.macho` (sha256 `4a83f568ac7b378bb8dbc549fed2664c56d160762c8fb3f74e622234ab93aa09`); prelink still used the official profile `--allow-missing` (237 unresolved closure refs, 1088 stubbed functions, runtime qualification pending). Only logs and hashes were uploaded; the binary was deleted. Linux CI run `52058310492` independently built the 4-arg `__ptrauth` LLVM clang from source and passed the full Linux cross build, prelink and `strict-loader` check (`cpusubtype` stamped `0x80000002 -> 0xC0000002`, 95,141,888 bytes, sha256 `6cc5d63679fc629f801e3f4449e9c9364067fb4267d553cd4d2923d75f444c45`, 479 unresolved closure refs under `--allow-missing`).
- **Not yet done**: shrinking/qualifying prelink closure gaps and mapping on real OPPO Pad 6 hardware, a payload-preflighted bootable FD from a live FDT, real OPPO Pad 6 device boot, SMP validation, native GPU/Metal (Immortalis-G925 has no XNU Metal driver — see [docs/GPU-G925.md](docs/GPU-G925.md)), native UFS storage/root, touch, Wi-Fi, audio, charging.

Read **[README.zh-CN.md](README.zh-CN.md)** and **[docs/PORTING.zh-CN.md](docs/PORTING.zh-CN.md)** before doing anything with a real tablet.

## Build chain (host side only, never flashes)

1. Prepare pinned UEFI workspace with the companion `uefi-opd2601` repository's `scripts/prepare-workspace.sh`
   (clones UEFI-Dali `58729eb...`, initializes pinned submodules including `libfdt`, applies the exact 6 MuPatches,
   copies `overlay/`). The board DSC uses `ENABLE_SECUREBOOT="0"` and a 256 MiB DXE Heap (arena footprint 328 MiB).
2. Fill real DRAM windows from a **live** `/sys/firmware/fdt` dump via `scripts/apply-board-fdt.py --write --uefi-dir ...`
   and verify with `--check`. Without this, placeholder `memory@0` (`status = "disabled"`) blocks ADT generation and
   firmware preflight by design.
3. Run `unixnu build kernel package payload firmware` (framework `cmd_build` executes in fixed order
   `kernel -> package -> payload -> firmware`, so `payload.img` precedes firmware preflight) with `--uefi`, `--edk2`,
   `--unique-chip-id` and `--kernelcache` (or `--ipsw`). Firmware preflight embeds `payload.img` as read-only FAT inside FD.
4. Pack the boot image with `uefi-opd2601/tools/pack_boot.py` (or use `uefi-opd2601/scripts/build-all.sh` for steps 2-4).
   This produces Android boot header v4 + **legacy LZ4** (`lz4 -l`) + a 4096-byte ARM64 Image shim. It never calls `fastboot` or `adb`.

Full records of executed checks and unverified boundaries: [docs/host-validation.md](docs/host-validation.md).
See also [AGENTS.md](AGENTS.md) and [porting.toml](porting.toml) for area-by-area scope.
