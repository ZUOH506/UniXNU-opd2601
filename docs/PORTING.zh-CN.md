# OPPO Pad 6（OPD2601）UniXNU 移植与上机验证指南

> 本文是操作与安全边界说明。当前仓库完成的是**源码级移植 + 主机侧配置/设备树/补丁套用/打包预检验证**，尚未在 OPPO Pad 6 真机上刷入或启动验证。请不要跳过任何前置检查直接刷分区。

## 1. 为什么不是把 sheng 的配置直接改名

小米 Pad 6S Pro（代号 `sheng`）使用高通 SM8550、Adreno 740 GPU，UniXNU 原生显示依赖 `Adreno740`/`NativeMetal` 和高通 DPU 显示管线。

OPPO Pad 6（型号 **OPD2601**）的官方硬件参数完全不同：

| 部件 | OPPO Pad 6 参数 | 对 UniXNU 移植的影响 |
| --- | --- | --- |
| SoC | 联发科天玑 9500s（MT6991Z/SCZB 或 ECZB 家族，非天玑 9500 的 MT6993） | CPU/GIC/定时器/PSCI 走 MT6991 平台层 |
| CPU | 1× Cortex-X925 (3.73GHz) + 3× Cortex-X4 (3.3GHz) + 4× Cortex-A720 (2.4GHz) | 全大核架构，支持 arm64e / PAC；MPIDR Aff0 为 `0x0..0x700` |
| GPU | Arm Immortalis-G925 MC12 | **没有** UniXNU Metal 驱动，禁用 `Adreno740` / `NativeMetal` / `NativeMobileDisplay` |
| 屏幕 | 12.1 英寸 LCD，3000×2120，7:5，最高 144Hz | 首阶段走 UEFI GOP 直写显存 + XNU 文字控制台 |
| 内存 | 8 / 12 / 16 GB LPDDR5X | 必须从真机 FDT 提取可用内存窗口，不能硬编码 |
| 存储 | UFS 3.1（UFS HCI `0x16810000`），PMIC MT6363 + MT6379 充电 | 首阶段不挂 UFS 根卷；只提供显式开启的只读寄存器探测 |
| 电池/充电 | 10420mAh，67W SuperVOOC / UFCS | XNU 无充电驱动，禁止长期脱离电源测试，注意低电风险 |
| 基带/指纹 | 无蜂窝基带、无指纹 | 不影响 bring-up，网络/外设驱动均为后续工作 |

## 2. 启动链路

1. OPPO MTK `boot.img`（**boot v4** 头，内核载荷使用 **legacy LZ4** 压缩帧，magic `02 21 4c 18`）由 MTK LK 加载。
2. 自定义 `Opd2601Shim.S`（符合 ARM64 Linux `Image` 头规范，恰好 4096 字节后接 64 MiB UEFI FD 原始字节）把 UEFI FD 拷贝到经过 FDT 预检的 `FD_BASE`，恢复 LK 传入的 `x0`（FDT 地址）后跳转。
3. Mu-Silicium UEFI（MT6991 SEC/DXE）关闭 RGU 看门狗（最长间隔 31 秒），校验 FDT 与保留内存，选择 XNU RAM 窗口，通过纯 FDT 探测的 GOP 驱动输出文字菜单。
4. UEFI 内嵌只读 FAT 载荷卷（`PayloadDxe`）提供 `unixnu.toml`、`kernel.macho` 和 `kernel.macho.adt`。
5. `UniXNU` 菜单启动 `DarwinBoot`，加载打过补丁的 XNU arm64e 4K 页内核（`use_contiguous_hint=0`、`vmm-present=1`、`kernel-ctrr-to-be-enabled=0`），通过 `-uketextconsole` 和物理显存补丁在屏幕上显示内核日志。

## 3. 真机信息采集（只读）

1. 在 Windows/Linux/macOS 上安装 `adb`、`fastboot`、`dtc`、`lz4`、`mtools`。
2. 开启 USB 调试并连接 OPPO Pad 6，运行：
   ```bash
   bash scripts/collect-device-info.sh evidence
   ```
3. 确认 `evidence/getprop.txt` 中 `ro.product.model` 为 `OPD2601`。
   - 若脚本未能导出 `evidence/live-fdt.bin`（量产机 `adbd` 无 root），需要在已解锁且临时启动 root/bootloader 环境或使用 userdebug 环境下导出 `/sys/firmware/fdt`。**不要为了取 FDT 去刷未知镜像。**
4. 从与设备当前系统版本**完全一致**的官方 OTA 包中提取原厂 `boot.img`（只作为主机侧头格式与加载地址参考，不用于覆盖 `vbmeta`）。

## 4. 计算并写入安全内存窗口

`dts/opd2601.dts` 出厂时故意保持 `status = "disabled"`：在拿到真机 FDT 之前，框架无法生成 ADT，从机制上防止有人误把占位地址刷进真机。

先 dry-run 检查：

```bash
python3 scripts/apply-board-fdt.py \
  --fdt evidence/live-fdt.bin \
  --stock-boot stock-boot.img \
  --json layout.json
```

确认输出的 `UEFI arena` 和 `XNU window` 都在 DRAM bank 内、互不重叠且不落在保留区后，执行写入（同时同步 UEFI 工作区的配置、栈地址和头文件宏）：

```bash
# 先在另一个终端准备 UEFI 工作区（见 uefi-opd2601 README）
python3 scripts/apply-board-fdt.py \
  --fdt evidence/live-fdt.bin \
  --stock-boot stock-boot.img \
  --uefi-dir /path/to/uefi-workspace \
  --write
```

写入后可用 `--check` 或 CI 中的单元测试复核。

## 5. 编译内核与固件

### XNU 内核（Apple clang 或带第 4 参数补丁的 Linux clang）

内核源码 `os/base.h` 与 `IOCircularDataQueueImplementation.h` 使用 `__ptrauth(..., "authenticates-null-values")` 第 4 参数，**必须使用 Apple clang，或用 `patches/llvm/llvm-ptrauth-null-values.patch` 编译出的上游 clang**。不要在不支持该参数的 clang 上用 3 参数头文件退化产物上真机（`ucred.cr_label` 为空时 PAC 认证语义不一致）。建议直接使用仓库 `.github/workflows/kernel-build.yml`（`macos-26` + `Xcode_26.6`）或 `.github/workflows/linux-kernel-build.yml`（Ubuntu 24.04，自动套用 `scripts/prepare-linux-framework.py`、构建带第 4 参数支持的 clang、构建内核并自动执行 `stamp-fileset-cpusubtype.py --apply --strict-loader` 校验；只上传脱敏文本日志和 SHA-256，不上传任何含 Apple 版权代码的内核或 IPSW 文件）。

在 Linux 本地手动构建时：

```bash
git clone https://github.com/UniXNU/UniXNU.git
cd UniXNU && git checkout 5dc00d201496a1e7a72d1f5db23f041eb94ace1c
python3 /path/to/UniXNU-opd2601/scripts/prepare-linux-framework.py --framework "$PWD"
# 首次需要 root 构建交叉工具链（耗时约 1 小时；若启用 ccache 后续更快）
sudo env UNIXNU_TOOLCHAIN=/opt/unixnu-linux python3 scripts/linux/setup-toolchain.py \
  --package-manager none --llvm-config /usr/bin/llvm-config-18 -j 4 /opt/unixnu-linux
sudo install -m 755 /path/to/UniXNU-opd2601/scripts/linux/{ditto,sw_vers} /usr/local/bin/
sudo mv /usr/sbin/sysctl /usr/sbin/sysctl.procps  # 仅当 /usr/sbin/sysctl.procps 尚不存在时
sudo install -m 755 /path/to/UniXNU-opd2601/scripts/linux/sysctl /usr/sbin/sysctl
export UNIXNU_TOOLCHAIN=/opt/unixnu-linux
./unixnu defconfig opd2601_bootstrap_defconfig -D /path/to/UniXNU-opd2601
./unixnu build kernel -D /path/to/UniXNU-opd2601 -j 4
python3 /path/to/UniXNU-opd2601/scripts/stamp-fileset-cpusubtype.py \
  out/opd2601/*/kernel/kernel.macho --apply --strict-loader --json
```

若仍使用未打补丁的预编译 clang 做**纯本地管线冒烟**，需自行理解 3 参数退化仅用于测试构建脚本，产物严禁上机。

本地 macOS 构建：

```bash
git clone https://github.com/UniXNU/UniXNU.git
cd UniXNU && git checkout 5dc00d201496a1e7a72d1f5db23f041eb94ace1c
export UNIXNU_DEVICE=/path/to/UniXNU-opd2601
git apply "$UNIXNU_DEVICE/patches/framework/prepare-xnu-source.patch"
./unixnu defconfig opd2601_bootstrap_defconfig -D "$UNIXNU_DEVICE"
# 强烈建议设置 GITHUB_TOKEN，避免 GitHub API 未认证 60 次/小时限流
./unixnu fetch -D "$UNIXNU_DEVICE"
./unixnu build kernel -D "$UNIXNU_DEVICE"
```

### UEFI 固件与 LK 可引导 boot 镜像

进入 `uefi-opd2601` 仓库按其 README 执行：

1. `scripts/prepare-workspace.sh --dir <workspace>`：克隆钉住 commit `58729eb...` 的 UEFI-Dali（关闭 sparse-checkout），初始化精确 gitlink 子模块（含 `Mu_Basecore` 内嵌 `libfdt`、`mipisyst`、`libspdm`；后两者因 `.dec` 无条件 `[Includes]` 必须拉取），打入精确 6 个 `Resources/MuPatches` 并用 `verify_mu_patches.py` 核验，最后覆盖 `overlay/`。
   板级 `opd2601.dsc` 已配置 `ENABLE_SECUREBOOT = "0"`（因此**不需要 OpenSSL 子模块**）、256 MiB DXE Heap（arena 总 footprint 328 MiB）和 13 MHz `PcdTimerFreqOverwrite` 回退。仅做 EDK II 编译验证时可先准备完整工作区并构建 BaseTools，但不要在内核 `payload.img` 未就绪或 `memory@0` 仍为 disabled 时跳过 preflight 去制作刷机镜像。
2. 执行本仓库 `apply-board-fdt.py --fdt live.dtb --stock-boot boot.img --write --uefi-dir <workspace>` 并再跑一遍 `--check`（同步 `dts` `memory`、`board.toml` `dram_size`/`owned_memory_size`、UEFI `opd2601.toml`、`opd2601.dsc` 栈 PCD、`Mt6991PlatformLib.h` 宏，并验证不与 FDT 保留区冲突）。
3. 通过 UniXNU 框架构建 `./unixnu build -D <本仓库> --uefi <workspace> --edk2 <workspace>/Mu_Basecore --unique-chip-id <HEX> --kernelcache <原版内核cache> kernel package payload firmware`。
   已核对框架 `cli.py` `cmd_build`：内部固定按 **kernel → package → payload → firmware** 顺序执行，确保 `payload.img` 在固件 preflight（`scripts/prepare-uefi-payload.py`）运行前已生成并拷入固件内嵌 FAT。
   若已在外部编译好 `kernel.macho`，也可直接跑 `uefi-opd2601/scripts/build-all.sh --fdt live.dtb --stock-boot boot.img --unixnu <UniXNU路径> --kernel <kernel.macho路径> --unique-chip-id <HEX>` 一键完成第 2–4 步。
4. 打包工具 `uefi-opd2601/tools/pack_boot.py` 以**你自己的原厂 boot.img** 前 4096 字节为 boot header v4 模板（校验 `header_version=4`），对 `Shim + FD` 做 legacy LZ4（`lz4 -l -c`）并 `lz4 -d -c` 往返验证；`--target-partition` 仅接受 `boot`/`boot_a`/`boot_b`（并额外拒绝红线子串）。打包前还会用 `--fdt` 预检 UEFI arena 不与保留区重叠。

## 6. 上机测试铁律与已知坑

1. **绝不写 `lk`、`preloader`、`tee`、`scp`、`sspm`、`vbmeta` 分区。** MTK AVB 下改 `vbmeta` 会让 LK 显示 "the system has been destroyed"（红字警告图）或拒绝启动。
2. `fastboot boot` 在部分联发科机型被厂商裁剪（例如红米 K80 Ultra `dali` 就被移除）。先在 fastboot 下执行 `fastboot getvar all` 查询，并用**完全确认支持临时启动**的方法；不支持临时启动时，宁可停在源码分析，也不要直接 `fastboot flash boot`。
3. RGU 看门狗最长约 **31 秒**。UEFI SEC 已按 MT6589/MT6991 官方 `mtk_wdt` 契约（reload `+8 = 0x1971`，清 MODE bit0 并带 key `0x22000000`）关闭它。若内核随后 panic 或卡住，没有看门狗自动复位时需要手动按电源键重启。
4. 默认 `kernel_args` 里保留了 `smp=1`：先验证单核 XNU 进入文字控制台，再尝试去掉 `smp=1` 测多核（MT6991 是 4×A720 + 3×X4 + 1×X925 异构拓扑，PAC/PSCI IPI 需要实测）。
5. 不要把 OPPO Pad mini（OPD2515）经验里的 `offline-mobile-graphics-client=1` 加进来（`IOUserClient2022` 参数数量不匹配会崩）。本仓库根本没启用离线 GPU。
6. **可选只读 UFS 探测**：UFSHCI 基址 `0x16810000`（大小 `0x2a00`）来自 OPPO 官方 `mt6991.dts`（节点 `ufshci@16810000`）。如需确认该控制器在 XNU 下的寄存器状态，可临时在启动参数加 `opd2601-ufs-probe=1`（可在 `board.toml` 临时添加，用 `./unixnu build payload` 重打载荷）。该模块**零 MMIO 写、零 SCSI 命令**，但仅在 UFS 链路已由 LK 初始化且时钟正常时才有意义。
7. GPU Metal 加速在 Immortalis-G925 上目前不可行：苹果从未为 ARM Mali/Immortalis 发布 Metal 驱动，社区也没有可用的 XNU GPU 驱动。后续想进桌面，只能基于 `GopFramebuffer` 的 CPU 呈现路径（`NativeLegacyDisplay`）做 27.0.1 ABI 绑定适配（需要参考 `UniXNU-opd2515/scripts/build-opd2515-legacy-display-27.py` 和对应 ABI JSON 重新资格验证，不能直接照抄）。
