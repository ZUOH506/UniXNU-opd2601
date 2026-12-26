# UniXNU-opd2601

Format-2 UniXNU device repository for **OPPO Pad 6 (OPD2601, MediaTek MT6991Z / Dimensity 9500s)**.

- Base reference: Xiaomi Pad 6S Pro (`UniXNU-sheng`), ported across SoC families to MediaTek MT6991.
- OS target: iPadOS 27.0.1 (`ipados-27.0.1-24A446`, XNU `12377.121.6`, arm64e, 4 KiB pages).
- UEFI firmware overlay: companion repository `uefi-opd2601` (derived from `localhosts-A/UEFI-Dali`).

## Status (honest boundary)

- **Done and host-verified**: Format-2 configuration, embedded MT6991 SoC layer (CPU `0x0..0x700`, GICv3, 13 MHz timer, PSCI SMC, UART0), 78-patch XNU series verified with `git apply` on `xnu` commit `ac9718fb1af618d5ce8678d0dc6e8a58f252216f`, fail-closed FDT memory-window tooling, read-only UFSHCI register probe (opt-in only), CI workflows, and 13-area `porting.toml` (passes framework `porting-record.py check`).
- **Not yet done**: real OPPO Pad 6 device boot, SMP validation, native GPU/Metal (Immortalis-G925 has no XNU Metal driver — see the hardware facts, disabled reference nodes and PanVK/CSF roadmap in [docs/GPU-G925.md](docs/GPU-G925.md)), native UFS storage/root, touch, Wi-Fi, audio, charging.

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
