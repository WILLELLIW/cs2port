# cs2port

面向 **Source 1（CS:GO / CS:S）→ Counter-Strike 2** 的开源地图移植流水线与体检引擎。

`cs2port` 按编译器管线拆分迁移流程：`Ingest → Canonical IR (JSON) → 确定性规则 Pass → 可选 AI 插件 → Emit / 编译 → HTML 诊断报告`。每个阶段都输出可检查的结构化数据与诊断项，方便定位缺资产、坏实体和脚本不兼容问题。架构细节见 [docs/architecture.md](docs/architecture.md)，贡献规范与版权要求见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 里程碑进度（M0–M5 与实机专项增强已完成）

- [x] **M0**：`cs2port doctor`（Steam / CS2 / CS:GO Legacy / CS:S / HL2 三级环境检测）与 `cs2port inspect`（实体 I/O 有向图、ZE / 光照 / Surf 审计与离线 HTML 报告）
- [x] **M1**：本地 CS2 VPK 原生资产索引、YAML 分层映射表、Pakfile 解包、多核 `.vtf → .png` 解码、启发式 Sobel PBR 合成、确定性 `.vmt → .vmat` 写出器与 `resourcecompiler.exe` 批量编译
- [x] **M2**：便携 `BSPSource` 反编译、虚拟 `gameinfo.txt`（零 CS:GO Legacy 依赖）+ Tier 3 原版 VPK 抽提（支持 CS:GO / CS:S / HL2 合法 VPK 挂载、递归 `.phy` 可破坏碎片模型与参考 `.vmt` UV 保护）、`.mdl → .vmdl` 批量导入与待机动画修复、`.vmf` 清洗、`source1import.exe` 导入 `.vmap`、KV2 光照/水体/贴花/光束防崩溃补丁，以及 `cs2port port --compile-map` 整图编出 `.vpk`
- [x] **M3**：自定义与原版音频 `.mp3/.wav → .vsnd` + `soundevents_addon.vsndevts`（自动将 `ambient_generic` 与 `PlaySound`/`Volume 0` 转为 `point_soundevent`）、ZE `game_text`/`env_hudhint`/`game_player_equip` 自动桥接为 Panorama `custom_hud_layout` + TypeScript `cs_script`、Squirrel `.nut → TypeScript cs_script` 静态转译（含本地 `tsc` 对照官方 `point_script.d.ts` 校验与可选 LLM 插件协议）及 `SurfAuditPass` 斜坡/传送审计
- [x] **M4**：`WorldVertexTransition` 双层位移混合材质（`csgo_environment_blend.vfx`）、可选本地 ONNX Runtime PBR 增强插件（`--pbr-mode onnx / deepbump / auto`，含 `cs2port pbr-model` 开源预训练权重按需下载与校验）、100% 原创 MIT/CC0 示例图 [examples/ze_cs2port_showcase/](examples/ze_cs2port_showcase/README.md)（含 58° 真滑坡与传送垫），以及 `cs2port benchmark` 跨 `aim` / `de` / `surf` / `ze` 多图基准与基线回归检测
- [x] **M5**：`cs2port launch <addon>` 直启 CS2 加载本地 Addon、零额外运行时依赖的轻量桌面壳层 `cs2port gui`（`tkinter/ttk`，严格调用 CLI 子进程），以及 Windows PyInstaller 独立打包配置（`packaging/cs2port.spec` + `scripts/build_windows.ps1`）
- [x] **实机画质与机制专项**：自动拆分 Source 1 `sky_camera` 腔室并迁移为 CS2 原生 3D 天空盒（`mapUsageType="skybox"` + `skybox_reference`）、`--vis/--no-vis` 默认在 `fast`/`full` 编译 `world_visibility.vvis_c` 遮挡、`toolslightmapres` 自动注入、室内 48u 房间锚定 LPV + 室外 `io=-2` 安全网 LPV、自定义粒子 `.pcf → .vpcf` 校验映射，以及 Surf 传送/斜坡平滑角与物理配置（`cs2port_surf.cfg`）自动写入

## 安装

需要 Python 3.10 及以上版本：

```powershell
pip install -e .
# 开启本地 ONNX Runtime PBR 推理插件（可选）
pip install -e ".[onnx]"
# 开发测试或 Windows 独立打包（可选）
pip install -e ".[dev,packaging]"
```

## 快速开始

```powershell
# 1. 检测本机 Steam / CS2 Workshop Tools / CS:GO Legacy VPK 分级
cs2port doctor

# 2. 体检单张 .bsp 或 .vmf 地图，产出 map_ir.json 与 report.html
cs2port inspect path/to/map.bsp --out work/map_inspect

# 3. 单独解包并编译自定义材质（可选 --pbr-mode onnx）
cs2port assets path/to/map.bsp --addon my_port_addon --pbr-mode onnx --compile

# 4. 单独转译地图中的 Squirrel VScript (.nut) 并用本地 tsc 校验
cs2port vscript path/to/map.vmf --out work/map_vscript

# 5. 一键 6 阶段端到端移植并编译整图 .vpk（预设：preview / fast / full；fast/full 默认开 -vis，可加 --no-vis 跳过）
cs2port port examples/ze_cs2port_showcase/ze_cs2port_showcase.vmf `
  --addon cs2port_showcase --pbr-mode onnx --compile-map --compile-preset fast

# 5b. 可选：按需下载开源预训练 PBR 模型（如 DeepBump）并启用 --pbr-mode deepbump
cs2port pbr-model list
cs2port pbr-model download deepbump
cs2port port path/to/map.bsp --addon my_port --pbr-mode deepbump --compile-map --compile-preset fast

# 6. 绕开 Steam 残留启动项，直接以指定本地 Addon 启动 CS2 并进图
cs2port launch
cs2port launch cs2port_showcase

# 7. 运行多图基准与基线回归检测，输出 JSON 与 HTML 对比报告
cs2port benchmark tests/fixtures examples/ze_cs2port_showcase --out work/benchmark

# 8. 启动本地轻量桌面 GUI（等价于 `cs2port-gui`）
cs2port gui
```

## 开源原创示例图

仓库内置 100% 原创 MIT/CC0 示例图 [examples/ze_cs2port_showcase/](examples/ze_cs2port_showcase/README.md)（包含 `.vmf` 几何、58° 双面滑坡与传送垫、触发链、`env_beam`、`func_water`、自定义合成 `.wav` 音频与 `.nut` Boss 计时脚本），可直接作为端到端验证与二次开发样板，不包含任何第三方地图或 Valve 原版文件。

## Windows 独立打包

在已安装 `pyinstaller` 的 Windows 环境下，可直接生成包含 CLI、GUI、映射表、报告模板与原创示例图的独立目录 `dist/cs2port/`：

```powershell
pwsh scripts/build_windows.ps1 -PythonExe python -Clean
.\dist\cs2port\cs2port.exe --help
.\dist\cs2port\cs2port.exe gui
```

## Limitations（已知边界）

1. **依赖本机 Valve 工具链完成最终编译**：`.vmap → .vmap_c / .vpk` 编译与光照烘焙必须调用本机安装的 CS2 Workshop Tools（`source1import.exe` / `resourcecompiler.exe`）；缺少该工具链时自动降级为 Tier 1 离线体检与脚本静态转译。
2. **跨游戏老资源需用户自行挂载 VPK**：如果旧图引用了 CS:S、HL2 或第三方 Mod 独有模型/贴图（且未打包进 BSP Pakfile），CS:GO Legacy VPK 中不会包含这些文件。可通过 `--s1-vpk-dir` 挂载本地合法 VPK，或在 Windows 下运行 `scripts/fetch_css_hl2_vpk.ps1` 按需拉取公开的 CS:S / HL2 专用服务端资产包到 `work/css_hl2/`（`cs2port` 会自动发现并跳过缺少数据分块的头索引文件），未挂载的资产则按回退规则处理。
3. **复杂玩法与超大地图耗时仍需人工复核**：重度自定义 ZE 机关、复杂 Squirrel VScript（含动态实体过滤与自定义网络状态）及 Surf/KZ 高速斜坡接缝在自动化迁移后仍需进图实测与微调；竞技图高阶 Vis 裁剪与道具反弹点位同样需在 Hammer 2 中人工核对。此外，超大型 ZE 地图首次开启 `-vis` 可能需要十余分钟，纯调光或材质迭代时建议追加 `--no-vis`。
4. **ONNX 增强后端与第三方预训练权重**：本仓库仅内置纯 Python 生成的多尺度 ONNX 滤波图；执行 `cs2port pbr-model download deepbump` 或 `--pbr-mode deepbump` 会从外部开源仓库按需下载第三方预训练权重到本地缓存目录 `work/cache/models/`（不随本仓库分发，且遵循上游各自协议，例如 `DeepBump` 为 GPL-3.0）。也支持通过 `--onnx-model` 指定自定义 `.onnx` 模型。
5. **独立打包脚本面向 Windows**：CS2 Workshop Tools 仅支持 Windows 64 位，`scripts/build_windows.ps1` 与 `cs2port launch` 目前仅在 Windows 10/11 验证。

## 许可与版权声明

本仓库源码与原创示例图采用 [MIT License](LICENSE) 开源。请勿在公开分发或仓库 PR 中夹带未经原作者授权的第三方 `.bsp`/`.vpk` 地图或 Valve 游戏原版资产。
