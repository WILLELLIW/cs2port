"""Post-import CS2 .vmap patcher via Valve's dmxconvert.exe.

Fixes three chronic Source 1 -> Source 2 visual failures automatically:
1. Empty/broken `env_sky` skyname (causes pitch-black skybox and zero outdoor IBL).
2. Under-scaled `light_environment` missing `skytexture` & baked flags.
3. Sparse local light probe volumes leaving player viewmodels (hands/knife) pitch black.
"""

from __future__ import annotations

import fnmatch
import math
import re
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field
from srctools import Keyvalues
from srctools.vmf import VMF

from cs2port.emitters.models import discover_vmdl_default_idle_anims
from cs2port.emitters.sounds import strip_soundchars
from cs2port.emitters.weather import (
    emit_weather_particles,
    precipitation_kind,
    weather_vpcf_rel,
)
from cs2port.emitters.ze_bridge import ZeBridgeSummary
from cs2port.env.vpk_index import Cs2AssetIndex
from cs2port.ir.models import MapProjectIR

_SKY_SEMANTIC_RULES: list[tuple[tuple[str, ...], list[str]]] = [
    (
        ("blackout", "overcast", "cloudy", "rain", "storm", "fog"),
        [
            "materials/skybox/sky_overcast_01.vmat",
            "materials/skybox/sky_csgo_cloudy01.vmat",
            "materials/skybox/sky_rain_night_01.vmat",
        ],
    ),
    (
        ("night", "dark", "moon", "midnight"),
        [
            "materials/skybox/sky_rain_night_01.vmat",
            "materials/skybox/light_test_sky_night_basic.vmat",
            "materials/skybox/sky_overcast_01.vmat",
        ],
    ),
    (
        ("italy",),
        [
            "materials/skybox/cs_italy_s2_skybox_2.vmat",
            "materials/skybox/sky_overcast_01.vmat",
        ],
    ),
    (
        ("dust", "desert", "mirage"),
        [
            "materials/skybox/sky_de_dust2.vmat",
            "materials/skybox/sky_de_mirage.vmat",
        ],
    ),
    (
        ("nuke", "train", "industrial"),
        [
            "materials/skybox/sky_de_nuke.vmat",
            "materials/skybox/sky_de_train03.vmat",
        ],
    ),
    (
        ("sunset", "dusk", "cbble"),
        [
            "materials/skybox/sky_cbble_sunset.vmat",
            "materials/skybox/light_test_sky_sunset.vmat",
        ],
    ),
    (
        ("day", "sun", "office", "vertigo"),
        [
            "materials/skybox/sky_cs15_daylight01_hdr.vmat",
            "materials/skybox/sky_de_vertigo.vmat",
            "materials/skybox/sky_ar_baggage_01.vmat",
        ],
    ),
]
_DEFAULT_SKIES = [
    "materials/skybox/sky_overcast_01.vmat",
    "materials/skybox/sky_csgo_cloudy01.vmat",
    "materials/skybox/sky_ar_baggage_01.vmat",
]


AtmosphereMode = Literal["auto", "dark_rain", "overcast", "daylight"]
ResolvedAtmosphereMode = Literal["dark_rain", "overcast", "daylight"]


class FogSpec(BaseModel):
    """Normalized Source 1 distance fog parameters for CS2 `env_gradient_fog`."""

    enabled: bool = False
    color: str = "72 81 88"
    start: float = 1250.0
    end: float = 4000.0
    max_opacity: float = 1.0


class AtmosphereProfile(BaseModel):
    """Resolved lighting, fog, rain, and exposure mood profile for a ported map."""

    mode: ResolvedAtmosphereMode = "daylight"
    has_rain: bool = False
    has_snow: bool = False
    has_ash: bool = False
    sun_luminance: float | None = None
    fog: FogSpec | None = None


class VmapPatchSummary(BaseModel):
    """Summary of automated post-import .vmap sky, lighting, and probe fixes."""

    selected_sky_vmat: str
    atmosphere_mode: ResolvedAtmosphereMode = "daylight"
    patched_lighting_prefab: bool = False
    patched_fog_entities: int = 0
    patched_exposure_volumes: int = 0
    patched_environment_lights: bool = False
    fixed_env_lights: int = 0
    fixed_prop_dynamic_anims: int = 0
    upgraded_prop_physics: int = 0
    fixed_beam_entities: int = 0
    remapped_particles: int = 0
    injected_weather_particles: int = 0
    generated_weather_vpcfs: list[str] = Field(default_factory=list)
    rain_map_params_injected: bool = False
    fixed_dangling_filters: int = 0
    fixed_interactive_buttons: int = 0
    fixed_surf_entities: int = 0
    converted_soundevents: int = 0
    rewritten_sound_io: int = 0
    injected_ze_bridge_entities: int = 0
    rewritten_ze_hud_io: int = 0
    injected_global_probe: bool = False
    injected_probe_count: int = 0
    injected_lightmap_res_volumes: int = 0
    injected_skybox_occluders: int = 0
    skybox_3d_injected: bool = False


def _parse_rgb_intensity(raw: str | None) -> tuple[tuple[int, int, int], float] | None:
    if not raw:
        return None
    parts = str(raw).strip().split()
    if len(parts) < 3:
        return None
    try:
        r, g, b = int(float(parts[0])), int(float(parts[1])), int(float(parts[2]))
        inten = float(parts[3]) if len(parts) >= 4 else 200.0
    except ValueError:
        return None
    return (r, g, b), inten


def extract_vmf_precipitations(vmf_path: Path) -> list[dict[str, Any]]:
    """Extract Source 1 `func_precipitation` brush volumes (rain / snow / ash) from a `.vmf`."""
    if not vmf_path.exists():
        return []
    try:
        with vmf_path.open("r", encoding="utf-8", errors="ignore") as f:
            vmf = VMF.parse(Keyvalues.parse(f))
    except Exception:
        return []

    out: list[dict[str, Any]] = []
    for ent in vmf.entities:
        if str(ent.get("classname", "")).strip().lower() != "func_precipitation":
            continue
        try:
            ptype = int(float(str(ent.get("preciptype", "0")).strip()))
        except ValueError:
            ptype = 0
        try:
            density = float(str(ent.get("renderamt", "50")).strip())
        except ValueError:
            density = 50.0
        targetname = str(ent.get("targetname", "")).strip()
        for s_idx, solid in enumerate(ent.solids):
            bmin, bmax = solid.get_bbox()
            out.append(
                {
                    "targetname": targetname,
                    "solid_index": s_idx,
                    "preciptype": ptype,
                    "density": density,
                    "min_xyz": (float(bmin.x), float(bmin.y), float(bmin.z)),
                    "max_xyz": (float(bmax.x), float(bmax.y), float(bmax.z)),
                }
            )
    return out


def resolve_atmosphere_profile(
    ir: MapProjectIR,
    *,
    raw_vmf: Path | None = None,
    atmosphere: AtmosphereMode = "auto",
) -> AtmosphereProfile:
    """Detect (or apply explicit override for) a map's lighting, fog, and weather atmosphere."""
    has_rain = False
    has_snow = False
    has_ash = False
    sun_lum: float | None = None
    fog: FogSpec | None = None

    # Gather quick entity hints from IR first
    for n in ir.entities.nodes:
        cls = n.classname.lower()
        if cls == "func_precipitation":
            # Default to rain if raw_vmf isn't available to refine preciptype
            has_rain = True

    if raw_vmf is not None and raw_vmf.exists():
        try:
            with raw_vmf.open("r", encoding="utf-8", errors="ignore") as f:
                vmf = VMF.parse(Keyvalues.parse(f))
            has_rain = False
            for ent in vmf.entities:
                cls = str(ent.get("classname", "")).strip().lower()
                if cls == "func_precipitation":
                    try:
                        pt = int(float(str(ent.get("preciptype", "0")).strip()))
                    except ValueError:
                        pt = 0
                    if pt in {0, 4, 6}:
                        has_rain = True
                    elif pt in {1, 3, 7}:
                        has_snow = True
                    elif pt in {2, 5}:
                        has_ash = True
                elif cls == "light_environment" and sun_lum is None:
                    parsed = _parse_rgb_intensity(ent.get("_light"))
                    if parsed is not None:
                        (r, g, b), inten = parsed
                        sun_lum = (max(r, g, b) / 255.0) * (max(0.0, inten) / 255.0)
                elif cls == "env_fog_controller" and fog is None:
                    enabled = str(ent.get("fogenable", "0")).strip().lower() in {"1", "true"}
                    col = str(ent.get("fogcolor", "72 81 88")).strip() or "72 81 88"
                    try:
                        fstart = float(str(ent.get("fogstart", "1250")).strip())
                    except ValueError:
                        fstart = 1250.0
                    try:
                        fend = float(str(ent.get("fogend", "4000")).strip())
                    except ValueError:
                        fend = 4000.0
                    try:
                        fmax = float(str(ent.get("fogmaxdensity", "1")).strip())
                    except ValueError:
                        fmax = 1.0
                    fog = FogSpec(
                        enabled=enabled,
                        color=col,
                        start=fstart,
                        end=max(fstart + 256.0, fend),
                        max_opacity=max(0.05, min(1.0, fmax)),
                    )
        except Exception:
            pass

    if atmosphere in {"dark_rain", "overcast", "daylight"}:
        resolved_mode: ResolvedAtmosphereMode = atmosphere
        return AtmosphereProfile(
            mode=resolved_mode,
            has_rain=has_rain,
            has_snow=has_snow,
            has_ash=has_ash,
            sun_luminance=sun_lum,
            fog=fog,
        )

    # Automatic atmosphere classification from authentic Source 1 lighting + weather + fog
    fog_max_rgb = 255
    if fog is not None and fog.enabled:
        parsed_fog = _parse_rgb_intensity(fog.color)
        if parsed_fog is not None:
            fog_max_rgb = max(parsed_fog[0])

    probe_text = f"{ir.meta.map_name} {ir.lighting.skybox_name or ''}".lower()
    dark_name_hint = any(
        kw in probe_text for kw in ("blackout", "night", "dark", "midnight", "storm", "silent_hill")
    )
    overcast_name_hint = any(
        kw in probe_text for kw in ("overcast", "cloudy", "rain", "borealis", "fog", "winter")
    )

    fog_active = fog is not None and fog.enabled
    if (
        (has_rain and ((sun_lum is not None and sun_lum < 0.28) or fog_max_rgb < 130 or dark_name_hint))
        or (sun_lum is not None and sun_lum < 0.12 and fog_active and fog_max_rgb < 130)
        or (dark_name_hint and (sun_lum is not None and sun_lum < 0.20))
    ):
        resolved_mode = "dark_rain"
    elif (
        has_rain
        or has_snow
        or (fog is not None and fog.enabled and sun_lum is not None and sun_lum < 0.45)
        or overcast_name_hint
    ):
        resolved_mode = "overcast"
    else:
        resolved_mode = "daylight"

    return AtmosphereProfile(
        mode=resolved_mode,
        has_rain=has_rain,
        has_snow=has_snow,
        has_ash=has_ash,
        sun_luminance=sun_lum,
        fog=fog,
    )


def select_cs2_sky_material(
    ir: MapProjectIR,
    cs2_index: Cs2AssetIndex | None = None,
    *,
    sky_override: str | None = None,
    atmosphere_mode: ResolvedAtmosphereMode | None = None,
) -> str:
    """Pick a verified CS2 native skybox .vmat matching the map's mood & legacy skyname."""
    if sky_override:
        cand = sky_override.replace("\\", "/").lower()
        if not cand.startswith("materials/"):
            cand = f"materials/skybox/{cand}"
        if not cand.endswith(".vmat"):
            cand = f"{cand}.vmat"
        return cand

    candidates: list[str] = []
    if atmosphere_mode == "dark_rain":
        candidates.extend(
            [
                "materials/skybox/sky_rain_night_01.vmat",
                "materials/skybox/sky_overcast_01.vmat",
                "materials/skybox/sky_de_train03.vmat",
            ]
        )
    elif atmosphere_mode == "overcast":
        candidates.extend(
            [
                "materials/skybox/sky_overcast_01.vmat",
                "materials/skybox/sky_de_train03.vmat",
                "materials/skybox/sky_csgo_cloudy01.vmat",
            ]
        )

    probe_text = f"{ir.meta.map_name} {ir.lighting.skybox_name or ''}".lower()
    for keywords, skies in _SKY_SEMANTIC_RULES:
        if any(kw in probe_text for kw in keywords):
            candidates.extend(skies)
            break
    candidates.extend(_DEFAULT_SKIES)

    if cs2_index is not None:
        for cand in candidates:
            if cs2_index.has_material(cand):
                return cand
    return candidates[0]


def _convert_vmap_to_kv2(dmxconvert_exe: Path, src_vmap: Path, dst_kv2: Path) -> None:
    proc = subprocess.run(
        [
            str(dmxconvert_exe),
            "-i",
            str(src_vmap.resolve()),
            "-o",
            str(dst_kv2.resolve()),
            "-oe",
            "keyvalues2",
        ],
        cwd=str(dmxconvert_exe.parent),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=60,
        check=False,
    )
    if proc.returncode != 0 or not dst_kv2.exists():
        msg = (proc.stderr or proc.stdout or "").strip()[-400:]
        raise RuntimeError(f"dmxconvert failed on {src_vmap.name}: {msg}")


def patch_lighting_kv2_text(
    kv2_text: str,
    *,
    sky_vmat: str,
    atmosphere_mode: ResolvedAtmosphereMode = "daylight",
    fog_spec: FogSpec | None = None,
) -> str:
    """Patch env_sky, light_environment, env_gradient_fog & exposure in a lighting_prefab.vmap."""
    out = kv2_text

    # 1. Ensure sky_vmat is registered in $prefix_element$ map_asset_references
    if sky_vmat not in out:
        out = re.sub(
            r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
            rf'\1\t\t"{sky_vmat}",\n',
            out,
            count=1,
        )

    # 2. Patch env_sky block: fill empty skyname and calibrate brightness/tint to atmosphere mood
    sky_targetname = "default_sky"
    sky_brightness = (
        "0.55"
        if atmosphere_mode == "dark_rain"
        else ("0.9" if atmosphere_mode == "overcast" else "1.0")
    )
    sky_tint = (
        "150 165 180"
        if atmosphere_mode == "dark_rain"
        else ("215 225 235" if atmosphere_mode == "overcast" else "255 255 255")
    )

    def _fix_env_sky(match: re.Match[str]) -> str:
        nonlocal sky_targetname
        block = match.group(0)
        m_tn = re.search(r'"targetname"\s+"string"\s+"([^"]*)"', block)
        if m_tn and m_tn.group(1).strip():
            sky_targetname = m_tn.group(1).strip()
        elif m_tn:
            block = re.sub(
                r'"targetname"\s+"string"\s+"[^"]*"',
                f'"targetname" "string" "{sky_targetname}"',
                block,
            )
        else:
            block = block.replace(
                '"classname" "string" "env_sky"',
                f'"classname" "string" "env_sky"\n\t\t\t\t\t"targetname" "string" "{sky_targetname}"',
            )
        block = re.sub(
            r'"skyname"\s+"string"\s+"[^"]*"',
            f'"skyname" "string" "{sky_vmat}"',
            block,
        )
        block = re.sub(
            r'"brightnessscale"\s+"string"\s+"[^"]*"',
            f'"brightnessscale" "string" "{sky_brightness}"',
            block,
        )
        if atmosphere_mode != "daylight":
            block = _upsert_kv2_string_prop(block, "tint_color", sky_tint)
        block = re.sub(
            r'"StartDisabled"\s+"string"\s+"[^"]*"',
            '"StartDisabled" "string" "0"',
            block,
        )
        return block

    out = re.sub(
        r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"env_sky"[^}]*\}',
        _fix_env_sky,
        out,
        flags=re.DOTALL,
    )

    # 3. Patch light_environment block according to resolved atmosphere mood
    def _fix_light_env(match: re.Match[str]) -> str:
        block = match.group(0)
        if '"skytexture"' in block:
            block = re.sub(
                r'"skytexture"\s+"string"\s+"[^"]*"',
                f'"skytexture" "string" "{sky_targetname}"',
                block,
            )
        else:
            block = block.replace(
                '"classname" "string" "light_environment"',
                '"classname" "string" "light_environment"\n'
                f'\t\t\t\t\t"skytexture" "string" "{sky_targetname}"',
            )
        if '"skydirectlight"' not in block:
            block = block.replace(
                f'"skytexture" "string" "{sky_targetname}"',
                f'"skytexture" "string" "{sky_targetname}"\n\t\t\t\t\t"skydirectlight" "string" "1"',
            )
        block = re.sub(r'"directlight"\s+"string"\s+"[^"]*"', '"directlight" "string" "1"', block)
        block = re.sub(r'"indirectlight"\s+"string"\s+"[^"]*"', '"indirectlight" "string" "1"', block)
        block = re.sub(r'"rendertocubemaps"\s+"string"\s+"[^"]*"', '"rendertocubemaps" "string" "1"', block)
        if '"baked_light_indexing"' in block:
            block = re.sub(
                r'"baked_light_indexing"\s+"string"\s+"[^"]*"',
                '"baked_light_indexing" "string" "1"',
                block,
            )
        else:
            block = block.replace(
                '"directlight" "string" "1"',
                '"directlight" "string" "1"\n\t\t\t\t\t"baked_light_indexing" "string" "1"',
            )

        m_br = re.search(r'"brightness"\s+"string"\s+"([^"]*)"', block)
        try:
            cur_br = float(m_br.group(1)) if m_br else 0.0
        except ValueError:
            cur_br = 0.0
        m_si = re.search(r'"skyintensity"\s+"string"\s+"([^"]*)"', block)
        try:
            cur_si = float(m_si.group(1)) if m_si else 0.0
        except ValueError:
            cur_si = 0.0

        if atmosphere_mode == "dark_rain":
            # Faithfully preserve moody dark-rain silhouettes (no bright daytime washout),
            # keeping just enough cool overcast/moon directional rim so props & terrain stay legible.
            target_br = "0.28"
            target_si = "0.42"
            block = _upsert_kv2_string_prop(block, "brightness", target_br)
            block = _upsert_kv2_string_prop(block, "skyintensity", target_si)
            block = _upsert_kv2_string_prop(block, "color", "115 135 160")
            block = _upsert_kv2_string_prop(block, "skycolor", "110 125 140")
            block = _upsert_kv2_string_prop(block, "skyambientbounce", "60 72 88")
            min_pitch = 26.0
        elif atmosphere_mode == "overcast":
            if cur_br < 0.65:
                block = _upsert_kv2_string_prop(block, "brightness", "0.70")
            if cur_si < 0.65:
                block = _upsert_kv2_string_prop(block, "skyintensity", "0.75")
            m_col = re.search(r'"color"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', block)
            if m_col and max(int(m_col.group(1)), int(m_col.group(2)), int(m_col.group(3))) < 110:
                block = _upsert_kv2_string_prop(block, "color", "175 190 210")
            m_scol = re.search(r'"skycolor"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', block)
            if m_scol and max(int(m_scol.group(1)), int(m_scol.group(2)), int(m_scol.group(3))) < 130:
                block = _upsert_kv2_string_prop(block, "skycolor", "155 170 190")
            m_sab = re.search(r'"skyambientbounce"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', block)
            if not m_sab or max(int(m_sab.group(1)), int(m_sab.group(2)), int(m_sab.group(3))) == 0:
                block = _upsert_kv2_string_prop(block, "skyambientbounce", "90 100 115")
            min_pitch = 34.0
        else:
            if cur_br < 1.0:
                block = re.sub(
                    r'"brightness"\s+"string"\s+"[^"]*"',
                    '"brightness" "string" "1.5"',
                    block,
                )
            if cur_si < 0.70:
                block = re.sub(
                    r'"skyintensity"\s+"string"\s+"[^"]*"',
                    '"skyintensity" "string" "0.85"',
                    block,
                )
            m_col = re.search(r'"color"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', block)
            if m_col and max(int(m_col.group(1)), int(m_col.group(2)), int(m_col.group(3))) < 110:
                block = re.sub(
                    r'"color"\s+"string"\s+"[^"]*"',
                    '"color" "string" "205 215 230"',
                    block,
                )
            m_scol = re.search(r'"skycolor"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', block)
            if m_scol and max(int(m_scol.group(1)), int(m_scol.group(2)), int(m_scol.group(3))) < 130:
                block = re.sub(
                    r'"skycolor"\s+"string"\s+"[^"]*"',
                    '"skycolor" "string" "165 185 210"',
                    block,
                )
            m_sab = re.search(r'"skyambientbounce"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', block)
            if not m_sab or max(int(m_sab.group(1)), int(m_sab.group(2)), int(m_sab.group(3))) == 0:
                block = _upsert_kv2_string_prop(block, "skyambientbounce", "110 120 135")
            min_pitch = 38.0

        def _lift_pitch(ang_match: re.Match[str]) -> str:
            p, y, r = float(ang_match.group(1)), float(ang_match.group(2)), float(ang_match.group(3))
            if abs(p) < 18.0:
                return f'"angles" "qangle" "{min_pitch:g} {y:g} {r:g}"'
            return ang_match.group(0)

        block = re.sub(
            r'"angles"\s+"qangle"\s+"(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)\s+(-?\d+(?:\.\d+)?)"',
            _lift_pitch,
            block,
        )
        return block

    out = re.sub(
        r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"light_environment"[^}]*\}\s*'
        r'(?:"hitNormal"[^}]*?"angles"\s+"qangle"\s+"[^"]*")?',
        _fix_light_env,
        out,
        flags=re.DOTALL,
    )

    # 4. Fix source1import's quartic env_gradient_fog falloff (exponent=4.0 crushes mid-range fog!)
    target_fog_exp = (
        "1.15"
        if atmosphere_mode == "dark_rain"
        else ("1.35" if atmosphere_mode == "overcast" else "1.5")
    )

    def _fix_gradient_fog(match: re.Match[str]) -> str:
        blk = match.group(0)
        m_exp = re.search(r'"fogfalloffexponent"\s+"string"\s+"([^"]*)"', blk)
        try:
            cur_exp = float(m_exp.group(1)) if m_exp else 4.0
        except ValueError:
            cur_exp = 4.0
        if cur_exp >= 2.5 or atmosphere_mode == "dark_rain":
            blk = _upsert_kv2_string_prop(blk, "fogfalloffexponent", target_fog_exp)
        if atmosphere_mode == "dark_rain":
            blk = _upsert_kv2_string_prop(blk, "StartDisabled", "0")
        return blk

    has_grad_fog = '"classname" "string" "env_gradient_fog"' in out
    if has_grad_fog:
        out = re.sub(
            r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"env_gradient_fog"[^}]*\}',
            _fix_gradient_fog,
            out,
            flags=re.DOTALL,
        )
    elif fog_spec is not None and fog_spec.enabled:
        # Inject native CS2 env_gradient_fog when source1import omitted env_fog_controller
        existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
        nid = (max(existing_ids) + 1) if existing_ids else 700
        fog_blk = _build_kv2_point_entity(
            node_id=nid,
            classname="env_gradient_fog",
            targetname="cs2port_gradient_fog",
            origin="0 0 64",
            extra_props={
                "StartDisabled": "0",
                "fogcolor": fog_spec.color,
                "fogstrength": "1.0",
                "fogmaxopacity": f"{fog_spec.max_opacity:.2f}",
                "fogstart": f"{fog_spec.start:.1f}",
                "fogend": f"{fog_spec.end:.1f}",
                "fogfalloffexponent": target_fog_exp,
                "heightfog": "0",
                "fadetime": "0",
                "farz": "-1",
            },
        )
        world_pos = out.find('"world" "CMapWorld"')
        if world_pos != -1:
            cm = re.search(r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)', out[world_pos:])
            if cm:
                ins = world_pos + cm.end()
                is_empty = out[ins:].lstrip().startswith("]")
                out = out[:ins] + fog_blk + ("\n" if is_empty else ",\n") + out[ins:]

    # 5. Lock master post_processing_volume auto-exposure on dark_rain maps so CS2 doesn't wash
    #    out dark stormy silhouettes into bright grey twilight.
    if atmosphere_mode == "dark_rain" and '"classname" "string" "post_processing_volume"' in out:
        def _fix_postprocess(match: re.Match[str]) -> str:
            blk = match.group(0)
            blk = _upsert_kv2_string_prop(blk, "enableexposure", "1")
            blk = _upsert_kv2_string_prop(blk, "minexposure", "0.75")
            blk = _upsert_kv2_string_prop(blk, "maxexposure", "0.95")
            return blk

        out = re.sub(
            r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"post_processing_volume"[^}]*\}',
            _fix_postprocess,
            out,
            flags=re.DOTALL,
        )

    return out


def _build_box_mesh_kv2(
    *,
    node_id: int,
    origin: tuple[float, float, float],
    half_extents: tuple[float, float, float],
    material: str,
    bake_lighting: bool = True,
    disable_shadows: bool = False,
    physics_type: str = "default",
) -> str:
    """Build a Valve-verified 6-face axis-aligned CMapMesh textured with ``material``."""
    ox, oy, oz = origin
    hx, hy, hz = half_extents
    ref_hex = f"0x{uuid.uuid4().int & ((1 << 64) - 1):016x}"
    # Exact 8-vertex ordering matching Valve addon_template/maps/xxx_mapname_xxx.vmap
    verts = [
        f"{-hx:.1f} {-hy:.1f} {hz:.1f}",
        f"{hx:.1f} {-hy:.1f} {hz:.1f}",
        f"{-hx:.1f} {hy:.1f} {hz:.1f}",
        f"{hx:.1f} {hy:.1f} {-hz:.1f}",
        f"{-hx:.1f} {hy:.1f} {-hz:.1f}",
        f"{hx:.1f} {hy:.1f} {hz:.1f}",
        f"{hx:.1f} {-hy:.1f} {-hz:.1f}",
        f"{-hx:.1f} {-hy:.1f} {-hz:.1f}",
    ]

    t5, t6, t7, t8, t9 = "\t" * 5, "\t" * 6, "\t" * 7, "\t" * 8, "\t" * 9

    def _kv_arr(key: str, typ: str, vals: list[str], indent: str, item_indent: str) -> str:
        body = ",\n".join(f'{item_indent}"{v}"' for v in vals)
        return f'{indent}"{key}" "{typ}" \n{indent}[\n{body}\n{indent}]\n'

    def _stream(name: str, sem: str, flags: int, arr_type: str, vals: list[str]) -> str:
        data_blk = _kv_arr("data", arr_type, vals, t8, t9)
        return (
            f'{t7}"CDmePolygonMeshDataStream"\n'
            f"{t7}{{\n"
            f'{t8}"id" "elementid" "{uuid.uuid4()}"\n'
            f'{t8}"name" "string" "{name}"\n'
            f'{t8}"standardAttributeName" "string" "{sem}"\n'
            f'{t8}"semanticName" "string" "{sem}"\n'
            f'{t8}"semanticIndex" "int" "0"\n'
            f'{t8}"vertexBufferLocation" "int" "0"\n'
            f'{t8}"dataStateFlags" "int" "{flags}"\n'
            f'{t8}"subdivisionBinding" "element" ""\n'
            f"{data_blk}"
            f"{t7}}}"
        )

    def _data_array(key: str, size: int, streams: list[str]) -> str:
        joined = ",\n".join(streams)
        return (
            f'{t5}"{key}" "CDmePolygonMeshDataArray"\n'
            f"{t5}{{\n"
            f'{t6}"id" "elementid" "{uuid.uuid4()}"\n'
            f'{t6}"size" "int" "{size}"\n'
            f'{t6}"streams" "element_array" \n'
            f"{t6}[\n{joined}\n{t6}]\n"
            f"{t5}}}\n\n"
        )

    v_edge = ["0", "1", "22", "15", "8", "14", "6", "18"]
    v_data = [str(i) for i in range(8)]
    e_vert = [
        "1", "0", "5", "1", "2", "5", "1", "6", "3", "4", "6", "3",
        "7", "6", "3", "5", "7", "4", "0", "7", "2", "0", "4", "2",
    ]
    e_opp = [
        "1", "0", "3", "2", "5", "4", "7", "6", "9", "8", "11", "10",
        "13", "12", "15", "14", "17", "16", "19", "18", "21", "20", "23", "22",
    ]
    e_next = [
        "2", "19", "4", "7", "21", "14", "1", "11", "10", "23", "12", "15",
        "17", "6", "9", "3", "18", "8", "20", "13", "22", "0", "16", "5",
    ]
    e_face = [
        "0", "5", "0", "3", "0", "4", "5", "3", "1", "4", "1", "3",
        "1", "5", "4", "3", "2", "1", "2", "5", "2", "0", "2", "4",
    ]
    e_data = [str(i // 2) for i in range(24)]
    e_vdata = [
        "1", "0", "3", "2", "5", "4", "6", "7", "9", "8", "11", "10",
        "13", "12", "14", "15", "17", "16", "19", "18", "21", "20", "23", "22",
    ]
    f_edge = ["21", "17", "22", "15", "14", "6"]
    f_data = [str(i) for i in range(6)]
    uvs = ["0 0"] * 24
    norms = [
        "0 -1 0", "0 0 1", "1 0 0", "0 0 1", "0 1 0", "0 0 1",
        "0 -1 0", "1 0 0", "0 1 0", "0 0 -1", "1 0 0", "0 0 -1",
        "0 -1 0", "0 0 -1", "0 1 0", "1 0 0", "0 0 -1", "-1 0 0",
        "0 -1 0", "-1 0 0", "0 0 1", "-1 0 0", "0 1 0", "-1 0 0",
    ]
    tangs = [
        "1 0 0 -1", "1 0 0 -1", "0 1 0 -1", "1 0 0 -1", "1 0 0 1", "1 0 0 -1",
        "1 0 0 -1", "0 1 0 -1", "1 0 0 1", "1 0 0 1", "0 1 0 -1", "1 0 0 1",
        "1 0 0 -1", "1 0 0 1", "1 0 0 1", "0 1 0 -1", "1 0 0 1", "0 1 0 1",
        "1 0 0 -1", "0 1 0 1", "1 0 0 -1", "0 1 0 1", "1 0 0 1", "0 1 0 1",
    ]
    zeros6 = ["0"] * 6
    zeros12 = ["0"] * 12
    zeros24 = ["0"] * 24
    scales6 = ["0.125 0.125"] * 6
    axis_u = ["1 0 0 0", "1 0 0 0", "0 1 0 0", "0 1 0 0", "1 0 0 0", "1 0 0 0"]
    axis_v = ["0 -1 0 0", "0 -1 0 0", "0 0 -1 0", "0 0 -1 0", "0 0 -1 0", "0 0 -1 0"]

    topo_blocks = "".join(
        [
            _kv_arr("vertexEdgeIndices", "int_array", v_edge, t5, t6),
            _kv_arr("vertexDataIndices", "int_array", v_data, t5, t6),
            _kv_arr("edgeVertexIndices", "int_array", e_vert, t5, t6),
            _kv_arr("edgeOppositeIndices", "int_array", e_opp, t5, t6),
            _kv_arr("edgeNextIndices", "int_array", e_next, t5, t6),
            _kv_arr("edgeFaceIndices", "int_array", e_face, t5, t6),
            _kv_arr("edgeDataIndices", "int_array", e_data, t5, t6),
            _kv_arr("edgeVertexDataIndices", "int_array", e_vdata, t5, t6),
            _kv_arr("faceEdgeIndices", "int_array", f_edge, t5, t6),
            _kv_arr("faceDataIndices", "int_array", f_data, t5, t6),
            _kv_arr(
                "materials",
                "string_array",
                [material],
                t5,
                t6,
            ),
        ]
    )
    vdata_blk = _data_array(
        "vertexData", 8, [_stream("position:0", "position", 3, "vector3_array", verts)]
    )
    fvdata_blk = _data_array(
        "faceVertexData",
        24,
        [
            _stream("texcoord:0", "texcoord", 1, "vector2_array", uvs),
            _stream("normal:0", "normal", 1, "vector3_array", norms),
            _stream("tangent:0", "tangent", 1, "vector4_array", tangs),
        ],
    )
    edata_blk = _data_array(
        "edgeData", 12, [_stream("flags:0", "flags", 3, "int_array", zeros12)]
    )
    fdata_blk = _data_array(
        "faceData",
        6,
        [
            _stream("textureScale:0", "textureScale", 0, "vector2_array", scales6),
            _stream("textureAxisU:0", "textureAxisU", 0, "vector4_array", axis_u),
            _stream("textureAxisV:0", "textureAxisV", 0, "vector4_array", axis_v),
            _stream("materialindex:0", "materialindex", 8, "int_array", zeros6),
            _stream("flags:0", "flags", 3, "int_array", zeros6),
            _stream("lightmapScaleBias:0", "lightmapScaleBias", 1, "int_array", zeros6),
        ],
    )
    subdiv_blk = (
        f'{t5}"subdivisionData" "CDmePolygonMeshSubdivisionData"\n'
        f"{t5}{{\n"
        f'{t6}"id" "elementid" "{uuid.uuid4()}"\n'
        + _kv_arr("subdivisionLevels", "int_array", zeros24, t6, t7)
        + f'{t6}"streams" "element_array" \n{t6}[\n{t6}]\n'
        f"{t5}}}\n\n"
    )

    return (
        '\t\t\t"CMapMesh"\n'
        "\t\t\t{\n"
        f'\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        f'\t\t\t\t"nodeID" "int" "{node_id}"\n'
        f'\t\t\t\t"referenceID" "uint64" "{ref_hex}"\n'
        '\t\t\t\t"children" "element_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"variableTargetKeys" "string_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"variableNames" "string_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"cubeMapName" "string" ""\n'
        '\t\t\t\t"lightGroup" "string" ""\n'
        '\t\t\t\t"visexclude" "bool" "0"\n'
        '\t\t\t\t"disablemerging" "bool" "0"\n'
        '\t\t\t\t"renderwithdynamic" "bool" "0"\n'
        '\t\t\t\t"disableHeightDisplacement" "bool" "0"\n'
        '\t\t\t\t"fademindist" "float" "-1"\n'
        '\t\t\t\t"fademaxdist" "float" "0"\n'
        f'\t\t\t\t"bakelighting" "bool" "{"1" if bake_lighting else "0"}"\n'
        f'\t\t\t\t"precomputelightprobes" "bool" "{"1" if bake_lighting else "0"}"\n'
        '\t\t\t\t"renderToCubemaps" "bool" "1"\n'
        f'\t\t\t\t"emissiveLightingEnabled" "bool" "{"1" if bake_lighting else "0"}"\n'
        '\t\t\t\t"emissiveLightingBoost" "float" "1"\n'
        f'\t\t\t\t"disableShadows" "int" "{"1" if disable_shadows else "0"}"\n'
        '\t\t\t\t"lightingDummy" "bool" "0"\n'
        '\t\t\t\t"smoothingAngle" "float" "40"\n'
        '\t\t\t\t"tintColor" "color" "255 255 255 255"\n'
        '\t\t\t\t"renderAmt" "int" "255"\n'
        f'\t\t\t\t"physicsType" "string" "{physics_type}"\n'
        '\t\t\t\t"physicsGroup" "string" ""\n'
        '\t\t\t\t"physicsInteractsAs" "string" ""\n'
        '\t\t\t\t"physicsInteractsWith" "string" ""\n'
        '\t\t\t\t"physicsInteractsExclude" "string" ""\n'
        '\t\t\t\t"meshData" "CDmePolygonMesh"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"name" "string" "meshData"\n'
        f"{topo_blocks}{vdata_blk}{fvdata_blk}{edata_blk}{fdata_blk}{subdiv_blk}"
        "\t\t\t\t}\n\n"
        '\t\t\t\t"physicsSimplificationOverride" "bool" "0"\n'
        '\t\t\t\t"physicsSimplificationError" "float" "0"\n'
        f'\t\t\t\t"origin" "vector3" "{ox:.1f} {oy:.1f} {oz:.1f}"\n'
        '\t\t\t\t"angles" "qangle" "0 0 0"\n'
        '\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t"transformLocked" "bool" "0"\n'
        '\t\t\t\t"force_hidden" "bool" "0"\n'
        '\t\t\t\t"editorOnly" "bool" "0"\n'
        "\t\t\t}"
    )


def _build_toolslightmapres_mesh_kv2(
    *,
    node_id: int,
    origin: tuple[float, float, float],
    half_extents: tuple[float, float, float],
) -> str:
    """Build a Valve-verified 6-face axis-aligned CMapMesh textured with toolslightmapres.vmat."""
    return _build_box_mesh_kv2(
        node_id=node_id,
        origin=origin,
        half_extents=half_extents,
        material="materials/tools/toolslightmapres.vmat",
        bake_lighting=True,
        disable_shadows=False,
        physics_type="default",
    )


def extract_vmf_skybox_boxes(
    vmf_path: Path,
    *,
    exclude_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None,
) -> list[tuple[tuple[float, float, float], tuple[float, float, float]]]:
    """Extract pure ``tools/toolsskybox`` world brush AABBs from a Source 1 VMF.

    Valve's ``source1import_map_brushexclusionlist.txt`` strips every ``toolsskybox`` brush on
    import. Restoring them with CS2's native ``materials/tools/toolsskybox_occluder.vmat``
    (``sky_occluder.vfx``: non-solid, DoNotCastShadows, visblocker) keeps distant underground
    rooms from bleeding through 3D skybox mountains.
    """
    if not vmf_path.exists():
        return []
    try:
        from srctools import Keyvalues
        from srctools.vmf import VMF

        with vmf_path.open("r", encoding="utf-8", errors="ignore") as f:
            vmf = VMF.parse(Keyvalues.parse(f, filename=str(vmf_path)))
    except Exception:
        return []

    boxes: list[tuple[tuple[float, float, float], tuple[float, float, float]]] = []
    for brush in vmf.brushes:
        mats = [s.mat.replace("\\", "/").strip().lower() for s in brush.sides]
        if not any("toolsskybox" in m for m in mats):
            continue
        if not all("toolsskybox" in m or "toolsnodraw" in m for m in mats):
            continue
        # Only convert strictly axis-aligned 6-face rectangular brushes into AABB boxes.
        # Sloped/angled skybox roofs or corner walls (common on multi-elevation surf/KZ tracks)
        # bloat into giant 3D AABB cubes whose unused corners cut across playable ramps and
        # hide geometry behind blank sky_occluder.vfx walls until the player passes through.
        if len(brush.sides) != 6:
            continue
        try:
            if any(
                max(abs(float(n.x)), abs(float(n.y)), abs(float(n.z))) < 0.999
                for n in (s.normal() for s in brush.sides)
            ):
                continue
            mn, mx = brush.get_bbox()
        except Exception:
            continue
        hx = 0.5 * (float(mx.x) - float(mn.x))
        hy = 0.5 * (float(mx.y) - float(mn.y))
        hz = 0.5 * (float(mx.z) - float(mn.z))
        if hx < 0.5 or hy < 0.5 or hz < 0.5:
            continue
        # Skip horizontal skybox ceiling/floor slabs (Source 1 VBSP leak-sealing caps):
        # capping outdoor areas with visblocker roofs blocks Source 2 VIS3 outside flood-fill
        # and explodes cluster counts / compile RAM; keep vertical horizon curtains only
        # (matching Valve's official `de_cbble` toolsskybox_occluder usage).
        if hz < min(hx, hy) and max(hx, hy) > 128.0:
            continue
        cx = 0.5 * (float(mn.x) + float(mx.x))
        cy = 0.5 * (float(mn.y) + float(mx.y))
        cz = 0.5 * (float(mn.z) + float(mx.z))
        if _point_in_exclude_bbox((cx, cy, cz), exclude_bbox, pad=32.0):
            continue
        boxes.append(((cx, cy, cz), (hx, hy, hz)))
    return boxes


def inject_skybox_occluders_kv2(
    kv2_text: str,
    skybox_boxes: list[tuple[tuple[float, float, float], tuple[float, float, float]]],
) -> tuple[str, int]:
    """Inject ``materials/tools/toolsskybox_occluder.vmat`` CMapMeshes into environment prefab."""
    occ_mat = "materials/tools/toolsskybox_occluder.vmat"
    if not skybox_boxes or occ_mat in kv2_text:
        return kv2_text, 0

    out = re.sub(
        r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
        rf'\1\t\t"{occ_mat}",\n',
        kv2_text,
        count=1,
    )
    out = re.sub(rf'("{re.escape(occ_mat)}"),(\s*\])', r"\1\2", out)

    existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
    next_node_id = (max(existing_ids) + 1) if existing_ids else 12000
    meshes = [
        _build_box_mesh_kv2(
            node_id=next_node_id + idx,
            origin=org,
            half_extents=he,
            material=occ_mat,
            bake_lighting=False,
            disable_shadows=True,
            physics_type="none",
        )
        for idx, (org, he) in enumerate(skybox_boxes)
    ]

    anchor = '"world" "CMapWorld"'
    world_pos = out.find(anchor)
    if world_pos == -1:
        return kv2_text, 0
    children_match = re.search(
        r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)',
        out[world_pos:],
    )
    if not children_match:
        return kv2_text, 0
    insert_at = world_pos + children_match.end()
    rest = out[insert_at:].lstrip()
    is_empty_arr = rest.startswith("]")
    joined = ",\n".join(meshes) + ("\n" if is_empty_arr else ",\n")
    out = out[:insert_at] + joined + out[insert_at:]
    return out, len(meshes)


def _point_in_exclude_bbox(
    pt: tuple[float, float, float],
    exclude_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None,
    *,
    pad: float = 32.0,
) -> bool:
    if exclude_bbox is None:
        return False
    bmin, bmax = exclude_bbox
    return (
        bmin[0] - pad <= pt[0] <= bmax[0] + pad
        and bmin[1] - pad <= pt[1] <= bmax[1] + pad
        and bmin[2] - pad <= pt[2] <= bmax[2] + pad
    )


def inject_lightmap_res_volumes_kv2(
    kv2_text: str,
    ir: MapProjectIR,
    *,
    max_volumes: int = 16,
    exclude_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None,
) -> tuple[str, int]:
    """Inject toolslightmapres.vmat CMapMesh volumes around playable areas to boost VRAD3 density.

    Without toolslightmapres volumes, VRAD3 allocates uniform texel density across distant
    decorative oceans/skybox cliffs, starving playable indoor rooms of lightmap resolution.
    """
    lm_mat = "materials/tools/toolslightmapres.vmat"
    if lm_mat in kv2_text:
        return kv2_text, 0

    # Gather playable entity coordinates (exclude 3D skybox camera / extracted skybox / distant logic)
    pts: list[tuple[float, float, float]] = []
    for n in ir.entities.nodes:
        if n.origin is None:
            continue
        cls = n.classname.lower()
        if cls in {"sky_camera", "env_sky", "light_environment", "shadow_control", "env_fog_controller"}:
            continue
        if _point_in_exclude_bbox(n.origin, exclude_bbox):
            continue
        pts.append(n.origin)

    if not pts:
        if ir.meta.world_bounds is None:
            return kv2_text, 0
        b = ir.meta.world_bounds
        cx = 0.5 * (b.min_xyz[0] + b.max_xyz[0])
        cy = 0.5 * (b.min_xyz[1] + b.max_xyz[1])
        cz = 0.5 * (b.min_xyz[2] + b.max_xyz[2])
        hx = max(256.0, 0.5 * (b.max_xyz[0] - b.min_xyz[0]) + 128.0)
        hy = max(256.0, 0.5 * (b.max_xyz[1] - b.min_xyz[1]) + 128.0)
        hz = max(192.0, 0.5 * (b.max_xyz[2] - b.min_xyz[2]) + 128.0)
        vol_boxes = [((cx, cy, cz), (hx, hy, hz))]
    else:
        chosen: dict[tuple[int, int, int], list[tuple[float, float, float]]] = {}
        for cell_xy, cell_z in ((2560.0, 1024.0), (3584.0, 1536.0), (5120.0, 2048.0)):
            cells: dict[tuple[int, int, int], list[tuple[float, float, float]]] = {}
            for x, y, z in pts:
                key = (
                    int(math.floor(x / cell_xy)),
                    int(math.floor(y / cell_xy)),
                    int(math.floor(z / cell_z)),
                )
                cells.setdefault(key, []).append((x, y, z))
            chosen = cells
            if len(cells) <= max_volumes:
                break
        ordered = sorted(chosen.values(), key=len, reverse=True)[:max_volumes]
        vol_boxes = []
        for grp in ordered:
            xs = [p[0] for p in grp]
            ys = [p[1] for p in grp]
            zs = [p[2] for p in grp]
            cx = 0.5 * (min(xs) + max(xs))
            cy = 0.5 * (min(ys) + max(ys))
            cz = 0.5 * (min(zs) + max(zs))
            hx = max(320.0, 0.5 * (max(xs) - min(xs)) + 224.0)
            hy = max(320.0, 0.5 * (max(ys) - min(ys)) + 224.0)
            hz = max(224.0, 0.5 * (max(zs) - min(zs)) + 160.0)
            vol_boxes.append(((cx, cy, cz), (hx, hy, hz)))

    out = kv2_text
    if lm_mat not in out:
        out = re.sub(
            r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
            rf'\1\t\t"{lm_mat}",\n',
            out,
            count=1,
        )
        # Clean dangling comma if map_asset_references was empty
        out = re.sub(rf'("{re.escape(lm_mat)}"),(\s*\])', r"\1\2", out)

    existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
    next_node_id = (max(existing_ids) + 1) if existing_ids else 8000
    meshes = [
        _build_toolslightmapres_mesh_kv2(
            node_id=next_node_id + idx,
            origin=org,
            half_extents=he,
        )
        for idx, (org, he) in enumerate(vol_boxes)
    ]

    anchor = '"world" "CMapWorld"'
    world_pos = out.find(anchor)
    if world_pos == -1:
        return out, 0
    children_match = re.search(
        r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)',
        out[world_pos:],
    )
    if not children_match:
        return out, 0
    insert_at = world_pos + children_match.end()
    rest = out[insert_at:].lstrip()
    is_empty_arr = rest.startswith("]")
    joined = ",\n".join(meshes) + ("\n" if is_empty_arr else ",\n")
    return out[:insert_at] + joined + out[insert_at:], len(meshes)


def _strip_giant_fallback_lpvs(kv2_text: str, *, max_extent: float = 3072.0) -> str:
    """Remove source1import's giant unvoxelized outdoor fallback LPV (io=-2, flood=0).

    source1import.exe appends a map-spanning env_combined_light_probe_volume (often >12,000u)
    with flood_fill=0 and an outdoor cubemap origin. That monster eats half the VRAD3 LPV Atlas,
    forces 500-700u voxels that bleed skybox sunlight through walls, and overrides indoor rooms.
    Small hand-placed Source 1 cubemap volumes (<= 3072u) are preserved intact.
    """
    if '"env_combined_light_probe_volume"' not in kv2_text:
        return kv2_text

    out = kv2_text
    # Locate each CMapEntity block by matching balanced braces
    marker = '"CMapEntity"'
    pos = 0
    removals: list[tuple[int, int]] = []
    while True:
        idx = out.find(marker, pos)
        if idx == -1:
            break
        brace_open = out.find("{", idx)
        if brace_open == -1:
            break
        depth = 0
        end = -1
        for i in range(brace_open, len(out)):
            ch = out[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end == -1:
            break
        blk = out[idx:end]
        if '"env_combined_light_probe_volume"' in blk:
            m_io = re.search(r'"indoor_outdoor_level"\s+"string"\s+"([^"]*)"', blk)
            m_min = re.search(r'"box_mins"\s+"string"\s+"([^"]*)"', blk)
            m_max = re.search(r'"box_maxs"\s+"string"\s+"([^"]*)"', blk)
            is_giant = False
            if m_io and m_io.group(1).strip() == "-2":
                is_giant = True
            elif m_min and m_max:
                try:
                    bmin = [float(v) for v in m_min.group(1).split()[:3]]
                    bmax = [float(v) for v in m_max.group(1).split()[:3]]
                    if len(bmin) == 3 and len(bmax) == 3:
                        extents = [abs(bmax[k] - bmin[k]) for k in range(3)]
                        if max(extents) > max_extent:
                            is_giant = True
                except ValueError:
                    pass
            if is_giant:
                # Include leading indentation and trailing comma/newline cleanly
                rm_start = idx
                while rm_start > 0 and out[rm_start - 1] in " \t":
                    rm_start -= 1
                rm_end = end
                while rm_end < len(out) and out[rm_end] in " \t":
                    rm_end += 1
                if rm_end < len(out) and out[rm_end] == ",":
                    rm_end += 1
                if rm_end < len(out) and out[rm_end] == "\r":
                    rm_end += 1
                if rm_end < len(out) and out[rm_end] == "\n":
                    rm_end += 1
                removals.append((rm_start, rm_end))
        pos = end

    for s, e in reversed(removals):
        out = out[:s] + out[e:]
    # Clean any dangling comma left right before a closing `]`
    out = re.sub(r",(\s*\])", r"\1", out)
    return out


def _pick_cell_anchor_origin(
    cell_items: list[tuple[int, tuple[float, float, float]]],
    centroid: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Select an authentic open-air entity coordinate inside the cell for cubemap capture."""
    best_prio = min(prio for prio, _ in cell_items)
    cands = [pt for prio, pt in cell_items if prio == best_prio]
    cx, cy, cz = centroid
    return min(
        cands,
        key=lambda p: (p[0] - cx) ** 2 + (p[1] - cy) ** 2 + (p[2] - cz) ** 2,
    )


def _compute_probe_clusters(
    ir: MapProjectIR,
    *,
    max_clusters: int = 48,
    exclude_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None,
    include_outdoor_fallback: bool = True,
) -> list[
    tuple[
        tuple[float, float, float],
        tuple[float, float, float],
        tuple[float, float, float],
        float,
        int,
    ]
]:
    """Tile playable regions into compact, room-anchored 48u LPV + cubemap volumes.

    Returns tuples of `(origin, box_mins, box_maxs, voxel_size, indoor_outdoor_level)` where
    `box_mins` / `box_maxs` are relative to `origin`.

    Why spatial tiling + 1 low-priority outdoor safety-net beats one giant map-spanning LPV:
    1. VRAD3 caps single-volume grid resolution (~52 voxels/axis), crushing a 29,000u box down
       to 500-700u voxels that bleed outdoor skybox sunlight straight through concrete walls.
    2. Capturing each local `io=1` box's cubemap at an actual indoor light/cubemap/spawn coordinate
       prevents indoor dynamic props & viewmodel arms from reflecting outdoor daylight skyboxes.
    3. Appending 1 lowest-priority (`io=-2`, `voxelize=1`, `voxel_size=108.0`) playable-bounds
       safety-net volume ensures sparse outdoor rooftops & perimeter ledges outside local room
       cells never lose LPV coverage (preventing pitch-black weapons) while every `io=1` indoor
       room strictly overrides it.
    """
    weighted_pts: list[tuple[int, tuple[float, float, float]]] = []
    fallback_pts: list[tuple[int, tuple[float, float, float]]] = []
    for n in ir.entities.nodes:
        if n.origin is None:
            continue
        x, y, z = n.origin
        cls = n.classname.lower()
        if cls in {"sky_camera", "env_sky", "light_environment", "shadow_control", "env_fog_controller"}:
            continue
        if _point_in_exclude_bbox((x, y, z), exclude_bbox):
            continue
        if cls == "env_cubemap":
            weighted_pts.append((0, (x, y, z)))
        elif cls in {"light", "light_spot"}:
            # Nudge 16u below ceiling brush so the cubemap camera stays in open room air
            weighted_pts.append((1, (x, y, z - 16.0)))
        elif cls in {
            "info_player_counterterrorist",
            "info_player_terrorist",
            "info_player_start",
            "info_teleport_destination",
        }:
            # Chest/eye height inside playable floor
            weighted_pts.append((1, (x, y, z + 48.0)))
        elif cls.startswith(("prop_", "weapon_", "item_", "hostage_", "info_")):
            weighted_pts.append((2, (x, y, z + 16.0)))
        else:
            # Skip fail-pit triggers (e.g. jail_teleport), logic_*, func_* brush centers when
            # real playable/lighting anchors exist so VRAD3 doesn't bake unlit void LPVs -> NaN.
            fallback_pts.append((2, (x, y, z + 16.0)))

    if not weighted_pts:
        weighted_pts = fallback_pts

    if not weighted_pts:
        if ir.meta.world_bounds is not None:
            b = ir.meta.world_bounds
            pad = 256.0
            cx = (b.min_xyz[0] + b.max_xyz[0]) * 0.5
            cy = (b.min_xyz[1] + b.max_xyz[1]) * 0.5
            cz = (b.min_xyz[2] + b.max_xyz[2]) * 0.5
            hx = max(512.0, (b.max_xyz[0] - b.min_xyz[0]) * 0.5 + pad)
            hy = max(512.0, (b.max_xyz[1] - b.min_xyz[1]) * 0.5 + pad)
            hz = max(384.0, (b.max_xyz[2] - b.min_xyz[2]) * 0.5 + pad)
            vox = 48.0 if max(2.0 * hx, 2.0 * hy) <= 2304.0 else 108.0
            return [((cx, cy, cz), (-hx, -hy, -hz), (hx, hy, hz), vox, 1)]
        return [((0.0, 0.0, 128.0), (-2048.0, -2048.0, -512.0), (2048.0, 2048.0, 512.0), 48.0, 1)]

    local_cap = max(1, max_clusters - 1) if include_outdoor_fallback else max_clusters

    # Pick the finest 3D cell grid that keeps total occupied zones <= local_cap
    chosen_cells: dict[tuple[int, int, int], list[tuple[int, tuple[float, float, float]]]] = {}
    grid_steps = (
        (1536.0, 512.0),
        (1920.0, 640.0),
        (2304.0, 768.0),
        (2880.0, 896.0),
    )
    for cell_xy, cell_z in grid_steps:
        cells: dict[tuple[int, int, int], list[tuple[int, tuple[float, float, float]]]] = {}
        for prio, pt in weighted_pts:
            key = (
                int(math.floor(pt[0] / cell_xy)),
                int(math.floor(pt[1] / cell_xy)),
                int(math.floor(pt[2] / cell_z)),
            )
            cells.setdefault(key, []).append((prio, pt))
        chosen_cells = cells
        if len(cells) <= local_cap:
            break

    # Sort densest / highest-priority cells first and cap at local_cap
    ordered_cells = sorted(
        chosen_cells.values(),
        key=lambda items: (
            sum(1 for prio, _ in items if prio <= 1),
            len(items),
        ),
        reverse=True,
    )[:local_cap]

    boxes: list[
        tuple[
            tuple[float, float, float],
            tuple[float, float, float],
            tuple[float, float, float],
            float,
            int,
        ]
    ] = []
    for items in ordered_cells:
        xs = [p[0] for _, p in items]
        ys = [p[1] for _, p in items]
        zs = [p[2] for _, p in items]
        pad_xy = 256.0
        pad_z = 192.0
        min_x, max_x = min(xs) - pad_xy, max(xs) + pad_xy
        min_y, max_y = min(ys) - pad_xy, max(ys) + pad_xy
        min_z, max_z = min(zs) - pad_z, max(zs) + pad_z

        # Guarantee minimum room coverage around single-entity cells
        if max_x - min_x < 640.0:
            mid = 0.5 * (min_x + max_x)
            min_x, max_x = mid - 320.0, mid + 320.0
        if max_y - min_y < 640.0:
            mid = 0.5 * (min_y + max_y)
            min_y, max_y = mid - 320.0, mid + 320.0
        if max_z - min_z < 384.0:
            mid = 0.5 * (min_z + max_z)
            min_z, max_z = mid - 192.0, mid + 192.0

        centroid = (0.5 * (min_x + max_x), 0.5 * (min_y + max_y), 0.5 * (min_z + max_z))
        ox, oy, oz = _pick_cell_anchor_origin(items, centroid)
        bmins = (min_x - ox, min_y - oy, min_z - oz)
        bmaxs = (max_x - ox, max_y - oy, max_z - oz)
        max_axis = max(max_x - min_x, max_y - min_y, max_z - min_z)
        # CS2 csgo.fgd valid voxel_size choices: 6.0 / 12.0 / 24.0 / 48.0 / 108.0
        # Keep every volume <= 50 voxels per axis so VRAD3 never crushes resolution!
        vox = 48.0 if max_axis <= 2400.0 else 108.0
        boxes.append(((ox, oy, oz), bmins, bmaxs, vox, 1))

    if include_outdoor_fallback:
        all_xs = [p[0] for _, p in weighted_pts]
        all_ys = [p[1] for _, p in weighted_pts]
        all_zs = [p[2] for _, p in weighted_pts]
        fb_min_x, fb_max_x = min(all_xs) - 512.0, max(all_xs) + 512.0
        fb_min_y, fb_max_y = min(all_ys) - 512.0, max(all_ys) + 512.0
        fb_min_z, fb_max_z = min(all_zs) - 384.0, max(all_zs) + 512.0
        # Anchor the outdoor safety-net cubemap near the highest-Z playable point so it captures
        # open rooftop/sky illumination instead of an underground corridor.
        top_pt = max((p for _, p in weighted_pts), key=lambda p: p[2])
        ox, oy, oz = top_pt[0], top_pt[1], min(fb_max_z - 64.0, top_pt[2] + 64.0)
        boxes.append(
            (
                (ox, oy, oz),
                (fb_min_x - ox, fb_min_y - oy, fb_min_z - oz),
                (fb_max_x - ox, fb_max_y - oy, fb_max_z - oz),
                108.0,
                -2,
            )
        )

    return boxes


def _build_lpv_entity_kv2(
    *,
    node_id: int,
    targetname: str,
    origin: tuple[float, float, float],
    box_mins: tuple[float, float, float],
    box_maxs: tuple[float, float, float],
    voxel_size: float,
    io_level: int,
    edge_fade: str,
    bake_far_z: str = "4096.0",
    seed: int = 123456789,
) -> str:
    ox, oy, oz = origin
    mnx, mny, mnz = box_mins
    mxx, mxy, mxz = box_maxs
    ref_hex = f"0x{uuid.uuid4().int & ((1 << 64) - 1):016x}"
    return (
        '\t\t\t"CMapEntity"\n'
        "\t\t\t{\n"
        f'\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        f'\t\t\t\t"nodeID" "int" "{node_id}"\n'
        f'\t\t\t\t"referenceID" "uint64" "{ref_hex}"\n'
        '\t\t\t\t"children" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableTargetKeys" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableNames" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"relayPlugData" "DmePlugList"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"names" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"dataTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"plugTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"descriptions" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"connectionsData" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"entity_properties" "EditGameClassProps"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"classname" "string" "env_combined_light_probe_volume"\n'
        f'\t\t\t\t\t"targetname" "string" "{targetname}"\n'
        '\t\t\t\t\t"StartDisabled" "string" "0"\n'
        '\t\t\t\t\t"cubemaptexture" "string" ""\n'
        f'\t\t\t\t\t"bakefarz" "string" "{bake_far_z}"\n'
        f'\t\t\t\t\t"box_mins" "string" "{mnx:.0f} {mny:.0f} {mnz:.0f}"\n'
        f'\t\t\t\t\t"box_maxs" "string" "{mxx:.0f} {mxy:.0f} {mxz:.0f}"\n'
        f'\t\t\t\t\t"voxel_size" "string" "{voxel_size:.1f}"\n'
        '\t\t\t\t\t"flood_fill" "string" "0"\n'
        '\t\t\t\t\t"voxelize" "string" "1"\n'
        f'\t\t\t\t\t"indoor_outdoor_level" "string" "{io_level}"\n'
        f'\t\t\t\t\t"edge_fade_dists" "string" "{edge_fade}"\n'
        '\t\t\t\t\t"clientSideEntity" "string" "1"\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"hitNormal" "vector3" "0 0 1"\n'
        '\t\t\t\t"isProceduralEntity" "bool" "0"\n'
        f'\t\t\t\t"origin" "vector3" "{ox:.1f} {oy:.1f} {oz:.1f}"\n'
        '\t\t\t\t"angles" "qangle" "0 0 0"\n'
        '\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t"transformLocked" "bool" "0"\n'
        '\t\t\t\t"transformPin" "DmElement"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"name" "string" "transformPin"\n'
        '\t\t\t\t\t"referenceName" "string" ""\n'
        '\t\t\t\t\t"targetReferenceID" "uint64" "0x0"\n'
        '\t\t\t\t\t"offsetOrigin" "vector3" "0 0 0"\n'
        '\t\t\t\t\t"offsetAngles" "qangle" "0 0 0"\n'
        '\t\t\t\t\t"pinAngles" "bool" "1"\n'
        '\t\t\t\t\t"twoWay" "bool" "0"\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"force_hidden" "bool" "0"\n'
        '\t\t\t\t"editorOnly" "bool" "0"\n'
        '\t\t\t\t"customVisGroup" "string" ""\n'
        f'\t\t\t\t"randomSeed" "int" "{seed}"\n'
        "\t\t\t}"
    )


def inject_global_light_probe_kv2(
    kv2_text: str,
    ir: MapProjectIR,
    *,
    exclude_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None,
    include_outdoor_fallback: bool = True,
) -> tuple[str, int]:
    """Replace coarse fallback LPVs with crisp room-anchored 48u LPVs + 1 outdoor safety-net LPV."""
    if "cs2port_global_light_probe" in kv2_text:
        return kv2_text, 0

    cleaned = _strip_giant_fallback_lpvs(kv2_text)
    clusters = _compute_probe_clusters(
        ir,
        exclude_bbox=exclude_bbox,
        include_outdoor_fallback=include_outdoor_fallback,
    )
    existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', cleaned)]
    next_node_id = (max(existing_ids) + 1) if existing_ids else 100

    blocks: list[str] = []
    for idx, (org, bmins, bmaxs, vox, io_level) in enumerate(clusters):
        is_fallback = io_level == -2
        blocks.append(
            _build_lpv_entity_kv2(
                node_id=next_node_id + idx,
                targetname=(
                    "cs2port_global_light_probe_fallback"
                    if is_fallback
                    else f"cs2port_global_light_probe_{idx}"
                ),
                origin=org,
                box_mins=bmins,
                box_maxs=bmaxs,
                voxel_size=vox,
                io_level=io_level,
                edge_fade="64 64 64" if is_fallback else "48 48 32",
                bake_far_z="8192.0" if is_fallback else "4096.0",
                seed=123456789 + idx,
            )
        )

    # Insert right at the start of world.children array
    anchor = '"world" "CMapWorld"'
    world_pos = cleaned.find(anchor)
    if world_pos == -1:
        return cleaned, 0
    children_match = re.search(
        r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)',
        cleaned[world_pos:],
    )
    if not children_match:
        return cleaned, 0
    insert_at = world_pos + children_match.end()
    rest = cleaned[insert_at:].lstrip()
    is_empty_arr = rest.startswith("]")
    joined = ",\n".join(blocks) + ("\n" if is_empty_arr else ",\n")
    patched = cleaned[:insert_at] + joined + cleaned[insert_at:]
    return patched, len(blocks)


def extract_vmf_s1_lights(
    raw_vmf: Path,
) -> list[tuple[tuple[float, float, float], str, float, float, int]]:
    """Read Source 1 light / light_spot (origin, classname, raw_intensity, raw_distance, spawnflags)."""
    if not raw_vmf.exists():
        return []
    try:
        with raw_vmf.open("r", encoding="utf-8", errors="ignore") as f:
            vmf = VMF.parse(Keyvalues.parse(f, filename=str(raw_vmf)))
    except Exception:  # noqa: BLE001
        return []

    records: list[tuple[tuple[float, float, float], str, float, float, int]] = []
    for ent in vmf.entities:
        cls = str(ent.get("classname", "")).lower()
        if cls not in {"light", "light_spot"}:
            continue
        org_parts = str(ent.get("origin", "")).split()
        if len(org_parts) < 3:
            continue
        try:
            origin = (float(org_parts[0]), float(org_parts[1]), float(org_parts[2]))
        except ValueError:
            continue
        raw_light_parts = str(ent.get("_light", "")).split()
        try:
            intensity = float(raw_light_parts[3]) if len(raw_light_parts) >= 4 else 100.0
        except ValueError:
            intensity = 100.0
        try:
            dist = float(str(ent.get("_distance", "0")).strip() or "0")
        except ValueError:
            dist = 0.0
        try:
            sf = int(str(ent.get("spawnflags", "0")).strip() or "0")
        except ValueError:
            sf = 0
        records.append((origin, cls, intensity, dist, sf))
    return records


def _match_s1_light(
    origin: tuple[float, float, float] | None,
    s2_cls: str,
    s1_lights: list[tuple[tuple[float, float, float], str, float, float, int]] | None,
) -> tuple[float, float, int] | None:
    if origin is None or not s1_lights:
        return None
    want_cls = "light_spot" if s2_cls == "light_barn" else "light"
    best: tuple[float, float, float, int] | None = None
    ox, oy, oz = origin
    for (sx, sy, sz), s_cls, inten, dist, sf in s1_lights:
        if s_cls != want_cls:
            continue
        d2 = (ox - sx) ** 2 + (oy - sy) ** 2 + (oz - sz) ** 2
        if d2 <= 25.0 and (best is None or d2 < best[0]):
            best = (d2, inten, dist, sf)
    if best is None:
        return None
    return best[1], best[2], best[3]


def _set_kv2_string_prop(block: str, key: str, value: str) -> str:
    pattern = rf'"{re.escape(key)}"\s+"string"\s+"[^"]*"'
    if re.search(pattern, block):
        return re.sub(pattern, lambda _: f'"{key}" "string" "{value}"', block, count=1)
    return block


def _upsert_kv2_string_prop(block: str, key: str, value: str) -> str:
    pattern = rf'"{re.escape(key)}"\s+"string"\s+"[^"]*"'
    if re.search(pattern, block):
        return re.sub(pattern, lambda _: f'"{key}" "string" "{value}"', block, count=1)
    idx = block.rfind("}")
    if idx < 0:
        return block
    return block[:idx] + f'\t"{key}" "string" "{value}"\n' + block[idx:]


def _remove_kv2_string_prop(block: str, key: str) -> str:
    return re.sub(rf'^[ \t]*"{re.escape(key)}"\s+"string"\s+"[^"]*"\r?\n?', "", block, flags=re.MULTILINE)


def _soften_s1_linear_color(r: int, g: int, b: int) -> tuple[int, int, int, float]:
    """Compensate Source 1 gamma-space neon RGBs for Source 2's linear (c/255)^2.2 GI saturation."""
    mx = max(r, g, b, 1)
    mn = min(r, g, b)
    sat = (mx - mn) / mx
    if sat <= 0.55:
        return r, g, b, sat
    # Gently pull pure 0-channels upward toward luminance so red/green/cyan stay moody, not neon
    blend = 0.32 * ((sat - 0.55) / 0.45)
    nr = min(255, int(round(r + (mx - r) * blend)))
    ng = min(255, int(round(g + (mx - g) * blend)))
    nb = min(255, int(round(b + (mx - b) * blend)))
    return nr, ng, nb, sat


def patch_environment_lights_kv2(
    kv2_text: str,
    *,
    s1_lights: list[tuple[tuple[float, float, float], str, float, float, int]] | None = None,
) -> tuple[str, int]:
    """Repair source1import.exe's broken indoor light_omni2 & light_barn entities.

    Fixes four systematic Source 1 -> Source 2 lighting defects:
    1. Respects Source 1 `spawnflags & 1` ("Initially Dark") so alarm/boss lights aren't baked ON.
    2. Eliminates `"brightness" "nan"` and restores crushed light_omni2 / light_barn lumens & range.
    3. Keeps tiny saturated indicator LEDs & short-`_distance` colored accents localized.
    4. Gently desaturates extreme Source 1 neon RGBs for Source 2's linear PBR bounce space.
    """
    fixed_count = 0

    def _fix_light_entity(match: re.Match[str]) -> str:
        nonlocal fixed_count
        full_block = match.group(0)
        props_block = match.group(1)
        tail = match.group(2)

        m_cls = re.search(r'"classname"\s+"string"\s+"(light_omni2|light_barn)"', props_block)
        if not m_cls:
            return full_block
        cls = m_cls.group(1)

        m_br = re.search(r'"brightness"\s+"string"\s+"([^"]*)"', props_block)
        m_lum = re.search(r'"brightness_lumens"\s+"string"\s+"([^"]*)"', props_block)
        m_rng = re.search(r'"range"\s+"string"\s+"([^"]*)"', props_block)
        m_col = re.search(r'"color"\s+"string"\s+"(\d+)\s+(\d+)\s+(\d+)"', props_block)
        m_org = re.search(r'"origin"\s+"vector3"\s+"([^"]+)"', tail)

        br_raw = m_br.group(1).strip().lower() if m_br else ""
        is_nan_br = br_raw in {"nan", "-nan", "inf", "-inf", "1.#qnan", "-1.#ind"}
        try:
            cur_lumens = float(m_lum.group(1)) if m_lum else 0.0
        except ValueError:
            cur_lumens = 0.0
        try:
            cur_range = float(m_rng.group(1)) if m_rng else 0.0
        except ValueError:
            cur_range = 0.0

        origin: tuple[float, float, float] | None = None
        if m_org:
            op = m_org.group(1).split()
            if len(op) >= 3:
                try:
                    origin = (float(op[0]), float(op[1]), float(op[2]))
                except ValueError:
                    origin = None

        matched = _match_s1_light(origin, cls, s1_lights)
        raw_intensity = matched[0] if matched is not None else None
        raw_dist = matched[1] if matched is not None else 0.0
        raw_sf = matched[2] if matched is not None else 0

        new_props = props_block
        changed = False

        # 1. Disable lights marked "Initially Dark" (spawnflags & 1) in Source 1
        if raw_sf & 1:
            new_props = _set_kv2_string_prop(new_props, "enabled", "0")
            changed = True

        # 2. Gently soften extreme Source 1 neon RGB colors for VRAD3 linear-space GI
        sat = 0.0
        if m_col:
            r0, g0, b0 = int(m_col.group(1)), int(m_col.group(2)), int(m_col.group(3))
            nr, ng, nb, sat = _soften_s1_linear_color(r0, g0, b0)
            if (nr, ng, nb) != (r0, g0, b0):
                new_props = _set_kv2_string_prop(new_props, "color", f"{nr} {ng} {nb}")
                changed = True

        # 3. Repair NaN / crushed brightness & preserve localized saturated accents
        if cls == "light_omni2":
            is_tiny_colored_accent = (
                sat > 0.70 and raw_intensity is not None and raw_intensity <= 15.0
            )
            is_short_colored_accent = sat > 0.70 and 0.0 < raw_dist <= 160.0
            if is_tiny_colored_accent:
                target_lumens = min(cur_lumens if cur_lumens > 0 else 600.0, 600.0)
                target_range = min(cur_range if cur_range > 0 else 240.0, 240.0)
                ev = math.log2(max(target_lumens, 1.0) / 1000.0)
                legacy = target_lumens / 1000.0
                new_props = _set_kv2_string_prop(
                    new_props, "brightness_lumens", f"{int(round(target_lumens))}"
                )
                new_props = _set_kv2_string_prop(new_props, "brightness", f"{ev:.4f}")
                new_props = _set_kv2_string_prop(new_props, "brightness_legacy", f"{legacy:.4f}")
                new_props = _set_kv2_string_prop(new_props, "range", f"{target_range:.2f}")
                changed = True
            elif is_short_colored_accent:
                base_i = raw_intensity if raw_intensity is not None else 30.0
                target_lumens = min(1200.0, max(650.0, 450.0 + base_i * 12.0))
                target_range = max(raw_dist, 180.0)
                ev = math.log2(max(target_lumens, 1.0) / 1000.0)
                legacy = target_lumens / 1000.0
                new_props = _set_kv2_string_prop(
                    new_props, "brightness_lumens", f"{int(round(target_lumens))}"
                )
                new_props = _set_kv2_string_prop(new_props, "brightness", f"{ev:.4f}")
                new_props = _set_kv2_string_prop(new_props, "brightness_legacy", f"{legacy:.4f}")
                new_props = _set_kv2_string_prop(new_props, "range", f"{target_range:.2f}")
                changed = True
            elif is_nan_br or (cur_range > 0.0 and cur_range <= 96.0):
                if raw_intensity is not None and raw_intensity < 10.0 and 0.0 < raw_dist <= 96.0:
                    target_lumens = max(cur_lumens, 1600.0)
                    target_range = max(cur_range, 360.0)
                else:
                    base_i = raw_intensity if raw_intensity is not None else 50.0
                    # Slightly cap saturated colored fills so they don't overpower neutral lighting
                    cap = 2600.0 if sat > 0.70 else 4800.0
                    target_lumens = max(cur_lumens, min(cap, max(2000.0, 1600.0 + base_i * 20.0)))
                    target_range = max(cur_range, 512.0) if cur_range > 0.0 else cur_range
                ev = math.log2(max(target_lumens, 1.0) / 1000.0)
                legacy = target_lumens / 1000.0
                new_props = _set_kv2_string_prop(
                    new_props, "brightness_lumens", f"{int(round(target_lumens))}"
                )
                new_props = _set_kv2_string_prop(new_props, "brightness", f"{ev:.4f}")
                new_props = _set_kv2_string_prop(new_props, "brightness_legacy", f"{legacy:.4f}")
                if target_range > cur_range:
                    new_props = _set_kv2_string_prop(new_props, "range", f"{target_range:.2f}")
                changed = True

        elif cls == "light_barn":
            if is_nan_br or cur_lumens < 450.0 or (0.0 < cur_range < 512.0):
                base_i = raw_intensity if raw_intensity is not None else 200.0
                target_lumens = max(cur_lumens, min(950.0, max(520.0, 350.0 + base_i * 1.1)))
                target_range = max(cur_range, 640.0) if cur_range > 0.0 else 640.0
                ev = math.log2(max(target_lumens, 1.0) / 250.0)
                legacy = target_lumens / 250.0
                new_props = _set_kv2_string_prop(
                    new_props, "brightness_lumens", f"{int(round(target_lumens))}"
                )
                new_props = _set_kv2_string_prop(new_props, "brightness", f"{ev:.4f}")
                new_props = _set_kv2_string_prop(new_props, "brightness_legacy", f"{legacy:.4f}")
                if target_range > cur_range:
                    new_props = _set_kv2_string_prop(new_props, "range", f"{int(round(target_range))}")
                new_props = _set_kv2_string_prop(new_props, "bouncescale", "1.4")
                changed = True

        if changed:
            fixed_count += 1
            return new_props + tail
        return full_block

    patched = re.sub(
        r'("entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"(?:light_omni2|light_barn)"[^}]*\})'
        r'(\s*"hitNormal"[^}]*?"origin"\s+"vector3"\s+"[^"]*")',
        _fix_light_entity,
        kv2_text,
        flags=re.DOTALL,
    )
    return patched, fixed_count


def patch_prop_dynamic_anims_kv2(
    kv2_text: str,
    vmdl_idle_anims: dict[str, tuple[str, bool]],
) -> tuple[str, int]:
    """Configure legacy Source 1 animated prop_dynamic entities to play their idle sequence in CS2.

    `source1import.exe` leaves `use_animgraph = "1"` and `StartingAnim = ""` on imported
    `prop_dynamic` entities. In CS2, `use_animgraph = "1"` ignores `StartingAnim` and can break
    legacy `SetAnimation` I/O, while Maya Y-up models render sideways in bind pose unless their
    initial sequence plays on spawn. Leave `IdleAnim` empty so scripted `SetAnimation(open)` holds.
    """
    if not vmdl_idle_anims or '"prop_dynamic"' not in kv2_text:
        return kv2_text, 0

    fixed = 0

    def _fix_prop(match: re.Match[str]) -> str:
        nonlocal fixed
        props_block = match.group(0)
        m_mdl = re.search(r'"model"\s+"string"\s+"([^"]+)"', props_block)
        if not m_mdl:
            return props_block
        mdl_key = m_mdl.group(1).replace("\\", "/").strip().lower()
        info = vmdl_idle_anims.get(mdl_key)
        if info is None:
            return props_block
        idle_name, is_looping = info
        new_block = _set_kv2_string_prop(props_block, "use_animgraph", "0")
        m_start = re.search(r'"StartingAnim"\s+"string"\s+"([^"]*)"', new_block)
        if m_start is None or m_start.group(1).strip() == "":
            new_block = _set_kv2_string_prop(new_block, "StartingAnim", idle_name)
            loop_mode = "ANIM_LOOP_MODE_LOOPING" if is_looping else "ANIM_LOOP_MODE_NOT_LOOPING"
            new_block = _set_kv2_string_prop(new_block, "StartingAnimationLoopMode", loop_mode)
        if new_block != props_block:
            fixed += 1
        return new_block

    patched = re.sub(
        r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"prop_dynamic"[^}]*\}',
        _fix_prop,
        kv2_text,
        flags=re.DOTALL,
    )
    return patched, fixed


def patch_audio_entities_kv2(
    kv2_text: str,
    message_to_event: dict[str, str],
) -> tuple[str, int, set[str]]:
    """Convert imported ambient_generic entities to CS2 point_soundevent bound to soundevents_addon."""
    if not message_to_event or '"ambient_generic"' not in kv2_text:
        return kv2_text, 0, set()

    converted = 0
    converted_targets: set[str] = set()

    def _convert_ambient(match: re.Match[str]) -> str:
        nonlocal converted
        props = match.group(0)
        m_msg = re.search(r'"message"\s+"string"\s+"([^"]*)"', props)
        if not m_msg:
            return props
        clean_msg, _ = strip_soundchars(m_msg.group(1))
        event_name = message_to_event.get(clean_msg.lower())
        if not event_name:
            return props

        m_tn = re.search(r'"targetname"\s+"string"\s+"([^"]*)"', props)
        if m_tn and m_tn.group(1).strip():
            converted_targets.add(m_tn.group(1).strip().lower())

        m_sf = re.search(r'"spawnflags"\s+"string"\s+"([^"]*)"', props)
        try:
            sf = int(float(m_sf.group(1).strip())) if m_sf and m_sf.group(1).strip() else 0
        except ValueError:
            sf = 0
        start_on_spawn = "0" if (sf & 16) else "1"
        entity_idx_sel = "0" if (sf & 1) else "1"

        m_src = re.search(r'"SourceEntityName"\s+"string"\s+"([^"]*)"', props)
        src_ent = m_src.group(1).strip() if m_src else ""

        new_props = _set_kv2_string_prop(props, "classname", "point_soundevent")
        new_props = _remove_kv2_string_prop(new_props, "message")
        new_props = _upsert_kv2_string_prop(new_props, "soundName", event_name)
        new_props = _upsert_kv2_string_prop(new_props, "startOnSpawn", start_on_spawn)
        new_props = _upsert_kv2_string_prop(new_props, "stopOnNew", "1")
        new_props = _upsert_kv2_string_prop(new_props, "toLocalPlayer", "0")
        new_props = _upsert_kv2_string_prop(new_props, "entityIndexSelection", entity_idx_sel)
        if src_ent:
            new_props = _upsert_kv2_string_prop(new_props, "sourceEntityName", src_ent)
        converted += 1
        return new_props

    patched = re.sub(
        r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*"classname"\s+"string"\s+"ambient_generic"[^}]*\}',
        _convert_ambient,
        kv2_text,
        flags=re.DOTALL,
    )
    return patched, converted, converted_targets


def rewrite_soundevent_connections_kv2(
    kv2_text: str,
    converted_targets: set[str],
) -> tuple[str, int]:
    """Rewrite legacy ambient_generic I/O (PlaySound / Volume 0 / StopSound) to point_soundevent."""
    if not converted_targets or '"DmeConnectionData"' not in kv2_text:
        return kv2_text, 0

    rewritten = 0

    def _matches_target(tgt: str) -> bool:
        low = tgt.strip().lower()
        if not low:
            return False
        if low in converted_targets:
            return True
        if "*" in low:
            return any(fnmatch.fnmatchcase(cand, low) for cand in converted_targets)
        return False

    def _fix_conn(match: re.Match[str]) -> str:
        nonlocal rewritten
        blk = match.group(0)
        m_tgt = re.search(r'"targetName"\s+"string"\s+"([^"]*)"', blk)
        m_inp = re.search(r'"inputName"\s+"string"\s+"([^"]*)"', blk)
        if not (m_tgt and m_inp) or not _matches_target(m_tgt.group(1)):
            return blk

        inp_low = m_inp.group(1).strip().lower()
        m_par = re.search(r'"overrideParam"\s+"string"\s+"([^"]*)"', blk)
        param = m_par.group(1).strip() if m_par else ""

        new_inp: str | None = None
        if inp_low in {"playsound", "togglesound"}:
            new_inp = "StartSound"
        elif inp_low in {"stopsound", "fadeout"}:
            new_inp = "StopSound"
        elif inp_low == "volume":
            try:
                val = float(param) if param else 0.0
            except ValueError:
                val = 0.0
            new_inp = "StopSound" if val <= 0.01 else "StartSound"

        if new_inp is None:
            return blk
        new_blk = _set_kv2_string_prop(blk, "inputName", new_inp)
        new_blk = _set_kv2_string_prop(new_blk, "overrideParam", "")
        if new_blk != blk:
            rewritten += 1
        return new_blk

    patched = re.sub(
        r'"DmeConnectionData"\s*\{[^}]*\}',
        _fix_conn,
        kv2_text,
        flags=re.DOTALL,
    )
    return patched, rewritten


def _build_kv2_point_entity(
    *,
    node_id: int,
    classname: str,
    targetname: str,
    extra_props: dict[str, str],
    origin: str = "0 0 64",
    seed: int = 234567890,
) -> str:
    ref_hex = f"0x{uuid.uuid4().int & ((1 << 64) - 1):016x}"
    prop_lines = [
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"',
        f'\t\t\t\t\t"classname" "string" "{classname}"',
        f'\t\t\t\t\t"targetname" "string" "{targetname}"',
    ]
    for k, v in extra_props.items():
        prop_lines.append(f'\t\t\t\t\t"{k}" "string" "{v}"')
    props_joined = "\n".join(prop_lines)
    return (
        '\t\t\t"CMapEntity"\n'
        "\t\t\t{\n"
        f'\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        f'\t\t\t\t"nodeID" "int" "{node_id}"\n'
        f'\t\t\t\t"referenceID" "uint64" "{ref_hex}"\n'
        '\t\t\t\t"children" "element_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"variableTargetKeys" "string_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"variableNames" "string_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"relayPlugData" "DmePlugList"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"names" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"dataTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"plugTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"descriptions" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"connectionsData" "element_array" \n\t\t\t\t[\n\t\t\t\t]\n'
        '\t\t\t\t"entity_properties" "EditGameClassProps"\n'
        "\t\t\t\t{\n"
        f"{props_joined}\n"
        "\t\t\t\t}\n\n"
        '\t\t\t\t"hitNormal" "vector3" "0 0 1"\n'
        '\t\t\t\t"isProceduralEntity" "bool" "0"\n'
        f'\t\t\t\t"origin" "vector3" "{origin}"\n'
        '\t\t\t\t"angles" "qangle" "0 0 0"\n'
        '\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t"transformLocked" "bool" "0"\n'
        '\t\t\t\t"transformPin" "DmElement"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"name" "string" "transformPin"\n'
        '\t\t\t\t\t"referenceName" "string" ""\n'
        '\t\t\t\t\t"targetReferenceID" "uint64" "0x0"\n'
        '\t\t\t\t\t"offsetOrigin" "vector3" "0 0 0"\n'
        '\t\t\t\t\t"offsetAngles" "qangle" "0 0 0"\n'
        '\t\t\t\t\t"pinAngles" "bool" "1"\n'
        '\t\t\t\t\t"twoWay" "bool" "0"\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"force_hidden" "bool" "0"\n'
        '\t\t\t\t"editorOnly" "bool" "0"\n'
        '\t\t\t\t"customVisGroup" "string" ""\n'
        f'\t\t\t\t"randomSeed" "int" "{seed}"\n'
        "\t\t\t}"
    )


def patch_ze_bridge_kv2(
    kv2_text: str,
    bridge: ZeBridgeSummary,
    *,
    inject_entities: bool = True,
) -> tuple[str, int, int]:
    """Inject point_script + custom_hud_layout into gameplay.vmap and rewire game_text/equip I/O."""
    if not bridge.enabled:
        return kv2_text, 0, 0

    out = kv2_text
    injected = 0

    if inject_entities and '"cs2port_ze_script"' not in out:
        existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
        next_node_id = (max(existing_ids) + 1) if existing_ids else 9000
        ent_blocks: list[str] = []
        if bridge.bridge_js_rel:
            vjs_rel = bridge.bridge_js_rel[:-3] + ".vjs"
            ent_blocks.append(
                _build_kv2_point_entity(
                    node_id=next_node_id,
                    classname="point_script",
                    targetname="cs2port_ze_script",
                    extra_props={"cs_script": vjs_rel},
                    seed=234567891,
                )
            )
            next_node_id += 1
        if bridge.hud_xml_rel:
            vxml_rel = bridge.hud_xml_rel[:-4] + ".vxml"
            ent_blocks.append(
                _build_kv2_point_entity(
                    node_id=next_node_id,
                    classname="custom_hud_layout",
                    targetname="cs2port_hud_layout",
                    extra_props={"layout": vxml_rel, "observable": ""},
                    seed=234567892,
                )
            )
        if ent_blocks:
            anchor = '"world" "CMapWorld"'
            world_pos = out.find(anchor)
            if world_pos != -1:
                children_match = re.search(
                    r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)',
                    out[world_pos:],
                )
                if children_match:
                    insert_at = world_pos + children_match.end()
                    rest = out[insert_at:].lstrip()
                    is_empty_arr = rest.startswith("]")
                    joined = ",\n".join(ent_blocks) + ("\n" if is_empty_arr else ",\n")
                    out = out[:insert_at] + joined + out[insert_at:]
                    injected = len(ent_blocks)

    rewritten = 0

    def _rewire_conn(match: re.Match[str]) -> str:
        nonlocal rewritten
        blk = match.group(0)
        m_tgt = re.search(r'"targetName"\s+"string"\s+"([^"]*)"', blk)
        m_inp = re.search(r'"inputName"\s+"string"\s+"([^"]*)"', blk)
        if not (m_tgt and m_inp):
            return blk
        tgt_low = m_tgt.group(1).strip().lower()
        inp_low = m_inp.group(1).strip().lower()
        m_par = re.search(r'"overrideParam"\s+"string"\s+"([^"]*)"', blk)
        param = m_par.group(1) if m_par else ""

        script_input: str | None = None
        if tgt_low in bridge.display_key_by_target:
            if inp_low in {"display", "showhudhint"}:
                script_input = bridge.display_key_by_target[tgt_low]
            elif inp_low == "hidehudhint":
                script_input = bridge.hide_key_by_target.get(tgt_low)
            elif inp_low == "settext":
                script_input = bridge.settext_key_by_pair.get(f"{tgt_low}::{param}")
        elif tgt_low in bridge.equip_key_by_target:
            if inp_low in {"use", "triggerforactivatedplayer", "triggerforallplayers"}:
                script_input = bridge.equip_key_by_target[tgt_low]
        elif inp_low == "command":
            script_input = bridge.say_key_by_pair.get(f"{tgt_low}::{param}")

        if script_input is None:
            return blk
        new_blk = _set_kv2_string_prop(blk, "targetName", "cs2port_ze_script")
        new_blk = _set_kv2_string_prop(new_blk, "inputName", "RunScriptInput")
        new_blk = _set_kv2_string_prop(new_blk, "overrideParam", script_input)
        if new_blk != blk:
            rewritten += 1
        return new_blk

    if '"DmeConnectionData"' in out:
        out = re.sub(r'"DmeConnectionData"\s*\{[^}]*\}', _rewire_conn, out, flags=re.DOTALL)
    return out, injected, rewritten


def patch_dangling_filters_kv2(
    kv2_text: str,
    valid_targetnames: set[str],
) -> tuple[str, int]:
    """Clear `filtername`/`damagefilter` properties referencing non-existent entities in KV2.

    Source 1 treats an unresolved filter entity handle (`m_hFilter == NULL`) as pass-through,
    whereas CS2 Source 2 fails closed and permanently blocks every trigger with a missing
    `filtername` (common in GMod/CS:S->CS:GO ZE maps with leftover `filtername = human_only`).
    """
    if '"filtername"' not in kv2_text and '"damagefilter"' not in kv2_text:
        return kv2_text, 0

    valid_low = {t.strip().lower() for t in valid_targetnames if t and t.strip()}
    fixed = 0

    def _clear_dangling(match: re.Match[str]) -> str:
        nonlocal fixed
        prefix = match.group(1)
        raw_val = match.group(2).strip()
        if not raw_val or raw_val.startswith("!") or "*" in raw_val:
            return match.group(0)
        norm = raw_val.removeprefix("[PR#]").strip().lower()
        if norm in valid_low:
            return match.group(0)
        fixed += 1
        return f'{prefix}""'

    patched = re.sub(
        r'("(?:filtername|damagefilter)"\s+"string"\s+)"([^"]+)"',
        _clear_dangling,
        kv2_text,
    )
    return patched, fixed


def _expand_mesh_vertex_positions_kv2(entity_blk: str, pad: float = 2.0) -> str:
    """Expand a CDmePolygonMesh's `vertexData` `vector3_array` outward by `pad` units per axis."""
    vd_pos = entity_blk.find('"vertexData" "CDmePolygonMeshDataArray"')
    if vd_pos == -1:
        return entity_blk
    m = re.search(
        r'("data"\s+"vector3_array"\s*\r?\n\s*\[\r?\n)(.*?)(\r?\n\s*\])',
        entity_blk[vd_pos:],
        flags=re.DOTALL,
    )
    if not m:
        return entity_blk
    raw_vecs = re.findall(r'"([^"]+)"', m.group(2))
    pts: list[tuple[float, float, float]] = []
    for rv in raw_vecs:
        parts = rv.split()
        if len(parts) != 3:
            return entity_blk
        try:
            pts.append((float(parts[0]), float(parts[1]), float(parts[2])))
        except ValueError:
            return entity_blk
    if not pts:
        return entity_blk
    cx = sum(p[0] for p in pts) / len(pts)
    cy = sum(p[1] for p in pts) / len(pts)
    cz = sum(p[2] for p in pts) / len(pts)

    def _pad_axis(v: float, c: float) -> float:
        if v > c + 1e-4:
            return v + pad
        if v < c - 1e-4:
            return v - pad
        return v

    new_body = m.group(2)
    idx_iter = iter(
        f"{_pad_axis(x, cx):g} {_pad_axis(y, cy):g} {_pad_axis(z, cz):g}" for x, y, z in pts
    )
    new_body = re.sub(r'"[^"]+"', lambda _: f'"{next(idx_iter)}"', new_body)
    abs_start = vd_pos + m.start(2)
    abs_end = vd_pos + m.end(2)
    return entity_blk[:abs_start] + new_body + entity_blk[abs_end:]


def patch_interactive_buttons_kv2(kv2_text: str) -> tuple[str, int]:
    """Fix Source 1 `func_button` / `momentary_rot_button` brushes that CS2 `+use` cannot hit.

    1. Source 1 buttons textured with `toolsplayerclip`/`toolsclip` compile to CS2
       `conditionallysolid` (`playerclip`) hulls that `+use` (`E`) raycasts pass straight through;
       remap them to `materials/tools/toolsinvisible.vmat` (`npcclip`+`passbullets` usable hull).
    2. Expand those embedded invisible console button meshes outward by +2u per axis in
       `vertexData` so CS2's strict `+use` raycast hits the button before enclosing `prop_static`
       consoles (e.g. `desk_console3.mdl`).
    """
    if '"func_button"' not in kv2_text and '"momentary_rot_button"' not in kv2_text:
        return kv2_text, 0

    clip_re = re.compile(
        r'"materials/tools/tools(?:playerclip|clip|npcclip|blockbullets)\.vmat"',
        flags=re.IGNORECASE,
    )
    invis_mat = "materials/tools/toolsinvisible.vmat"
    fixed = 0
    lines = kv2_text.splitlines(keepends=True)
    out_lines: list[str] = []
    i = 0
    while i < len(lines):
        if (
            lines[i].strip() == '"CMapEntity"'
            and i + 1 < len(lines)
            and lines[i + 1].strip() == "{"
        ):
            depth = 0
            j = i + 1
            while j < len(lines):
                depth += lines[j].count("{") - lines[j].count("}")
                if depth == 0:
                    break
                j += 1
            blk = "".join(lines[i : j + 1])
            is_btn = any(
                f'"classname" "string" "{c}"' in blk
                for c in ("func_button", "func_rot_button", "momentary_rot_button")
            )
            if is_btn and clip_re.search(blk):
                blk = clip_re.sub(f'"{invis_mat}"', blk)
                blk = _expand_mesh_vertex_positions_kv2(blk, pad=2.0)
                fixed += 1
            out_lines.append(blk)
            i = j + 1
            continue
        out_lines.append(lines[i])
        i += 1

    out = "".join(out_lines)
    if fixed > 0 and invis_mat not in out.split('"world" "CMapWorld"')[0]:
        out = re.sub(
            r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
            rf'\1\t\t"{invis_mat}",\n',
            out,
            count=1,
        )
        out = re.sub(rf'("{re.escape(invis_mat)}"),(\s*\])', r"\1\2", out)
    return out, fixed


def patch_prop_physics_kv2(
    kv2_text: str,
    *,
    addon_content_root: Path | None = None,
    cs2_index: Cs2AssetIndex | None = None,
) -> tuple[str, int]:
    """Upgrade `prop_physics` to `prop_physics_override` when its `.vmdl` lacks `prop_data`.

    CS2 deletes `prop_physics` entities at map spawn if their `.vmdl` has no `prop_data` block
    (e.g. Valve CS2 native `nuke_chair.vmdl`, `fire_extinguisher.vmdl`, `crate_extrasmall.vmdl`,
    or extracted Source 1 models without `$keyvalues { prop_data }`).
    """
    if '"prop_physics"' not in kv2_text and '"prop_physics_multiplayer"' not in kv2_text:
        return kv2_text, 0

    local_cache: dict[str, bool] = {}

    def _model_has_prop_data(model_rel: str) -> bool:
        norm = model_rel.replace("\\", "/").strip().lower()
        if norm.endswith("_c"):
            norm = norm[:-2]
        if not norm.endswith(".vmdl"):
            return True
        if norm in local_cache:
            return local_cache[norm]
        if addon_content_root is not None:
            local_p = addon_content_root / norm
            if local_p.exists():
                has_pd = '"prop_data"' in local_p.read_text(encoding="utf-8", errors="ignore")
                local_cache[norm] = has_pd
                return has_pd
        if cs2_index is not None:
            has_pd = cs2_index.model_has_prop_data(norm)
            local_cache[norm] = has_pd
            return has_pd
        local_cache[norm] = True
        return True

    upgraded = 0

    def _fix_phys(match: re.Match[str]) -> str:
        nonlocal upgraded
        props = match.group(0)
        m_mdl = re.search(r'"model"\s+"string"\s+"([^"]*)"', props)
        if not m_mdl:
            return props
        mdl = m_mdl.group(1).strip()
        if not mdl or _model_has_prop_data(mdl):
            return props
        upgraded += 1
        return _set_kv2_string_prop(props, "classname", "prop_physics_override")

    out = re.sub(
        r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*'
        r'"classname"\s+"string"\s+"(?:prop_physics|prop_physics_multiplayer)"[^}]*\}',
        _fix_phys,
        kv2_text,
        flags=re.DOTALL,
    )
    return out, upgraded


def patch_beam_entities_kv2(
    kv2_text: str,
    *,
    prefab_prefix: str = "[PR#]",
    addon_content_root: Path | None = None,
    cs2_index: Cs2AssetIndex | None = None,
) -> tuple[str, int]:
    """Guard env_beam/env_laser against CS2 server.dll CBeam::SetStartPos NULL-parent crash.

    In CS2 Source 2 server.dll, CBeam::SetStartPos/SetEndPos infinitely recurse/loop when
    GetMoveParent() == nullptr (0xC00000FD stack overflow on unparented env_beam/env_laser).
    Also fixes missing prefab `[PR#]` prefixes and remaps legacy/missing beam textures
    (`sprites/lgtning.vmt`, `sprites/laserbeam.vmat`) to verified native CS2 beam `.vmat`s.
    """
    if '"env_beam"' not in kv2_text and '"env_laser"' not in kv2_text:
        return kv2_text, 0

    fixed = 0
    need_anchor = False
    anchor_name = "cs2port_beam_anchor"
    prefixed_anchor = f"{prefab_prefix}{anchor_name}"
    added_refs: list[str] = []
    removed_refs: list[str] = []

    def _prefix_ref(val: str) -> str:
        s = val.strip()
        if not s or not prefab_prefix or s.startswith((prefab_prefix, "!")):
            return s
        return f"{prefab_prefix}{s}"

    def _beam_vmat_exists(vmat_rel: str) -> bool:
        low = vmat_rel.replace("\\", "/").strip().lower()
        if not low.startswith("materials/") or not low.endswith(".vmat"):
            return False
        if addon_content_root is not None and (addon_content_root / low).exists():
            return True
        if cs2_index is not None:
            return cs2_index.has_material(low)
        return not low.startswith("materials/sprites/")

    def _fix_beam(match: re.Match[str]) -> str:
        nonlocal fixed, need_anchor
        props = match.group(0)
        new_props = props

        m_parent = re.search(r'"parentname"\s+"string"\s+"([^"]*)"', new_props)
        cur_parent = m_parent.group(1).strip() if m_parent else ""
        if not cur_parent:
            new_props = _upsert_kv2_string_prop(new_props, "parentname", prefixed_anchor)
            need_anchor = True
        else:
            fixed_parent = _prefix_ref(cur_parent)
            if fixed_parent != cur_parent:
                new_props = _set_kv2_string_prop(new_props, "parentname", fixed_parent)

        for ref_key in ("LightningStart", "LightningEnd", "LaserTarget"):
            m_ref = re.search(rf'"{ref_key}"\s+"string"\s+"([^"]*)"', new_props)
            if m_ref and m_ref.group(1).strip():
                fixed_ref = _prefix_ref(m_ref.group(1))
                if fixed_ref != m_ref.group(1):
                    new_props = _set_kv2_string_prop(new_props, ref_key, fixed_ref)

        m_tex = re.search(r'"texture"\s+"string"\s+"([^"]*)"', new_props)
        if m_tex:
            cur_tex = m_tex.group(1).strip()
            tex_low = cur_tex.replace("\\", "/").lower()
            if cur_tex and (
                tex_low.endswith((".vmt", ".spr"))
                or not tex_low.startswith("materials/")
                or not _beam_vmat_exists(tex_low)
            ):
                target_mat = (
                    "materials/cable/lightning.vmat"
                    if ("lgtning" in tex_low or "lightning" in tex_low)
                    else "materials/cable/cable.vmat"
                )
                new_props = _set_kv2_string_prop(new_props, "texture", target_mat)
                if target_mat not in added_refs:
                    added_refs.append(target_mat)
                if cur_tex not in removed_refs:
                    removed_refs.append(cur_tex)

        if new_props != props:
            fixed += 1
        return new_props

    out = re.sub(
        r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*'
        r'"classname"\s+"string"\s+"(?:env_beam|env_laser)"[^}]*\}',
        _fix_beam,
        kv2_text,
        flags=re.DOTALL,
    )

    for old_ref in removed_refs:
        out = re.sub(
            rf'^\s*"{re.escape(old_ref)}",?\r?\n',
            "",
            out,
            flags=re.MULTILINE | re.IGNORECASE,
        )
    for ref in added_refs:
        if ref not in out:
            out = re.sub(
                r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
                rf'\1\t\t"{ref}",\n',
                out,
                count=1,
            )
            out = re.sub(rf'("{re.escape(ref)}"),(\s*\])', r"\1\2", out)

    if need_anchor and f'"{anchor_name}"' not in out:
        existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
        next_node_id = (max(existing_ids) + 1) if existing_ids else 9500
        anchor_block = _build_kv2_point_entity(
            node_id=next_node_id,
            classname="info_target",
            targetname=anchor_name,
            extra_props={"spawnflags": "1"},
            origin="0 0 0",
            seed=234567899,
        )
        world_pos = out.find('"world" "CMapWorld"')
        if world_pos != -1:
            children_match = re.search(
                r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)',
                out[world_pos:],
            )
            if children_match:
                insert_at = world_pos + children_match.end()
                rest = out[insert_at:].lstrip()
                is_empty_arr = rest.startswith("]")
                out = out[:insert_at] + anchor_block + ("\n" if is_empty_arr else ",\n") + out[insert_at:]

    return out, fixed


def _load_particle_rules() -> dict[str, Any]:
    rel = Path("mappings") / "particles" / "csgo_to_cs2.yaml"
    candidates: list[Path] = []
    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidates.append(Path(meipass) / rel)
    candidates.append(Path(__file__).resolve().parents[3] / rel)
    candidates.append(Path.cwd() / rel)
    for path in candidates:
        if path.exists():
            return dict(yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return {}


def resolve_cs2_particle(
    effect_name: str,
    cs2_index: Cs2AssetIndex | None = None,
    *,
    rules: dict[str, Any] | None = None,
) -> str:
    """Resolve a Source 1 bare particle name or custom `.pcf` effect to a verified CS2 `.vpcf`."""
    raw = effect_name.replace("\\", "/").strip()
    if not raw:
        return raw
    norm = raw.lower()
    if norm.endswith(".vpcf_c"):
        norm = norm[:-2]
    if norm.endswith(".pcf"):
        norm = norm[:-4] + ".vpcf"

    # 0. Preserve cs2port-emitted custom addon particles (e.g. cs2port_weather/cs2port_rain.vpcf)
    if norm.startswith("particles/cs2port_") and norm.endswith(".vpcf"):
        return norm

    # 1. Already a verified CS2 native .vpcf
    if cs2_index is not None and norm.endswith(".vpcf") and cs2_index.has_particle(norm):
        return norm

    rule_data = rules if rules is not None else _load_particle_rules()
    exact_map: dict[str, str] = {
        str(k).strip().lower(): str(v).strip().lower()
        for k, v in (rule_data.get("exact_overrides") or {}).items()
    }
    stem = Path(norm).stem.lower()

    def _valid(cand: str) -> bool:
        if not cand:
            return False
        if cs2_index is None:
            return True
        return cs2_index.has_particle(cand)

    # 2. Exact override table (full path or bare stem)
    for key in (norm, stem):
        if key in exact_map and _valid(exact_map[key]):
            return exact_map[key]

    # 3. Exact stem match against CS2 native VPK particle catalog
    if cs2_index is not None:
        stem_hits = cs2_index.find_particles_by_stem(stem)
        if stem_hits:
            return stem_hits[0]

    # 4. Semantic keyword rules
    for item in rule_data.get("keyword_rules") or []:
        if not isinstance(item, dict):
            continue
        kws = [str(kw).lower() for kw in (item.get("keywords") or [])]
        tgt = str(item.get("target") or "").strip().lower()
        if tgt and any(kw in norm for kw in kws) and _valid(tgt):
            return tgt

    # 5. Safe verified CS2 placeholder particle
    fallback = str(
        rule_data.get("default_fallback") or "particles/ambient_fx/ambient_sparks_glow.vpcf"
    ).strip().lower()
    if _valid(fallback):
        return fallback
    if cs2_index is not None and cs2_index.particles:
        return cs2_index.particles[0]
    return fallback


_MISSING_CS2_SPRITE_VTEX_FALLBACKS: dict[str, str] = {
    # Legacy Source 1 sprite textures referenced by source1import env_particle_glow that
    # do not exist in CS2 pak01_dir.vpk; map to verified stock CS2 glow sprites.
    "materials/sprites/light_glow01.vtex": "materials/sprites/light_glow02.vtex",
    "materials/sprites/light_glow01_add.vtex": "materials/sprites/light_glow02.vtex",
    "materials/sprites/light_glow02_add.vtex": "materials/sprites/light_glow02.vtex",
    "materials/sprites/light_glow02_add_noz.vtex": "materials/sprites/light_glow02.vtex",
    "materials/sprites/light_glow03_add.vtex": "materials/sprites/light_glow03.vtex",
    "materials/sprites/glow02.vtex": "materials/sprites/glow01.vtex",
    "materials/sprites/glow05.vtex": "materials/sprites/glow04.vtex",
    "materials/sprites/glow08.vtex": "materials/sprites/glow07.vtex",
    "materials/sprites/physcannon_blueflare1.vtex": "materials/sprites/light_glow02.vtex",
    "materials/sprites/blueflare1.vtex": "materials/sprites/light_glow02.vtex",
    "materials/sprites/redglow1.vtex": "materials/sprites/glow01.vtex",
    "materials/sprites/orangeglow1.vtex": "materials/sprites/glow01.vtex",
}


def patch_particle_entities_kv2(
    kv2_text: str,
    *,
    cs2_index: Cs2AssetIndex | None = None,
) -> tuple[str, int]:
    """Remap missing Source 1 particles and `env_particle_glow` sprite overrides to verified CS2 assets."""
    has_ips = '"info_particle_system"' in kv2_text
    has_glow = '"env_particle_glow"' in kv2_text
    if not has_ips and not has_glow:
        return kv2_text, 0

    rules = _load_particle_rules()
    remapped = 0
    added_refs: list[str] = []
    removed_sprite_refs: list[str] = []

    def _fix_particle(match: re.Match[str]) -> str:
        nonlocal remapped
        props = match.group(0)
        m_eff = re.search(r'"effect_name"\s+"string"\s+"([^"]*)"', props)
        if not m_eff:
            return props
        cur = m_eff.group(1).strip()
        if not cur:
            return props
        resolved = resolve_cs2_particle(cur, cs2_index, rules=rules)
        if resolved and resolved.lower() != cur.lower():
            remapped += 1
            if resolved not in added_refs:
                added_refs.append(resolved)
            return _set_kv2_string_prop(props, "effect_name", resolved)
        return props

    def _fix_glow_sprite(match: re.Match[str]) -> str:
        nonlocal remapped
        props = match.group(0)
        m_tex = re.search(r'"effect_textureOverride"\s+"string"\s+"([^"]*)"', props)
        if not m_tex:
            return props
        cur = m_tex.group(1).strip()
        if not cur:
            return props
        norm = cur.replace("\\", "/").lower()
        if norm.endswith("_c"):
            norm = norm[:-2]
        fallback = _MISSING_CS2_SPRITE_VTEX_FALLBACKS.get(norm)
        if fallback and fallback != norm:
            remapped += 1
            if fallback not in added_refs:
                added_refs.append(fallback)
            if cur not in removed_sprite_refs:
                removed_sprite_refs.append(cur)
            return _set_kv2_string_prop(props, "effect_textureOverride", fallback)
        return props

    out = kv2_text
    if has_ips:
        out = re.sub(
            r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*'
            r'"classname"\s+"string"\s+"info_particle_system"[^}]*\}',
            _fix_particle,
            out,
            flags=re.DOTALL,
        )
    if has_glow:
        out = re.sub(
            r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*'
            r'"classname"\s+"string"\s+"env_particle_glow"[^}]*\}',
            _fix_glow_sprite,
            out,
            flags=re.DOTALL,
        )

    for old_ref in removed_sprite_refs:
        # Drop stale missing sprite reference from map_asset_references if unused
        out = re.sub(
            rf'^\s*"{re.escape(old_ref)}",?\r?\n',
            "",
            out,
            flags=re.MULTILINE | re.IGNORECASE,
        )
    for ref in added_refs:
        if ref not in out:
            out = re.sub(
                r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
                rf'\1\t\t"{ref}",\n',
                out,
                count=1,
            )
            out = re.sub(rf'("{re.escape(ref)}"),(\s*\])', r"\1\2", out)
    return out, remapped


def patch_surf_entities_kv2(
    kv2_text: str,
    *,
    is_surf_map: bool = False,
) -> tuple[str, int]:
    """Fix trigger_teleport landmark/clear flags & smooth curved surf ramp CMapMesh seams."""
    fixed = 0
    out = kv2_text

    if '"trigger_teleport"' in out:
        def _fix_tp(match: re.Match[str]) -> str:
            nonlocal fixed
            props = match.group(0)
            new_props = props
            m_lm = re.search(r'"landmark"\s+"string"\s+"([^"]*)"', new_props)
            has_lm = bool(m_lm and m_lm.group(1).strip())
            if not has_lm:
                for key in ("UseLandmarkAngles", "uselandmarkangles"):
                    m_ula = re.search(rf'"{key}"\s+"string"\s+"([^"]*)"', new_props)
                    if m_ula and m_ula.group(1).strip() == "1":
                        new_props = _set_kv2_string_prop(new_props, key, "0")
            new_props = _upsert_kv2_string_prop(new_props, "CheckDestIfClearForPlayer", "0")
            if new_props != props:
                fixed += 1
            return new_props

        out = re.sub(
            r'"entity_properties"\s+"EditGameClassProps"\s*\{[^}]*'
            r'"classname"\s+"string"\s+"trigger_teleport"[^}]*\}',
            _fix_tp,
            out,
            flags=re.DOTALL,
        )

    if is_surf_map and '"smoothingAngle"' in out:
        # Raise mesh smoothing angle & disable aggressive physics simplification on surf ramps
        out_s, n_sm = re.subn(
            r'"smoothingAngle"\s+"float"\s+"40(?:\.0*)?"',
            '"smoothingAngle" "float" "60"',
            out,
        )
        if n_sm > 0:
            out = out_s
            fixed += n_sm

    return out, fixed
def set_map_usage_type_kv2(kv2_text: str, usage_type: str = "skybox") -> tuple[str, bool]:
    """Set `CMapWorld.mapUsageType` (e.g. `standard` -> `skybox`) in a KV2 `.vmap`."""
    patched, count = re.subn(
        r'("mapUsageType"\s+"string"\s+)"[^"]*"',
        rf'\1"{usage_type}"',
        kv2_text,
        count=1,
    )
    return patched, count > 0


def patch_sky_camera_kv2(kv2_text: str, *, scale: int | None = None) -> tuple[str, int]:
    """Ensure `sky_camera` entities are active (`editorOnly=0`), centered at `0 0 0`, and scaled.

    Valve's `source1import.exe` imports Source 1 `sky_camera` with `"editorOnly" "bool" "1"`,
    which causes `resourcecompiler.exe` to drop it during compile.
    """
    if '"sky_camera"' not in kv2_text:
        return kv2_text, 0

    out = kv2_text
    marker = '"CMapEntity"'
    pos = 0
    replacements: list[tuple[int, int, str]] = []
    while True:
        idx = out.find(marker, pos)
        if idx == -1:
            break
        brace_open = out.find("{", idx)
        if brace_open == -1:
            break
        depth = 0
        end = -1
        for i in range(brace_open, len(out)):
            ch = out[i]
            if ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end == -1:
            break
        blk = out[idx:end]
        if '"classname" "string" "sky_camera"' in blk:
            fixed_blk = re.sub(
                r'("editorOnly"\s+"bool"\s+)"[^"]*"',
                r'\1"0"',
                blk,
            )
            fixed_blk = re.sub(
                r'("origin"\s+"vector3"\s+)"[^"]*"',
                r'\1"0 0 0"',
                fixed_blk,
            )
            fixed_blk = re.sub(
                r'("angles"\s+"qangle"\s+)"[^"]*"',
                r'\1"0 0 0"',
                fixed_blk,
            )
            if scale is not None:
                fixed_blk = _upsert_kv2_string_prop(fixed_blk, "scale", str(scale))
            replacements.append((idx, end, fixed_blk))
        pos = end

    for s, e, rep in reversed(replacements):
        out = out[:s] + rep + out[e:]
    return out, len(replacements)


def inject_skybox_reference_kv2(
    kv2_text: str,
    *,
    target_vmap_rel: str,
    world_group_id: str = "skyboxWorldGroup0",
) -> tuple[str, bool]:
    """Inject Valve's native CS2 `skybox_reference` entity into a main `.vmap`."""
    if '"classname" "string" "skybox_reference"' in kv2_text:
        return kv2_text, False

    ref_rel = target_vmap_rel.replace("\\", "/")
    out = kv2_text
    if ref_rel not in out:
        out = re.sub(
            r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
            rf'\1\t\t"{ref_rel}",\n',
            out,
            count=1,
        )
        out = re.sub(rf'("{re.escape(ref_rel)}"),(\s*\])', r"\1\2", out)

    existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
    next_node_id = (max(existing_ids) + 1) if existing_ids else 9000
    ref_hex = f"0x{uuid.uuid4().int & ((1 << 64) - 1):016x}"
    entity_blk = (
        '\t\t\t"CMapEntity"\n'
        "\t\t\t{\n"
        f'\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        f'\t\t\t\t"nodeID" "int" "{next_node_id}"\n'
        f'\t\t\t\t"referenceID" "uint64" "{ref_hex}"\n'
        '\t\t\t\t"children" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableTargetKeys" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableNames" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"relayPlugData" "DmePlugList"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"names" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"dataTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"plugTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"descriptions" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"connectionsData" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"entity_properties" "EditGameClassProps"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"classname" "string" "skybox_reference"\n'
        '\t\t\t\t\t"targetname" "string" "cs2port_skybox_reference"\n'
        '\t\t\t\t\t"vscripts" "string" ""\n'
        f'\t\t\t\t\t"targetMapName" "string" "{ref_rel}"\n'
        '\t\t\t\t\t"fixupNames" "string" "0"\n'
        f'\t\t\t\t\t"worldGroupID" "string" "{world_group_id}"\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"hitNormal" "vector3" "0 0 1"\n'
        '\t\t\t\t"isProceduralEntity" "bool" "0"\n'
        '\t\t\t\t"origin" "vector3" "0 0 0"\n'
        '\t\t\t\t"angles" "qangle" "0 0 0"\n'
        '\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t"transformLocked" "bool" "0"\n'
        '\t\t\t\t"force_hidden" "bool" "0"\n'
        '\t\t\t\t"editorOnly" "bool" "0"\n'
        "\t\t\t}"
    )

    anchor = '"world" "CMapWorld"'
    world_pos = out.find(anchor)
    if world_pos == -1:
        return out, False
    children_match = re.search(
        r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)',
        out[world_pos:],
    )
    if not children_match:
        return out, False
    insert_at = world_pos + children_match.end()
    rest = out[insert_at:].lstrip()
    is_empty_arr = rest.startswith("]")
    suffix = "\n" if is_empty_arr else ",\n"
    return out[:insert_at] + entity_blk + suffix + out[insert_at:], True


def _build_weather_particle_kv2(
    *,
    node_id: int,
    targetname: str,
    effect_name: str,
    origin: tuple[float, float, float],
    yaw: float = 0.0,
) -> str:
    ox, oy, oz = origin
    ref_hex = f"0x{uuid.uuid4().int & ((1 << 64) - 1):016x}"
    return (
        '\t\t\t"CMapEntity"\n'
        "\t\t\t{\n"
        f'\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        f'\t\t\t\t"nodeID" "int" "{node_id}"\n'
        f'\t\t\t\t"referenceID" "uint64" "{ref_hex}"\n'
        '\t\t\t\t"children" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableTargetKeys" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableNames" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"relayPlugData" "DmePlugList"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"names" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"dataTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"plugTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"descriptions" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"connectionsData" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"entity_properties" "EditGameClassProps"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"classname" "string" "info_particle_system"\n'
        f'\t\t\t\t\t"targetname" "string" "{targetname}"\n'
        f'\t\t\t\t\t"effect_name" "string" "{effect_name}"\n'
        '\t\t\t\t\t"start_active" "string" "1"\n'
        '\t\t\t\t\t"clientSideEntity" "string" "0"\n'
        '\t\t\t\t\t"useLocalOffset" "string" "0"\n'
        '\t\t\t\t\t"no_save" "string" "0"\n'
        '\t\t\t\t\t"snapshot_mesh" "string" "0"\n'
        '\t\t\t\t\t"data_cp" "string" "-1"\n'
        '\t\t\t\t\t"tint_cp" "string" "-1"\n'
        '\t\t\t\t\t"tint_cp_color" "string" "255 255 255"\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"hitNormal" "vector3" "0 0 1"\n'
        '\t\t\t\t"isProceduralEntity" "bool" "0"\n'
        f'\t\t\t\t"origin" "vector3" "{ox:.1f} {oy:.1f} {oz:.1f}"\n'
        f'\t\t\t\t"angles" "qangle" "0 {yaw:g} 0"\n'
        '\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t"transformLocked" "bool" "0"\n'
        '\t\t\t\t"force_hidden" "bool" "0"\n'
        '\t\t\t\t"editorOnly" "bool" "0"\n'
        "\t\t\t}"
    )


def _build_rain_map_parameters_kv2(
    *,
    node_id: int,
    rain_strength: float = 1.0,
) -> str:
    """Build a CS2 `info_map_parameters` CMapEntity enabling native rain traces & wetness."""
    ref_hex = f"0x{uuid.uuid4().int & ((1 << 64) - 1):016x}"
    strength_s = f"{max(0.1, min(2.0, float(rain_strength))):g}"
    return (
        '\t\t\t"CMapEntity"\n'
        "\t\t\t{\n"
        f'\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        f'\t\t\t\t"nodeID" "int" "{node_id}"\n'
        f'\t\t\t\t"referenceID" "uint64" "{ref_hex}"\n'
        '\t\t\t\t"children" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableTargetKeys" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"variableNames" "string_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"relayPlugData" "DmePlugList"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"names" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"dataTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"plugTypes" "int_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        '\t\t\t\t\t"descriptions" "string_array" \n\t\t\t\t\t[\n\t\t\t\t\t]\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"connectionsData" "element_array" \n'
        "\t\t\t\t[\n"
        "\t\t\t\t]\n"
        '\t\t\t\t"entity_properties" "EditGameClassProps"\n'
        "\t\t\t\t{\n"
        f'\t\t\t\t\t"id" "elementid" "{uuid.uuid4()}"\n'
        '\t\t\t\t\t"classname" "string" "info_map_parameters"\n'
        '\t\t\t\t\t"buying" "string" "0"\n'
        '\t\t\t\t\t"bombradius" "string" "500"\n'
        '\t\t\t\t\t"gpucullskybox" "string" "0"\n'
        '\t\t\t\t\t"botmaxvisiondistance" "string" "-1"\n'
        '\t\t\t\t\t"raintracetoskyenabled" "string" "1"\n'
        f'\t\t\t\t\t"envrainstrength" "string" "{strength_s}"\n'
        '\t\t\t\t\t"envpuddleripplestrength" "string" "1"\n'
        '\t\t\t\t\t"envpuddlerippledirection" "string" "0"\n'
        '\t\t\t\t\t"envwetnesscoverage" "string" "1"\n'
        '\t\t\t\t\t"envwetnessdryingamount" "string" "0"\n'
        "\t\t\t\t}\n\n"
        '\t\t\t\t"hitNormal" "vector3" "0 0 1"\n'
        '\t\t\t\t"isProceduralEntity" "bool" "0"\n'
        '\t\t\t\t"origin" "vector3" "0 0 0"\n'
        '\t\t\t\t"angles" "qangle" "0 0 0"\n'
        '\t\t\t\t"scales" "vector3" "1 1 1"\n'
        '\t\t\t\t"transformLocked" "bool" "0"\n'
        '\t\t\t\t"force_hidden" "bool" "0"\n'
        '\t\t\t\t"editorOnly" "bool" "0"\n'
        "\t\t\t}"
    )


def inject_rain_map_parameters_kv2(
    kv2_text: str,
    *,
    rain_strength: float = 1.0,
) -> tuple[str, bool]:
    """Enable CS2's native `info_map_parameters` sky rain traces & wetness on rainy maps."""
    strength_s = f"{max(0.1, min(2.0, float(rain_strength))):g}"
    if '"classname" "string" "info_map_parameters"' in kv2_text:
        if '"raintracetoskyenabled" "string" "1"' in kv2_text:
            return kv2_text, False
        patched = re.sub(
            r'("classname"\s+"string"\s+"info_map_parameters"\s*\r?\n)',
            (
                r"\1"
                '\t\t\t\t\t"raintracetoskyenabled" "string" "1"\n'
                f'\t\t\t\t\t"envrainstrength" "string" "{strength_s}"\n'
                '\t\t\t\t\t"envpuddleripplestrength" "string" "1"\n'
                '\t\t\t\t\t"envwetnesscoverage" "string" "1"\n'
            ),
            kv2_text,
            count=1,
        )
        return patched, patched != kv2_text

    world_pos = kv2_text.find('"world" "CMapWorld"')
    if world_pos == -1:
        return kv2_text, False
    cm = re.search(r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)', kv2_text[world_pos:])
    if not cm:
        return kv2_text, False
    existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', kv2_text)]
    next_id = (max(existing_ids) + 1) if existing_ids else 14000
    block = _build_rain_map_parameters_kv2(node_id=next_id, rain_strength=rain_strength)
    ins = world_pos + cm.end()
    is_empty = kv2_text[ins:].lstrip().startswith("]")
    return kv2_text[:ins] + block + ("\n" if is_empty else ",\n") + kv2_text[ins:], True


def inject_precipitation_particles_kv2(
    kv2_text: str,
    precipitations: list[dict[str, Any]],
    *,
    ir: MapProjectIR | None = None,
    cs2_index: Cs2AssetIndex | None = None,
    enhance_rain_volume: bool = True,
    max_sheet_emitters: int = 40,
    max_volume_emitters: int = 12,
) -> tuple[str, int]:
    """Convert Source 1 `func_precipitation` brush volumes into addon-compiled CS2 weather emitters.

    Valve's shipped `particles/rain_fx/rain_sheet.vpcf` has conflicting draw-distance / visibility
    fade rules (`MaxDrawDistance=600` vs `DistanceInputMax=800`) that make it 100% invisible, and
    `rain_volume.vpcf` only spans a 70u sphere. Instead we tile addon-compiled `vpcf66` 3D column
    emitters (`particles/cs2port_weather/cs2port_{rain,snow,ash}.vpcf`, 1024x1024u spawn box,
    `C_INIT_LifespanFromVelocity` roof/floor collision, 3200u draw distance, self-illum trails)
    near the upper sky plane of each Source 1 `func_precipitation` volume.
    """
    _ = (ir, cs2_index, enhance_rain_volume, max_volume_emitters)
    if not precipitations or "cs2port_weather_" in kv2_text:
        return kv2_text, 0

    placements: list[tuple[str, tuple[float, float, float], float]] = []

    # Filter out tiny doorway slivers when larger outdoor volumes exist
    large_vols = [
        p
        for p in precipitations
        if (p["max_xyz"][0] - p["min_xyz"][0]) >= 128.0
        and (p["max_xyz"][1] - p["min_xyz"][1]) >= 128.0
    ]
    active_vols = large_vols or precipitations

    total_area = sum(
        max(1.0, (p["max_xyz"][0] - p["min_xyz"][0]) * (p["max_xyz"][1] - p["min_xyz"][1]))
        for p in active_vols
    )

    for p in active_vols:
        bmin = p["min_xyz"]
        bmax = p["max_xyz"]
        ptype = int(p.get("preciptype", 0))
        dx = max(64.0, bmax[0] - bmin[0])
        dy = max(64.0, bmax[1] - bmin[1])
        dz = max(64.0, bmax[2] - bmin[2])

        kind = precipitation_kind(ptype)
        primary_fx = weather_vpcf_rel(kind)

        # Allocate emitter budget proportionally to volume area (each column spans 1024x1024u)
        vol_budget = max(1, int(round(max_sheet_emitters * ((dx * dy) / total_area))))
        # Place near top of precipitation volume (capped 920u above floor) so drops spawn above
        # roofs/bridges in open sky and stop cleanly on roofs/ground via LifespanFromVelocity.
        z_layers = [min(bmax[2] - 24.0, bmin[2] + 920.0)]
        if dz > 1050.0 and vol_budget >= 8:
            upper_z = min(bmax[2] - 24.0, z_layers[0] + 900.0)
            if upper_z - z_layers[0] >= 300.0:
                z_layers.append(upper_z)

        per_layer_budget = max(1, vol_budget // len(z_layers))
        step = max(920.0, math.sqrt((dx * dy) / per_layer_budget))
        nx = max(1, int(round(dx / step)))
        ny = max(1, int(round(dy / step)))
        while nx * ny > per_layer_budget and (nx > 1 or ny > 1):
            if nx >= ny and nx > 1:
                nx -= 1
            elif ny > 1:
                ny -= 1

        for z_val in z_layers:
            for ix in range(nx):
                x_val = bmin[0] + (ix + 0.5) * (dx / nx)
                for iy in range(ny):
                    y_val = bmin[1] + (iy + 0.5) * (dy / ny)
                    placements.append((primary_fx, (x_val, y_val, z_val), 0.0))

    if not placements:
        return kv2_text, 0

    out = kv2_text
    for fx in sorted({p[0] for p in placements}):
        if fx not in out:
            out = re.sub(
                r'("map_asset_references"\s+"string_array"\s*\r?\n\s*\[\r?\n)',
                rf'\1\t\t"{fx}",\n',
                out,
                count=1,
            )
            out = re.sub(rf'("{re.escape(fx)}"),(\s*\])', r"\1\2", out)

    existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', out)]
    next_id = (max(existing_ids) + 1) if existing_ids else 12000
    blocks = [
        _build_weather_particle_kv2(
            node_id=next_id + idx,
            targetname=f"cs2port_weather_{idx}",
            effect_name=fx,
            origin=org,
            yaw=yaw,
        )
        for idx, (fx, org, yaw) in enumerate(placements)
    ]

    world_pos = out.find('"world" "CMapWorld"')
    if world_pos == -1:
        return out, 0
    cm = re.search(r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)', out[world_pos:])
    if not cm:
        return out, 0
    ins = world_pos + cm.end()
    is_empty = out[ins:].lstrip().startswith("]")
    joined = ",\n".join(blocks) + ("\n" if is_empty else ",\n")
    return out[:ins] + joined + out[ins:], len(blocks)


def patch_skybox3d_vmap_kv2(
    dmxconvert_exe: Path,
    addon_content_root: Path,
    sky_map_name: str,
    *,
    sky_vmat: str,
    scale: int = 16,
    translated_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None,
    atmosphere_mode: ResolvedAtmosphereMode = "daylight",
) -> bool:
    """Patch an imported CS2 3D skybox `.vmap` and its prefabs for native compilation.

    Sets `mapUsageType="skybox"`, fixes `sky_camera` (`editorOnly=0`, `0 0 0`, `scale`),
    patches `env_sky` / `light_environment`, fixes dynamic prop idle anims, and injects
    1 dedicated LPV covering the miniature 3D skybox so distant buildings & trees render lit.
    """
    root_vmap = addon_content_root / "maps" / f"{sky_map_name}.vmap"
    if not root_vmap.exists():
        return False

    vmdl_idle_anims = discover_vmdl_default_idle_anims(addon_content_root)
    prefab_dir = addon_content_root / "maps" / "prefabs" / sky_map_name
    lighting_vmap = prefab_dir / f"{sky_map_name}_lighting_prefab.vmap"
    env_vmap = prefab_dir / f"{sky_map_name}_environment_prefab.vmap"
    cubemaps_vmap = prefab_dir / f"{sky_map_name}_cubemaps_prefab.vmap"

    # 1. Patch lighting prefab (env_sky + light_environment + skybox fog)
    if lighting_vmap.exists():
        tmp = lighting_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, lighting_vmap, tmp)
        txt = tmp.read_text(encoding="utf-8", errors="ignore")
        txt = patch_lighting_kv2_text(
            txt,
            sky_vmat=sky_vmat,
            atmosphere_mode=atmosphere_mode,
        )
        txt, _ = patch_sky_camera_kv2(txt, scale=scale)
        lighting_vmap.write_text(txt, encoding="utf-8")
        tmp.unlink(missing_ok=True)

    # 2. Patch environment prefab (sky_camera editorOnly=0, prop_dynamic idle anims, lights)
    if env_vmap.exists():
        tmp = env_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, env_vmap, tmp)
        txt = tmp.read_text(encoding="utf-8", errors="ignore")
        txt, _ = patch_sky_camera_kv2(txt, scale=scale)
        txt, _ = patch_prop_dynamic_anims_kv2(txt, vmdl_idle_anims)
        txt, _ = patch_environment_lights_kv2(txt, s1_lights=None)
        env_vmap.write_text(txt, encoding="utf-8")
        tmp.unlink(missing_ok=True)

    # 3. Compute 1 crisp LPV spanning the miniature 3D skybox chamber
    if translated_bbox is not None:
        bmin, bmax = translated_bbox
        pad = 256.0
        ox, oy, oz = 0.0, 0.0, max(bmin[2] + 32.0, min(bmax[2] - 32.0, 64.0))
        box_mins = (bmin[0] - pad - ox, bmin[1] - pad - oy, bmin[2] - pad - oz)
        box_maxs = (bmax[0] + pad - ox, bmax[1] + pad - oy, bmax[2] + pad - oz)
        max_axis = max(bmax[0] - bmin[0] + 2 * pad, bmax[1] - bmin[1] + 2 * pad)
        vox = 48.0 if max_axis <= 2400.0 else 108.0
    else:
        ox, oy, oz = 0.0, 0.0, 64.0
        box_mins = (-2048.0, -2048.0, -1024.0)
        box_maxs = (2048.0, 2048.0, 1024.0)
        vox = 108.0

    def _inject_sky_lpv(kv2_txt: str) -> str:
        if "cs2port_skybox3d_lpv" in kv2_txt:
            return kv2_txt
        cleaned = _strip_giant_fallback_lpvs(kv2_txt)
        existing_ids = [int(x) for x in re.findall(r'"nodeID"\s+"int"\s+"(\d+)"', cleaned)]
        next_node_id = (max(existing_ids) + 1) if existing_ids else 500
        lpv_blk = _build_lpv_entity_kv2(
            node_id=next_node_id,
            targetname="cs2port_skybox3d_lpv",
            origin=(ox, oy, oz),
            box_mins=box_mins,
            box_maxs=box_maxs,
            voxel_size=vox,
            io_level=0,
            edge_fade="64 64 64",
            bake_far_z="8192.0",
            seed=987654321,
        )
        world_pos = cleaned.find('"world" "CMapWorld"')
        if world_pos == -1:
            return cleaned
        m = re.search(r'("children"\s+"element_array"\s*\r?\n\s*\[\r?\n)', cleaned[world_pos:])
        if not m:
            return cleaned
        insert_at = world_pos + m.end()
        is_empty = cleaned[insert_at:].lstrip().startswith("]")
        return cleaned[:insert_at] + lpv_blk + ("\n" if is_empty else ",\n") + cleaned[insert_at:]

    if cubemaps_vmap.exists():
        tmp = cubemaps_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, cubemaps_vmap, tmp)
        txt = _inject_sky_lpv(tmp.read_text(encoding="utf-8", errors="ignore"))
        cubemaps_vmap.write_text(txt, encoding="utf-8")
        tmp.unlink(missing_ok=True)

    # 4. Patch root 3D skybox .vmap: set mapUsageType="skybox", fix any root sky_camera
    tmp = root_vmap.with_suffix(".kv2.vmap")
    _convert_vmap_to_kv2(dmxconvert_exe, root_vmap, tmp)
    root_txt = tmp.read_text(encoding="utf-8", errors="ignore")
    root_txt, _ = set_map_usage_type_kv2(root_txt, "skybox")
    root_txt, _ = patch_sky_camera_kv2(root_txt, scale=scale)
    if not cubemaps_vmap.exists():
        root_txt = _inject_sky_lpv(root_txt)
    root_vmap.write_text(root_txt, encoding="utf-8")
    tmp.unlink(missing_ok=True)
    return True


def patch_imported_vmap_lighting_and_probes(
    dmxconvert_exe: Path,
    addon_content_root: Path,
    map_name: str,
    ir: MapProjectIR,
    *,
    cs2_index: Cs2AssetIndex | None = None,
    sky_override: str | None = None,
    atmosphere: AtmosphereMode = "auto",
    raw_vmf: Path | None = None,
    fix_indoor_lights: bool = True,
    sound_message_to_event: dict[str, str] | None = None,
    ze_bridge: ZeBridgeSummary | None = None,
    exclude_bbox: tuple[tuple[float, float, float], tuple[float, float, float]] | None = None,
    skybox_3d_vmap_rel: str | None = None,
) -> VmapPatchSummary:
    """Convert imported lighting, environment, audio & cubemap prefabs via dmxconvert and patch."""
    profile = resolve_atmosphere_profile(ir, raw_vmf=raw_vmf, atmosphere=atmosphere)
    sky_vmat = select_cs2_sky_material(
        ir,
        cs2_index,
        sky_override=sky_override,
        atmosphere_mode=profile.mode,
    )
    summary = VmapPatchSummary(
        selected_sky_vmat=sky_vmat,
        atmosphere_mode=profile.mode,
    )
    vmdl_idle_anims = discover_vmdl_default_idle_anims(addon_content_root)
    sound_map = sound_message_to_event or {}
    valid_targetnames = {
        n.targetname.strip().lower()
        for n in ir.entities.nodes
        if n.targetname and n.targetname.strip()
    }
    is_surf_map = ir.meta.map_archetype == "surf_kz"
    precipitations = extract_vmf_precipitations(raw_vmf) if raw_vmf is not None else []
    if precipitations:
        written_weather = emit_weather_particles(addon_content_root, precipitations)
        summary.generated_weather_vpcfs = [str(p) for p in written_weather]

    prefab_dir = addon_content_root / "maps" / "prefabs" / map_name
    lighting_vmap = prefab_dir / f"{map_name}_lighting_prefab.vmap"
    env_vmap = prefab_dir / f"{map_name}_environment_prefab.vmap"
    audio_vmap = prefab_dir / f"{map_name}_audio_prefab.vmap"
    gameplay_vmap = prefab_dir / f"{map_name}_gameplay.vmap"
    cubemaps_vmap = prefab_dir / f"{map_name}_cubemaps_prefab.vmap"

    if lighting_vmap.exists():
        tmp_kv2 = lighting_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, lighting_vmap, tmp_kv2)
        orig_lighting = tmp_kv2.read_text(encoding="utf-8", errors="ignore")
        patched = patch_lighting_kv2_text(
            orig_lighting,
            sky_vmat=sky_vmat,
            atmosphere_mode=profile.mode,
            fog_spec=profile.fog,
        )
        n_lm_vols = 0
        if not is_surf_map:
            patched, n_lm_vols = inject_lightmap_res_volumes_kv2(
                patched, ir, exclude_bbox=exclude_bbox
            )
        lighting_vmap.write_text(patched, encoding="utf-8")
        tmp_kv2.unlink(missing_ok=True)
        summary.patched_lighting_prefab = True
        summary.patched_fog_entities = patched.count('"classname" "string" "env_gradient_fog"')
        summary.patched_exposure_volumes = (
            patched.count('"classname" "string" "post_processing_volume"')
            if profile.mode == "dark_rain"
            else 0
        )
        summary.injected_lightmap_res_volumes = n_lm_vols

    converted_sound_targets: set[str] = set()
    if audio_vmap.exists() and sound_map:
        tmp_kv2 = audio_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, audio_vmap, tmp_kv2)
        audio_text = tmp_kv2.read_text(encoding="utf-8", errors="ignore")
        audio_text, n_snd, targets = patch_audio_entities_kv2(audio_text, sound_map)
        converted_sound_targets.update(targets)
        audio_text, n_io = rewrite_soundevent_connections_kv2(audio_text, converted_sound_targets)
        if n_snd > 0 or n_io > 0:
            audio_vmap.write_text(audio_text, encoding="utf-8")
            summary.converted_soundevents += n_snd
            summary.rewritten_sound_io += n_io
        tmp_kv2.unlink(missing_ok=True)

    if env_vmap.exists():
        s1_lights = (
            extract_vmf_s1_lights(raw_vmf) if (fix_indoor_lights and raw_vmf is not None) else None
        )
        tmp_kv2 = env_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, env_vmap, tmp_kv2)
        env_text = tmp_kv2.read_text(encoding="utf-8", errors="ignore")
        n_fixed = 0
        if fix_indoor_lights:
            env_text, n_fixed = patch_environment_lights_kv2(env_text, s1_lights=s1_lights)
        env_text, n_props = patch_prop_dynamic_anims_kv2(env_text, vmdl_idle_anims)
        env_text, n_phys = patch_prop_physics_kv2(
            env_text, addon_content_root=addon_content_root, cs2_index=cs2_index
        )
        env_text, n_beams = patch_beam_entities_kv2(
            env_text, addon_content_root=addon_content_root, cs2_index=cs2_index
        )
        env_text, n_parts = patch_particle_entities_kv2(env_text, cs2_index=cs2_index)
        env_text, n_weather = inject_precipitation_particles_kv2(
            env_text,
            precipitations,
            ir=ir,
            cs2_index=cs2_index,
            enhance_rain_volume=(profile.mode in {"dark_rain", "overcast"}),
        )
        env_text, n_surf = patch_surf_entities_kv2(env_text, is_surf_map=is_surf_map)
        env_text, n_flt = patch_dangling_filters_kv2(env_text, valid_targetnames)
        env_text, n_btn = patch_interactive_buttons_kv2(env_text)
        n_sky_occ = 0
        if raw_vmf is not None:
            skybox_boxes = extract_vmf_skybox_boxes(raw_vmf, exclude_bbox=exclude_bbox)
            if skybox_boxes:
                env_text, n_sky_occ = inject_skybox_occluders_kv2(env_text, skybox_boxes)
        n_snd = 0
        if sound_map:
            env_text, n_snd, targets = patch_audio_entities_kv2(env_text, sound_map)
            converted_sound_targets.update(targets)
        env_text, n_io = rewrite_soundevent_connections_kv2(env_text, converted_sound_targets)
        n_ze_io = 0
        if ze_bridge and ze_bridge.enabled:
            env_text, _, n_ze_io = patch_ze_bridge_kv2(env_text, ze_bridge, inject_entities=False)
        if (
            n_fixed > 0
            or n_props > 0
            or n_phys > 0
            or n_beams > 0
            or n_parts > 0
            or n_weather > 0
            or n_surf > 0
            or n_flt > 0
            or n_btn > 0
            or n_sky_occ > 0
            or n_snd > 0
            or n_io > 0
            or n_ze_io > 0
        ):
            env_vmap.write_text(env_text, encoding="utf-8")
            summary.patched_environment_lights = n_fixed > 0
            summary.fixed_env_lights = n_fixed
            summary.fixed_prop_dynamic_anims += n_props
            summary.upgraded_prop_physics += n_phys
            summary.fixed_beam_entities += n_beams
            summary.remapped_particles += n_parts
            summary.injected_weather_particles += n_weather
            summary.fixed_surf_entities += n_surf
            summary.fixed_dangling_filters += n_flt
            summary.fixed_interactive_buttons += n_btn
            summary.injected_skybox_occluders += n_sky_occ
            summary.converted_soundevents += n_snd
            summary.rewritten_sound_io += n_io
            summary.rewritten_ze_hud_io += n_ze_io
        tmp_kv2.unlink(missing_ok=True)

    if gameplay_vmap.exists():
        tmp_kv2 = gameplay_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, gameplay_vmap, tmp_kv2)
        gp_text = tmp_kv2.read_text(encoding="utf-8", errors="ignore")
        gp_text, n_gp_props = patch_prop_dynamic_anims_kv2(gp_text, vmdl_idle_anims)
        gp_text, n_gp_phys = patch_prop_physics_kv2(
            gp_text, addon_content_root=addon_content_root, cs2_index=cs2_index
        )
        gp_text, n_gp_beams = patch_beam_entities_kv2(
            gp_text, addon_content_root=addon_content_root, cs2_index=cs2_index
        )
        gp_text, n_gp_parts = patch_particle_entities_kv2(gp_text, cs2_index=cs2_index)
        gp_text, n_gp_surf = patch_surf_entities_kv2(gp_text, is_surf_map=is_surf_map)
        gp_text, n_gp_flt = patch_dangling_filters_kv2(gp_text, valid_targetnames)
        gp_text, n_gp_btn = patch_interactive_buttons_kv2(gp_text)
        n_gp_snd = 0
        if sound_map:
            gp_text, n_gp_snd, targets = patch_audio_entities_kv2(gp_text, sound_map)
            converted_sound_targets.update(targets)
        gp_text, n_gp_io = rewrite_soundevent_connections_kv2(gp_text, converted_sound_targets)
        n_ze_ent, n_ze_io = 0, 0
        if ze_bridge and ze_bridge.enabled:
            gp_text, n_ze_ent, n_ze_io = patch_ze_bridge_kv2(
                gp_text, ze_bridge, inject_entities=True
            )
        if (
            n_gp_props > 0
            or n_gp_phys > 0
            or n_gp_beams > 0
            or n_gp_parts > 0
            or n_gp_surf > 0
            or n_gp_flt > 0
            or n_gp_btn > 0
            or n_gp_snd > 0
            or n_gp_io > 0
            or n_ze_ent > 0
            or n_ze_io > 0
        ):
            gameplay_vmap.write_text(gp_text, encoding="utf-8")
            summary.fixed_prop_dynamic_anims += n_gp_props
            summary.upgraded_prop_physics += n_gp_phys
            summary.fixed_beam_entities += n_gp_beams
            summary.remapped_particles += n_gp_parts
            summary.fixed_surf_entities += n_gp_surf
            summary.fixed_dangling_filters += n_gp_flt
            summary.fixed_interactive_buttons += n_gp_btn
            summary.converted_soundevents += n_gp_snd
            summary.rewritten_sound_io += n_gp_io
            summary.injected_ze_bridge_entities += n_ze_ent
            summary.rewritten_ze_hud_io += n_ze_io
        tmp_kv2.unlink(missing_ok=True)

    if cubemaps_vmap.exists():
        tmp_kv2 = cubemaps_vmap.with_suffix(".kv2.vmap")
        _convert_vmap_to_kv2(dmxconvert_exe, cubemaps_vmap, tmp_kv2)
        patched, count = inject_global_light_probe_kv2(
            tmp_kv2.read_text(encoding="utf-8", errors="ignore"),
            ir,
            exclude_bbox=exclude_bbox,
        )
        cubemaps_vmap.write_text(patched, encoding="utf-8")
        tmp_kv2.unlink(missing_ok=True)
        summary.injected_global_probe = count > 0
        summary.injected_probe_count = count

    need_rain_map_params = profile.has_rain or profile.mode == "dark_rain"
    if skybox_3d_vmap_rel or need_rain_map_params:
        main_vmap = addon_content_root / "maps" / f"{map_name}.vmap"
        if main_vmap.exists():
            tmp_kv2 = main_vmap.with_suffix(".kv2.vmap")
            _convert_vmap_to_kv2(dmxconvert_exe, main_vmap, tmp_kv2)
            patched_main = tmp_kv2.read_text(encoding="utf-8", errors="ignore")
            main_changed = False
            if skybox_3d_vmap_rel:
                patched_main, sky_injected = inject_skybox_reference_kv2(
                    patched_main,
                    target_vmap_rel=skybox_3d_vmap_rel,
                )
                summary.skybox_3d_injected = sky_injected
                main_changed = main_changed or sky_injected
            if need_rain_map_params:
                patched_main, rain_params_injected = inject_rain_map_parameters_kv2(
                    patched_main,
                    rain_strength=1.0,
                )
                summary.rain_map_params_injected = rain_params_injected
                main_changed = main_changed or rain_params_injected
            if main_changed:
                main_vmap.write_text(patched_main, encoding="utf-8")
            tmp_kv2.unlink(missing_ok=True)

    return summary
