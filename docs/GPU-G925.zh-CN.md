# Immortalis-G925（OPPO Pad 6 / OPD2601）GPU 调用问题说明与路线图

本文回答一个常见问题：**为什么 OPPO Pad 6 的 UniXNU 移植现在调用不了 GPU，能不能像小米 Pad 6S 那样改几行配置就开起来？**

简短结论：**不能靠改配置解决。** 当前设备仓只实现了「XNU 内核早期启动 + GOP 物理显存文字控制台」链路，内核里没有、社区也尚未出现能驱动 Arm Immortalis-G925 的 XNU GPU 驱动。本文把已核实的硬件参数、不能照搬高通方案的原因、以及一条现实可执行的自研路线完整记录下来，并提供了可复现的只读信息采集和一致性校验工具。

> 安全前提：在 GPUEB 电源域、电压轨、SMMU 与缓存一致性全部实现之前，**不要对 `0x48000000` 做任何 MMIO 读写**。ARM64 在未上电的设备寄存器窗口执行 load/store 通常会触发 SError 外部中止（external abort），直接内核 panic。本文涉及的 DTSI 节点全部 `status = "disabled"` 且不带 `unixnu,adt-name`，不会进入 XNU ADT，也不会改变 `arm-io` 窗口。

---

## 1. 根因拆解：GPU 调用断在哪几层

在 iPadOS / XNU 上，应用调用 GPU（例如 `MTLCreateSystemDefaultDevice()`、QuartzCore、SpringBoard）需要下面一整条链同时成立。目前 OPD2601 这一链在每一环的状态如下：

| 层级 | 小米 Pad 6S（sheng）的实现 | OPD2601 当前状态 | 差距本质 |
| --- | --- | --- | --- |
| 硬件架构 | Qualcomm Adreno 740（PM4 命令包 + GMU 固件/HFI） | Arm Immortalis-G925 MC12（CSF 命令流前端 + GPU MCU/固件接口，Panfrost 架构 v13） | **指令集、提交协议、固件模型完全不同** |
| 内核态驱动 | `UniXNU/Adreno740`（静态链接进内核的 IOKit 驱动）+ `AdrenoPM4` + `AdrenoFirmware` | **不存在**。`board.toml` 只有 `ArmDTPlatform`/`ArmCpu`/`XnuPrelink`/`DarwinBoot` | 需要从零编写 XNU 内核态 CSF GPU 驱动 |
| DMA / MMU | `ArmSmmu4K`（框架组件为 **ARM SMMUv2**） | 独立 **`arm,smmu-v3`（`mtk,smmu-v700`）** `gpu_smmu@48600000` | SMMUv3 使用命令队列/事件队列/STE 上下文描述符，与 SMMUv2 寄存器模型不兼容 |
| 上电、时钟、电压 | `Sm8550Platform` GMU 电源投票 + `ShengGmuVotes` | 依赖 **`gpueb` 协处理器固件与邮箱 IPI**、`mfgpll` PLL、**双路电压 `dual-buck=1`（VGPU/VSTACK）** | 必须先跑通联发科 GPUEB 固件加载和 IPI 协议，不能直接写 Mali 寄存器 |
| 着色器编译与 Metal 前端 | `AdrenoMetal`（`NativeAdrenoMetal.bundle`）：AIR → metal2vulkan → SPIR-V → **Mesa Turnip（IR3）** → Adreno | Turnip 只能生成 Adreno 机器码，**无法生成 G925 指令**；但开源 **Mesa PanVK** 已支持 G925 | 需要移植/适配 PanVK 作为 Vulkan 后端，再桥接 Metal 前端 |
| 图形显示与运行时 | `GopFramebuffer`（iPadOS 27 `NativeMobileDisplay`/`NativeLegacyDisplay`）、IOSurface、持久 Data APFS 根卷/种子、trust cache 和 GPU addon 挂载 | 当前为 `-uketextconsole` 文字控制台；`[payload.runtime]` 未启用；无 Data 种子、无 IOSurface/IOMFB 驱动、无 Metal bundle | 没有显示服务器和根文件系统，即使 GPU 能算也无法呈现桌面 |

**绝对不要做的事**：不要为了「打开 GPU」把 `Adreno740`、`AdrenoMetal`、`NativeMetal` 或 `ArmSmmu4K` 加进 `board.toml` 的 `components.include`。它们的 `compatible`/探针条件不匹配 G925，即使强行走 prelink 链接，也会因高通固件文件缺失、错误的寄存器偏移或错误的 SMMU 操作而失败或 panic。`scripts/check-gpu-hardware.py` 已经把这一禁区做成了自动化检查。

---

## 2. 已从官方 DTS 核实的 MT6991 GPU 硬件事实

以下来自 OPPO 官方内核 DTS（`mt6991.dts`，commit `ee089cfc417fe13070b7038db9b93353b261471b`），并已写入 `soc/mt6991/dts/mt6991.dtsi`（默认禁用、不导出 ADT）：

| 子系统 | 官方节点名 | MMIO 地址与大小 | 中断（GIC SPI，电平高触发 type=4） | 关键属性 |
| --- | --- | --- | --- | --- |
| Mali GPU 本体 | `mali@48000000` | `0x48000000` / `0x480000` | 顺序为：`JOB=606`、`MMU=605`、`GPU=604`、`EVENT=607`、`PWR=608`、`GPUEB_MBOX1=612` | `compatible = "mediatek,mali", "arm,mali-valhall"`；`system-coherency = <0>`（**非一致性，必须手动做缓存同步**）；`l2-hash-values = <0xb 0xe 0x0>` |
| GPU SMMU | `iommu@48600000` | `0x48600000`/`0x1e0000` 和 `0x487e0000`/`0x10000` | `combined=616` | `compatible = "arm,smmu-v3", "mtk,smmu-v700", "mediatek,mt6991-gpu-smmu"`；`dma-coherent`；`#iommu-cells = <1>` |
| GPUPMDA（电源/DMA 控制） | `gpupdma@48540000` | `0x48540000`/`0x2000`、`0x4b800704`/`0x4`、`0x13f840`/`0x28` | 无独立中断项 | `ringbuf-page-order = <3>`、`config-mode = <1>` |
| GPUEB 协处理器 | `gpueb@4b000000` | 首段 `0x4b000000`/`0xa0000`，另有邮箱/GPR/配置等共 12 段（见 DTSI） | `mbox0=608`（**见下方 IRQ 重叠警告**） | 邮箱槽大小 4 字节、mailbox0 共 160 槽；`gpueb-mem-table`：`MEM_ID_GPUFREQ`（`0x4000`）、`MEM_ID_LOG`（`0x180000`） |
| MFG PLL 时钟控制 | `syscon@4b810000` 等 | `0x4b810000`/`0x400`（主 PLL）、`0x4b810400`/`0x400`（sc0）、`0x4b810800`/`0x1000`（sc1） | — | 官方 compatible 为 `mediatek,mt6991-mfgpll_*_pll_ctrl` |

### 其他重要细节与「待真机确认」项

1. **SPI 608 重叠（厂商 DTS 遗留疑点）**：官方 `mt6991.dts` 把 SPI 608 同时写进了 Mali 的 `PWR` 中断项和 `gpueb` 的 `mbox0` 中断。这可能是不同封装层级的复用说明，也可能是厂商配置重叠。**未来写驱动时绝不能两个驱动同时盲抢 SPI 608**，必须对照真机 live FDT 和联发科 `mali_kbase` / `gpueb` 驱动的实际 IRQ 申请方式核实。
2. **GPUEB 邮箱 IPI 命令集**：官方 `send-name-table` 包含 `IPI_ID_FAST_DVFS_EVENT`、`IPI_ID_GPUFREQ`、`IPI_ID_SLEEP`、`IPI_ID_TIMER`、`IPI_ID_FHCTL`、`IPI_ID_CCF`、`IPI_ID_GPUMPU`、`IPI_ID_FAST_DVFS` 等。这说明频率/电压切换大量通过 GPUEB 固件完成，而不是 CPU 直接拧 PLL。
3. **双路电压与 OPP**：`gpufreq_wrapper` 指定 `dual-buck = <1>`（VGPU 与 VSTACK 分离）。SoC 级 `gpu_mali_opp` 最高 OPP 为 `1508000000` Hz @ `850000` uV（1.508 GHz / 0.85 V），往下有多档 26 MHz 步进频率。**电压对应的具体 PMIC 通道或外置 buck（例如其他平台 DTS 中出现的 `ext_buck_vgpu`）属于项目级配置，必须从你自己的 OPD2601 live FDT 里读取确认，绝不能照搬通用 `k62v1` BSP 的地址（如 `@55`）。**
4. **SMMU SID**：官方 `protected-memory-allocator` 下写明普通 GPU 流量 SID=1、受保护内存（protected memory）SID=2，并带有 `mtk,smmu-dma-mode = "disable"` 子属性。
5. **GPU 设备 ID（GPU_ID）与 CSF 固件**：同代 G925 MC12 在其他联发科平台公开资料中报告的设备 ID 为 `0xd8300015`（供参考），**OPD2601 的真实 `GPU_ID` / CSF MCU 固件文件名必须在确认安全上电流程后于真机读取/核实**，本文不把它当作已验证常量。
6. **GPUEB `mbox0_init` 是 dummy 占位地址（不可读写）**：`gpueb@4b000000` 的 `reg[6]` 为 `0x4b170008`/`0x4`，`reg-names` 为 `mbox0_init`，官方 `mt6991.dts` 明确注释 `/* arbitrary addr to avoid error msg */`，只是喂给 Linux `mtk_mbox_probe` 的占位参数。驱动按 `reg-names` 建映射时必须把它标记为 dummy 并跳过 MMIO。真实的邮箱读写槽位在 `mbox0_base`/`set`/`clr`/`send`/`recv` 五段。
7. **SMMUv3 关闭了硬件中断（`interrupt-disable = <1>`）**：`iommu@48600000` 带有该属性。这意味着 GPU SMMU 故障不能依赖 SPI 616 中断回调，驱动必须配置带超时的故障同步/状态轮询；同时官方 `mtk,mpam-cfg = <1 5 0>, <2 5 0>` 为 SID 1/2 配了 MPAM `partid=5, pmg=0`，而 PMA 子节点写明了 `mtk,smmu-dma-mode = "disable"` 与 `disable-init-gpu-iommu = <0>`（Android PMA 初始化会提前动 GPU IOMMU，XNU 里必须自己掌握初始化顺序，不能照搬 Android PMA 时序）。
8. **OPP 表含重复档位**：`gpu_mali_opp` 共有 48 个 `opp` 子节点，其中 `opp45`/`opp46`/`opp47` 三档的 `opp-hz` 全部是 `338000000` Hz、`opp-microvolt` 全部为 `500000` uV。做频率→索引/电压映射时必须按频率去重或处理多表索引，规划器会自动列出重复项并检查电压随频率单调不降（`monotonic_ok`）。
9. **公开 DTS 未指明 VGPU/VSTACK 具体对应哪几路 `mt6316` 外置 buck**：`mt6991.dts` 列出了 `mt6316@6`（`6_vbuck1`、`6_vbuck3`）、`mt6316@7`（`7_vbuck1`）、`mt6316@8`（`8_vbuck1`、`8_vbuck3`）、`mt6316@15`（`15_vbuck1`、`15_vbuck3`）等候选外置降压器，均支持 `400000..1275000` uV、默认 `regulator-always-on`，覆盖 OPP 的 `500000..850000` uV 窗口；但公开 DTS 没有把哪一路标为 VGPU、哪一路标为 VSTACK。**因此绝不能在代码里猜写 `6_vbuck1` 之类映射**：必须结合真机 `/sys/kernel/debug/regulator/regulator_summary`（看 Android 下 GPU 运行时的实际供电关系）与原理图/board 证据确认，再显式喂给工具。
10. **GPUEB 收发 IPI 表结构不同且邮箱非一致性**：`send-table` 每行 3 个 cell（`<id, mbox, send_size>`），`recv-table` 每行 5 个 cell（`<id, mbox, recv_size, recv_opt, cb_ctx_opt>`），行数必须与 `send-name-table`/`recv-name-table` 字符串数量严格一致；`ts-mbox` 必须小于 `mbox-count`。GPUEB 共享内存表为 `MEM_ID_GPUFREQ`（16 KiB）和 `MEM_ID_LOG`（1.5 MiB）。Mali `system-coherency = <0>` 决定 IPI 载荷/共享描述符写入前必须 cache clean，读取前必须 cache invalidate。

---

## 3. 现实可行的技术路线：XNU 驱动 + PanVK CSF，而不是硬塞 Turnip

好消息是，Arm 这边的开源生态比两年前成熟得多：

- **Mesa PanVK**（Panfrost 的 Vulkan 实现）从 **Mesa 25.1** 起正式支持 G925 / G720（架构 v13/v12）。上游文档见 <https://docs.mesa3d.org/drivers/panfrost.html>。
- 上游 PanVK 通常通过 Linux **`panthor`** DRM 内核接口通信；而在联发科原厂 Android 上，内核跑的是 ARM/联发科的闭源 **`mali_kbase`** 驱动（暴露 `/dev/mali0`，走 **kbase CSF UAPI**，如 UAPI 1.30），没有 DRM render node。
- 针对这一点，社区已经做出了开源的 **PanVK `kbase` 后端**：
  - <https://github.com/Alhkxsj/mesa> —— 公开 Mesa fork，带 `mali_kbase` CSF 后端（`/dev/mali0`），面向 Mali-G925 / G720。
  - <https://github.com/JimVulkan/mali-panvk> —— PanVK 移植仓库（`MrClone22/PanVK-Mali` 的 MT6991 工作即基于其 kbase CSF 后端加联发科修正）。
  - <https://github.com/MrClone22/PanVK-Mali> —— 专门记录 **MT6991 + Mali-G925 Immortalis MC12** 在 `kbase` CSF 上跑 Mesa PanVK 的进度与测试（截至其 README，源码补丁尚未全部公开，但其中已公开的进度、测试方法和工具链极具参考价值）。

### 两条内核接口路线对比

要在 XNU 里对接上面的 PanVK，内核驱动有两个可选的用户态接口（UAPI）目标：

| 方案 | 内核侧工作 | 用户态（PanVK）侧工作 | 评价 |
| --- | --- | --- | --- |
| **路线 A：XNU 实现 `kbase` CSF UAPI 兼容层** | IOKit 驱动实现 `kbase` 的上下文创建/版本握手、内存区域 `MEM_ALLOC`/`MEM_MAP`/`MEM_IMPORT`/`MEM_FREE`、CSF 队列创建与环形缓冲/doorbell 映射、同步对象与事件读取 | 移植 `Alhkxsj/mesa` 或 `JimVulkan/mali-panvk` 的 **kbase 后端**到 Darwin（类似 UniXNU `build-turnip-darwin.py` 把 Turnip 移植到 iOS 的思路） | **更贴近联发科真机现有内核驱动行为**，方便对照真机 trace 排错；但 `kbase` ioctl ABI 版本多、状态机细节繁杂 |
| **路线 B：XNU 移植 Linux `panthor` UAPI** | IOKit 驱动实现 Panthor 的 GEM/VM 上下文、BO mmap、group/queue ioctl、syncobj 时间线语义，需在内核内模拟一套 Linux DRM/shmem/dma-buf 基础设施 | 直接对接上游 Mesa PanVK（panthor 后端） | 上游 UAPI 干净且有文档；但在 XNU 里复刻 DRM GEM/dma-buf/syncobj 语义的工作量非常大 |

**综合建议：优先评估路线 A（kbase CSF UAPI 子集）**，因为硬件真机运行的是同一套 `kbase` 协议，社区已有专门给 G925/MT6991 适配过的 PanVK 客户端代码可对照。

### 即使路线 A 成立，Metal 桌面还需要补齐什么

1. **内核驱动（`ImmortalisG925`）**：IOKit `IOService` + 匹配 ADT 节点（届时才给 DTSI 的 `gpu` 节点加 `unixnu,adt-name`，并保证 `arm-io` 地址窗口合法）。内部包含：GPUEB 上电/下电与 DVFS 状态机、非一致性 DMA 的缓存维护（clean/invalidate）、Mali GPU MMU 页表映射、SMMUv3 上下文配置（或确认硬件直通/绕过路径）、CSF ring/doorbell/fault 中断处理、超时恢复与 fence 重置。
2. **Vulkan 运行时移植**：把支持 G925 的 PanVK 编译为 Darwin arm64 dylib（需要 meson/ninja/mesa_clc 交叉构建链；iOS 沙箱内还要处理可执行内存与 JIT/预编译着色器缓存策略）。UniXNU 的 `scripts/build-turnip-darwin.py` 和 `docs/porting/gpu.md` 提供了 Mesa 在 XNU/iOS 上移植的现成工程模板。
3. **Metal 前端桥接**：UniXNU 的 `AdrenoMetal` 前端负责把 Apple AIR 经 metal2vulkan 变成 Vulkan 调用，再把命令提交给 `NativeOfflineAccelerator` 协议对应的内核后端。要做 Metal，就需要写一个平行于 `AdrenoMetal` 的前端（例如暂称 `G925Metal`），让 AIR→SPIR-V 后的 Vulkan 设备实例由 **PanVK** 而不是 Turnip 创建。也可以先把 Vulkan 打通做计算/渲染验证，再攻 Metal 前端。
4. **显示与根文件系统**：
   - 接入 `GopFramebuffer`（`ipados-27.0.1-24A446` 已在其 `os_abi` 列表中）并通过 `scripts/build-gop-legacy-display-27.py` 之类流程在 macOS 上做 ABI 限定，拿到 XNU 下的 MobileFramebuffer/IOSurface 呈现能力。
   - 配置 `board.toml [payload.runtime]`（参考 `UniXNU-sheng` 的 `build-boot-runtime.py`），在 macOS 上首次用 `--init-data` 生成持久 Data APFS 种子，编译时绑定 `CONFIG_XNU_OWNER_DATA_VOLUME_UUID`。
   - 生成并携带匹配的 trust cache 与 GPU addon（框架 `runtime.py` 已支持自动生成/传递 `--gpu-addon` 和 `--owner-trust-cache`，并在 ADT `/chosen/memory-map` 写入 `GpuAddon` 和 `TrustCache` 映射；内核侧需开启对应的 addon 挂载/Metal 加载启动参数）。
   - 整个过程的 **XNU arm64e 内核编译和插件链接都需要 macOS + Xcode（Apple clang）**，且 Metal/驱动在真机上的每一步都必须实测。

---

## 4. 现在仓库里已经落地了什么（本次更改）

1. **SoC DTSI 参考节点**（`soc/mt6991/dts/mt6991.dtsi`）：写入 `gpu@48000000`、`iommu@48600000`、`gpupdma@48540000`、`gpueb@4b000000` 四个节点，参数与官方一致，全部 `status = "disabled"` 且无 `unixnu,adt-name`。经框架 `devicetree.generate` 实测，生成的 ADT 中 `arm-io` 子节点列表和地址范围**与改动前完全一致**。
2. **离线一致性检查器**：`scripts/check-gpu-hardware.py`
   - 编译 DTSI 并逐项核对上述 4 个节点的 `compatible`、`reg`、`interrupts`、`interrupt-names`、`system-coherency`/`#iommu-cells`。
   - 强制这 4 个节点保持 `disabled` 且没有 `unixnu,adt-name`。
   - 强制 `board.toml` 不含 `Adreno740`/`AdrenoMetal`/`NativeMetal`/`ArmSmmu4K`，且保留 `-uketextconsole`。
   - 可选 `--live-fdt FILE`（加 `--strict-live` 则不一致时报错）把你的真机 FDT 与官方参考比对。
3. **纯 Python FDT 查看器**：`scripts/inspect-gpu-fdt.py`（不依赖 `dtc`、不碰设备 MMIO），解析 `/sys/firmware/fdt` 中的 Mali/SMMU/GPUEB/GPUPMDA/PLL 节点（含 OPP 频率列表，如果 FDT 里带的话），输出文本和 JSON。
4. **只读采集扩展**：`scripts/collect-device-info.sh` 现在额外把 GPU 信息写到输出目录的 `gpu/` 子目录：
   - `fdt-gpu-summary.json` / `.txt`：真机 FDT 的 GPU 节点及与官方参考的差异；
   - `getprop-gpu.txt`、`proc-modules.txt`：GPU/Vulkan/OpenGL 属性和内核模块列表；
   - `kbase-parameters.txt`（以及 `su` 可用时的 `-root.txt`）：`/sys/module/mali_kbase/parameters/*` 只读参数；
   - `devfreq.txt`、`platform-gpu.txt`：GPU 频率 governor/当前频率和平台设备 `runtime_status`；
   - `vendor-blob-paths.txt`：`/vendor/lib64/hw` 里的 Vulkan 驱动文件名与 `/vendor/firmware` 下疑似 GPU 固件文件名（**只记录文件名，不自动拉取、不写入仓库**）。
5. **自动化测试**：`tests/test_gpu_hardware.py`（6 项测试）+ 新增 `tests/test_gpu_bringup.py`（10 项测试），均已接入 `host-check.yml`；`.gitignore` 忽略 `evidence/`、`*.so`、`*.ko`，防止误传私有固件或驱动二进制。
6. **完整拓扑提取与上电依赖规划器（新增，离线只读）**：`scripts/plan-gpu-bringup.py`
   - 解析完整 live FDT 的 phandle 引用、父子 `#address-cells/#size-cells` 下的 `reg`、中断父节点 cell 宽度（兼容 3/4 cell），提取 OPP（去重、重复项、单调性检查）、GPUEB 收发 IPI 表与名称一致性、dummy `mbox0_init` 标注、共享内存表、GHPM/GPUPMDA 寄存器名、PMA 与 SMMUv3 SID/MPAM/`interrupt-disable`、全树共享 SPI 冲突和 `mt6316` 候选 buck。
   - 输出带 `depends_on` 的 8 步上电顺序（采证据 → 确认 VGPU/VSTACK 电压轨 → 电源与 GHPM → GPUEB 固件/邮箱 IPI 同步 → SMMUv3 STE/队列 → CSF 固件与首次受限 GPU_ID 读取 → CSF 队列与内存映射 → 用户态 PanVK/Metal 桥接）和明确的 `blockers` 列表。始终固定输出 `hardware_safe_to_enable_now: false`、`mmio_execution_performed: false`，只做离线规划，绝不发硬件命令。
   - 支持 `--vbuck-map <json>` 交叉核验用户确认的电压轨：检查调节器在 FDT 中确实存在、电压落在该调节器 min/max 与 OPP 电压窗口内，且 VGPU 与 VSTACK 不能映射到同一个物理 buck。
7. **主机可验证的安全上电状态机模型（新增，不碰真实 MMIO）**：`scripts/gpu_bringup_model.py`
   - 线性状态 `UNINITIALIZED → TOPOLOGY_VERIFIED → RAILS_READY → GHPM_POWERED → GPUEB_BOOTED → SMMU3_READY → CSF_FIRMWARE_READY → GPU_IDENTIFIED`（外加粘滞终态 `FAULT_LOCKED`）。
   - 强制执行：live FDT sha256 与板型校验、电压轨来源证明（`confirmed_from` 只能是 `live-regulator-summary`/`live-fdt`/`board-schematic`）与双路独立性、**在所有上电+GPUEB 启动 ACK+SMMUv3 挂载完成前零 Mali 寄存器访问**、非一致性 IPI 的 cache clean/invalidate 顺序、SPI 608 单一中断归属（`gpueb` 持有中断时 Mali PWR 必须轮询/走通知；`mali` 持有中断时 GPUEB 轮询）、SMMU `interrupt-disable` 时启用故障轮询。
   - 任何乱序调用、IPI 超长、GPUEB 启动 ACK 超时或中断双申请都会立即进入 `FAULT_LOCKED`，并按里程碑逆序回滚（含 GPUEB 邮箱/复位清理 → GHPM 下电 → 电压轨关闭）。该模型是对接未来 XNU IOKit 驱动的契约测试，**不是已完成的真机驱动**。
8. **只读采集增强**：`scripts/collect-device-info.sh` 在 `gpu/` 下额外生成 `gpu-bringup-plan.json`/`.txt`、`proc-interrupts.txt`（核实 SPI 608/616 在 Android 下的真实归属）、`regulator-summary.txt`（定位 VGPU/VSTACK 实际物理 buck）、`clk-summary.txt`/`clk-summary-gpu.txt`（MFGPLL 频率）和 `dmesg-gpu.txt`（Android GPUEB/Mali 启动日志，含实际固件名与上电顺序）。全部通过 `cat`/`dmesg`/`grep` 只读读取。

---

## 5. 你可以怎么配合推进（给真机持有者）

如果你手上有 OPPO Pad 6（OPD2601）并能用 USB 连电脑（不需要刷机）：

```bash
# 1. 只读采集（默认写入当前目录下的 opd2601-evidence-<时间戳>/，已被 .gitignore 忽略）
bash scripts/collect-device-info.sh

# 2. 查看真机 GPU 参数与官方参考是否一致
cat opd2601-evidence-*/gpu/fdt-gpu-summary.txt

# 3. 查看自动生成的离线 GPU 上电规划与阻塞项（纯离线，不会给设备发任何命令）
cat opd2601-evidence-*/gpu/gpu-bringup-plan.txt

# 4. 运行离线硬件检查（不连真机也能跑）
python3 scripts/check-gpu-hardware.py
python3 tests/test_gpu_bringup.py -v
```

如果你愿意分享采集结果来帮助写驱动，**只需要贴出以下文本/JSON 文件的内容**（不含个人数据、内存转储或二进制固件）：
- `gpu/gpu-bringup-plan.json`（或 `.txt`）和 `gpu/fdt-gpu-summary.json`
- `gpu/regulator-summary.txt`（用来确认 VGPU/VSTACK 对应哪两路物理 buck）
- `gpu/proc-interrupts.txt`、`gpu/clk-summary-gpu.txt`、`gpu/dmesg-gpu.txt`
- `gpu/platform-gpu.txt`、`gpu/devfreq.txt`
- `gpu/getprop-gpu.txt` 和 `gpu/vendor-blob-paths.txt`

下一步最有价值的两件事：
1. 确认阶段 1（`-uketextconsole`）在真机上先能点亮文字控制台；
2. 拿到 `gpueb` 节点在你**具体 ColorOS 版本 live FDT** 中的完整内存/中断/固件预留属性，以及 `/vendor` 中 GPUEB 固件和 `kbase` 模块的确切版本，再开始写 GPUEB 邮箱的最小安全上电原型（这一步仍然需要真机调试环境，不能靠盲猜寄存器完成）。
