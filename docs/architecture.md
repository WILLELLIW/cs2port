# cs2port 架构说明

`cs2port` 采用类编译器管线，把 Source 1（CS:GO / CS:S）地图迁移拆分为可检查、可缓存、可回归的独立阶段，避免黑盒脚本出错后无法定位。

## 整体数据流

```mermaid
flowchart LR
    In["Source 1 输入 (.bsp / .vmf)"] --> Ingest["Frontend 解析 (frontends/)"]
    Ingest --> IR["Canonical Map IR (ir/models.py, JSON)"]
    IR --> Pass1["AssetResolvePass (CS2 VPK 索引 + YAML + Tier 3 S1 库)"]
    Pass1 --> Pass2["EntityAuditPass / LightingAssetAuditPass / SurfAuditPass"]
    Pass2 --> Report["诊断报告 (map_ir.json + report.html)"]
    Pass2 --> Assets["资产转换 (emitters/materials, models, sounds, s1_vpk_extract)"]
    Assets --> OptionalAI["可选插件 (plugins/onnx_pbr, VScript LLM)"]
    Pass2 --> VmfRewrite["VMF 清洗与回写 (passes/vmf_rewrite.py)"]
    VmfRewrite["VMF 清洗与 3D 天空盒拆分 (vmf_rewrite, skybox3d)"] --> S1Import["Valve source1import.exe -> .vmap"]
    S1Import --> VmapPatch["KV2 补丁 (vmap_patch, ze_bridge, vscript_ts)"]
    VmapPatch --> Compile["Valve resourcecompiler.exe (-world -phys -vis -bakelighting) -> .vpk"]
    Compile --> Launch["cs2port launch (直启 CS2 加载 Addon)"]
```

## 环境三级降级模型

`src/cs2port/env/probe.py` 自动检测 Steam 库目录与可用工具，把运行能力分为三级：

| 分级 | 本机依赖 | 可执行能力 |
| :--- | :--- | :--- |
| **Tier 1（离线）** | 仅 Python 依赖 | `doctor`、`inspect`、`vscript`（静态转译）、`benchmark`（离线夹具） |
| **Tier 2（CS2 工具链）** | CS2 + Workshop Tools（`source1import.exe` / `resourcecompiler.exe`） | 完整原生资产索引、自定义资产编译、虚拟 `gameinfo.txt` 导入 `.vmap`、整图编译 `.vpk`、`cs2port launch` |
| **Tier 3（原版资源库）** | Tier 2 + CS:GO Legacy / CS:S / HL2 完整 VPK（自动过滤缺分块的 stub `_dir.vpk`） | 按需抽提原版缺失模型与材质、补全 Pakfile 缺贴图、递归解析 `.phy` 可破坏碎片模型与 `WorldVertexTransition` 第二层贴图 |

## 核心模块职责

- **`src/cs2port/frontends/`**：解析 `.bsp`（含 Pakfile 索引、Entity lump、Static Prop lump、BSP 平面）与 `.vmf`，输出统一 `MapProjectIR`。
- **`src/cs2port/ir/models.py`**：基于 Pydantic v2 的规范中间表示（`MapProjectIR`），包含资产清单、材质参数、光照、实体有向 I/O 图、VScript 单元与结构化诊断。
- **`src/cs2port/passes/`**：
  - `asset_resolve.py`：按 `pakfile → 显式 YAML 规则 → CS2 本地 VPK 索引 → 语义回退 → Tier 3 S1 库` 顺序解析材质与模型，跳过原生已损坏的 CS2 资产。
  - `entity_audit.py`：构建实体 I/O 有向图，标记悬空连接、Valve 废弃实体及 ZE 关键交互实体。
  - `lighting_asset_audit.py` & `surf_audit.py`：审计环境光、Cubemap 覆盖、Surf/KZ 30°–65° 斜坡接缝风险与传送目标完整性。
  - `vmf_rewrite.py`：清洗损坏浮点（如 `.43.5`）、越界 `rendermode`、无用实体，并回写路径映射，输出供 `source1import.exe` 读取的安全 `.vmf`。
- **`src/cs2port/emitters/`**：
  - `materials.py`：多核 `.vtf → .png` 解码、启发式 Sobel PBR（或调用 `PbrEnhancerPlugin`），写出确定性 `.vmat`（覆盖 `csgo_complex`、`csgo_environment_blend`、`csgo_water_fancy`、`csgo_unlitgeneric` 等着色器）。
  - `s1_vpk_extract.py`：Tier 3 原版 VPK 抽提器，支持递归 `.phy` 可破坏碎片模型提取、材质缺失贴图回填，以及为 `source1import.exe` 暂存参考 `.vmt` 保留笔刷 UV 比例。
  - `models.py` & `map_import.py`：通过虚拟 `gameinfo.txt` 调用 `source1import.exe` 批量导入 `.mdl → .vmdl` 与 `.vmf → .vmap`，修补缺失材质与 `prop_dynamic` 待机动画；封装 `resourcecompiler.exe` 的 `preview`/`fast`/`full` 编译预设与 `--vis/--no-vis` 开关，并自动生成跑图与 Surf 物理配置（`cs2port_tour.cfg` / `cs2port_surf.cfg`）。
  - `skybox3d.py`：检测并分离 Source 1 `sky_camera` 所在的独立 3D 天空盒腔室（按世界笔刷连通分量与内部孤立笔刷提取，带防误切出生点/触发器护栏），同步平移笔刷平面、纹理 UV、位移地形 `disp_pos` 与实体坐标使 `sky_camera` 归零至 `0 0 0`，写出独立 `<map>_3dskybox.vmf` 并从主图剔除。
  - `sounds.py`：抽取并清理 `.wav`/`.mp3`，生成 `soundevents_addon.vsndevts`，将 `ambient_generic` 与 `PlaySound`/`Volume 0` I/O 转换为原生 `point_soundevent`。
  - `vmap_patch.py`：在 KV2 层面直接修补 `.vmap` 与 3D 天空盒地图，包括室内 48u 房间锚定 LPV + 室外 `io=-2` 安全网 LPV、`toolslightmapres` 自动注入、室内暗灯物理衰减补偿、原生 `skybox_reference` 注入与 `sky_camera` `editorOnly=0` 修复、自定义粒子 `.pcf → .vpcf` 校验重映射、Surf 传送与斜坡平滑角修补，以及 `env_beam`/`env_laser` 防崩溃锚点挂载与 `[PR#]` 前缀补全。
  - `ze_bridge.py` & `vscript_ts.py`：将 ZE `game_text`/`env_hudhint`/`game_player_equip` 桥接为 Panorama `custom_hud_layout` + TypeScript `cs_script`，并将 Squirrel `.nut` 转译为通过本地 `tsc` 校验的 TypeScript。
- **`src/cs2port/plugins/`**：定义 `PbrEnhancerPlugin` 与 `VScriptTranslatorPlugin` 协议；内置可选 `onnx_pbr`（包含纯 Python 多尺度 ONNX opset-17 基线图、支持 SHA-256 校验与 256×256 重叠分块推理的 `DeepBump` 预训练权重下载器 `model_registry.py`，以及自定义 `--onnx-model` 加载）。
- **`src/cs2port/benchmark.py`**：多图回归评测器，支持跨 `aim` / `de` / `surf` / `ze` 自动汇总解析率、诊断数、TS 编译通过数，并与历史基线 JSON 做倒退检测。
- **`src/cs2port/gui/app.py`**：零额外运行时依赖的 `tkinter/ttk` 轻量桌面壳层，严格通过子进程调用 `cs2port` CLI 并实时回显日志。
- **`src/cs2port/env/launcher.py`**：`cs2port launch <addon>`，绕开 Steam 残留启动项直接以 `-steam -worldwide -tools -addon <name> -insecure` 启动 CS2 并加载目标地图。

## 已实机验证的关键 CS2 Schema 发现

以下规则均经本地 CS2 `resourceinfo.exe`、`resourcecompiler.exe` 或崩溃转储验证，已固化在代码中：

1. **双层位移混合材质（`WorldVertexTransition`）**：编译目标为 `csgo_environment_blend.vfx`，贴图槽位为 `TextureColor1/2`、`TextureNormal1/2`、`TextureRoughness1/2`、`TextureAmbientOcclusion1/2`、`TextureHeight1/2`，配合 `g_flBlendSoftness2` 与 `g_bFogEnabled`。
2. **叠加发光贴花（`$additive 1`）**：`csgo_unlitgeneric.vfx` 会忽略 `F_ADDITIVE_BLEND 1` 并退化为不透明黑底造成 Z-fighting；实测必须写入 `F_BLEND_MODE 4`、`F_UNLIT 1` 与 `F_VERTEX_COLOR 1`。
3. **无父级光束栈溢出崩溃（`0xC00000FD`）**：在 `ze_obj_ambustion` 上经崩溃转储定位，`server.dll` 内 `CBeam::SetStartPos` / `SetEndPos` 遇到 `GetMoveParent() == nullptr` 的 `env_beam`/`env_laser` 时会触发栈溢出。`patch_beam_entities_kv2()` 自动注入 `[PR#]cs2port_beam_anchor` 锚点并绑定 `parentname`，同时补全 `LightningStart`/`LightningEnd`/`LaserTarget` 的 `[PR#]` 前缀。
4. **Source 1 老水体法线过平**：部分 CS:GO 原版 `dev/water_normal` RG 通道标准差仅约 3.5，在 CS2 水体着色器下几乎呈平灰面；`ensure_water_textures()` 对 RG 标准差低于 12.0 的法线自动替换为高对比度波纹法线。
5. **本地未打包 Addon 加载要求**：`game/csgo_addons/<addon>/` 下的本地测试地图需携带 `-tools -addon <name> -insecure` 启动参数，否则客户端会报缺少地图；`cs2port launch` 已封装该启动链。
6. **原生 CS2 3D 天空盒编译协议**：经对照官方 `ar_pool_day.vpk` 与 `toolscene_lighting_de_dust_day.vmap` 验证，独立天空盒地图须在 `CMapWorld` 设置 `"mapUsageType" "string" "skybox"` 并先编译为 `<map>_3dskybox.vpk`；`source1import.exe` 会把导入的 `sky_camera` 误标为 `"editorOnly" "bool" "1"`，须翻回 `"0"` 并归零到 `0 0 0`；主图通过 `skybox_reference`（`targetMapName="maps/<map>_3dskybox.vmap"`、`worldGroupID="skyboxWorldGroup0"`）引用。
7. **VRAD3 分区探针与 `toolslightmapres` 拓扑**：单个跨全图的 LPV 会因轴向约 52 体素上限被压糊，导致室外天空光穿墙泄入暗房；拆为最高 47 组 `io=1` 48u 房间锚定体素（`voxelize=1`、`flood_fill=0`）并叠加 1 组 `io=-2` `108u` 室外安全网可同时保证暗房不泛白、屋顶边缘武器不变黑。`toolslightmapres.vmat` 体积须采用合法 8 顶点 6 面 `CMapMesh` 拓扑。
8. **DeepBump 法线绿通道极性**：实测 `HugoTini/DeepBump`（`deepbump256.onnx`）输出 OpenGL `+Y` 法线，导入 Source 2 `.vmat` 前需自动执行 `G = 1 - G` 转为 DirectX `-Y` 坐标系，否则凹凸明暗上下颠倒。
