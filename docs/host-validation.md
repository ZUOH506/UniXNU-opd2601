# 主机侧验证记录 — OPPO Pad 6（OPD2601 / MT6991Z）UniXNU 移植

本文档如实记录**在 Linux x86_64 沙箱中真实执行并看到通过的验证项**、使用的上游精确版本，以及**尚未执行**的验证。
这里没有一项属于“OPPO Pad 6 真机刷机或启动通过”。

## 1. 精确基线版本

| 依赖 | 固定版本 / 提交 |
| --- | --- |
| UniXNU Format-2 框架 | commit `5dc00d201496a1e7a72d1f5db23f041eb94ace1c`（同 `ci/framework-revision`） |
| OS profile | `ipados-27.0.1-24A446`（iPadOS 27.0.1，XNU `12377.121.6`，arm64e，4 KiB 页） |
| 真实 Apple XNU 源码（仅主机 `git apply` 测试） | commit `ac9718fb1af618d5ce8678d0dc6e8a58f252216f` |
| 固件基座 UEFI-Dali | `localhosts-A/UEFI-Dali` commit `58729eb922b608b3691fbc59c04b2f35e0de75d2` |
| Mu_Basecore（固件子模块 gitlink） | `3c9c7b2e211e62d2a954ad760a36fe05adc43aa3`（官方 `microsoft/mu_basecore`） |
| DarwinBoot（组件声明） | `components.toml` pin `3c75734014cdab0acd9541e88057b7606ee7ae08`（另核对源码确认窗口分配逻辑） |
| OPPO 官方内核 DTS 参考 | `oppo-source/android_kernel_modules_and_devicetree_oppo_mt6991` `mt6991.dts` / `mt6363.dtsi`（本地源码树核对） |

## 2. 框架与补丁层验证（通过）

1. **78 个 XNU 补丁干净应用**：
   - 解析后的总序列 = 框架 `arch` 序列 + SoC `soc/mt6991/patches/xnu/series` + `os`（`ipados-27.0.1-24A446`）序列 + 本设备仓库
     `patches/xnu-12377/series`（9 项），共 **78 个补丁**。
   - 在真实 `xnu` 源码 commit `ac9718fb1af618d5ce8678d0dc6e8a58f252216f` 上按顺序 `git apply` 全部干净通过（无 fuzz）。
   - 其中引入原版 `zzyd-sheng-audio-addon-mount.patch` 是为了满足 OS 序列 `zzzz-sheng-ipados27-bringup.patch` 的符号/上下文依赖，
     并不代表 MT6991 音频已移植。
2. **框架解析与 dry-run 计划**（在框架 `5dc00d2` 上运行）：
   - `./unixnu defconfig opd2601_bootstrap_defconfig -D <repo>`：成功。
   - `./unixnu status --json -D <repo>`：JSON 配置正常输出，无来源解析错误。
   - `kernel.archive_plan(ctx)`：解析出 **8 项** archive 任务（含 `component:ArmDTPlatform`、`component:ArmCpu`、
     `build-opd2601-stubs.py` 等）。
   - `patches.plan(...)`：解析出 **78 项**补丁计划。
3. **`porting.toml` 官方校验**：
   - `python3 scripts/porting-record.py check --device <repo>` 输出：`opd2601: 13 structured areas checked`。
   - 所有 `kind = "source"` 的本地 `evidence.reference` 均指向仓库内真实存在的文件；13 个 area 的 `paths` 覆盖所有非 Markdown
     仓库文件（满足 `check_changes` 归属要求）。
4. **SoC 与板级静态检查**：
   - `python3 scripts/check-board-inputs.py`：输出 `PASS: board.toml, SoC metadata, archive list and DTS checks passed`。
   - 官方 DTS 参数复核：`uart0` `0x16000000` size `0x1000` SPI `311`（GIC_SPI=0, level high=4 → `<0 311 4 0>`）、26 MHz 时钟、
     UFSHCI `0x16810000` size `0x2a00`、看门狗 `0x1c010000`、pinctrl `0x1002d000`（GPIO60 volume down）均在 OPPO `mt6991.dts` 中核实。
     注：MT6991 的 UART0 位于 `0x16000000`（此代 SoC 的官方地址），已在官方 `mt6991.dts:5467` 确认，非沿用其他 SoC 猜测值。
5. **桩库 / UFS 只读探针源码**：
   - `package/Opd2601Stubs.c` 与 `package/Opd2601UfsProbe.c` 使用交叉 `clang` `-Wall -Wextra -Werror -fsyntax-only` 检查通过。
   - UFS 探针代码静态审计：仅读寄存器（`volatile` 读 `CAP/VER/AHIT/IS/IE/HCS/HCE/BA/BAU`），**无任何 MMIO 写、无 SCSI/UIC 命令**，
     且只有启动参数 `opd2601-ufs-probe=1`（默认关闭）时才执行 `ml_io_map`。

## 3. 内存窗口与 ADT 生成链路验证（通过）

### 3.1 单元测试 `tests/test_board_fdt.py`

命令：`python3 tests/test_board_fdt.py -v` → **Ran 4 tests ... OK**（约 0.1 s，真实调用 `dtc`）。

- `test_arena_and_window_avoid_all_reservations`：多保留区 FDT 下 UEFI arena 与 XNU 窗口避开 splash、动态池、`mmctp`、initrd，且 arena 在 4 GiB 以下。
- `test_high_dram_bank_used_when_low_bank_crowded`：低内存被完全占满时 `find_uefi_arena` 明确抛 `RuntimeError` 而非越界放置。
- `test_placeholder_dts_is_disabled`：仓库内提交的 `dts/opd2601.dts` `memory@0` 保持 `status = "disabled"`（fail-closed）。
- `test_cli_write_check_and_uefi_sync_roundtrip`（本轮新增）：在**临时副本**中运行真实 CLI
  `--write` 和 `--check`（带 `--stock-boot` 与 `--uefi-dir`），验证写入后 DTS memory 非 disabled、`owned_memory_size` 合法且 UEFI 三文件同步一致。

### 3.2 端到端合成 FDT → DTS/board.toml → 固件 preflight → ADT 生成实测

在临时目录内执行以下真实组件（未污染仓库工作树）：

1. 用 `dtc` 编译合成 FDT：低 bank `0x80000000` 起 4 GiB、高 bank `0x180000000` 起 6 GiB，含 `/reserved-memory` 固定节点 `splash@9f000000`、
   `size + alignment + alloc-ranges` 动态池、`linux,initrd-start/end` 和 `atag,videolfb-*` 显存属性。
2. 运行 `apply-board-fdt.py --fdt live.dtb --write --uefi-dir <uefi_copy>`：成功（联合搜索选出的 UEFI arena 自动移到了 `0xb3800000` 以获得更大的
   XNU 连续窗口）。
3. 运行 `apply-board-fdt.py --fdt live.dtb --check --uefi-dir <uefi_copy>`：输出
   `CHECK PASS: board memory window, owned_memory_size and UEFI arena are consistent`。
   - 本轮在此测试中发现并修复了 `--check` 分支的真实 bug：`for bb, bs in collect_blocked(fdt)` 未按三元组 `(label, base, size)` 解包导致
     `ValueError: too many values to unpack`。修复后由上面的第 4 个单元测试锁定回归。
4. 运行 `uefi-opd2601/tools/sync_layout.py --root <uefi_copy> --fdt live.dtb --check`：
   输出 `FDT ARENA CHECK PASS: configured arena base=0xb3800000 ...`。
5. 运行固件 preflight `scripts/prepare-uefi-payload.py`（模拟 `cwd = ctx.tree` 和 64 MiB 合成 FAT `payload.img`）：成功复制
   `67108864` 字节到 `<uefi>/out/opd2601-payload.img`（同时验证过占位 disabled memory 下会拒绝构建）。
6. 调用框架 `devicetree.compile_hardware(ctx)` 与 `devicetree.generate(dtb, board, unique_chip_id=...)`：
   - `dtc` 成功编译 `dts/opd2601.dts` + `soc/mt6991/dts`（`hardware.dtb` 2613 字节）。
   - 成功生成 ADT（本例 13,568 字节），包含 `darwinboot-memory-size`（= `owned_memory_size`，上限 1 GiB）与 `dram-base`/`dram-size`。

### 3.3 与 DarwinBoot 真实分配逻辑核对（读源码验证）

下载并阅读了 `UniXNU/DarwinBoot` 仓库源码（`DarwinBoot.c`、`MemoryWindow.h`、`LoaderInputs.h`）确认交接模型：
- ADT `/chosen` 的 `darwinboot-memory-size` 是 DarwinBoot 申请的**窗口大小请求**（默认 `WINDOW_SIZE`），而非固定物理地址。
- 在没有 `darwinboot-memory-excluded` 表时（本板未设置该表），`DarwinBoot` 走 `AllocateWindow`：遍历 UEFI 内存映射中的
  **`EfiConventionalMemory`** 描述符，找能容纳 `WindowSize` 的连续物理区段并调用 `AllocatePages(AllocateAddress, EfiLoaderCode, ...)`。
- 因此本工程把 UEFI `"XNU RAM"` 作为 `AddMem` + `SYS_MEM` + `Conv` 放进 UEFI 可用内存池、`owned_memory_size` 默认封顶 1 GiB，
  与 DarwinBoot 的真实行为一致。`Display Reserved` 使用 `MEM_RES`/`Reserv` 不进入普通 `Conv` 堆，GOP `FrameBufferBase` 位于其中。

## 4. 姊妹固件仓库 `uefi-opd2601` 的主机验证（通过）

详见 `uefi-opd2601/docs/host-validation.md`，要点：

- `tools/check_overlay.py` 通过：7 个 overlay INF 的 `FILE_GUID` 唯一、`ENTRY_POINT`/`CONSTRUCTOR` 符号存在、FDF/DEC/DSC/DXE.inc 一致，
  新增 INF `[LibraryClasses]` 依赖静态审计（修复了 `DisplayDxe.inf` 和 `KeypadDeviceLib.inf` 漏声明 `Mt6991PlatformLib` 的真实链接隐患）。
- `tests/test_uefi_tools.py` **8 项单测全过**（含真实交叉汇编 `Opd2601Shim.S` 到精确 4096 字节、`lz4 -l`/`lz4 -d -c` 往返、boot v4 头字段、
  红线分区名拒绝与 FDT 冲突拒绝打包）。
- `tests/check_c_syntax.py`：全部 **9/9** 个 C 翻译单元在真实 Mu_Basecore / mu_plus / Silicium / MT6991 头文件下
  `clang --target=aarch64-none-elf -fshort-wchar -fsyntax-only -Wall -Wextra -Werror` 通过且 0 告警。
- 所有 4 个 `.S` 文件与上游 UEFI-Dali 原件逐字节一致；`opd2601.dsc` 的 PCD TokenSpaceGuid 与上游验证过的 `dali.dsc` 及 `.dec` 核对一致。
- UniXNU 框架 `cli.py` `cmd_build` 顺序经读源码确认为 `kernel → package → payload → firmware`（与参数书写顺序无关），因此
  `payload.img` 一定先于固件 preflight 生成。`firmware.py` 直接调用 `build` 所需的 `ENABLE_SECUREBOOT="0"` 已写入 `[firmware.defines]`。

## 5. 尚未执行 / 未验证的事项（必须如实告知用户）

1. **完整 EDK II 编译与链接**：未在本沙箱拉取完整多 GB 子模块并运行 `BaseTools` + `build -p Platforms/OPPO/opd2601Pkg/opd2601.dsc`
   生成 `SILICIUM_UEFI.fd`。`AutoGen` 生成、全部库实例链接、FV/LZMA 压缩仍待用户在 Linux 构建机上实测。
   - 若后续完整构建暴露单个模块的 C/汇编问题，应先修在 `uefi-opd2601` overlay 中并重跑 `check_overlay.py` 与 `check_c_syntax.py`。
2. **XNU arm64e 内核编译与 XnuPrelink**：未在本沙箱编译 XNU 内核。arm64e 带 PAC 的内核构建需要 Apple clang（macOS + Xcode，
   参考 `kernel-build.yml`）以及 iPadOS 27.0.1 原版 `kernelcache` 做 prelink（另需 `--unique-chip-id HEX` 或环境变量 `UNIXNU_UNIQUE_CHIP_ID`）。
   - 本仓库 CI 的 `kernel-build.yml` 依赖 GitHub Actions `macos` 运行器及 Apple 构建环境，本次未在远端 CI 执行。
3. **真机启动、显示刷新与内存交接**：未在 OPPO Pad 6 上启动 UEFI 或 XNU。特别是：
   - 命令模式 DSI 面板在 LK 不持续刷新的情况下，GOP 写入显存后屏幕是否实时更新未验证。
   - UEFI `MemoryInitPei` 运行时检查、DarwinBoot 从 `EfiConventionalMemory` 申请窗口是否成功、`dram-base/dram-size` 与实际分配位置在 XNU
     pmap 中的配合均未做真机验证。
4. **OPPO Pad 6 临时启动（`fastboot boot`）支持情况与解锁状态未知**。本工程只打包不刷机；严禁把测试镜像直接写入 `lk`/`preloader`/`tee`/`vbmeta`。
5. **串口与 pstore 边界**：UEFI 的 `RamoopsSerialPortLib` 只写内部 RAM 环形缓冲，不向物理 UART 或 pstore 地址写数据；SoC DTS 中的 `uart0` 节点
   仅作为描述存在，不意味着外部串口日志链路已调通。阶段 1 的主要可视化诊断依赖屏幕 GOP 文字控制台。
