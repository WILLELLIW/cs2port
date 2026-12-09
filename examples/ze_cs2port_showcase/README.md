# `ze_cs2port_showcase`（原创 MIT / CC0 开源示例地图）

本目录提供一张 **100% 原创、无第三方版权争议** 的最小端到端示例地图，用于复现 `cs2port` 从 M0 到 M4 的完整移植能力：

- 封闭室外庭院 + 室内控制室（自动匹配 CS2 天空盒、室内暗灯补偿、光照探针）
- 动态水池（`dev/dev_water4` → `csgo_water.vfx` 多频海浪与菲涅尔反射）
- 45° Surf 斜坡（验证 `SurfAuditPass` 坡面检测）
- 原创 CC0 合成环境音 `sounds/cs2port_showcase/theme.wav`（`ambient_generic` + `Volume 0` 自动转为 `point_soundevent` 与 `soundevents_addon.vsndevts`）
- `game_text` + `game_player_equip` 自动桥接为原生 Panorama `custom_hud_layout` + TypeScript `cs_script`
- 无父物体开局亮起的 `env_beam`（验证 CS2 `server.dll` `CBeam::SetStartPos` 栈溢出防崩溃补丁）
- 原创 Squirrel 脚本 `scripts/vscripts/cs2port_showcase/boss_demo.nut`（离线转译并通过 `tsc` 对照官方 `point_script.d.ts` 校验）

## 一键运行

```powershell
# 重新生成示例地图源码（可选）
python examples/ze_cs2port_showcase/generate_showcase.py

# 仅体检与生成 HTML 报告
cs2port inspect examples/ze_cs2port_showcase/ze_cs2port_showcase.vmf --out work/showcase_inspect

# 端到端移植并编译为可进 CS2 游玩的 .vpk（需本机安装 CS2 Workshop Tools）
cs2port port examples/ze_cs2port_showcase/ze_cs2port_showcase.vmf --addon cs2port_showcase --compile-map --compile-preset fast

# 一键启动 CS2 并自动进图
cs2port launch cs2port_showcase
```
