"""Source 1 .vmf rewriter: remap materials/models, strip obsolete entities, ensure baseline lighting."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel
from srctools import Keyvalues
from srctools.vmf import VMF, Entity

from cs2port.frontends.source1 import normalize_asset_path
from cs2port.ir.models import MapProjectIR
from cs2port.passes.entity_audit import load_entity_rules


class VmfRewriteSummary(BaseModel):
    """Counts of edits applied while rewriting a Source 1 VMF before CS2 import."""

    output_vmf: str
    brush_sides_remapped: int = 0
    overlays_remapped: int = 0
    models_remapped: int = 0
    entities_removed: int = 0
    entities_converted: int = 0
    indoor_lights_boosted: int = 0
    props_solid_fixed: int = 0
    breakable_lightmaps_fixed: int = 0
    dangling_filters_cleared: int = 0
    injected_light_env: bool = False
    injected_cubemaps: int = 0


def _vmat_to_vmf_mat_name(vmat_path: str) -> str:
    """Convert 'materials/foo/bar.vmat' -> 'foo/bar' for VMF brush side material field."""
    norm = normalize_asset_path(vmat_path)
    if norm.startswith("materials/"):
        norm = norm[len("materials/") :]
    if norm.endswith((".vmat", ".vmt")):
        norm = norm[:-5] if norm.endswith(".vmat") else norm[:-4]
    return norm


def _vmdl_to_vmf_mdl_path(vmdl_path: str) -> str:
    """Convert 'models/foo/bar.vmdl' -> 'models/foo/bar.mdl' for VMF entity model field."""
    norm = normalize_asset_path(vmdl_path)
    if norm.endswith(".vmdl"):
        return norm[:-5] + ".mdl"
    return norm


def build_material_remap_table(ir: MapProjectIR) -> dict[str, str]:
    """Build Source 1 VMF material name -> CS2-aligned material name table."""
    remap: dict[str, str] = {}
    for mat_path, mat in ir.materials.items():
        src_key = _vmat_to_vmf_mat_name(mat_path)
        if mat.patch_of is not None:
            parent_asset = ir.assets.get(mat.patch_of)
            if parent_asset and parent_asset.target_path:
                remap[src_key] = _vmat_to_vmf_mat_name(parent_asset.target_path)
            else:
                remap[src_key] = _vmat_to_vmf_mat_name(mat.patch_of)
            continue

        asset = ir.assets.get(mat_path)
        if asset and asset.strategy == "map_to_cs2_native" and asset.target_path:
            dst_key = _vmat_to_vmf_mat_name(asset.target_path)
            if dst_key != src_key:
                remap[src_key] = dst_key
    return remap


def build_model_remap_table(ir: MapProjectIR) -> dict[str, str]:
    """Build Source 1 model path -> redirected CS2 native model path (.mdl form for source1import)."""
    remap: dict[str, str] = {}
    for path, asset in ir.assets.items():
        if asset.kind != "model" or asset.strategy != "map_to_cs2_native" or not asset.target_path:
            continue
        dst = _vmdl_to_vmf_mdl_path(asset.target_path)
        if dst != path:
            remap[path] = dst
    return remap


def _boost_indoor_light_entity(ent: Entity) -> bool:
    """Compensate dim Source 1 indoor lights for Source 2's steeper PBR inverse-square falloff.

    Preserves the original RGB color temperature while lifting dim corridor lights (brightness
    < 180) and gently widening 50%/0% attenuation radii so dark hallways remain legible.
    """
    try:
        sf = int(str(ent.get("spawnflags", "0")).strip() or "0")
    except ValueError:
        sf = 0
    # Respect Source 1 "Initially Dark" (spawnflags & 1) alarm/boss lights
    if sf & 1:
        return False

    raw_light = str(ent.get("_light", "")).strip()
    parts = raw_light.split()
    if len(parts) < 4:
        return False
    try:
        r, g, b, intensity = int(parts[0]), int(parts[1]), int(parts[2]), float(parts[3])
    except ValueError:
        return False

    if intensity <= 0.0 or intensity >= 180.0:
        return False

    # Do not inflate tiny saturated indicator LEDs (e.g. 255 0 0 5) into giant floodlights
    mx = max(r, g, b, 1)
    sat = (mx - min(r, g, b)) / mx
    if sat > 0.70 and intensity <= 15.0:
        return False

    if intensity < 5.0:
        new_intensity = 35.0
    else:
        new_intensity = min(240.0, max(intensity * 2.4, 95.0))
    ent["_light"] = f"{r} {g} {b} {int(round(new_intensity))}"

    for dist_key in ("_fifty_percent_distance", "_zero_percent_distance"):
        raw_d = str(ent.get(dist_key, "")).strip()
        if not raw_d:
            continue
        try:
            d_val = float(raw_d)
        except ValueError:
            continue
        if d_val > 0.0:
            ent[dist_key] = str(int(round(d_val * 1.35)))
    return True


def rewrite_vmf_for_cs2(
    input_vmf: Path,
    output_vmf: Path,
    ir: MapProjectIR,
    *,
    boost_indoor_lights: bool = True,
) -> VmfRewriteSummary:
    """Rewrite a decompiled .vmf so materials, models, entities, and lighting cleanly enter CS2."""
    with input_vmf.open("r", encoding="utf-8", errors="ignore") as f:
        tree = Keyvalues.parse(f, filename=str(input_vmf))
    vmf = VMF.parse(tree)

    mat_remap = build_material_remap_table(ir)
    mdl_remap = build_model_remap_table(ir)
    rules = load_entity_rules()
    remove_classes = {
        str(item["classname"]).lower()
        for item in rules.get("valve_excluded_entities", [])
        if item.get("action") == "remove"
    }
    replace_classes = {
        str(item["classname"]).lower(): str(item["target_classname"])
        for item in (
            list(rules.get("valve_excluded_entities", []))
            + list(rules.get("ze_critical_entities", []))
        )
        if item.get("action") == "replace_class" and item.get("target_classname")
    }

    summary = VmfRewriteSummary(output_vmf=str(output_vmf.resolve()))

    # 1. Rewrite world brush side materials
    for brush in vmf.brushes:
        for side in brush.sides:
            cur = normalize_asset_path(side.mat)
            if cur in mat_remap:
                side.mat = mat_remap[cur]
                summary.brush_sides_remapped += 1

    # 2. Rewrite entities (brush entities, props, overlays, excluded classes)
    surviving_targetnames: set[str] = {
        str(e.get("targetname", "")).strip().lower()
        for e in vmf.entities
        if str(e.get("classname", "")).lower() not in remove_classes
        and str(e.get("targetname", "")).strip()
    }
    to_remove: list[Entity] = []
    has_light_env = False
    has_cubemap = False

    for ent in vmf.entities:
        cls = str(ent.get("classname", "")).lower()
        if cls == "light_environment":
            has_light_env = True
        elif cls == "env_cubemap":
            has_cubemap = True
        elif boost_indoor_lights and cls in {"light", "light_spot"}:
            if _boost_indoor_light_entity(ent):
                summary.indoor_lights_boosted += 1

        if cls in remove_classes:
            to_remove.append(ent)
            continue

        if cls in replace_classes:
            new_cls = replace_classes[cls]
            ent["classname"] = new_cls
            if cls == "func_illusionary" and new_cls == "func_brush":
                ent["Solidity"] = "1"  # Never Solid
            summary.entities_converted += 1

        # Remap brush entity face materials
        is_interactive_brush = cls in {
            "func_button",
            "func_rot_button",
            "momentary_rot_button",
            "func_breakable",
        }
        for solid in ent.solids:
            for side in solid.sides:
                cur = normalize_asset_path(side.mat)
                cur_bare = cur[len("materials/") :] if cur.startswith("materials/") else cur
                # CS2 compiles `toolsplayerclip` as `conditionallysolid/playerclip`, which +use
                # raycasts ignore completely; upgrade interactive buttons/breakables to toolsinvisible.
                if is_interactive_brush and cur_bare in {
                    "tools/toolsplayerclip",
                    "tools/toolsclip",
                    "tools/toolsnpcclip",
                    "tools/toolsblockbullets",
                }:
                    side.mat = "tools/toolsinvisible"
                    summary.brush_sides_remapped += 1
                    continue
                if cur in mat_remap:
                    side.mat = mat_remap[cur]
                    summary.brush_sides_remapped += 1

        # Remap info_overlay / infodecal material references
        for mat_key in ("material", "texture"):
            if mat_key in ent:
                cur_m = normalize_asset_path(str(ent[mat_key]))
                if cur_m in mat_remap:
                    ent[mat_key] = mat_remap[cur_m]
                    summary.overlays_remapped += 1

        # Upgrade deprecated Source 1 AABB solid=2 to VPhysics solid=6 so CS2 preserves collision
        if cls in {"prop_static", "prop_dynamic", "prop_dynamic_override"}:
            if str(ent.get("solid", "")).strip() == "2":
                ent["solid"] = "6"
                summary.props_solid_fixed += 1

        # Bake static lightmaps onto stationary opaque breakable walls so they blend seamlessly
        if cls == "func_breakable" and str(ent.get("material", "")).strip() != "0":
            if "lightmapstatic" not in ent:
                ent["lightmapstatic"] = "1"
                summary.breakable_lightmaps_fixed += 1

        # Normalize Source 1 string Negated values on filter_activator_team
        if cls == "filter_activator_team" and "Negated" in ent:
            neg_raw = str(ent["Negated"]).strip().lower()
            if "disallow" in neg_raw:
                ent["Negated"] = "1"
            elif "allow" in neg_raw:
                ent["Negated"] = "0"

        # Clear dangling filtername / damagefilter references to non-existent entities:
        # Source 1 treats NULL filter handles as pass-through, whereas CS2 fails closed
        # and silently disables every trigger referencing a missing filter (e.g. `human_only`).
        for filter_key in ("filtername", "damagefilter"):
            if filter_key not in ent:
                continue
            raw_fn = str(ent[filter_key]).strip()
            if (
                raw_fn
                and not raw_fn.startswith("!")
                and "*" not in raw_fn
                and raw_fn.lower() not in surviving_targetnames
            ):
                ent[filter_key] = ""
                summary.dangling_filters_cleared += 1

        # Sanitize malformed float typos on game_text (e.g. ".43.5" -> "0.435")
        if cls == "game_text":
            for num_key in ("x", "y", "fadein", "fadeout", "holdtime", "fxtime"):
                if num_key not in ent:
                    continue
                raw_num = str(ent[num_key]).strip()
                if not raw_num:
                    continue
                try:
                    float(raw_num)
                except ValueError:
                    first_dot = raw_num.find(".")
                    if first_dot != -1:
                        cleaned = raw_num[: first_dot + 1] + raw_num[first_dot + 1 :].replace(".", "")
                        try:
                            ent[num_key] = f"{float(cleaned):g}"
                            continue
                        except ValueError:
                            pass
                    ent[num_key] = "-1" if num_key in {"x", "y"} else "1"

        # Clamp legacy Source 1 RenderMode_t values (> 3, e.g. kRenderTransAdd = 5) on env_explosion
        if cls == "env_explosion" and "rendermode" in ent:
            raw_rm = str(ent["rendermode"]).strip()
            try:
                if int(float(raw_rm)) > 3 or int(float(raw_rm)) < 0:
                    ent["rendermode"] = "0"
            except ValueError:
                pass

        # Fix legacy Surf/ZE trigger_teleport keys that break destination facing or block spawns in CS2
        if cls == "trigger_teleport":
            lm = str(ent.get("landmark", "")).strip()
            if not lm and str(ent.get("UseLandmarkAngles", "")).strip() == "1":
                ent["UseLandmarkAngles"] = "0"
            if not lm and str(ent.get("uselandmarkangles", "")).strip() == "1":
                ent["uselandmarkangles"] = "0"
            ent["CheckDestIfClearForPlayer"] = "0"

        # Remap model paths
        if "model" in ent:
            cur_mdl = normalize_asset_path(str(ent["model"]))
            if cur_mdl in mdl_remap:
                ent["model"] = mdl_remap[cur_mdl]
                summary.models_remapped += 1

    for ent in to_remove:
        vmf.remove_ent(ent)
        summary.entities_removed += 1

    # 3. Baseline lighting & cubemap fallback if missing
    if not has_light_env:
        origin_str = "0 0 512"
        if ir.meta.world_bounds is not None:
            b = ir.meta.world_bounds
            cx = (b.min_xyz[0] + b.max_xyz[0]) * 0.5
            cy = (b.min_xyz[1] + b.max_xyz[1]) * 0.5
            cz = b.max_xyz[2] - 64.0
            origin_str = f"{cx:.1f} {cy:.1f} {cz:.1f}"
        vmf.create_ent(
            classname="light_environment",
            origin=origin_str,
            angles="0 45 0",
            pitch="-55",
            _light="255 245 225 600",
            _ambient="150 175 210 150",
        )
        summary.injected_light_env = True

    if not has_cubemap and ir.lighting.generated_probes:
        for probe in ir.lighting.generated_probes:
            ox, oy, oz = probe.origin
            vmf.create_ent(
                classname="env_cubemap",
                origin=f"{ox:.1f} {oy:.1f} {oz:.1f}",
                cubemapsize="0",
            )
            summary.injected_cubemaps += 1

    output_vmf.parent.mkdir(parents=True, exist_ok=True)
    with output_vmf.open("w", encoding="utf-8") as f:
        vmf.export(f)

    return summary
