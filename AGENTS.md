# AGENTS.md — UniXNU-opd2601 (OPPO Pad 6 / MT6991Z)

## Scope

Format-2 (`schema_version = 2`) device repository for OPPO Pad 6 (`OPD2601`, MediaTek Dimensity 9500s /
`MT6991Z`). Target profile is iPadOS `27.0.1` (`ipados-27.0.1-24A446`, XNU `12377.121.6`, arm64e, 4 KiB pages).

Stage 1 is a **cross-SoC kernel bring-up + GOP physical framebuffer text console** (`-uketextconsole`).
It is NOT a sheng (`UniXNU-sheng`, SM8550) board with a different name, and it does **not** target native
Metal GPU acceleration on Immortalis-G925.

Companion repository: **`uefi-opd2601`** (overlay on pinned UEFI-Dali `58729eb922b608b3691fbc59c04b2f35e0de75d2`).

## Non-negotiable rules

1. **Never flash or script writes to** `lk`, `preloader`, `tee`, `vbmeta`, `dtbo`, `scp`, `sspm`, `mcupm`, `logo`
   or `gz` partitions. Keep AVB / `vbmeta` stock. Never add `fastboot flash` or `fastboot boot` calls to scripts.
2. **Fail-closed DRAM placeholder**: `dts/opd2601.dts` ships `memory@0` with `status = "disabled"`.
   Never commit a guessed physical RAM window from another device. Only `scripts/apply-board-fdt.py --write`
   with a real `/sys/firmware/fdt` dump (and `--stock-boot`) may enable it, and it must pass `--check`.
3. **Cross-SoC isolation**:
   - Do NOT enable `Adreno740`, `NativeMetal`, `NativeMobileDisplay` or sheng-only UFS/PMGR drivers on MT6991.
   - `soc/mt6991/patches/xnu/platform-power-hook.patch` stays `XNU_SHENG_PMGR`-guarded (no-op for MT6991).
   - `patches/xnu-12377/zzyd-sheng-audio-addon-mount.patch` is carried ONLY for symbol compatibility with
     `zzzz-sheng-ipados27-bringup.patch`, not as an MT6991 audio driver. Keep patch order verified.
4. **Archive list coupling**: `kernel.archives` uses `component:ArmDTPlatform` and `component:ArmCpu` — because any
   `component:NAME` disables automatic archive expansion, always keep those explicit component entries present.
5. **Memory layout coupling**: `apply-board-fdt.py`, UEFI `Mt6991PlatformLib.h` (`OPD2601_*` macros),
   `opd2601.dsc` (`PcdCPUCoresStackBase`) and `Resources/Configs/opd2601.toml` must all agree on the 328 MiB arena
   footprint (`FD` at +0, `Stack` at `+0x4000000` (256 KiB), `FDT` at `+0x4100000` (4 MiB), 256 MiB `DXE Heap` at
   `+0x4800000`). When changing offsets, update `apply-board-fdt.py`, UEFI `tools/layout.py`, C header and tests
   together and run both test suites.
6. **Never commit Apple copyrighted binaries** (IPSWs, kernelcaches, compiled `kernel.macho` / prelinked kernels)
   or proprietary firmware blobs. `.gitignore` already excludes `*.img`, `*.dtb`, `*.bin`, `*.ipsw` and evidence dirs.

## `porting.toml` discipline

- Keep all 13 area IDs present and `device.{name,soc,os_profile}` identical to `board.toml [board]`.
- Status meanings: `implemented` = source implementation exists for the described stage-1 scope (with non-empty
  `evidence` of kind `source`); `planned` = not implemented in stage-1 XNU (e.g. GPU Metal, touch input, Wi-Fi,
  audio, PMGR power management). Never claim `host-verified` or `device-verified` for hardware/EDK2/XNU builds
  that were not actually run on the pinned commit with a recorded `command` and 40-char `revision`.
- When editing any non-`.md` file, make sure at least one area's `paths` glob covers it and update that area's
  `findings` or `evidence` if it relates to an area change (`scripts/porting-record.py check --base` rule).

## Required host checks before handing off changes

```sh
python3 scripts/check-board-inputs.py
python3 tests/test_board_fdt.py -v
python3 /path/to/UniXNU/scripts/porting-record.py check --device "$PWD"

cd /path/to/uefi-opd2601
python3 tools/check_overlay.py
python3 tools/sync_layout.py --check-internal
python3 -m unittest discover -s tests -v
python3 tests/check_c_syntax.py --workspace /path/to/prepared-uefi-workspace
```

See `docs/host-validation.md` for the exact validations that were run and those still outstanding.
