"""Automatic Source 1 `sky_camera` -> CS2 native 3D skybox (.vmap) extractor.

Source 1 maps embed their 1/16th-scale 3D skybox inside a sealed miniature room
located anywhere in the same `.vmf`, anchored by a `sky_camera` entity. Source 2 /
CS2 instead compiles 3D skyboxes from a dedicated `.vmap` with
`mapUsageType = "skybox"` and `sky_camera` at `(0, 0, 0)`, referenced from the main
level via a `skybox_reference` entity (`worldGroupID = "skyboxWorldGroup0"`).

This module isolates the connected-component 3D skybox chamber enclosing `sky_camera`,
translates its brushes (including displacements and texture UVs) and entities so
`sky_camera` sits cleanly at `(0, 0, 0)`, copies the main map's `light_environment`,
and strips the miniature chamber from the main `.vmf` so main-map bounds, Vis, LPVs,
and `toolslightmapres` volumes stay focused on playable space.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from pydantic import BaseModel
from srctools import Keyvalues
from srctools.math import Vec
from srctools.vmf import VMF, Entity, Solid

_GLOBAL_LIGHTING_CLASSES = frozenset(
    {
        "light_environment",
        "env_fog_controller",
        "shadow_control",
        "env_sun",
        "env_tonemap_controller",
        "water_lod_control",
        "color_correction",
        "logic_auto",
        "sky_camera",
    }
)

_FORBIDDEN_PLAYABLE_PREFIXES = (
    "info_player_",
    "trigger_",
    "func_bomb_target",
    "func_buyzone",
    "func_hostage_rescue",
    "game_player_equip",
)


class Skybox3DSummary(BaseModel):
    """Structured report of Source 1 -> CS2 3D skybox extraction."""

    found: bool = False
    sky_camera_origin: tuple[float, float, float] | None = None
    scale: int = 16
    extracted_brushes: int = 0
    extracted_entities: int = 0
    skybox_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None
    translated_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None
    skybox_vmf_path: str | None = None
    skybox_vmap_path: str | None = None
    skybox_vmap_rel: str | None = None
    skipped_reason: str | None = None


def _parse_origin(val: object) -> tuple[float, float, float] | None:
    if val is None:
        return None
    parts = str(val).strip().split()
    if len(parts) < 3:
        return None
    try:
        return (float(parts[0]), float(parts[1]), float(parts[2]))
    except ValueError:
        return None


def _translate_solid(solid: Solid, offset: Vec) -> None:
    """Translate a VMF solid, preserving both UV offsets and displacement start positions."""
    solid.translate(offset)
    for side in solid.sides:
        if side.is_disp and side.disp_pos is not None:
            side.disp_pos = side.disp_pos + offset


def _translate_entity(ent: Entity, offset: Vec) -> None:
    """Translate a point or brush entity and all of its solids by `offset`."""
    for solid in ent.solids:
        _translate_solid(solid, offset)
    org = _parse_origin(ent.get("origin"))
    if org is not None:
        ent["origin"] = f"{org[0] + offset.x:g} {org[1] + offset.y:g} {org[2] + offset.z:g}"


def _entity_center(ent: Entity) -> tuple[float, float, float] | None:
    if ent.solids:
        bboxes = [s.get_bbox() for s in ent.solids]
        min_x = min(b[0].x for b in bboxes)
        max_x = max(b[1].x for b in bboxes)
        min_y = min(b[0].y for b in bboxes)
        max_y = max(b[1].y for b in bboxes)
        min_z = min(b[0].z for b in bboxes)
        max_z = max(b[1].z for b in bboxes)
        return (0.5 * (min_x + max_x), 0.5 * (min_y + max_y), 0.5 * (min_z + max_z))
    return _parse_origin(ent.get("origin"))


def _point_in_box(
    pt: tuple[float, float, float],
    bmin: tuple[float, float, float],
    bmax: tuple[float, float, float],
    pad: float = 0.0,
) -> bool:
    return (
        bmin[0] - pad <= pt[0] <= bmax[0] + pad
        and bmin[1] - pad <= pt[1] <= bmax[1] + pad
        and bmin[2] - pad <= pt[2] <= bmax[2] + pad
    )


def _copy_entity_into(dst_vmf: VMF, ent: Entity) -> Entity:
    """Clone an entity (keyvalues, solids, and outputs) into another VMF."""
    cloned = ent.copy(vmf_file=dst_vmf)
    dst_vmf.add_ent(cloned)
    return cloned


def extract_3d_skybox_from_vmf(
    src_vmf: Path,
    main_out_vmf: Path,
    skybox_out_vmf: Path,
    *,
    touch_pad: float = 48.0,
    seed_pad: float = 128.0,
) -> Skybox3DSummary:
    """Split a Source 1 VMF's isolated `sky_camera` chamber into a standalone CS2 3D skybox VMF.

    If no `sky_camera` exists or safety guards detect that the chamber is merged with playable
    world geometry / spawns / triggers, the main VMF is left untouched and `found=False` is returned.
    """
    src = Path(src_vmf).resolve()
    main_out = Path(main_out_vmf).resolve()
    sky_out = Path(skybox_out_vmf).resolve()

    def _passthrough(summary: Skybox3DSummary) -> Skybox3DSummary:
        if src != main_out:
            main_out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, main_out)
        return summary

    with src.open("r", encoding="utf-8", errors="ignore") as f:
        vmf = VMF.parse(Keyvalues.parse(f))

    sky_cams = [
        ent for ent in vmf.entities if str(ent.get("classname", "")).strip().lower() == "sky_camera"
    ]
    if not sky_cams:
        return _passthrough(Skybox3DSummary(found=False))

    sky_cam = sky_cams[0]
    cam_origin = _parse_origin(sky_cam.get("origin"))
    if cam_origin is None:
        return _passthrough(Skybox3DSummary(found=False, skipped_reason="sky_camera_missing_origin"))

    try:
        scale = max(1, int(round(float(str(sky_cam.get("scale", "16")).strip()))))
    except ValueError:
        scale = 16

    if not vmf.brushes:
        return _passthrough(
            Skybox3DSummary(
                found=False,
                sky_camera_origin=cam_origin,
                scale=scale,
                skipped_reason="no_world_brushes",
            )
        )

    bboxes = [b.get_bbox() for b in vmf.brushes]
    sx, sy, sz = cam_origin

    # Prefer seeding from enclosing TOOLSSKYBOX ceiling/floor brushes directly above/below
    # sky_camera so tall ocean/mountain skyboxes don't get stuck on a tiny floating brush
    # sitting near sky_camera (as in ze_obj_blackout_v1).
    sky_shell_seeds: list[tuple[float, int]] = []
    for i, brush in enumerate(vmf.brushes):
        if not any("toolsskybox" in s.mat.lower() for s in brush.sides):
            continue
        bmin, bmax = bboxes[i]
        if (
            bmin.x - 64.0 <= sx <= bmax.x + 64.0
            and bmin.y - 64.0 <= sy <= bmax.y + 64.0
        ):
            dz = max(bmin.z - sz, 0.0, sz - bmax.z)
            if dz <= 2048.0:
                sky_shell_seeds.append((dz, i))

    seed_idxs: list[int] = []
    if sky_shell_seeds:
        sky_shell_seeds.sort(key=lambda item: item[0])
        # Take the closest enclosing skybox ceiling/floor pair (within 2048u)
        seed_idxs = [idx for _, idx in sky_shell_seeds[:2]]

    if not seed_idxs:
        # Next fallback: brushes whose padded AABB contains sky_camera
        seed_idxs = [
            i
            for i, (bmin, bmax) in enumerate(bboxes)
            if bmin.x - seed_pad <= sx <= bmax.x + seed_pad
            and bmin.y - seed_pad <= sy <= bmax.y + seed_pad
            and bmin.z - seed_pad <= sz <= bmax.z + seed_pad
        ]

    if not seed_idxs:
        # Final fallback: pick nearest brush within 2048u in case sky_camera floats inside a tall dome
        best_idx = -1
        best_d2 = 2048.0 * 2048.0
        for i, (bmin, bmax) in enumerate(bboxes):
            dx = max(bmin.x - sx, 0.0, sx - bmax.x)
            dy = max(bmin.y - sy, 0.0, sy - bmax.y)
            dz = max(bmin.z - sz, 0.0, sz - bmax.z)
            d2 = dx * dx + dy * dy + dz * dz
            if d2 < best_d2:
                best_d2 = d2
                best_idx = i
        if best_idx >= 0:
            seed_idxs = [best_idx]

    if not seed_idxs:
        return _passthrough(
            Skybox3DSummary(
                found=False,
                sky_camera_origin=cam_origin,
                scale=scale,
                skipped_reason="no_enclosing_skybox_brushes",
            )
        )

    # Connected component BFS across world brushes touching within `touch_pad`
    comp: set[int] = set(seed_idxs)
    queue = list(seed_idxs)
    while queue:
        cur = queue.pop()
        cmin, cmax = bboxes[cur]
        for j, (bmin, bmax) in enumerate(bboxes):
            if j in comp:
                continue
            if (
                cmin.x - touch_pad <= bmax.x
                and cmax.x + touch_pad >= bmin.x
                and cmin.y - touch_pad <= bmax.y
                and cmax.y + touch_pad >= bmin.y
                and cmin.z - touch_pad <= bmax.z
                and cmax.z + touch_pad >= bmin.z
            ):
                comp.add(j)
                queue.append(j)

    xs = [p.x for i in comp for p in bboxes[i]]
    ys = [p.y for i in comp for p in bboxes[i]]
    zs = [p.z for i in comp for p in bboxes[i]]
    smin = (min(xs), min(ys), min(zs))
    smax = (max(xs), max(ys), max(zs))

    # Absorb any floating detail world brushes strictly contained inside the skybox chamber shell
    for i, (bmin, bmax) in enumerate(bboxes):
        if i in comp:
            continue
        if (
            bmin.x >= smin[0] - 8.0
            and bmax.x <= smax[0] + 8.0
            and bmin.y >= smin[1] - 8.0
            and bmax.y <= smax[1] + 8.0
            and bmin.z >= smin[2] - 8.0
            and bmax.z <= smax[2] + 8.0
        ):
            comp.add(i)

    # Guard 1: ensure the skybox chamber is genuinely isolated from the main map world
    total_brushes = len(vmf.brushes)
    if len(comp) >= total_brushes or (total_brushes > 12 and len(comp) >= int(0.45 * total_brushes)):
        return _passthrough(
            Skybox3DSummary(
                found=False,
                sky_camera_origin=cam_origin,
                scale=scale,
                skipped_reason="skybox_connected_to_main_world",
            )
        )

    # Locate entities inside the 3D skybox bounding box
    extracted_ent_idxs: set[int] = set()
    for idx, ent in enumerate(vmf.entities):
        cls = str(ent.get("classname", "")).strip().lower()
        if cls == "sky_camera":
            extracted_ent_idxs.add(idx)
            continue
        if cls in _GLOBAL_LIGHTING_CLASSES:
            continue
        center = _entity_center(ent)
        if center is None:
            continue
        if _point_in_box(center, smin, smax, pad=8.0):
            # Guard 2: abort if playable spawn points or gameplay triggers sit inside this box
            if cls.startswith(_FORBIDDEN_PLAYABLE_PREFIXES):
                return _passthrough(
                    Skybox3DSummary(
                        found=False,
                        sky_camera_origin=cam_origin,
                        scale=scale,
                        skipped_reason=f"playable_entity_inside_skybox:{cls}",
                    )
                )
            extracted_ent_idxs.add(idx)

    # Build the standalone 3D skybox VMF translated so sky_camera sits at (0, 0, 0)
    offset = Vec(-sx, -sy, -sz)
    sky_vmf = VMF()
    for key in ("skyname", "detailmaterial", "detailvbsp", "maxpropscreenwidth"):
        val = vmf.spawn.get(key)
        if val:
            sky_vmf.spawn[key] = str(val)

    kept_brushes: list[Solid] = []
    for i, brush in enumerate(vmf.brushes):
        if i in comp:
            cloned_solid = brush.copy(vmf_file=sky_vmf)
            _translate_solid(cloned_solid, offset)
            sky_vmf.add_brush(cloned_solid)
        else:
            kept_brushes.append(brush)
    # Mutate in-place so `vmf.spawn.solids` (which aliases `vmf.brushes`) stays synchronized!
    vmf.brushes[:] = kept_brushes

    removed_entities: list[Entity] = []
    light_env_template: Entity | None = None
    moved_ent_count = 0
    for idx, ent in enumerate(vmf.entities):
        cls = str(ent.get("classname", "")).strip().lower()
        if cls == "light_environment" and light_env_template is None:
            light_env_template = ent
        if idx in extracted_ent_idxs:
            removed_entities.append(ent)
            if cls == "sky_camera" and ent is not sky_cam:
                # Drop duplicate sky_camera entities from both main & skybox
                continue
            cloned_ent = _copy_entity_into(sky_vmf, ent)
            _translate_entity(cloned_ent, offset)
            if cls == "sky_camera":
                cloned_ent["origin"] = "0 0 0"
                cloned_ent["angles"] = "0 0 0"
                cloned_ent["scale"] = str(scale)
            moved_ent_count += 1
    for ent in removed_entities:
        vmf.remove_ent(ent)

    # Mirror main map's light_environment into the 3D skybox so sun & sky lighting match
    if light_env_template is not None:
        sky_sun = _copy_entity_into(sky_vmf, light_env_template)
        sky_sun["origin"] = "0 0 128"

    # Mirror fog from sky_camera into the 3D skybox as env_fog_controller when enabled
    if str(sky_cam.get("fogenable", "0")).strip() in {"1", "true", "True"}:
        sky_fog = sky_vmf.create_ent(
            classname="env_fog_controller",
            origin="0 0 64",
            targetname="cs2port_skybox_fog",
            fogenable="1",
            fogcolor=str(sky_cam.get("fogcolor", "72 81 88")),
            fogcolor2=str(sky_cam.get("fogcolor2", sky_cam.get("fogcolor", "72 81 88"))),
            fogstart=str(sky_cam.get("fogstart", "2000")),
            fogend=str(sky_cam.get("fogend", "12000")),
            fogmaxdensity=str(sky_cam.get("fogmaxdensity", "1")),
        )
        _ = sky_fog

    translated_bbox = (
        (smin[0] - sx, smin[1] - sy, smin[2] - sz),
        (smax[0] - sx, smax[1] - sy, smax[2] - sz),
    )

    main_out.parent.mkdir(parents=True, exist_ok=True)
    with main_out.open("w", encoding="utf-8") as mf:
        vmf.export(mf)

    sky_out.parent.mkdir(parents=True, exist_ok=True)
    with sky_out.open("w", encoding="utf-8") as sf:
        sky_vmf.export(sf)

    return Skybox3DSummary(
        found=True,
        sky_camera_origin=cam_origin,
        scale=scale,
        extracted_brushes=len(comp),
        extracted_entities=moved_ent_count,
        skybox_bbox=(smin, smax),
        translated_bbox=translated_bbox,
        skybox_vmf_path=str(sky_out),
    )
