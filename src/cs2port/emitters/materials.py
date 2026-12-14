"""Pakfile extraction, multicore VTF->PNG + heuristic PBR synthesis, and .vmt -> .vmat emitter."""

from __future__ import annotations

import io
import os
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
from PIL import Image
from pydantic import BaseModel, Field
from srctools.bsp import BSP
from srctools.vtf import VTF

from cs2port.frontends.source1 import classify_asset_kind, normalize_asset_path
from cs2port.ir.models import MapProjectIR, MaterialIR
from cs2port.plugins.base import PbrEnhancerPlugin

_ROUGHNESS_KEYWORDS: list[tuple[tuple[str, ...], float]] = [
    (("glass", "window", "ice", "mirror"), 0.10),
    (("tile", "marble", "ceramic", "plastic", "vinyl"), 0.34),
    (("metal", "steel", "iron", "pipe", "vent", "duct", "door", "truss", "grate"), 0.42),
    (("wood", "plank", "crate", "plywood", "timber", "cardboard"), 0.74),
    (("concrete", "brick", "stone", "plaster", "cement", "asphalt", "rock"), 0.85),
    (("dirt", "mud", "grass", "sand", "snow", "cloth", "fabric", "carpet"), 0.90),
]


class MaterialExportSummary(BaseModel):
    """Structured summary of Pakfile extraction and material conversion."""

    output_root: str
    extracted_raw_files: int = 0
    extracted_sounds: int = 0
    extracted_models: int = 0
    converted_vtfs: int = 0
    failed_vtfs: dict[str, str] = Field(default_factory=dict)
    synthesized_pbr_pairs: int = 0
    pbr_backend: str = "heuristic"
    generated_vmats: list[str] = Field(default_factory=list)
    skipped_patch_materials: int = 0
    mapped_native_materials: dict[str, str] = Field(default_factory=dict)
    mapped_native_models: dict[str, str] = Field(default_factory=dict)


def infer_base_roughness(material_path: str) -> float:
    low = material_path.lower()
    for keywords, value in _ROUGHNESS_KEYWORDS:
        if any(kw in low for kw in keywords):
            return value
    return 0.78


def _safe_rel_path(rel_path: str) -> str:
    """Sanitize archive paths against traversal or invalid Windows characters."""
    norm = normalize_asset_path(rel_path)
    parts = [p for p in norm.split("/") if p and p not in {".", ".."}]
    cleaned = "/".join(re.sub(r'[<>:"|?*]', "_", p) for p in parts)
    return cleaned


def synthesize_normal_and_roughness(
    color_img: Image.Image,
    *,
    base_roughness: float,
    normal_strength: float = 2.0,
) -> tuple[Image.Image, Image.Image]:
    """Synthesize a DirectX normal map (Y-down) and roughness map from an albedo image."""
    rgb = np.asarray(color_img.convert("RGB"), dtype=np.float32) / 255.0
    # Perceived luminance height proxy
    lum = 0.299 * rgb[:, :, 0] + 0.587 * rgb[:, :, 1] + 0.114 * rgb[:, :, 2]

    # Fast vectorized Sobel gradients with edge padding
    pad = np.pad(lum, 1, mode="edge")
    gx = (
        (pad[:-2, 2:] + 2.0 * pad[1:-1, 2:] + pad[2:, 2:])
        - (pad[:-2, :-2] + 2.0 * pad[1:-1, :-2] + pad[2:, :-2])
    )
    gy = (
        (pad[2:, :-2] + 2.0 * pad[2:, 1:-1] + pad[2:, 2:])
        - (pad[:-2, :-2] + 2.0 * pad[:-2, 1:-1] + pad[:-2, 2:])
    )

    nx = -gx * normal_strength
    ny = gy * normal_strength  # Source 2 expects DirectX Y-down green channel
    nz = np.ones_like(lum, dtype=np.float32)
    inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-8)
    nx *= inv_len
    ny *= inv_len
    nz *= inv_len

    normal_rgb = np.stack(
        [
            np.clip((nx * 0.5 + 0.5) * 255.0, 0, 255),
            np.clip((ny * 0.5 + 0.5) * 255.0, 0, 255),
            np.clip((nz * 0.5 + 0.5) * 255.0, 0, 255),
        ],
        axis=-1,
    ).astype(np.uint8)
    normal_img = Image.fromarray(normal_rgb, mode="RGB")

    # Subtle roughness modulation around the heuristic surface baseline
    centered = lum - float(np.mean(lum))
    rough = np.clip(base_roughness - centered * 0.18, 0.05, 0.98)
    rough_img = Image.fromarray((rough * 255.0).astype(np.uint8), mode="L")
    return normal_img, rough_img


_PURE_EMISSIVE_TOKENS = (
    "lights/",
    "light_",
    "bulb",
    "lamp",
    "neon",
    "glow",
    "screen",
    "monitor",
    "ads/",
    "sign",
    "laser",
    "florescent",
    "fluorescent",
)


def ensure_self_illum_mask(
    png_path: Path,
    *,
    mat_path: str = "",
) -> tuple[Path | None, bool]:
    """Resolve CS2 `TextureSelfIllumMask` for Source 1 `$selfillum 1` materials.

    Source 1 stores `$selfillum` masks in the RGBA alpha channel of `$basetexture`, whereas CS2's
    `csgo_complex.vfx` samples `TextureSelfIllumMask` from RGB/Red. Passing the RGB albedo directly
    makes entire opaque panels (like `desk_console2`) glow fullbright.

    Returns `(mask_png_path, enable_self_illum)`:
      - Partial RGBA alpha (`0 < max`, `min < 250`): extract grayscale alpha to `*_cs2port_selfillum.png`.
      - All-zero alpha: disable `F_SELF_ILLUM`.
      - Fully opaque (`min >= 250` or no alpha band, e.g. DXT1): keep emissive only for pure light/
        screen/ad materials; disable `F_SELF_ILLUM` on opaque metal/console panels.
    """
    if not png_path.exists():
        return None, False
    mask_path = png_path.with_name(f"{png_path.stem}_cs2port_selfillum.png")
    try:
        with Image.open(png_path) as im:
            if "A" in im.getbands():
                alpha = im.getchannel("A")
                lo, hi = alpha.getextrema()
                if isinstance(lo, (int, float)) and isinstance(hi, (int, float)):
                    if hi <= 0:
                        return None, False
                    if lo < 250:
                        if not mask_path.exists():
                            alpha.save(mask_path, format="PNG")
                        return mask_path, True
            hint = f"{mat_path} {png_path.as_posix()}".lower()
            if any(tok in hint for tok in _PURE_EMISSIVE_TOKENS):
                return png_path, True
            return None, False
    except Exception:  # noqa: BLE001 - corrupt/unreadable image
        return None, False


def ensure_translucency_mask(png_path: Path) -> Path | None:
    """Extract an 8-bit grayscale alpha mask (`*_cs2port_trans.png`) from an RGBA PNG if translucent.

    CS2's `csgo_complex.vfx` samples `TextureTranslucency` from the RGB/Red channel rather than
    RGBA alpha; dark opaque alpha-tested textures (like chainlink wire fences) vanish completely
    if the RGB albedo is passed directly to `TextureTranslucency`.
    """
    if not png_path.exists():
        return None
    trans_path = png_path.with_name(f"{png_path.stem}_cs2port_trans.png")
    if trans_path.exists():
        return trans_path
    try:
        with Image.open(png_path) as im:
            if "A" not in im.getbands():
                return None
            alpha = im.getchannel("A")
            lo, _ = alpha.getextrema()
            if isinstance(lo, (int, float)) and lo >= 255:
                return None
            alpha.save(trans_path, format="PNG")
            return trans_path
    except Exception:  # noqa: BLE001 - corrupt/unreadable image
        return None


def _convert_vtf_worker(
    task: tuple[str, str, bool, float],
) -> tuple[str, bool, str | None, str | None, str | None, str | None]:
    """Top-level multiprocessing worker: decode one .vtf to .png (+ optional PBR & alpha mask)."""
    vtf_abs, png_abs, need_pbr, base_rough = task
    vtf_path = Path(vtf_abs)
    png_path = Path(png_abs)
    try:
        raw = vtf_path.read_bytes()
        vtf = VTF.read(io.BytesIO(raw))
        frame = vtf.get(frame=0, mipmap=0)
        img = frame.to_PIL()
        png_path.parent.mkdir(parents=True, exist_ok=True)
        img.save(png_path, format="PNG")

        trans_out: str | None = None
        if "A" in img.getbands():
            alpha = img.getchannel("A")
            lo, _ = alpha.getextrema()
            if isinstance(lo, (int, float)) and lo < 255:
                t_path = png_path.with_name(f"{png_path.stem}_cs2port_trans.png")
                alpha.save(t_path, format="PNG")
                trans_out = str(t_path)

        normal_out: str | None = None
        rough_out: str | None = None
        if need_pbr:
            n_img, r_img = synthesize_normal_and_roughness(img, base_roughness=base_rough)
            n_path = png_path.with_name(f"{png_path.stem}_cs2port_normal.png")
            r_path = png_path.with_name(f"{png_path.stem}_cs2port_rough.png")
            n_img.save(n_path, format="PNG")
            r_img.save(r_path, format="PNG")
            normal_out = str(n_path)
            rough_out = str(r_path)
        return (vtf_abs, True, None, normal_out, rough_out, trans_out)
    except Exception as exc:  # noqa: BLE001 - isolate bad VTFs
        return (vtf_abs, False, repr(exc), None, None, None)


def _tex_rel_to_png(tex_ref: str | None, converted_pngs: set[str]) -> str | None:
    """Resolve a VMT texture ref (e.g. 'custom/wall') to an exported addon-relative PNG path."""
    if not tex_ref:
        return None
    norm = _safe_rel_path(tex_ref)
    if norm.endswith(".vtf"):
        norm = norm[:-4]
    if not norm.startswith("materials/"):
        norm = f"materials/{norm}"
    candidate = f"{norm}.png"
    if candidate in converted_pngs:
        return candidate
    return None


def _render_special_vmat(
    mat: MaterialIR,
    color: str,
    normal: str,
    rough: str,
    trans_tex: str | None,
    *,
    color2: str | None = None,
    normal2: str | None = None,
    rough2: str | None = None,
    blend_mod: str | None = None,
) -> str | None:
    """Emit specialized CS2 shaders for WorldVertexTransition, DecalModulate, $additive, and $decal."""
    shader_low = (mat.shader or "").strip().lower()
    is_additive = mat.params.get("$additive", "").strip().lower() in {"1", "true", "yes"}
    is_decal = (
        mat.params.get("$decal", "").strip().lower() in {"1", "true", "yes"}
        or mat.path.lower().startswith("materials/decals/")
    )

    if shader_low == "worldvertextransition" and color2:
        n2 = normal2 or "materials/default/default_normal.tga"
        r2 = rough2 or "materials/default/default_rough.tga"
        h1 = blend_mod or "materials/default/default_color.tga"
        h2 = blend_mod or "materials/default/default_color.tga"
        return "\n".join(
            [
                "// GENERATED BY cs2port (M4 dual-layer displacement blend emitter)",
                "",
                "Layer0",
                "{",
                '\tshader "csgo_environment_blend.vfx"',
                "",
                "\t//---- Fog ----",
                '\tg_bFogEnabled "1"',
                "",
                "\t//---- Material 1 ----",
                f'\tTextureColor1 "{color}"',
                f'\tTextureNormal1 "{normal}"',
                f'\tTextureRoughness1 "{rough}"',
                '\tTextureAmbientOcclusion1 "materials/default/default_ao.tga"',
                f'\tTextureHeight1 "{h1}"',
                "",
                "\t//---- Material 2 ----",
                f'\tTextureColor2 "{color2}"',
                f'\tTextureNormal2 "{n2}"',
                f'\tTextureRoughness2 "{r2}"',
                '\tTextureAmbientOcclusion2 "materials/default/default_ao.tga"',
                f'\tTextureHeight2 "{h2}"',
                '\tg_flBlendSoftness2 "0.500"',
                "}",
                "",
            ]
        )

    if shader_low == "decalmodulate":
        return "\n".join(
            [
                "// GENERATED BY cs2port (M1 deterministic PBR emitter)",
                "",
                "Layer0",
                "{",
                '\tshader "csgo_decalmodulate.vfx"',
                "\tF_OVERLAY 1",
                f'\tTextureColor "{color}"',
                "}",
                "",
            ]
        )

    if is_additive:
        # Exact Valve CS2 schema (verified from materials/decals/offexitlightwe.vmat_c):
        # F_BLEND_MODE 4 = Additive blend on csgo_unlitgeneric.vfx (F_ADDITIVE_BLEND is ignored!).
        lines = [
            "// GENERATED BY cs2port (M1 deterministic PBR emitter)",
            "",
            "Layer0",
            "{",
            '\tshader "csgo_unlitgeneric.vfx"',
            "\tF_BLEND_MODE 4",
            "\tF_UNLIT 1",
            "\tF_VERTEX_COLOR 1",
            f'\tTextureColor "{color}"',
            "}",
            "",
        ]
        return "\n".join(lines)

    if is_decal and (mat.translucent or mat.alpha_test):
        alpha_src = trans_tex or color
        return "\n".join(
            [
                "// GENERATED BY cs2port (M1 deterministic PBR emitter)",
                "",
                "Layer0",
                "{",
                '\tshader "csgo_static_overlay.vfx"',
                "\tF_BLEND_MODE 1",
                "\tF_LIT 1",
                "",
                "\t//---- Ambient Occlusion ----",
                '\tTextureAmbientOcclusion "materials/default/default_ao.tga"',
                "",
                "\t//---- Color ----",
                '\tg_vColorTint "[1.000000 1.000000 1.000000 0.000000]"',
                f'\tTextureColor "{color}"',
                "",
                "\t//---- Fog ----",
                '\tg_bFogEnabled "1"',
                "",
                "\t//---- Lighting ----",
                '\tTextureMetalness "materials/default/default_metal.tga"',
                f'\tTextureRoughness "{rough}"',
                "",
                "\t//---- Normal Map ----",
                f'\tTextureNormal "{normal}"',
                "",
                "\t//---- Translucent ----",
                '\tg_flOpacityScale "1.000"',
                f'\tTextureTranslucency "{alpha_src}"',
                "}",
                "",
            ]
        )

    return None


def ensure_water_textures(
    out_root: Path, normal_tex: str | None = None
) -> tuple[str, str, str]:
    """Ensure clean tileable flowmap, noise, and wave normal PNGs exist for csgo_water.vfx."""
    wdir = out_root / "materials" / "_cs2port_water"
    wdir.mkdir(parents=True, exist_ok=True)

    flow_rel = "materials/_cs2port_water/cs2port_water_flow.png"
    flow_abs = out_root / flow_rel
    if not flow_abs.exists():
        # Smooth steady diagonal current (128 = zero flow; slight smooth curl avoids tiling seams)
        yy, xx = np.mgrid[0:64, 0:64].astype(np.float32)
        u_flow = np.clip(164.0 + 10.0 * np.sin(2.0 * np.pi * yy / 64.0), 0.0, 255.0)
        v_flow = np.clip(144.0 + 10.0 * np.cos(2.0 * np.pi * xx / 64.0), 0.0, 255.0)
        flow_rgba = np.zeros((64, 64, 4), dtype=np.uint8)
        flow_rgba[..., 0] = u_flow.astype(np.uint8)
        flow_rgba[..., 1] = v_flow.astype(np.uint8)
        flow_rgba[..., 3] = 255
        Image.fromarray(flow_rgba, mode="RGBA").save(flow_abs, format="PNG")

    noise_rel = "materials/_cs2port_water/cs2port_water_noise.png"
    noise_abs = out_root / noise_rel
    if not noise_abs.exists():
        yy, xx = np.mgrid[0:64, 0:64].astype(np.float32)
        n = (
            128.0
            + 42.0 * np.sin(2.0 * np.pi * xx / 64.0) * np.cos(2.0 * np.pi * yy / 64.0)
            + 26.0 * np.sin(4.0 * np.pi * (xx + yy) / 64.0)
            + 16.0 * np.cos(6.0 * np.pi * (xx - 2.0 * yy) / 64.0)
        )
        Image.fromarray(np.clip(n, 0.0, 255.0).astype(np.uint8), mode="L").save(
            noise_abs, format="PNG"
        )

    if normal_tex:
        cand_abs = out_root / normal_tex
        use_supplied = True
        if cand_abs.exists():
            try:
                arr = np.asarray(Image.open(cand_abs).convert("RGB"), dtype=np.float32)
                # Legacy 2004 Source 1 water normals (e.g. dev/water_normal.vtf) have tiny RG std (~3-4)
                # and look flat/mirror-grey under CS2 csgo_water.vfx; prefer our multi-octave ripples.
                if float(max(arr[..., 0].std(), arr[..., 1].std())) < 12.0:
                    use_supplied = False
            except Exception:  # noqa: BLE001
                use_supplied = False
        if use_supplied:
            return normal_tex, flow_rel, noise_rel

    norm_rel = "materials/_cs2port_water/cs2port_water_normal.png"
    norm_abs = out_root / norm_rel
    if not norm_abs.exists():
        # Tileable multi-octave ocean/ripple heightfield -> DirectX normal map
        yy, xx = np.mgrid[0:256, 0:256].astype(np.float32)
        tau = 2.0 * np.pi / 256.0
        h = (
            0.35 * np.sin(tau * (3.0 * xx + 2.0 * yy))
            + 0.25 * np.cos(tau * (5.0 * xx - 4.0 * yy))
            + 0.18 * np.sin(tau * (9.0 * xx + 7.0 * yy))
            + 0.12 * np.cos(tau * (13.0 * xx - 11.0 * yy))
            + 0.10 * np.sin(tau * (19.0 * xx + 17.0 * yy))
        )
        gx = np.roll(h, -1, axis=1) - np.roll(h, 1, axis=1)
        gy = np.roll(h, -1, axis=0) - np.roll(h, 1, axis=0)
        nx = -gx * 2.2
        ny = gy * 2.2
        nz = np.ones_like(h)
        inv = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz)
        rgb = np.stack(
            [
                np.clip((nx * inv * 0.5 + 0.5) * 255.0, 0.0, 255.0),
                np.clip((ny * inv * 0.5 + 0.5) * 255.0, 0.0, 255.0),
                np.clip((nz * inv * 0.5 + 0.5) * 255.0, 0.0, 255.0),
            ],
            axis=-1,
        ).astype(np.uint8)
        Image.fromarray(rgb, mode="RGB").save(norm_abs, format="PNG")
    return norm_rel, flow_rel, noise_rel


def render_vmat_text(
    mat: MaterialIR,
    *,
    color_tex: str | None,
    normal_tex: str | None,
    rough_tex: str | None,
    trans_tex: str | None = None,
    self_illum_tex: str | None = None,
    allow_self_illum: bool | None = None,
    water_flow_tex: str | None = None,
    water_noise_tex: str | None = None,
    color_tex2: str | None = None,
    normal_tex2: str | None = None,
    rough_tex2: str | None = None,
    blend_mod_tex: str | None = None,
) -> str:
    """Emit a deterministic CS2 Layer0 .vmat file compilable by resourcecompiler.exe."""
    eff_color = color_tex
    eff_normal = normal_tex
    eff_rough = rough_tex
    eff_color2 = color_tex2
    if eff_color is None and eff_color2 is not None:
        # Half-missing WorldVertexTransition: render the available custom layer instead of blank white.
        eff_color = eff_color2
        eff_normal = eff_normal or normal_tex2
        eff_rough = eff_rough or rough_tex2
        eff_color2 = None

    color = eff_color or "materials/default/default_color.tga"
    normal = eff_normal or "materials/default/default_normal.tga"
    rough = eff_rough or "materials/default/default_rough.tga"

    special = _render_special_vmat(
        mat,
        color,
        normal,
        rough,
        trans_tex,
        color2=eff_color2 if eff_color is not None else None,
        normal2=normal_tex2,
        rough2=rough_tex2,
        blend_mod=blend_mod_tex,
    )
    if special is not None:
        return special

    lines = [
        "// GENERATED BY cs2port (M1 deterministic PBR emitter)",
        "",
        "Layer0",
        "{",
    ]

    if mat.is_water:
        flow_t = water_flow_tex or "materials/_cs2port_water/cs2port_water_flow.png"
        noise_t = water_noise_tex or "materials/_cs2port_water/cs2port_water_noise.png"
        low_path = mat.path.lower()
        is_toxic = any(k in low_path for k in ("slime", "toxic", "acid", "waste"))
        is_ocean = not is_toxic and any(
            k in low_path for k in ("water2", "water4", "dev_water", "ocean", "sea", "coast")
        )
        uv_scale = "420.000" if is_ocean else "180.000"
        bump_str = "4.000" if is_ocean else "3.500"
        if is_toxic:
            fog_col = "[0.055000 0.165000 0.065000 0.000000]"
        elif is_ocean:
            fog_col = "[0.095000 0.185000 0.245000 0.000000]"
        else:
            fog_col = "[0.065000 0.135000 0.145000 0.000000]"
        lines.extend(
            [
                '\tshader "csgo_water.vfx"',
                "\tF_FLOW_NORMALS 1",
                "\tF_FRESNEL 1",
                "\tF_LIGHTMAP_WATER_FOG 1",
                f'\tTextureNormal "{normal}"',
                f'\tTextureFlow "{flow_t}"',
                f'\tTextureNoise "{noise_t}"',
                f'\tg_flBumpStrength "{bump_str}"',
                '\tg_flFlowTimeScale "1.000"',
                '\tg_flNoiseUvScale "0.001"',
                '\tg_flNormalFlowTimeIntervalInSeconds "1.000"',
                '\tg_flNormalFlowUvScrollDistance "0.500"',
                f'\tg_flNormalUvScale "{uv_scale}"',
                '\tg_flWorldUvScale "1.000"',
                '\tg_flReflectionAmount "0.900"',
                '\tg_flRefractionAmount "0.800"',
                '\tg_flWaterDepth "32.000"',
                '\tg_flWaterStart "-16.000"',
                '\tg_vExtraTexCoordScroll "[0.000000 0.000000 0.000000 0.000000]"',
                '\tg_vReflectionTint "[0.784314 0.784314 0.784314 0.000000]"',
                '\tg_vRefractionTint "[0.784314 0.784314 0.784314 0.000000]"',
                f'\tg_vWaterFogColor "{fog_col}"',
                "\tAttributes",
                "\t{",
                '\t\tmapbuilder.nonsolid "1"',
                '\t\tmapbuilder.water "1"',
                "\t}",
                "\tSystemAttributes",
                "\t{",
                '\t\tPhysicsSurfaceProperties "water"',
                "\t}",
                "}",
                "",
            ]
        )
        return "\n".join(lines)

    lines.append('\tshader "csgo_complex.vfx"')

    # Feature flags
    emit_self_illum = mat.self_illum and (allow_self_illum is not False)
    if mat.alpha_test:
        lines.append('\tF_ALPHA_TEST "1"')
    elif mat.translucent:
        lines.append('\tF_TRANSLUCENT "1"')
        # Match Valve CS2 glass/translucent convention so skylights & windows let
        # VRAD3 direct sun/sky rays pass instead of casting opaque shadows.
        lines.append('\tF_DO_NOT_CAST_SHADOWS "1"')
    if emit_self_illum:
        lines.append('\tF_SELF_ILLUM "1"')

    lines.extend(
        [
            "",
            "\t//---- Ambient Occlusion ----",
            '\tTextureAmbientOcclusion "materials/default/default_ao.tga"',
            "",
            "\t//---- Color ----",
            '\tg_vColorTint "[1.000000 1.000000 1.000000 0.000000]"',
            f'\tTextureColor "{color}"',
            "",
            "\t//---- Fog ----",
            '\tg_bFogEnabled "1"',
            "",
            "\t//---- Lighting ----",
            '\tTextureMetalness "materials/default/default_metal.tga"',
            f'\tTextureRoughness "{rough}"',
            "",
            "\t//---- Normal Map ----",
            f'\tTextureNormal "{normal}"',
        ]
    )

    if mat.alpha_test or mat.translucent:
        alpha_src = trans_tex or color
        lines.extend(
            [
                "",
                "\t//---- Translucent ----",
                f'\tTextureTranslucency "{alpha_src}"',
            ]
        )
        if mat.alpha_test:
            lines.append('\tg_flAlphaTestReference "0.500"')
    if emit_self_illum:
        si_mask = self_illum_tex or color
        low_path = mat.path.lower()
        is_light_panel = (
            low_path.startswith("materials/lights/")
            or (mat.shader or "").strip().lower() == "unlitgeneric"
        )
        si_brightness = "3.000" if is_light_panel else "1.000"
        lines.extend(
            [
                "",
                "\t//---- Self Illum ----",
                '\tg_flSelfIllumAlbedoFactor "1.000"',
                f'\tg_flSelfIllumBrightness "{si_brightness}"',
                '\tg_flSelfIllumScale "1.000"',
                f'\tTextureSelfIllumMask "{si_mask}"',
            ]
        )

    lines.extend(["}", ""])
    return "\n".join(lines)


def export_map_assets_and_materials(
    bsp_path: Path,
    ir: MapProjectIR,
    output_root: Path,
    *,
    raw_staging_root: Path | None = None,
    synthesize_pbr: bool = True,
    pbr_enhancer: PbrEnhancerPlugin | None = None,
    workers: int | None = None,
) -> MaterialExportSummary:
    """Extract custom pakfile assets, batch-convert VTF->PNG/PBR, and emit CS2 .vmat files."""
    out = Path(output_root).resolve()
    out.mkdir(parents=True, exist_ok=True)
    raw_staging = Path(raw_staging_root).resolve() if raw_staging_root else (out / "_s1_pak_raw")
    raw_staging.mkdir(parents=True, exist_ok=True)

    backend_label = (
        f"{pbr_enhancer.name} ({pbr_enhancer.provider})"
        if (synthesize_pbr and pbr_enhancer is not None)
        else ("heuristic" if synthesize_pbr else "disabled")
    )
    summary = MaterialExportSummary(output_root=str(out), pbr_backend=backend_label)

    # Record native CS2 asset mappings computed by AssetResolvePass
    for path, asset in ir.assets.items():
        if asset.strategy == "map_to_cs2_native" and asset.target_path:
            if asset.kind == "material":
                summary.mapped_native_materials[path] = asset.target_path
            elif asset.kind == "model":
                summary.mapped_native_models[path] = asset.target_path

    # 1. Extract non-junk custom files from BSP pakfile
    vtf_rel_to_abs: dict[str, Path] = {}
    if bsp_path.suffix.lower() == ".bsp":
        bsp = BSP(bsp_path)
        pak = bsp.pakfile
        for info in pak.infolist():
            if info.is_dir():
                continue
            safe_rel = _safe_rel_path(info.filename)
            if not safe_rel:
                continue
            kind = classify_asset_kind(safe_rel)
            if kind == "compiled_junk":
                continue

            data = pak.read(info)
            summary.extracted_raw_files += 1

            if safe_rel.endswith(".vtf"):
                dst = raw_staging / safe_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                vtf_rel_to_abs[safe_rel] = dst
            elif kind == "sound":
                dst = out / safe_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                summary.extracted_sounds += 1
            elif kind == "model":
                dst = raw_staging / safe_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)
                summary.extracted_models += 1
            else:
                dst = raw_staging / safe_rel
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(data)

    # 2. Identify which albedo VTFs need synthesized PBR maps (no explicit $bumpmap)
    albedo_pbr_roughness: dict[str, float] = {}
    if synthesize_pbr:
        for mat in ir.materials.values():
            if mat.origin != "pakfile" or mat.patch_of is not None or mat.is_tool_material:
                continue
            if mat.is_water:
                continue
            layer_pairs = [
                (mat.base_texture, mat.bump_map),
                (mat.params.get("$basetexture2"), mat.params.get("$bumpmap2")),
            ]
            for bt_ref, bm_ref in layer_pairs:
                if bt_ref and not bm_ref:
                    norm_tex = _safe_rel_path(bt_ref)
                    if not norm_tex.startswith("materials/"):
                        norm_tex = f"materials/{norm_tex}"
                    if not norm_tex.endswith(".vtf"):
                        norm_tex = f"{norm_tex}.vtf"
                    albedo_pbr_roughness[norm_tex] = infer_base_roughness(mat.path)

    # 3. Multicore VTF -> PNG (+ heuristic Normal/Roughness when no ONNX plugin is active)
    tasks: list[tuple[str, str, bool, float]] = []
    abs_to_png_rel: dict[str, str] = {}
    onnx_pending: list[tuple[str, float]] = []
    for vtf_rel, vtf_abs in sorted(vtf_rel_to_abs.items()):
        png_rel = vtf_rel[:-4] + ".png"
        png_abs = out / png_rel
        wants_pbr = vtf_rel in albedo_pbr_roughness
        base_rough = albedo_pbr_roughness.get(vtf_rel, 0.78)
        need_cpu_pbr = wants_pbr and pbr_enhancer is None
        if wants_pbr and pbr_enhancer is not None:
            onnx_pending.append((png_rel, base_rough))
        tasks.append((str(vtf_abs), str(png_abs), need_cpu_pbr, base_rough))
        abs_to_png_rel[str(vtf_abs)] = png_rel

    converted_pngs: set[str] = set()
    synthesized_normal_for_png: dict[str, str] = {}
    synthesized_rough_for_png: dict[str, str] = {}
    extracted_trans_for_png: dict[str, str] = {}

    if tasks:
        max_workers = workers or min(12, max(1, (os.cpu_count() or 4) - 2))
        if max_workers <= 1 or len(tasks) <= 4:
            results = [_convert_vtf_worker(t) for t in tasks]
        else:
            with ProcessPoolExecutor(max_workers=max_workers) as pool:
                results = list(pool.map(_convert_vtf_worker, tasks))

        for vtf_abs_str, ok, err, n_abs, r_abs, t_abs in results:
            png_rel = abs_to_png_rel[vtf_abs_str]
            if ok:
                summary.converted_vtfs += 1
                converted_pngs.add(png_rel)
                if n_abs and r_abs:
                    summary.synthesized_pbr_pairs += 1
                    synthesized_normal_for_png[png_rel] = (
                        Path(n_abs).relative_to(out).as_posix().lower()
                    )
                    synthesized_rough_for_png[png_rel] = (
                        Path(r_abs).relative_to(out).as_posix().lower()
                    )
                if t_abs:
                    extracted_trans_for_png[png_rel] = (
                        Path(t_abs).relative_to(out).as_posix().lower()
                    )
            else:
                summary.failed_vtfs[png_rel.replace(".png", ".vtf")] = err or "unknown error"

    # 3b. Optional main-process ONNX/GPU PBR synthesis (never spawns CUDA DLLs in CPU workers)
    if pbr_enhancer is not None and onnx_pending:
        for png_rel, base_rough in onnx_pending:
            if png_rel not in converted_pngs:
                continue
            png_abs = out / png_rel
            try:
                with Image.open(png_abs) as img:
                    n_img, r_img = pbr_enhancer.enhance(
                        img,
                        material_path=png_rel,
                        base_roughness=base_rough,
                    )
                n_path = png_abs.with_name(f"{png_abs.stem}_cs2port_normal.png")
                r_path = png_abs.with_name(f"{png_abs.stem}_cs2port_rough.png")
                n_img.save(n_path, format="PNG")
                r_img.save(r_path, format="PNG")
                summary.synthesized_pbr_pairs += 1
                synthesized_normal_for_png[png_rel] = (
                    n_path.relative_to(out).as_posix().lower()
                )
                synthesized_rough_for_png[png_rel] = (
                    r_path.relative_to(out).as_posix().lower()
                )
            except Exception:  # noqa: BLE001 - fall back to heuristic Sobel on single-image error
                with Image.open(png_abs) as img:
                    n_img, r_img = synthesize_normal_and_roughness(img, base_roughness=base_rough)
                n_path = png_abs.with_name(f"{png_abs.stem}_cs2port_normal.png")
                r_path = png_abs.with_name(f"{png_abs.stem}_cs2port_rough.png")
                n_img.save(n_path, format="PNG")
                r_img.save(r_path, format="PNG")
                summary.synthesized_pbr_pairs += 1
                synthesized_normal_for_png[png_rel] = (
                    n_path.relative_to(out).as_posix().lower()
                )
                synthesized_rough_for_png[png_rel] = (
                    r_path.relative_to(out).as_posix().lower()
                )

    # 4. Emit CS2 .vmat files for every real custom pakfile material
    for mat in sorted(ir.materials.values(), key=lambda m: m.path):
        if mat.patch_of is not None:
            summary.skipped_patch_materials += 1
            continue
        if mat.origin != "pakfile" or mat.is_tool_material:
            continue

        safe_mat_rel = _safe_rel_path(mat.path)
        vmat_rel = safe_mat_rel[:-4] + ".vmat" if safe_mat_rel.endswith(".vmt") else f"{safe_mat_rel}.vmat"
        color_tex = _tex_rel_to_png(mat.base_texture, converted_pngs)
        color_tex2 = _tex_rel_to_png(mat.params.get("$basetexture2"), converted_pngs)
        if color_tex is None and color_tex2 is not None:
            color_tex = color_tex2
            color_tex2 = None
        normal_tex = _tex_rel_to_png(mat.bump_map, converted_pngs)
        normal_tex2 = _tex_rel_to_png(mat.params.get("$bumpmap2"), converted_pngs)
        if normal_tex is None and color_tex2 is None and normal_tex2 is not None:
            normal_tex = normal_tex2
            normal_tex2 = None
        blend_mod_tex = _tex_rel_to_png(mat.params.get("$blendmodulatetexture"), converted_pngs)
        rough_tex: str | None = None
        rough_tex2: str | None = None
        trans_tex: str | None = extracted_trans_for_png.get(color_tex) if color_tex else None
        if trans_tex is None and color_tex and (mat.alpha_test or mat.translucent):
            t_mask = ensure_translucency_mask(out / color_tex)
            if t_mask is not None:
                trans_tex = t_mask.relative_to(out).as_posix().lower()

        self_illum_tex: str | None = None
        allow_self_illum: bool | None = None
        if mat.self_illum:
            explicit_si = _tex_rel_to_png(mat.params.get("$selfillummask"), converted_pngs)
            if explicit_si is not None:
                self_illum_tex = explicit_si
                allow_self_illum = True
            elif color_tex is not None:
                si_path, allow_self_illum = ensure_self_illum_mask(
                    out / color_tex, mat_path=mat.path
                )
                if si_path is not None:
                    self_illum_tex = si_path.relative_to(out).as_posix().lower()

        if normal_tex is None and color_tex is not None:
            normal_tex = synthesized_normal_for_png.get(color_tex)
            rough_tex = synthesized_rough_for_png.get(color_tex)
        if normal_tex2 is None and color_tex2 is not None:
            normal_tex2 = synthesized_normal_for_png.get(color_tex2)
            rough_tex2 = synthesized_rough_for_png.get(color_tex2)

        water_flow_tex: str | None = None
        water_noise_tex: str | None = None
        if mat.is_water:
            # Prefer real tangent-space $normalmap over legacy DX8 $bumpmap (e.g. dev/water_dudv)
            water_norm = _tex_rel_to_png(mat.params.get("$normalmap"), converted_pngs)
            if water_norm is None and normal_tex and "dudv" not in normal_tex.lower():
                water_norm = normal_tex
            normal_tex, water_flow_tex, water_noise_tex = ensure_water_textures(out, water_norm)

        vmat_text = render_vmat_text(
            mat,
            color_tex=color_tex,
            normal_tex=normal_tex,
            rough_tex=rough_tex,
            trans_tex=trans_tex,
            self_illum_tex=self_illum_tex,
            allow_self_illum=allow_self_illum,
            water_flow_tex=water_flow_tex,
            water_noise_tex=water_noise_tex,
            color_tex2=color_tex2,
            normal_tex2=normal_tex2,
            rough_tex2=rough_tex2,
            blend_mod_tex=blend_mod_tex,
        )
        vmat_path = out / vmat_rel
        vmat_path.parent.mkdir(parents=True, exist_ok=True)
        vmat_path.write_text(vmat_text, encoding="utf-8")
        summary.generated_vmats.append(vmat_rel)
        if " " in vmat_rel:
            alias_rel = vmat_rel.replace(" ", "_")
            alias_path = out / alias_rel
            alias_path.parent.mkdir(parents=True, exist_ok=True)
            alias_path.write_text(vmat_text, encoding="utf-8")
            summary.generated_vmats.append(alias_rel)

    manifest_path = out / "material_manifest.json"
    manifest_path.write_text(summary.model_dump_json(indent=2), encoding="utf-8")
    return summary
