# UniXNU-opd2601 — OPPO Pad 6 的 UniXNU 移植工程

本仓库把 UniXNU（原支持小米 Pad 6S Pro `UniXNU-sheng`）移植到 **OPPO Pad 6（型号 OPD2601，联发科天玑 9500s / MT6991Z）**，采用官方 **Format-2（`schema_version = 2`）** 设备仓库规范，内嵌了 `soc/mt6991` 公共层，不需要额外拉取未发布的 SoC 仓库。

## 与小米 Pad 6S Pro 的核心差异

- **CPU 平台换了厂商**：SM8550（Adreno 740、DPU）→ MT6991Z（1× Cortex-X925 + 3× Cortex-X4 + 4× Cortex-A720，GICv3 `0x0c400000`，13 MHz 架构定时器，PSCI `smc`）。
- **GPU 完全不同**：OPPO Pad 6 的 **Arm Immortalis-G925 MC12** 没有现成 XNU Metal 驱动，因此本仓库**移除了 `Adreno740`、`NativeMetal`、`ShengUfs`**，第一阶段只做 **GOP 物理显存 + XNU 文字控制台（`-uketextconsole`）**。G925 的官方寄存器/SMMUv3/GPUEB 参数、为什么不能用 Adreno 驱动硬凑，以及基于 XNU CSF 驱动 + Mesa PanVK 的自研路线与只读采集工具，见 **[docs/GPU-G925.zh-CN.md](docs/GPU-G925.zh-CN.md)**。
- **启动链不同**：MTK LK 需要 boot v4 + **legacy LZ4** 压缩 + 自定义 Shim（见姊妹仓库 `uefi-opd2601`），不能使用通用 gzip `bootimg` 直接刷。

## 已完成（主机验证通过）

1. Format-2 `board.toml`、内嵌 `soc/mt6991` DTSI/配置/宏保护 power hook，DTS 通过 `dtc` 编译。
2. **78 个补丁**（框架 `arch` + SoC `platform-power-hook` + OS 序列 + 本仓库 9 个设备补丁）在真实 `xnu` commit `ac9718fb1af618d5ce8678d0dc6e8a58f252216f` 上逐条 `git apply --check` 全部干净通过（无 fuzz、无手改上游补丁）。其中补回了上游 `zzzz` 实际依赖的 sheng 原版 `zzyd-sheng-audio-addon-mount.patch`。
3. 桩库构建脚本与源码（`Opd2601Stubs.c`）+ 可选只读 UFSHCI 寄存器探测（`Opd2601UfsProbe.c`，零写寄存器、零 SCSI 命令，需启动参数 `opd2601-ufs-probe=1` 显式开启）。
4. 真机 FDT 采集与内存窗口自动计算工具（`scripts/apply-board-fdt.py`），自带 **fail-closed 占位内存**：未用真机 FDT 填充前，框架拒绝生成 ADT 和固件载荷。
5. 13 个 area 的 `porting.toml` 已通过框架 `porting-record.py check` 校验（`implemented` 仅代表对应阶段 1 源码已写并附主机证据，`planned` 表示阶段 1 未做，不虚标 `device-verified`）。
6. 姊妹固件仓库 `uefi-opd2601`：包含一键准备 UEFI 工作区的 `scripts/prepare-workspace.sh` 和端到端主机打包脚本 `scripts/build-all.sh`（`ENABLE_SECUREBOOT="0"`、256 MiB DXE Heap、328 MiB arena footprint、内嵌只读 FAT Payload）。固件侧 9/9 C 文件在真实 Mu/Silicium 头文件下通过 `-Werror` 语法检查，8 项 UEFI 单测全过。
7. **完整 EDK II 主机编译链接已通过**：在 Linux 上构建 BaseTools、补齐 `mipisyst`/`libspdm` 嵌套子模块后，用框架 `firmware.build` 实际跑通 `CLANGPDB` 全流程并链接出 **67,108,864 字节（64 MiB）** 的 `SILICIUM_UEFI.fd`（FV 头在偏移 `0x0`，`_FVH` 签名在 `0x28`）。注意这次测试用的是 `--skip-preflight` 和合成测试 FAT（默认 `FD_BASE=0xc0000000`），**不能用于刷机或启动**；仓库的固件 preflight 对当前 `memory@0 status="disabled"` 占位符会正确拒绝（exit 1）。
8. Linux `arm64e` 内核交叉编译支持：`patches/framework/linux-arm64e-build.patch`（让 `linux_env` 按 profile 使用 `arm64e-apple-ios27.0`、补齐 `__ARM_ARCH_8_2__..8_5__` 使 `OS_ATOMIC_USE_LLSC=0`、修复宿主 `libstdc++` 链接路径与 `libcc_kext` 架构、支持非 LTO snapshot reference）+ `patches/llvm/llvm-ptrauth-null-values.patch`（让上游 clang 支持第 4 个 `__ptrauth` 参数 `"authenticates-null-values"`，已验证在 `llvm` `58c46bae` 叠加官方补丁后 `git apply --check` 干净）+ `scripts/prepare-linux-framework.py`（幂等套用与工具准备）。
9. `scripts/stamp-fileset-cpusubtype.py`：把 fileset 内 `com.apple.kernel` 子头的 `cpusubtype` 对齐到外层，并提供 `--strict-loader` 完整复刻 DarwinBoot `3c757340` 的 `ParseKernelHeader`/`ParseKernel` 校验（`LC_UNIXTHREAD`、子/外层入口一致、段覆盖与权限子集）。8 项单测全过。
10. CI：官方 `porting-record.yml`、`host-check.yml`（含新增单测、fileset 校验和框架补丁幂等应用检查）、`kernel-build.yml`（macOS 26 + Xcode 26.6，含 fileset 修正/严格装载检查）和新增的 `linux-kernel-build.yml`（Ubuntu 24.04 从源码构建带第 4 参数 `__ptrauth` 语义的 clang，再编译 arm64e 内核与 prelink）。所有内核 CI 只上传脱敏文本日志和 SHA-256 manifest，**绝不上传 Apple 二进制**。

详细的已测/未测清单见 **[docs/host-validation.md](docs/host-validation.md)**。

## 未完成（需要真机推进）

- **ABI 正确、可用于启动链的 `kernel.macho` 与内嵌真实 `payload.img` 的 FD**：本地 Linux 交叉管线已端到端跑通（7 项归档 + 原生 `DEVELOPMENT` 链接 + prelink + `stamp-fileset-cpusubtype.py --apply --strict-loader` 校验全部通过，产出 95,207,424 字节的 `MH_FILESET`）；但本地冒烟临时把第 4 参数 `__ptrauth` 头文件降级为 3 参数，且 `mapping_complete=false`（官方 OS profile 默认 `--allow-missing`，下有 479 处未解析闭包引用；XnuPrelink 对所有产物固定写 `loadable=false`/`runtime_qualified=false`，需真机验证后再评估），因此本地冒烟内核**绝不能上机**。macOS 云端 `kernel-build.yml` 已在 run `52055182308` 用 Xcode 26.6 Apple clang（原生 4 参数 `__ptrauth`）产出 ABI 正确的 `kernel.macho`（95,813,632 字节，`cpusubtype` 天然一致，`--strict-loader` 零修改通过，SHA-256 `4a83f568…aa09`）；其 prelink 在官方 `--allow-missing` 下仍有 237 处未解析闭包引用、1088 个打桩函数（运行资格待真机验证），CI 只上传日志与哈希。Linux 侧云端 `linux-kernel-build.yml` 也已在 run `52058310492` 用源码编译的 4 参数 `__ptrauth` clang 跑通交叉构建与 prelink，并通过 `--apply --strict-loader`（自动修正子 `cpusubtype` 后 `changed=false`，大小 95,141,888 字节，SHA-256 `6cc5d636…f444c45`；`--allow-missing` 下 479 处未解析闭包引用）。
- OPPO Pad 6 真机启动与控制台实测（需要先解锁 bootloader，并确认该机是否支持临时 boot）。
- SMP 多核（默认 `smp=1`）、UFS 存储/根卷、触摸、Wi-Fi、音频、电源管理。
- Immortalis-G925 GPU Metal 加速（现阶段不可行）；后续若需 GUI，只能研究 `GopFramebuffer` CPU 呈现驱动的 27.0.1 ABI 适配。

## 快速开始

```bash
# 1. 主机静态检查与单元测试（不需要真机）
python3 scripts/check-board-inputs.py
python3 tests/test_board_fdt.py -v
python3 tests/test_fileset_stamp.py -v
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
