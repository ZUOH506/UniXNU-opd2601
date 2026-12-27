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

## 4.5 本轮新增的主机实测（真实命令与结果）

1. **完整 EDK II `CLANGPDB` 编译与链接（已通过，但产物不可刷机）**：
   - 准备：`uefi-opd2601/scripts/prepare-workspace.sh` 已在嵌套子模块列表中加入 `mipisyst` 和 `libspdm`（否则 `MdePkg.dec`/`SecurityPkg.dec` 的无条件 `[Includes]` 让 AutoGen 报 `error 000E`）；`tools/verify_mu_patches.py` 输出 `PASS`。
   - 在独立 UEFI 工作区构建 BaseTools，放入一个 64 MiB 的合成 FAT（内仅放一个测试说明文本 `README.TXT`）作为 `out/opd2601-payload.img`，并临时绕过 preflight（`--skip-preflight`），通过框架 `firmware.build` 执行 `build -p Platforms/OPPO/opd2601Pkg/opd2601.dsc -a AARCH64 -t CLANGPDB`。
   - 结果：**exit 0**，生成 `SILICIUM_UEFI.fd` 恰好 **67,108,864（`0x4000000`）字节**，FV 头位于偏移 `0x0`（`_FVH` 签名在 `0x28`，`FVMAIN_COMPACT`），仅一条上游库类声明 warning（`ArmPsciResetSystemLib.inf`）。
   - 反向验证 fail-closed：正常运行 `scripts/prepare-uefi-payload.py` 时，因仓库 `memory@0` 为 `status="disabled"` 而正确报错退出（exit 1）。因此上述临时 FD **不含真机内存布局、不含真 `kernel.macho`，不是可引导固件**。
2. **Linux arm64e 交叉工具链与 XNU 编译推进**：
   - 使用钉住 LLVM `58c46bae21181fb4240cf964461bea738d96d50e` + `llvm-xnu-builtin-type.patch` 构建的 Linux 交叉工具链（`cctools-port` `1030.6.3-ld64-956.6`、`mig`、`iig`、`lzfse`）。
   - 修复了框架 `5dc00d2` 在 Linux 下的几处问题并固化为 `patches/framework/linux-arm64e-build.patch`：
     - `linux_env` 原写死 `arm64-apple-ios17.0` 与 `-Wno-missing-designated-field-initializers` 等上游不存在的告警名；现按 profile 传 `arm64e-apple-ios27.0`、合法告警名，并补 `-D__ARM_ARCH_8_2__=1 .. -D__ARM_ARCH_8_5__=1`（否则 `libkern/os/atomic_private.h` 的 `OS_ATOMIC_USE_LLSC` 为 1，`sched_clutch.c` 报 `#error "Expecting CAS implementation of os_atomic_rmw_loop()"`）。
     - `xnu-host-cc` 带 `-nostdlib` 链接时找不到 `-lstdc++`；通过 `gcc -print-file-name=libstdc++.so` 自动补 `-L` 目录解决。
     - `prepare-xnu.py` 的 `libcc_kext.a` 原写死 `arm64`/iOS 17，现跟随目标架构与系统版本；`ipsw.py` 在 Linux 下用 Go 版 `ipsw fw aea` 处理 AEA（内核 cache 本身走 HTTP Range + `lzfse -decode`）。
   - 本地预编译 clang 不支持第 4 个 `__ptrauth` 参数，故本地冒烟仅在 `.cache/xnu-work` 与已安装到 `fakeroot`/`EXPORT_HDRS` 的头文件中把 `OS_PTRAUTH_SIGNED_PTR_AUTH_NULL` 临时退化为 3 参数（首次只改源码树未改 `fakeroot` 导致第 5 轮仍失败，同步全部副本后通过）。
     本地冒烟在补齐 `-mcpu=apple-a12+dit+bti`（只增加 `+dit/+bti`，保留默认 `+aes/+sha2/+fullfp16`）后编译通过全部 C/汇编源码与 `link.filelist`（1067 个对象）。**3 参数退化内核不具备真机 `cr_label` 空指针 PAC 语义，绝不用于真机启动。**
   - **本地第 11 轮端到端构建实测结果（2026-12-27，`./unixnu build kernel -j 2` exit 0）**：
     - 处理了 `startup.o` 未删导致 make 不重编、不重新生成 `startup.o.json` 的问题后，bootstrap 链接失败被框架按设计容忍；7 项归档全部构建成功（corecrypto 双归档各 `529 kernel C sources; 0 failures`，`ArmDTPlatform`/`ArmCpu` 通过 `-Werror` 和 `arm64e-apple-ios27.0` 审计，`libpthread` 3 个真实源文件，`libOpd2601Stubs.a`，非 LTO RELEASE 快照参考归档）。
     - 期间补齐两处真实链接问题并入库：`package/Opd2601Stubs.c` 增加空实现 `native_source_storage_start()`（`weak_import` 在静态 `ld64` 内核链接下仍要求解析）；`build-fileset-release-reference.py` 自动补桩正则加入 `opd2601_*`（否则快照参考链接缺 `_opd2601_ufs_probe_boot`）。
     - 原生 `DEVELOPMENT` 内核正式链接成功，`XnuPrelink` 通过 HTTP Range 从官方 `iPad17,1..4_27.0.1_24A446` IPSW 提取并 `lzfse` 解压 kernelcache（SHA-256 `38e6d9fa…fc1780a`），产出 `kernel.macho`（`MH_FILESET`，95,207,424 字节）。`stamp-fileset-cpusubtype.py` 将子入口 `cpusubtype` 从 `0x80000002` 修正为 `0xC0000002` 后，`--strict-loader` 严格校验通过（`strict_loader: true`，子/外层与 DarwinBoot 几何/权限/窗口规则全过）。
     - **不可上机边界**：除上述 3 参数头文件降级外，prelink 记录 `allow_missing=true`（闭包未解析引用 479 处、打桩函数 1923 个）、`mapping_complete=false`、`loadable=false`、`runtime_qualified=false`（后两者是 XnuPrelink `fileset_emit.py:740` 对所有产物写死的保守值，`runtime_qualified` 须经真机启动验证才会改变）。该产物仅证明 Linux 交叉编译→归档→正式链接→prelink→DarwinBoot 格式校验整条管线贯通，产物与 Apple kernelcache 均未提交或上传。
3. **ABI 正确的 LLVM 与 CI 构建链路**：
   - 新增 `patches/llvm/llvm-ptrauth-null-values.patch`（修改 `ParseDecl.cpp`、`SemaType.cpp`、`DiagnosticParseKinds.td`、`Attr.td`），已在真实 LLVM `58c46bae...` 源文件上验证：先 `git apply` `llvm-xnu-builtin-type.patch` 成功，再 `git apply --check` 本补丁成功。
   - `patches/xnu-prelink/reference-sections.patch` 修复 XnuPrelink `fileset_match.py` 中 `section_of` 返回 `'?'` 时 `.split(',')[1]` 越界问题（已在 `XnuPrelink` 钉住提交 `c645d76...` 上应用）。
   - `board.toml` 的 fileset reference 去掉 `--lto`（snapshot 模式同样产出 prelink 所需的 `mach.release.bcm2837.unstripped.noctf`，兼容 `setup-toolchain.py` 用 `--disable-lto-support` 编出的 `ld64`）。
   - 新增 `.github/workflows/linux-kernel-build.yml`（`ubuntu-24.04` 源码构建支持 4 参数 `__ptrauth` 的 clang 后构建 `kernel` + `prelink`），`macos` 的 `kernel-build.yml` 也补上 fileset 修正与严格校验。所有内核 CI 只上传脱敏文本日志与 SHA-256，不上传任何 Apple 二进制或 prelink 后内核。
4. **macOS Apple clang ABI 正确内核 + prelink 云端实测通过（run `52055182308`，2026-12-27）**：
   - 提交 `0383880` 在 `macos-26` + Xcode `26.6`（原生 4 参数 `__ptrauth` Apple clang）上执行 `./unixnu build kernel` 全流程 `exit 0`（7 项归档 + 原生链接 + prelink），耗时约 16 分钟。
   - 生成 `kernel.macho`：`MH_FILESET`（filetype 12），大小 **95,813,632** 字节，SHA-256 `4a83f568ac7b378bb8dbc549fed2664c56d160762c8fb3f74e622234ab93aa09`（CI 校验步骤两次运行 `stamp-fileset-cpusubtype.py`，Apple clang 产物的子/外层 `cpusubtype` 均为 `0xC0000002`，`changed=false` 无需改写，`--strict-loader` 全过）。
   - prelink 闭包统计：kext 可见目标命名 `1898/3046`；在官方 OS profile 默认 `--allow-missing` 下有 **237 处未解析闭包引用、1088 个打桩函数**，`mapping_complete=false`，`runtime qualification: pending`。
   - CI 仅上传脱敏文本日志与 `SHA256SUMS.txt`（artifact `opd2601-kernel-logs-52055182308`），`kernel.macho` 和 Apple 源码/构建树已在收尾步骤删除，**未上传任何 Apple 二进制**。

5. **Linux 交叉编译带第 4 参数 `__ptrauth` 的 clang 后构建 ABI 正确内核与 prelink 云端通过（run `52058310492`，2026-12-27）**：
   - 首轮 run `52052835651` 从源码编译钉住 LLVM `58c46bae...` 叠加 `llvm-xnu-builtin-type.patch` 与本仓 `llvm-ptrauth-null-values.patch` 成功，4 参数 `__ptrauth` 与 builtin-type 探针全部通过，LLVM 工具链缓存（约 55.7 MB）保存成功。其内核步骤因使用旧提交 `dd070b5`（不含 `+dit+bti` 等修复）未产出 `link.filelist`。
   - 第二轮 run `52058310492`（head `054688c`）通过 `restore-keys` 前缀回退命中首轮 LLVM 缓存（秒级跳过 LLVM 重编），随后用带第 4 参数 `__ptrauth` 语义的 clang 在 Ubuntu 24.04 完成 7 项归档、原生 `DEVELOPMENT` 链接与 prelink，全流程 `success`。
   - 产物 `kernel.macho`：`MH_FILESET`，大小 **95,141,888** 字节。上游 clang 把子头 `cpusubtype` 写为 `0x80000002`，`stamp-fileset-cpusubtype.py --apply` 将其修正为与外层一致的 `0xC0000002` 后，`--strict-loader` 复检 `changed=false` 通过。修正后 SHA-256 为 `6cc5d63679fc629f801e3f4449e9c9364067fb4267d553cd4d2923d75f444c45`。
   - prelink 闭包统计：`unresolved closure references: 479; stubbed functions: 1923`（官方 OS profile `--allow-missing`），`runtime qualification: pending`。同样只上传日志与 SHA-256，未上传二进制。

4. **DarwinBoot fileset 兼容性工具**：`scripts/stamp-fileset-cpusubtype.py` 与 `tests/test_fileset_stamp.py`（**8 项单测全过**）：
   - 修正上游 clang `MachObjectWriter` 把 arm64e 对象提升为 `0x80000002` 导致子头 `cpusubtype` 与外层不一致的问题（原子替换仅改 4 字节子头 `cpusubtype`）。
   - `--strict-loader` 完整对照 DarwinBoot `DarwinBoot.c`（`3c75734014cdab0acd9541e88057b7606ee7ae08`）第 148–287 行：检查 `LC_UNIXTHREAD`（cmdsize 288、flavor 6、count 68、入口可执行段内）、基址 4 KiB 对齐、窗口上界 `256 MiB - 2 MiB`、段不重叠、`LC_FILESET_ENTRY` 的 `entry_id >= 32` 及父段 VA 映射覆盖、`com.apple.kernel` 子/外层入口相等与子段权限/文件偏移被父段覆盖。

## 5. 尚未执行 / 未验证的事项（必须如实告知用户）

1. **真机可引导链仍未闭合**：ABI 正确的 prelinked `kernel.macho` 已在 macOS CI（Apple clang，237 处未解析闭包引用）与 Linux CI（4 参数 `__ptrauth` clang，479 处未解析闭包引用）双双通过 `strict-loader`（见上），但 prelink 闭包仍依赖官方 `--allow-missing` 打桩/未映射处理（对应 `_unixnu_fileset_unmapped`，被调用即失败），尚未经过真机启动验证；含真实 `payload.img` 且内存窗口来自真机 FDT 的可引导 FD 也尚未生成。云端 UEFI 工作流 `fd-host-build.yml` 已在 GitHub Actions run `52053889765` 中通过（同时验证 `memory@0` disabled 时 preflight exit 1 且含 `disabled` 字样；随后用合成 FAT 链接出 67,108,864 字节 FD，`0x28` 为 `_FVH`，SHA-256 `3d431794248841c2530c768d5c4fde9e320876f944cfc5686e7c010152ecbda6`，仅上传文本日志与哈希，未上传 FD）。上述 FD 内嵌合成测试 FAT，**不能刷机**。ABI 正确的云端 `kernel.macho` 仍需以 Linux/macOS Actions 实际完成日志为准。
2. **远端 CI 构建结果以 GitHub Actions 实际日志为准**：`kernel-build.yml` 依赖 GitHub Actions `macos` 运行器及 Apple 构建环境；`linux-kernel-build.yml` 需完整编译 LLVM 与 XNU（数十分钟量级），不预写未发生的结果。
3. **真机启动、显示刷新与内存交接**：未在 OPPO Pad 6 上启动 UEFI 或 XNU。特别是：
   - 命令模式 DSI 面板在 LK 不持续刷新的情况下，GOP 写入显存后屏幕是否实时更新未验证。
   - UEFI `MemoryInitPei` 运行时检查、DarwinBoot 从 `EfiConventionalMemory` 申请窗口是否成功、`dram-base/dram-size` 与实际分配位置在 XNU
     pmap 中的配合均未做真机验证。
4. **OPPO Pad 6 临时启动（`fastboot boot`）支持情况与解锁状态未知**。本工程只打包不刷机；严禁把测试镜像直接写入 `lk`/`preloader`/`tee`/`vbmeta`。
5. **串口与 pstore 边界**：UEFI 的 `RamoopsSerialPortLib` 只写内部 RAM 环形缓冲，不向物理 UART 或 pstore 地址写数据；SoC DTS 中的 `uart0` 节点
   仅作为描述存在，不意味着外部串口日志链路已调通。阶段 1 的主要可视化诊断依赖屏幕 GOP 文字控制台。
