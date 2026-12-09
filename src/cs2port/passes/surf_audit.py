"""M3.3 Surf / KZ ramp & movement-trigger static geometry/entity audit pass."""

from __future__ import annotations

import math
from pathlib import Path

from srctools import Keyvalues
from srctools.bsp import BSP
from srctools.vmf import VMF

from cs2port.ir.models import MapProjectIR
from cs2port.passes.base import MapPass


def _count_surf_ramps_from_planes(normals: list[tuple[float, float, float]]) -> tuple[int, int]:
    """Count faces angled like Surf ramps (30-65 deg from horizontal) & steep wedges."""
    ramp_faces = 0
    steep_ramps = 0
    for nx, ny, nz in normals:
        mag = math.sqrt(nx * nx + ny * ny + nz * nz)
        if mag < 1e-6:
            continue
        nz_abs = abs(nz) / mag
        # Angle of face from horizontal plane = acos(|nz|)
        deg = math.degrees(math.acos(min(1.0, max(0.0, nz_abs))))
        if 30.0 <= deg <= 65.0:
            ramp_faces += 1
            if deg >= 55.0:
                steep_ramps += 1
    return ramp_faces, steep_ramps


def _collect_map_face_normals(source_path: Path) -> list[tuple[float, float, float]]:
    """Extract surface normals from a .vmf or .bsp for ramp slope auditing."""
    normals: list[tuple[float, float, float]] = []
    if not source_path.exists():
        return normals
    ext = source_path.suffix.lower()
    if ext == ".vmf":
        try:
            with source_path.open("r", encoding="utf-8", errors="ignore") as f:
                vmf = VMF.parse(Keyvalues.parse(f))
            for brush in vmf.brushes:
                for side in brush.sides:
                    p0, p1, p2 = side.planes
                    ax, ay, az = p1.x - p0.x, p1.y - p0.y, p1.z - p0.z
                    bx, by, bz = p2.x - p0.x, p2.y - p0.y, p2.z - p0.z
                    normals.append((ay * bz - az * by, az * bx - ax * bz, ax * by - ay * bx))
        except Exception:  # noqa: BLE001
            return normals
    elif ext == ".bsp":
        try:
            bsp = BSP(source_path)
            for plane in bsp.planes:
                n = plane.normal
                normals.append((float(n.x), float(n.y), float(n.z)))
        except Exception:  # noqa: BLE001
            return normals
    return normals


class SurfAuditPass(MapPass):
    """Static Surf/KZ/movement audit: ramp slope seam risk, teleport integrity, push/gravity checks."""

    name = "surf_audit"

    def run(self, ir: MapProjectIR) -> MapProjectIR:
        dest_names = {
            (n.targetname or "").strip().lower()
            for n in ir.entities.nodes
            if n.classname.lower() == "info_teleport_destination" and n.targetname
        }

        missing_tp_dests = 0
        teleports = 0
        pushes = 0
        gravities = 0
        boosters = 0

        for node in ir.entities.nodes:
            cls = node.classname.lower()
            if cls == "trigger_teleport":
                teleports += 1
                tgt = node.kv.get("target", "").strip().lower()
                if tgt and tgt not in dest_names:
                    missing_tp_dests += 1
                    ir.add_diagnostic(
                        severity="error",
                        code="SURF_TELEPORT_MISSING_DEST",
                        category="geometry",
                        entity_ref=f"trigger_teleport:{node.targetname or node.index}",
                        message=f"trigger_teleport 引用了不存在的目标点 `{tgt}`，玩家触碰后将失效或卡死。",
                        fix_hint="在 Hammer 2 中补齐同名 info_teleport_destination 或修正 target 属性。",
                    )
            elif cls == "trigger_push":
                pushes += 1
                try:
                    spd = float(node.kv.get("speed", "0") or "0")
                except ValueError:
                    spd = 0.0
                if spd >= 600.0:
                    boosters += 1
            elif cls == "trigger_gravity":
                gravities += 1

        if gravities > 0:
            ir.add_diagnostic(
                severity="warn",
                code="SURF_TRIGGER_GRAVITY_REVIEW",
                category="entity",
                message=f"检测到 {gravities} 个 trigger_gravity，CS2 移动物理与 Source 1 重力曲线存在差异。",
                fix_hint="进图实测跳跃弧线与落点，必要时微调 gravity 倍率或改用 cs_script 控速。",
            )

        if boosters > 0 and ir.meta.map_archetype == "surf_kz":
            ir.add_diagnostic(
                severity="warn",
                code="SURF_HIGH_SPEED_PUSH",
                category="geometry",
                message=(
                    f"Surf/KZ 地图含 {boosters} 个高速 trigger_push（speed >= 600），"
                    "CS2 subtick 加速与旧版可能出现过冲或弹跳不足。"
                ),
                fix_hint="在 CS2 中开启 sv_accelerate / sv_airaccelerate 对应参数后逐段复测助推速度。",
            )

        # Ramp angle analysis (always on surf_kz; light summary if many 30-65 deg ramps exist)
        src_path = Path(ir.meta.source_path)
        if ir.meta.map_archetype == "surf_kz" or (teleports >= 4 and pushes >= 1):
            normals = _collect_map_face_normals(src_path)
            ramp_faces, steep_ramps = _count_surf_ramps_from_planes(normals)
            if ramp_faces >= 12 or ir.meta.map_archetype == "surf_kz":
                ir.add_diagnostic(
                    severity="warn" if ir.meta.map_archetype == "surf_kz" else "info",
                    code="SURF_RAMP_SEAM_ADVISORY",
                    category="geometry",
                    message=(
                        f"检测到 {ramp_faces} 个 30°–65° 滑翔/斜坡面（其中陡坡 {steep_ramps} 个）；"
                        "Source 1 笔刷转 Source 2 Mesh 后接缝处易出现 CS2 经典 ramp-bug 卡速。"
                    ),
                    fix_hint=(
                        "建议在 Hammer 2 中合并共面滑坡网格、开启平滑法线/Clip 简化，"
                        "并实测所有高速接缝。"
                    ),
                )

        if missing_tp_dests == 0 and ir.meta.map_archetype == "surf_kz" and teleports > 0:
            ir.add_diagnostic(
                severity="info",
                code="SURF_TELEPORTS_VALID",
                category="geometry",
                message=f"Surf/KZ 审计通过：{teleports} 个 trigger_teleport 的目标点均完整闭合。",
            )

        return ir
