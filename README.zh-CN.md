# UniXNU-opd2601 — OPPO Pad 6 的 UniXNU 移植工程

本仓库把 UniXNU（原支持小米 Pad 6S Pro `UniXNU-sheng`）移植到 **OPPO Pad 6（型号 OPD2601，联发科天玑 9500s / MT6991Z）**，采用官方 **Format-2（`schema_version = 2`）** 设备仓库规范，内嵌了 `soc/mt6991` 公共层，不需要额外拉取未发布的 SoC 仓库。

## 与小米 Pad 6S Pro 的核心差异

- **CPU 平台换了厂商**：SM8550（Adreno 740、DPU）→ MT6991Z（1× Cortex-X925 + 3× Cortex-X4 + 4× Cortex-A720，GICv3 `0x0c400000`，13 MHz 架构定时器，PSCI `smc`）。
- **GPU 完全不同**：OPPO Pad 6 的 **Arm Immortalis-G925 MC12** 没有 UniXNU Metal 驱动，因此本仓库**移除了 `Adreno740`、`NativeMetal`、`ShengUfs`**，第一阶段只做 **GOP 物理显存 + XNU 文字控制台（`-uketextconsole`）**。
- **启动链不同**：MTK LK 需要 boot v4 + **legacy LZ4** 压缩 + 自定义 Shim（见姊妹仓库 `uefi-opd2601`），不能使用通用 gzip `bootimg` 直接刷。

## 已完成（主机验证通过）

1. Format-2 `board.toml`、内嵌 `soc/mt6991` DTSI/配置/宏保护 power hook，DTS 通过 `dtc` 编译。
2. **78 个补丁**（框架 `arch` + SoC `platform-power-hook` + OS 序列 + 本仓库 9 个设备补丁）在真实 `xnu` commit `ac9718fb1af618d5ce8678d0dc6e8a58f252216f` 上逐条 `git apply --check` 全部干净通过（无 fuzz、无手改上游补丁）。其中补回了上游 `zzzz` 实际依赖的 sheng 原版 `zzyd-sheng-audio-addon-mount.patch`。
3. 桩库构建脚本与源码（`Opd2601Stubs.c`）+ 可选只读 UFSHCI 寄存器探测（`Opd2601UfsProbe.c`，零写寄存器、零 SCSI 命令，需启动参数 `opd2601-ufs-probe=1` 显式开启）。
4. 真机 FDT 采集与内存窗口自动计算工具（`scripts/apply-board-fdt.py`），自带 **fail-closed 占位内存**：未用真机 FDT 填充前，框架拒绝生成 ADT 和固件载荷。
5. 13 个 area 的 `porting.toml` 已通过框架 `porting-record.py check` 校验（`implemented` 仅代表对应阶段 1 源码已写并附主机证据，`planned` 表示阶段 1 未做，不虚标 `device-verified`）。
6. 姊妹固件仓库 `uefi-opd2601`：包含一键准备 UEFI 工作区的 `scripts/prepare-workspace.sh` 和端到端主机打包脚本 `scripts/build-all.sh`（`ENABLE_SECUREBOOT="0"`、256 MiB DXE Heap、328 MiB arena footprint、内嵌只读 FAT Payload）。固件侧 9/9 C 文件在真实 Mu/Silicium 头文件下通过 `-Werror` 语法检查，8 项 UEFI 单测全过。
7. CI：官方 `porting-record.yml`、`host-check.yml`（DTS + 4 项单元测试 + `porting-record.py check` + 框架 `defconfig`）和 `kernel-build.yml`（macOS 26 + Xcode 26.6 构建 arm64e 内核，仅上传文本日志，不分发苹果内核二进制）。

详细的已测/未测清单见 **[docs/host-validation.md](docs/host-validation.md)**。

## 未完成（需要真机推进）

- OPPO Pad 6 真机启动与控制台实测（需要先解锁 bootloader，并确认该机是否支持临时 boot）。
- SMP 多核（默认 `smp=1`）、UFS 存储/根卷、触摸、Wi-Fi、音频、电源管理。
- Immortalis-G925 GPU Metal 加速（现阶段不可行）；后续若需 GUI，只能研究 `GopFramebuffer` CPU 呈现驱动的 27.0.1 ABI 适配。

## 快速开始

```bash
# 1. 主机静态检查与单元测试（不需要真机）
python3 scripts/check-board-inputs.py
python3 tests/test_board_fdt.py -v
python3 /path/to/UniXNU/scripts/porting-record.py check --device "$PWD"

# 2. 只读采集真机信息（USB 调试连接后）
bash scripts/collect-device-info.sh evidence

# 3. 准备 UEFI 工作区（在姊妹仓库 uefi-opd2601 下执行）
# (cd ../uefi-opd2601 && scripts/prepare-workspace.sh --dir "$PWD/work/uefi")

# 4. 根据真机实时 FDT 写入并复核内存窗口（会同步 UEFI 三处 arena 文件）
python3 scripts/apply-board-fdt.py --fdt evidence/live-fdt.bin --stock-boot stock-boot.img \
  --uefi-dir /path/to/uefi-workspace --write
python3 scripts/apply-board-fdt.py --fdt evidence/live-fdt.bin --stock-boot stock-boot.img \
  --uefi-dir /path/to/uefi-workspace --check

# 5. 构建与打包（绝不刷机）：可用 uefi-opd2601/scripts/build-all.sh，或手动调用框架
#    框架 cmd_build 内部固定按 kernel -> package -> payload -> firmware 执行。
cd /path/to/UniXNU
./unixnu defconfig opd2601_bootstrap_defconfig -D /path/to/UniXNU-opd2601
./unixnu build -D /path/to/UniXNU-opd2601 \
  --uefi /path/to/uefi-workspace --edk2 /path/to/uefi-workspace/Mu_Basecore \
  --unique-chip-id <HEX> --kernelcache /path/to/kernelcache \
  kernel package payload firmware
```bash
# 1. 主机静态检查与单元测试
python3 scripts/check-board-inputs.py
python3 tests/test_board_fdt.py -v

# 2. 只读采集真机信息（USB 调试连接后）
bash scripts/collect-device-info.sh evidence

# 3. 计算并写入内存窗口（先 dry-run，再去掉最后一步的 --write 或加 --write）
python3 scripts/apply-board-fdt.py --fdt evidence/live-fdt.bin --stock-boot stock-boot.img   --uefi-dir ../uefi-workspace --write
```bash
# 1. 主机静态检查与单元测试（不需要真机）
python3 scripts/check-board-inputs.py
python3 tests/test_board_fdt.py -v
python3 /path/to/UniXNU/scripts/porting-record.py check --device "$PWD"

# 2. 只读采集真机信息（USB 调试连接后）
bash scripts/collect-device-info.sh evidence

# 3. 准备 UEFI 工作区（在姊妹仓库 uefi-opd2601 下执行）
# (cd ../uefi-opd2601 && scripts/prepare-workspace.sh --dir "$PWD/work/uefi")

# 4. 根据真机实时 FDT 写入并复核内存窗口（会同步 UEFI 三处 arena 文件）
python3 scripts/apply-board-fdt.py --fdt evidence/live-fdt.bin --stock-boot stock-boot.img \
  --uefi-dir /path/to/uefi-workspace --write
python3 scripts/apply-board-fdt.py --fdt evidence/live-fdt.bin --stock-boot stock-boot.img \
  --uefi-dir /path/to/uefi-workspace --check

# 5. 构建与打包（绝不刷机）：可用 uefi-opd2601/scripts/build-all.sh，或手动调用框架
#    框架 cmd_build 内部固定按 kernel -> package -> payload -> firmware 执行。
cd /path/to/UniXNU
./unixnu defconfig opd2601_bootstrap_defconfig -D /path/to/UniXNU-opd2601
./unixnu build -D /path/to/UniXNU-opd2601 \
  --uefi /path/to/uefi-workspace --edk2 /path/to/uefi-workspace/Mu_Basecore \
  --unique-chip-id <HEX> --kernelcache /path/to/kernelcache \
  kernel package payload firmware
```

详细步骤、编译方法和刷机红线见 **[docs/PORTING.zh-CN.md](docs/PORTING.zh-CN.md)**。

## 安全声明

- 不要把本工程用于写入 `lk`、`preloader`、`tee`、`vbmeta` 等关键分区。
- 不要将包含 Apple 版权内容的 IPSW、kernelcache、编译出的 XNU 内核二进制公开上传或分发。
- 移植过程中的一切硬件参数均来自 OPPO 官方开源 DTS 或联发科 UFS/GIC 官方规范；未知真机数值一律要求现场从 FDT 提取，不编造寄存器或内存地址。
