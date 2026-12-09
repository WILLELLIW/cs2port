"""Lighting, light probe planning, asset coverage, and Surf/KZ static audits."""

from __future__ import annotations

from cs2port.ir.models import LightProbeVolume, MapProjectIR
from cs2port.passes.base import MapPass


class LightingAssetAuditPass(MapPass):
    """Audit Source 1 lighting, plan default CS2 light probes, and summarize asset risks."""

    name = "lighting_asset_audit"

    def run(self, ir: MapProjectIR) -> MapProjectIR:
        self._audit_lighting_and_plan_probes(ir)
        self._audit_assets_and_materials(ir)
        self._audit_surf_kz_hints(ir)
        return ir

    def _audit_lighting_and_plan_probes(self, ir: MapProjectIR) -> None:
        lighting = ir.lighting
        if not lighting.has_light_environment:
            ir.add_diagnostic(
                severity="warn",
                code="LIGHT_NO_SUN",
                category="lighting",
                message="地图未检测到 `light_environment`（太阳光）。导入 CS2 后室外区域可能死黑或发灰。",
                fix_hint="M2 导出器将自动补充默认 env_sky 与基础定向光；纯室内图可忽略但仍需补全反射探针。",
            )
        elif lighting.sun_pitch is None:
            ir.add_diagnostic(
                severity="info",
                code="LIGHT_ENV_MISSING_PITCH",
                category="lighting",
                message="`light_environment` 缺少显式 pitch 字段，换算 CS2 太阳倾角时将回退使用 angles。",
            )

        if lighting.cubemap_count == 0:
            ir.add_diagnostic(
                severity="warn",
                code="LIGHT_NO_CUBEMAP",
                category="lighting",
                message="原图未布置 `env_cubemap`，导入 CS2 后金属/水面/光滑材质会出现异常黑反光。",
                fix_hint=(
                    "已按地图包围盒规划默认 `env_combined_light_probe_volume`，"
                    "进 Hammer 2 后建议按房间细化。"
                ),
            )

        # Plan baseline CS2 combined light probe volume(s) from world bounds or cubemaps.
        probes: list[LightProbeVolume] = []
        if ir.meta.world_bounds is not None:
            b = ir.meta.world_bounds
            pad = 128.0
            cx = (b.min_xyz[0] + b.max_xyz[0]) * 0.5
            cy = (b.min_xyz[1] + b.max_xyz[1]) * 0.5
            cz = (b.min_xyz[2] + b.max_xyz[2]) * 0.5
            half_x = max(256.0, (b.max_xyz[0] - b.min_xyz[0]) * 0.5 + pad)
            half_y = max(256.0, (b.max_xyz[1] - b.min_xyz[1]) * 0.5 + pad)
            half_z = max(256.0, (b.max_xyz[2] - b.min_xyz[2]) * 0.5 + pad)
            probes.append(
                LightProbeVolume(
                    name="cs2port_global_probe",
                    origin=(round(cx, 1), round(cy, 1), round(cz, 1)),
                    box_mins=(round(-half_x, 1), round(-half_y, 1), round(-half_z, 1)),
                    box_maxs=(round(half_x, 1), round(half_y, 1), round(half_z, 1)),
                    source="auto_grid",
                )
            )
        lighting.generated_probes = probes

    def _audit_assets_and_materials(self, ir: MapProjectIR) -> None:
        unresolved_mats = [
            m for m in ir.materials.values() if m.origin == "missing" and not m.is_tool_material
        ]
        tool_mats = [m for m in ir.materials.values() if m.is_tool_material]
        patch_mats = [m for m in ir.materials.values() if m.patch_of is not None]
        custom_mats = [
            m
            for m in ir.materials.values()
            if m.origin == "pakfile" and m.patch_of is None and not m.is_tool_material
        ]
        junk_assets = [a for a in ir.assets.values() if a.kind == "compiled_junk"]
        water_mats = [m for m in ir.materials.values() if m.is_water]
        custom_no_bump = [
            m for m in custom_mats if m.base_texture is not None and m.bump_map is None and not m.is_water
        ]
        pcf_assets = [a for a in ir.assets.values() if a.kind == "particle"]
        custom_sounds = [a for a in ir.assets.values() if a.kind == "sound" and a.origin == "pakfile"]
        unresolved_models = [
            a for a in ir.assets.values() if a.kind == "model" and a.origin == "missing"
        ]

        if junk_assets:
            ir.add_diagnostic(
                severity="info",
                code="ASSET_COMPILED_JUNK_DROPPED",
                category="asset",
                message=(
                    f"已自动过滤 {len(junk_assets)} 个 Source 1 编译缓存产物"
                    "（如 .vhv 顶点光照 / .ain 导航），CS2 不使用这些文件。"
                ),
            )

        if tool_mats:
            ir.add_diagnostic(
                severity="info",
                code="MAT_TOOL_TEXTURES_EXCLUDED",
                category="material",
                message=(
                    f"检测到 {len(tool_mats)} 个引擎工具材质（materials/tools/*），"
                    "已从缺失材质列表剔除。"
                ),
            )

        if patch_mats:
            ir.add_diagnostic(
                severity="info",
                code="MAT_CUBEMAP_PATCHES",
                category="material",
                message=(
                    f"pakfile 中有 {len(patch_mats)} 个 vbsp 自动生成的 patch 材质（maps/<地图名>/...），"
                    "只是为原材质挂 cubemap，迁移时应还原到被 include 的原始材质。"
                ),
                fix_hint="M1 材质转换阶段将按 patch_of 字段自动去重，不单独生成 .vmat。",
            )

        if unresolved_mats:
            ir.add_diagnostic(
                severity="info",
                code="MAT_NEEDS_NATIVE_MAPPING",
                category="material",
                message=(
                    f"共有 {len(unresolved_mats)} 个材质未内嵌在 pakfile 中"
                    "（多为 CS:GO 原生材质，需在 M1 阶段经映射表替换为 CS2 原生资产或从 CS:GO VPK 提取）。"
                ),
                fix_hint="Tier 2 模式下将优先走 `mappings/materials/` 替换为 CS2 原生 PBR 材质以减轻体积。",
            )

        if custom_no_bump:
            ir.add_diagnostic(
                severity="info",
                code="MAT_PBR_CANDIDATES",
                category="material",
                message=(
                    f"发现 {len(custom_no_bump)} 个自定义材质缺少法线/粗糙度贴图，"
                    "直接转入 CS2 观感易显平坦或塑料反光。"
                ),
                fix_hint="M1 规则转换将补齐基础 PBR；M4 开启 `--enable-onnx-pbr` 可批量生成法线/粗糙度/AO。",
            )

        if water_mats:
            ir.add_diagnostic(
                severity="warn",
                code="MAT_WATER_REVIEW",
                category="material",
                message=(
                    f"发现 {len(water_mats)} 个水体材质，"
                    "Source 1 Water 着色器需重映射到 CS2 水体着色器。"
                ),
                fix_hint="导出后在 Hammer 2 中检查水面折射、透明度与水下雾效。",
            )

        if pcf_assets:
            ir.add_diagnostic(
                severity="warn",
                code="ASSET_PARTICLES_INCOMPATIBLE",
                category="asset",
                message=f"检测到 {len(pcf_assets)} 个旧版粒子资产（.pcf），无法直接在 CS2 中加载。",
                fix_hint="需转换至 .vpcf 或替换为 CS2 原生粒子。",
            )

        if custom_sounds:
            ir.add_diagnostic(
                severity="info",
                code="ASSET_CUSTOM_SOUNDS",
                category="asset",
                message=(
                    f"检测到 {len(custom_sounds)} 个内嵌自定义音频文件，"
                    "CS2 需注册为 SoundEvents (.vsndevts)。"
                ),
                fix_hint="M1/M3 阶段将自动生成对应的 soundevents 声明并重写 ambient_generic 引用。",
            )

        if unresolved_models:
            ir.add_diagnostic(
                severity="info",
                code="MODEL_NEEDS_NATIVE_MAPPING",
                category="asset",
                message=f"有 {len(unresolved_models)} 个模型引用未打包进 pakfile（通常为 CS:GO 原版模型）。",
                fix_hint="在 Tier 2 模式下通过模型映射表替换，或在 Tier 3 下从 CS:GO Legacy VPK 提取。",
            )

    def _audit_surf_kz_hints(self, ir: MapProjectIR) -> None:
        if ir.meta.map_archetype != "surf_kz":
            return
        ir.add_diagnostic(
            severity="warn",
            code="SURF_RAMP_COLLISION_CHECK",
            category="surf",
            message=(
                "检测到 Surf/KZ 类型地图：Source 1 笔刷转 Source 2 网格后"
                "易出现斜坡接缝卡顿（Ramp Bug）。"
            ),
            fix_hint=(
                "导出 .vmap 后建议在 Hammer 2 中合并连续斜坡顶点并实测滑翔手感，"
                "检查 trigger_teleport 落地速度保留参数。"
            ),
        )
        teleports = ir.entities.classname_counts.get("trigger_teleport", 0)
        if teleports > 0:
            ir.add_diagnostic(
                severity="info",
                code="SURF_TELEPORT_COUNT",
                category="surf",
                message=(
                    f"地图包含 {teleports} 个 `trigger_teleport`，"
                    "需确认 CS2 中勾选或保留正确的速度重置/保持标志。"
                ),
            )
