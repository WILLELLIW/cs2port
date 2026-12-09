<div align="center">

# cs2port

**Source 1（CS:GO / CS:S）→ Counter-Strike 2 自动化地图移植流水线与体检引擎**

[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.10+](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](https://www.python.org/)
[![Platform: Windows](https://img.shields.io/badge/CS2%20Tools-Windows%20x64-0078D6.svg)](#环境要求)
[![PRs Welcome](https://img.shields.io/badge/PRs-welcome-brightgreen.svg)](CONTRIBUTING.md)

[English](README.md) | **简体中文**

</div>

---

**cs2port** 用于将 Source 1（CS:GO / CS:S）的 `.bsp` / `.vmf` 地图自动化迁移为可游玩的 Counter-Strike 2 创意工坊 Addon（`.vmap` / `.vpk`）。

与黑盒脚本不同，`cs2port` 把迁移过程拆成可检查的确定性管线：解包内嵌资产、匹配 CS2 原生替换件、合成 PBR 材质、拆分原生 3D 天空盒、修补光照/探针/实体、将僵尸逃跑（ZE）HUD 与 Squirrel VScript 桥接为 TypeScript `cs_script`，再调用 Valve 官方 CS2 Workshop Tools 完成编译，并生成离线 HTML 体检报告，方便在 Hammer 2 中快速定位需要人工精修的细节。

---

## 核心功能

### 几何、可见性剔除与原生 3D 天空盒
- **自动反编译与 VMF 清洗**：按需自动拉取开源 BSPSource 反编译 `.bsp`，修复异常浮点、越界 `rendermode` 与废弃实体，通过虚拟 `gameinfo.txt` 调用 `source1import.exe`（无需先安装 CS:GO Legacy 即可跑通基础流程）。
- **原生 CS2 3D 天空盒迁移**：自动识别 Source 1 中独立的 `sky_camera` 腔室（内置护栏，避免误切出生点或触发器），同步平移笔刷、纹理 UV 与位移地形（`disp_pos`）至 `(0, 0, 0)`，生成并预编译独立的 `<map>_3dskybox.vmap`（设置 `mapUsageType = "skybox"` 并修复 `sky_camera` 的 `editorOnly = 0`），同时在主图注入 Valve 原生 `skybox_reference`。
- **可见性遮挡（`-vis`）**：`fast` 与 `full` 编译预设默认编译 `world_visibility.vvis_c`，消除透过 `toolsskybox` 看见远处隐藏房间的穿帮；纯调光或材质快速迭代时可传 `--no-vis` 跳过。

### 材质、模型与 PBR 增强
- **本地 CS2 资产索引与老资源按需抽提**：自动索引本机 CS2 VPK 原生资产并套用 YAML 映射规则；挂载 CS:GO Legacy、CS:S 或 HL2 合法 VPK 后，可按需补全 `.bsp` 未打包的原版模型、贴图、递归 `.phy` 碎片模型以及参考 `.vmt` UV 比例。
- **Source 2 着色器适配**：确定性生成标准 PBR（`csgo_complex`）、双层位移混合（`WorldVertexTransition` → `csgo_environment_blend`）、叠加发光贴花（`F_BLEND_MODE 4`）与高对比度水体法线（`csgo_water_fancy`）`.vmat`。
- **可选 PBR 合成后端**：多核 `.vtf → .png` 解码，支持三种模式：
  - `heuristic`（默认）：基于 Sobel 的快速法线与粗糙度合成。
  - `onnx`：内置轻量多尺度 ONNX Runtime 滤波图，或通过 `--onnx-model` 加载自定义 `.onnx` 权重。
  - `deepbump`：通过 `cs2port pbr-model download deepbump` 按需拉取并校验开源 `HugoTini/DeepBump`（256×256 分块法线与曲率粗糙度模型），自动将 OpenGL `+Y` 法线翻转为 Source 2 DirectX `-Y`。

### 光照、雨雾氛围与 VRAD3 画质修补
- **氛围与雨雪自动保真（`--atmosphere`）**：支持自动识别或手动指定画面氛围（`auto` / `dark_rain` / `overcast` / `daylight`），在暗夜阴雨图自动匹配 `sky_rain_night_01.vmat`、把 `source1import` 偏陡的 `env_gradient_fog` 衰减指数由 `4.0` 校正回接近 Source 1 线性的 `1.15`、锁定主 `post_processing_volume` 自动曝光避免暗场泛灰，并按原 `func_precipitation` 笔刷范围自动替换为 CS2 原生 `particles/rain_fx/` 天气粒子（`rain_sheet.vpcf`、`rain_volume.vpcf`、`snow_drift.vpcf`）。
- **自动注入 `toolslightmapres` 体积**：围绕可游玩区域（排除已拆出的 3D 天空盒）自动生成合法 `toolslightmapres.vmat` 体积，让 VRAD3 把静态光照图密度集中在室内与主战场。
- **室内分区 LPV + 室外安全网**：按房间切分 `48u` 高优先级室内探针（`indoor_outdoor_level = 1`），并叠加 1 组低优先级体素化室外安全网（`indoor_outdoor_level = -2`、`108u`），兼顾暗房不透入室外天空光、屋顶边缘武器不变黑。
- **室内点光源衰减补偿**：自动换算 Source 1 室内暗点光源在 Source 2 物理光照模型下的亮度与范围。

### 玩法机制、音频与脚本迁移
- **音频与 SoundEvent**：自动抽取 `.wav` / `.mp3`，生成 `soundevents_addon.vsndevts`，并将 `ambient_generic` 与 `PlaySound`/`Volume 0` I/O 重写为原生 `point_soundevent`。
- **ZE HUD 与 VScript 转译**：将 `game_text`、`env_hudhint`、`game_player_equip` 自动桥接为 Panorama `custom_hud_layout` + TypeScript `cs_script`；静态转译 Squirrel `.nut` 为 TypeScript，并调用本机 `tsc` 对照官方 `point_script.d.ts` 校验。
- **崩溃防护与模式专项修补**：为无父级 `env_beam`/`env_laser` 自动挂载锚点（修复 CS2 `server.dll` `0xC00000FD` 栈溢出闪退）、缺失老粒子映射为已校验 CS2 `.vpcf`、补齐 `prop_dynamic` 待机动画，并为 Surf/KZ 地图自动修正传送标志、斜坡平滑角（`60°`）与滑翔物理配置（`cs2port_surf.cfg`）。

### 体检报告、直启器与桌面 GUI
- **离线体检（`inspect`）**：输出结构化 `map_ir.json` 与独立 `report.html`，汇总资产解析率、坏 I/O 连接、VScript 列表、光照与 Surf 斜坡审计结果。
- **CS2 Addon 直启器（`launch`）**：绕开 Steam 残留启动项，直接以 `-tools -addon <name> -insecure` 启动 CS2 并加载目标地图。
- **轻量桌面 GUI（`gui`）与便携打包**：内置零额外运行时依赖的 `tkinter/ttk` 界面与 Windows PyInstaller 打包脚本。

---

## 环境要求

| 使用级别 | 本机要求 | 支持的功能 |
| :--- | :--- | :--- |
| **离线体检** | Python 3.10+（Windows / Linux / macOS） | `doctor`、`inspect`、`vscript`、`benchmark` |
| **完整移植与编译** | Windows 10/11 (x64) + **CS2** + **CS2 Workshop Tools** | 完整 `port`、`.vmat`/`.vmdl`/`.vmap`/`.vpk` 编译、`launch`、`gui` |
| **原版老资源抽提（可选）** | 本机合法 CS:GO Legacy / CS:S / HL2 VPK | 自动补全 `.bsp` 未打包的原版模型、可破坏碎片与贴图 |

> **需要挂载 CS:S / HL2 老资源？** 可通过 `--s1-vpk-dir` 指定本地 VPK 目录，或在 Windows 下运行 `pwsh scripts/fetch_css_hl2_vpk.ps1` 拉取公开的 SteamCMD 专用服务端资源包至 `work/css_hl2/`（`cs2port` 会自动发现）。

---

## 安装

### 源码安装（Python 3.10+）

```powershell
git clone https://github.com/WILLELLIW/cs2port.git
cd cs2port

# 核心 CLI 与桌面 GUI
pip install -e .

# 可选：开启 ONNX Runtime 后端（使用 --pbr-mode onnx / deepbump 时需要）
pip install -e ".[onnx]"

# 可选：开发测试与 Windows 独立打包依赖
pip install -e ".[dev,packaging]"
```

### 构建 Windows 独立便携包

```powershell
pwsh scripts/build_windows.ps1 -PythonExe python -Clean
.\dist\cs2port\cs2port.exe --help
.\dist\cs2port\cs2port.exe gui
```

---

## 快速开始

### 1. 检测本机环境

```powershell
cs2port doctor
```

自动检查 Steam、CS2、CS2 Workshop Tools（`source1import.exe`、`resourcecompiler.exe`、`dmxconvert.exe`）以及已挂载的 Source 1 老资源库。

### 2. 移植前先做离线体检

```powershell
cs2port inspect path/to/map.bsp --out work/map_inspect
```

无需启动 CS2，直接产出 `work/map_inspect/map_ir.json` 与 `work/map_inspect/report.html`，直观查看资产覆盖率、实体悬空连接、脚本与光照问题。

### 3. 一键移植并编译整图

可以先用仓库自带的原创 MIT/CC0 示例图试跑，或直接传入任意 `.bsp` / `.vmf`：

```powershell
# 移植并编译仓库内置原创示例图（fast 预设：含 Vis + 2048px GPU 光照烘焙）
cs2port port examples/ze_cs2port_showcase/ze_cs2port_showcase.vmf `
  --addon cs2port_showcase --compile-map --compile-preset fast

# 使用开源 DeepBump 预训练模型合成 PBR 法线/粗糙度并编译社区图
cs2port pbr-model download deepbump
cs2port port path/to/map.bsp `
  --addon my_cs2_addon --pbr-mode deepbump --compile-map --compile-preset fast

# 超大地图快速迭代灯光/材质（跳过耗时的 -vis，并支持 --atmosphere dark_rain 等模式覆写）
cs2port port path/to/large_ze_map.bsp `
  --addon my_cs2_addon --atmosphere auto --compile-map --compile-preset fast --no-vis
```

编译预设说明：
- `preview`：仅编译几何与物理（`-world -phys`，跳过 Vis 与光照，出包最快）。
- `fast`：几何 + 物理 + Vis 遮挡 + 2048px 快速 GPU 光照烘焙（`-world -phys -vis -bakelighting`）。
- `full`：发布级编译，含 Vis 遮挡 + 4096px GPU 光照烘焙。

### 4. 一键启动 CS2 进图验收

```powershell
# 列出本机已生成的本地 Addon
cs2port launch

# 直接以指定 Addon 启动 CS2 并进图（跑图模式下按 V 键开关飞行）
cs2port launch cs2port_showcase
```

### 5. 使用桌面 GUI

```powershell
cs2port gui
```

---

## 命令速查

| 命令 | 说明 |
| :--- | :--- |
| `cs2port doctor` | 检测 Steam、CS2 Workshop Tools 与本地挂载的 Source 1 VPK |
| `cs2port inspect <map>` | 解析 `.bsp`/`.vmf` 并输出 `map_ir.json` 与 `report.html` 体检报告 |
| `cs2port assets <map>` | 单独解包自定义贴图并编译 `.vmat` 材质 |
| `cs2port vscript <map>` | 单独将内嵌 Squirrel `.nut` 脚本转译为 TypeScript `cs_script` 并校验 |
| `cs2port port <map>` | 端到端 6 阶段移植为 CS2 Addon（输出 `.vmap` 并可选编译 `.vpk`） |
| `cs2port launch [addon]` | 列出本地 Addon 或直接启动 CS2 加载 `<addon>` |
| `cs2port pbr-model <list\|download>` | 查看或按需下载经过 SHA-256 校验的开源 ONNX PBR 模型（如 `deepbump`） |
| `cs2port benchmark <paths...>` | 批量运行多图回归对比，生成 JSON 与 HTML 汇总报告 |
| `cs2port gui` | 启动本地轻量桌面界面（别名 `cs2port-gui`） |

具体参数可通过 `cs2port <命令> --help` 查看。

---

## 内置原创示例图

`examples/ze_cs2port_showcase/` 附带一张 100% 原创 MIT/CC0 示例图（`ze_cs2port_showcase.vmf`），包含基础笔刷几何、58° 双面滑坡与传送垫、触发链、`env_beam`、`func_water`、程序合成 `.wav` 音频以及 `.nut` Boss 计时脚本，方便在不涉及任何第三方版权地图的前提下直接跑通全流程。

---

## 已知边界

1. **最终编译依赖本机 CS2 Workshop Tools**：`.vmap` 导入与 `.vpk` 整图编译必须调用本机 Windows 64 位 `source1import.exe` 和 `resourcecompiler.exe`；缺少该工具链时仍可使用离线体检（`inspect`）与 VScript 静态转译（`vscript`）。
2. **跨游戏老资源需自行挂载合法 VPK**：旧图引用的 CS:S、HL2 或第三方 Mod 独有模型/贴图若未打包在 `.bsp` 内，需通过 `--s1-vpk-dir` 或 `scripts/fetch_css_hl2_vpk.ps1` 挂载本地合法 VPK，未挂载资产将按安全回退规则处理。
3. **复杂玩法仍需在 Hammer 2 复测微调**：重度自定义 ZE Boss 机关、复杂动态 VScript、Surf/KZ 高速接缝与竞技图精细 Vis/道具点位在自动迁移后仍建议进图复核。超大型 ZE 地图首次编译 `-vis` 可能需要 10–15 分钟，调光阶段建议加 `--no-vis`。
4. **第三方预训练 ONNX 权重**：通过 `cs2port pbr-model download` 下载的权重仅缓存在本地 `work/cache/models/`，不随本仓库分发，使用时请遵守上游协议（如 `DeepBump` 为 GPL-3.0）。

---

## 文档、贡献与许可

- **架构说明与 CS2 实机 Schema 笔记**：[docs/architecture.md](docs/architecture.md)
- **贡献指南与版权要求**：[CONTRIBUTING.md](CONTRIBUTING.md)
- **开源协议**：[MIT License](LICENSE)

> **尊重地图原作者版权**：请勿在公开 PR 或分发包中夹带未经原作者授权的第三方 `.bsp`/`.vpk` 地图文件或 Valve 游戏原版资产。
