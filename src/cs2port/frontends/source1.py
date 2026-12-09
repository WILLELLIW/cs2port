"""Source 1 (.bsp / .vmf) ingestion frontend backed by srctools."""

from __future__ import annotations

import re
from collections import Counter
from pathlib import Path

from srctools import Keyvalues
from srctools.bsp import BSP, BSP_LUMPS
from srctools.vmf import VMF

from cs2port.ir.models import (
    AABB,
    AssetEntry,
    AssetKind,
    AssetOrigin,
    EntityConnection,
    EntityGraphIR,
    EntityNode,
    LightingIR,
    MapArchetype,
    MapMeta,
    MapProjectIR,
    MaterialIR,
    ResolutionStrategy,
    VScriptUnit,
)

_EXT_TO_KIND: dict[str, AssetKind] = {
    ".vtf": "texture",
    ".tga": "texture",
    ".png": "texture",
    ".vmt": "material",
    ".mdl": "model",
    ".vvd": "model",
    ".vtx": "model",
    ".phy": "model",
    ".wav": "sound",
    ".mp3": "sound",
    ".ogg": "sound",
    ".pcf": "particle",
    ".nut": "script",
    ".vhv": "compiled_junk",
    ".ain": "compiled_junk",
    ".raw": "compiled_junk",
}

_VSCRIPT_API_PATTERNS: list[tuple[str, str]] = [
    ("Entities.FindBy", r"\bEntities\.FindBy\w*\b"),
    ("EntFire", r"\bEntFire(?:ByHandle)?\b"),
    ("DoEntFire", r"\bDoEntFire\b"),
    ("NetProps", r"\bNetProps\.\w+\b"),
    ("ScriptPrintMessage", r"\bScriptPrintMessage\w*\b"),
    ("SendToConsole", r"\bSendToConsole(?:Server)?\b"),
    ("Precache", r"\bPrecache\w*\b"),
    ("TraceLine", r"\bTraceLine\b"),
    ("DispatchParticleEffect", r"\bDispatchParticleEffect\b"),
    ("EmitSound", r"\bEmitSound\w*\b"),
    ("AddThinkToEnt", r"\bAddThinkToEnt\b"),
    ("SetVelocity", r"\bSetVelocity\b"),
]

_HIGH_RISK_APIS = {"NetProps", "SendToConsole", "TraceLine", "AddThinkToEnt"}


def normalize_asset_path(raw: str) -> str:
    """Normalize a Source relative asset path using lowercase forward slashes."""
    return raw.strip().replace("\\", "/").lstrip("/").lower()


def classify_asset_kind(path: str) -> AssetKind:
    norm = path.lower()
    # Compiled Source 1 cubemap bakes inside maps/<mapname>/ are obsolete in CS2
    if norm.startswith("materials/maps/") and norm.endswith(".vtf"):
        stem = Path(norm).stem
        if stem.startswith(("c-", "c0", "c1", "c2", "c3", "c4", "c5", "c6", "c7", "c8", "c9", "cubemap")):
            return "compiled_junk"
    suffix = Path(norm).suffix
    if suffix in _EXT_TO_KIND:
        return _EXT_TO_KIND[suffix]
    if path.startswith("materials/"):
        return "material"
    if path.startswith("models/"):
        return "model"
    if path.startswith("sound/"):
        return "sound"
    if path.startswith("particles/"):
        return "particle"
    if path.startswith("scripts/vscripts/"):
        return "script"
    return "other"


def _parse_vec3(raw: str | None) -> tuple[float, float, float] | None:
    if not raw:
        return None
    parts = raw.strip().split()
    if len(parts) < 3:
        return None
    try:
        return (float(parts[0]), float(parts[1]), float(parts[2]))
    except ValueError:
        return None


def _parse_vmt_text(path: str, text: str, origin: AssetOrigin) -> MaterialIR:
    """Lightweight resilient VMT parser that extracts core PBR-relevant keys."""
    lines = [line.split("//", 1)[0].strip() for line in text.splitlines()]
    shader: str | None = None
    for line in lines:
        if not line:
            continue
        m = re.match(r'^"?([A-Za-z0-9_]+)"?$', line)
        if m:
            shader = m.group(1)
            break

    params: dict[str, str] = {}
    for line in lines:
        m = re.match(r'^"?(\$?[A-Za-z0-9_]+)"?\s+"?([^"{}]+)"?$', line)
        if m:
            k = m.group(1).lower()
            v = m.group(2).strip().strip('"')
            if k not in params:
                params[k] = v

    def _truthy(key: str) -> bool:
        val = params.get(key, "").strip().lower()
        return val in {"1", "true", "yes"}

    shader_lower = (shader or "").lower()
    patch_of: str | None = None
    if shader_lower == "patch" and "include" in params:
        inc = normalize_asset_path(params["include"])
        if not inc.startswith("materials/"):
            inc = f"materials/{inc}"
        if not inc.endswith(".vmt"):
            inc = f"{inc}.vmt"
        patch_of = inc
    return MaterialIR(
        path=path,
        shader=shader,
        origin=origin,
        base_texture=normalize_asset_path(params["$basetexture"])
        if "$basetexture" in params
        else None,
        bump_map=normalize_asset_path(params["$bumpmap"]) if "$bumpmap" in params else None,
        envmap_mask=normalize_asset_path(params["$envmapmask"])
        if "$envmapmask" in params
        else None,
        self_illum=_truthy("$selfillum"),
        alpha_test=_truthy("$alphatest"),
        translucent=_truthy("$translucent"),
        is_water="water" in shader_lower,
        patch_of=patch_of,
        pbr_plan="rule_only" if origin == "pakfile" else "unresolved",
        params=params,
    )


def _analyze_vscript_source(
    path: str,
    text: str,
    origin: AssetOrigin,
    attached_entities: list[str],
) -> VScriptUnit:
    functions = re.findall(r"\bfunction\s+([A-Za-z0-9_:]+)\s*\(", text)
    apis: list[str] = []
    for label, pattern in _VSCRIPT_API_PATTERNS:
        if re.search(pattern, text):
            apis.append(label)

    high_risk_hits = [api for api in apis if api in _HIGH_RISK_APIS]
    if high_risk_hits or len(text.splitlines()) > 180:
        risk: str = "high"
    elif apis:
        risk = "medium"
    else:
        risk = "low"

    return VScriptUnit(
        path=path,
        origin=origin,
        attached_entities=sorted(set(attached_entities)),
        line_count=len(text.splitlines()),
        detected_apis=sorted(set(apis)),
        detected_functions=sorted(set(functions)),
        risk_level=risk,  # type: ignore[arg-type]
    )


def _infer_archetype(map_name: str, classname_counts: dict[str, int]) -> MapArchetype:
    lower = map_name.lower()
    if lower.startswith(("ze_", "zm_")):
        return "ze"
    if lower.startswith(("surf_", "kz_", "bhop_", "xc_")):
        return "surf_kz"
    if lower.startswith(("aim_", "awp_", "fy_", "am_", "1v1_")):
        return "aim"
    if lower.startswith(("de_", "cs_")):
        return "competitive"
    if classname_counts.get("func_bomb_target", 0) > 0 or classname_counts.get(
        "func_hostage_rescue", 0
    ) > 0:
        return "competitive"
    return "unknown"


def _register_asset(
    assets: dict[str, AssetEntry],
    path: str,
    *,
    kind: AssetKind | None = None,
    origin: AssetOrigin | None = None,
    size_bytes: int | None = None,
    ref_by: str | None = None,
) -> AssetEntry:
    norm = normalize_asset_path(path)
    entry = assets.get(norm)
    resolved_kind = kind or classify_asset_kind(norm)
    default_strategy: ResolutionStrategy | None = (
        "drop"
        if resolved_kind == "compiled_junk"
        else ("map_to_cs2_native" if norm.startswith("materials/tools/") else None)
    )
    resolved_strategy: ResolutionStrategy = (
        default_strategy
        if default_strategy is not None
        else ("convert_custom" if origin == "pakfile" else "unresolved")
    )
    if entry is None:
        entry = AssetEntry(
            path=norm,
            kind=resolved_kind,
            origin=origin or "missing",
            size_bytes=size_bytes,
            strategy=resolved_strategy,
        )
        assets[norm] = entry
    else:
        if origin is not None and entry.origin == "missing":
            entry.origin = origin
            if origin == "pakfile" and entry.strategy == "unresolved":
                entry.strategy = default_strategy if default_strategy is not None else "convert_custom"
        if size_bytes is not None and entry.size_bytes is None:
            entry.size_bytes = size_bytes
    if ref_by and ref_by not in entry.referenced_by:
        entry.referenced_by.append(ref_by)
    return entry


def _extract_entities_and_lighting(
    vmf: VMF,
    assets: dict[str, AssetEntry],
) -> tuple[EntityGraphIR, LightingIR, dict[str, list[str]], list[tuple[float, float, float]]]:
    nodes: list[EntityNode] = []
    connections: list[EntityConnection] = []
    classname_counts: Counter[str] = Counter()
    vscript_attachments: dict[str, list[str]] = {}
    points: list[tuple[float, float, float]] = []

    lighting = LightingIR()
    sky_name = vmf.spawn.get("skyname")
    if sky_name:
        lighting.skybox_name = str(sky_name)

    for idx, ent in enumerate(vmf.entities):
        kv = {str(k).lower(): str(v) for k, v in ent.items()}
        classname = kv.get("classname", "unknown").lower()
        targetname = kv.get("targetname") or None
        hammerid = kv.get("hammerid") or None
        origin = _parse_vec3(kv.get("origin"))
        if origin is not None:
            points.append(origin)

        model = kv.get("model") or None
        if model and not model.startswith("*"):
            norm_model = normalize_asset_path(model)
            if norm_model.endswith((".vmt", ".spr")):
                if not norm_model.startswith("materials/"):
                    norm_model = f"materials/{norm_model}"
                _register_asset(
                    assets,
                    norm_model,
                    kind="material",
                    ref_by=f"entity:{classname}#{idx}",
                )
            else:
                _register_asset(
                    assets,
                    norm_model,
                    kind="model",
                    ref_by=f"entity:{classname}#{idx}",
                )

        raw_vscripts = kv.get("vscripts", "").strip()
        vscript_list: list[str] = []
        if raw_vscripts:
            for item in raw_vscripts.split():
                norm_script = normalize_asset_path(item)
                if not norm_script.startswith("scripts/vscripts/"):
                    norm_script = f"scripts/vscripts/{norm_script}"
                if not norm_script.endswith(".nut"):
                    norm_script = f"{norm_script}.nut"
                vscript_list.append(norm_script)
                ref_label = f"{classname}({targetname or f'#{idx}'})"
                vscript_attachments.setdefault(norm_script, []).append(ref_label)
                _register_asset(assets, norm_script, kind="script", ref_by=ref_label)

        sound_val = kv.get("message") if classname == "ambient_generic" else None
        if sound_val and "." in sound_val:
            norm_snd = normalize_asset_path(sound_val.lstrip("#*@<>^)!"))
            if not norm_snd.startswith("sound/"):
                norm_snd = f"sound/{norm_snd}"
            _register_asset(assets, norm_snd, kind="sound", ref_by=f"entity:{classname}#{idx}")

        # Register info_overlay (`material`) and infodecal (`texture`) materials for remapping
        for mat_key in ("material", "texture"):
            raw_m = kv.get(mat_key, "").strip()
            if raw_m and classname in {"info_overlay", "infodecal"}:
                norm_m = normalize_asset_path(raw_m)
                if not norm_m.startswith("materials/"):
                    norm_m = f"materials/{norm_m}"
                if not norm_m.endswith(".vmt"):
                    norm_m = f"{norm_m}.vmt"
                _register_asset(assets, norm_m, kind="material", ref_by=f"entity:{classname}#{idx}")

        classname_counts[classname] += 1
        nodes.append(
            EntityNode(
                index=idx,
                classname=classname,
                targetname=targetname,
                hammerid=hammerid,
                origin=origin,
                model=model,
                vscripts=vscript_list,
                kv=kv,
            )
        )

        # Lighting extraction
        if classname == "light_environment":
            lighting.has_light_environment = True
            lighting.sun_angles = kv.get("angles")
            if "pitch" in kv:
                try:
                    lighting.sun_pitch = float(kv["pitch"])
                except ValueError:
                    pass
            lighting.sun_color = kv.get("_light")
            lighting.ambient_color = kv.get("_ambient")
        elif classname == "light":
            lighting.point_light_count += 1
        elif classname == "light_spot":
            lighting.spot_light_count += 1
        elif classname == "env_cubemap":
            lighting.cubemap_count += 1

        # Directed I/O outputs
        for out in ent.outputs:
            try:
                delay_val = float(out.delay)
            except (TypeError, ValueError):
                delay_val = 0.0
            try:
                times_val = int(out.times)
            except (TypeError, ValueError):
                times_val = -1
            connections.append(
                EntityConnection(
                    src_index=idx,
                    src_classname=classname,
                    src_targetname=targetname,
                    output=str(out.output),
                    target=str(out.target),
                    input=str(out.input),
                    param=str(out.params),
                    delay=delay_val,
                    times=times_val,
                )
            )

    graph = EntityGraphIR(
        nodes=nodes,
        connections=connections,
        classname_counts=dict(sorted(classname_counts.items())),
    )
    return graph, lighting, vscript_attachments, points


def _compute_bounds(points: list[tuple[float, float, float]]) -> AABB | None:
    if not points:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    zs = [p[2] for p in points]
    return AABB(
        min_xyz=(min(xs), min(ys), min(zs)),
        max_xyz=(max(xs), max(ys), max(zs)),
    )


def ingest_source1_map(path: Path) -> MapProjectIR:
    """Parse a Source 1 .bsp or .vmf file into the Canonical Map IR."""
    map_path = Path(path).resolve()
    if not map_path.exists():
        raise FileNotFoundError(f"Map file not found: {map_path}")

    suffix = map_path.suffix.lower()
    if suffix not in {".bsp", ".vmf"}:
        raise ValueError(f"Unsupported map format '{suffix}'. Expected .bsp or .vmf.")

    assets: dict[str, AssetEntry] = {}
    materials: dict[str, MaterialIR] = {}
    pak_vscripts: dict[str, str] = {}
    bsp_version: int | None = None
    brush_count = 0
    static_prop_count = 0
    pakfile_entry_count = 0
    extra_points: list[tuple[float, float, float]] = []
    ingest_failures: list[tuple[str, str]] = []
    bsp_cubemap_count = 0
    lightmap_bytes = 0
    bsp_world_bounds: AABB | None = None

    if suffix == ".bsp":
        bsp = BSP(map_path)
        raw_ver = bsp.version
        bsp_version = int(raw_ver.value) if hasattr(raw_ver, "value") else int(raw_ver)
        vmf = bsp.ents
        brush_count = len(bsp.brushes)

        # Static props
        try:
            props = list(bsp.props)
            static_prop_count = len(props)
            for prop in props:
                model_path = normalize_asset_path(str(prop.model))
                _register_asset(assets, model_path, kind="model", ref_by="static_prop")
                extra_points.append((float(prop.origin.x), float(prop.origin.y), float(prop.origin.z)))
        except Exception as exc:  # noqa: BLE001 - surface any lump parse failure
            ingest_failures.append(("static_props", repr(exc)))

        # BSP texture list
        try:
            for tex_name in bsp.textures:
                norm_mat = normalize_asset_path(f"materials/{tex_name}.vmt")
                _register_asset(assets, norm_mat, kind="material", ref_by="bsp_surface")
                materials.setdefault(
                    norm_mat,
                    MaterialIR(
                        path=norm_mat,
                        is_tool_material=norm_mat.startswith("materials/tools/"),
                    ),
                )
        except Exception as exc:  # noqa: BLE001
            ingest_failures.append(("textures", repr(exc)))

        # Compiled cubemaps: vbsp strips env_cubemap entities into the CUBEMAPS lump.
        try:
            bsp_cubemap_count = len(bsp.cubemaps)
        except Exception as exc:  # noqa: BLE001
            ingest_failures.append(("cubemaps", repr(exc)))

        # Baked lightmap size (LDR + HDR lighting lumps) as a proxy for baked lighting richness.
        for lump_id in (BSP_LUMPS.LIGHTING, BSP_LUMPS.LIGHTING_HDR):
            try:
                lightmap_bytes += len(bsp.get_lump(lump_id))
            except Exception:  # noqa: BLE001 - lump may be absent
                pass

        # World bounds from the worldspawn brush model.
        try:
            world_bm = bsp.bmodels.get(bsp.ents.spawn)
            if world_bm is not None:
                mn, mx = world_bm.mins, world_bm.maxes
                bsp_world_bounds = AABB(
                    min_xyz=(float(mn.x), float(mn.y), float(mn.z)),
                    max_xyz=(float(mx.x), float(mx.y), float(mx.z)),
                )
        except Exception as exc:  # noqa: BLE001
            ingest_failures.append(("world_bmodel", repr(exc)))

        # Embedded pakfile contents
        try:
            pak = bsp.pakfile
            infos = pak.infolist()
            pakfile_entry_count = len(infos)
            for info in infos:
                if info.is_dir():
                    continue
                norm = normalize_asset_path(info.filename)
                kind = classify_asset_kind(norm)
                _register_asset(
                    assets,
                    norm,
                    kind=kind,
                    origin="pakfile",
                    size_bytes=info.file_size,
                    ref_by="pakfile",
                )
                if norm.endswith(".vmt"):
                    raw_text = pak.read(info).decode("utf-8", errors="ignore")
                    parsed_mat = _parse_vmt_text(norm, raw_text, origin="pakfile")
                    materials[norm] = parsed_mat
                    if parsed_mat.patch_of is not None:
                        parent = parsed_mat.patch_of
                        _register_asset(assets, parent, kind="material", ref_by=f"patch:{norm}")
                        materials.setdefault(
                            parent,
                            MaterialIR(
                                path=parent,
                                is_tool_material=parent.startswith("materials/tools/"),
                            ),
                        )
                elif norm.endswith(".nut"):
                    pak_vscripts[norm] = pak.read(info).decode("utf-8", errors="ignore")
        except Exception as exc:  # noqa: BLE001
            ingest_failures.append(("pakfile", repr(exc)))
    else:
        with map_path.open("r", encoding="utf-8", errors="ignore") as f:
            tree = Keyvalues.parse(f, filename=str(map_path))
        vmf = VMF.parse(tree)
        brush_count = len(vmf.brushes)
        for brush in vmf.brushes:
            for side in brush.sides:
                mat_name = normalize_asset_path(f"materials/{side.mat}.vmt")
                _register_asset(assets, mat_name, kind="material", ref_by="vmf_brush")
                materials.setdefault(
                    mat_name,
                    MaterialIR(
                        path=mat_name,
                        is_tool_material=mat_name.startswith("materials/tools/"),
                    ),
                )
                for plane_pt in side.planes:
                    extra_points.append((float(plane_pt.x), float(plane_pt.y), float(plane_pt.z)))

    entity_graph, lighting, vscript_attachments, ent_points = _extract_entities_and_lighting(
        vmf, assets
    )
    # Ensure entity-referenced .vmt materials (e.g. infodecal/info_overlay) enter ir.materials
    for asset_path, asset_entry in assets.items():
        if asset_entry.kind == "material" and asset_path.endswith(".vmt"):
            materials.setdefault(
                asset_path,
                MaterialIR(
                    path=asset_path,
                    origin=asset_entry.origin,
                    is_tool_material=asset_path.startswith("materials/tools/"),
                ),
            )
    all_points = ent_points + extra_points
    bounds = bsp_world_bounds or _compute_bounds(all_points)
    if lighting.cubemap_count > 0:
        lighting.cubemap_source = "entity"
    elif bsp_cubemap_count > 0:
        lighting.cubemap_count = bsp_cubemap_count
        lighting.cubemap_source = "bsp_lump"
    lighting.lightmap_bytes = lightmap_bytes

    # Build VScript units combining pakfile scripts and entity-attached scripts
    scripts: list[VScriptUnit] = []
    all_script_paths = sorted(set(pak_vscripts.keys()) | set(vscript_attachments.keys()))
    for script_path in all_script_paths:
        attached = vscript_attachments.get(script_path, [])
        if script_path in pak_vscripts:
            scripts.append(
                _analyze_vscript_source(
                    script_path,
                    pak_vscripts[script_path],
                    origin="pakfile",
                    attached_entities=attached,
                )
            )
        else:
            # Check loose file relative to map directory (helpful for VMF fixtures)
            loose_candidate = map_path.parent / script_path
            if loose_candidate.exists():
                text = loose_candidate.read_text(encoding="utf-8", errors="ignore")
                _register_asset(assets, script_path, kind="script", origin="loose")
                scripts.append(
                    _analyze_vscript_source(
                        script_path, text, origin="loose", attached_entities=attached
                    )
                )
            else:
                scripts.append(
                    VScriptUnit(
                        path=script_path,
                        origin="missing",
                        attached_entities=sorted(set(attached)),
                        risk_level="medium",
                    )
                )

    map_name = map_path.stem
    archetype = _infer_archetype(map_name, entity_graph.classname_counts)
    meta = MapMeta(
        source_path=str(map_path),
        source_format="bsp" if suffix == ".bsp" else "vmf",
        source_engine="csgo" if bsp_version == 21 else "source1",
        bsp_version=bsp_version,
        map_name=map_name,
        map_archetype=archetype,
        world_bounds=bounds,
        brush_count=brush_count,
        static_prop_count=static_prop_count,
        pakfile_entry_count=pakfile_entry_count,
    )

    ir = MapProjectIR(
        meta=meta,
        assets=dict(sorted(assets.items())),
        materials=dict(sorted(materials.items())),
        lighting=lighting,
        entities=entity_graph,
        scripts=scripts,
    )

    for lump, err in ingest_failures:
        ir.add_diagnostic(
            severity="warn",
            code="INGEST_LUMP_FAILED",
            category="geometry",
            message=f"解析 BSP 数据块 `{lump}` 失败：{err}",
            fix_hint="该数据块相关的统计可能不完整；请把地图与报错反馈以便修复解析器。",
        )

    # Surface missing VScript files immediately
    for script in ir.scripts:
        if script.origin == "missing":
            ir.add_diagnostic(
                severity="warn",
                code="VSCRIPT_SOURCE_MISSING",
                category="vscript",
                asset_ref=script.path,
                message=f"实体挂载了 VScript '{script.path}'，但在 pakfile 或同级目录未找到源码。",
                fix_hint="确认该脚本位于 CS:GO 原生 scripts/vscripts/ 目录或补齐自定义 .nut 文件。",
            )

    return ir
