"""Generate native CS2 `.vpcf` weather particle systems for Source 1 `func_precipitation`.

CS2's `csgo.fgd` excludes `func_precipitation`, and Valve's shipped `particles/rain_fx/rain_sheet.vpcf`
is effectively invisible in-game (`m_flMaxDrawDistance = 600` conflicts with `VisibilityInputs` fading
to 0 below 800u, plus a tiny `[-8..8]` frustum box). Generating addon-local `vpcf66` particle systems
referenced by tiled `info_particle_system` entities gives reliable, roof-colliding, FPS-friendly
rain / snow / ash precipitation matching Source 1 volumes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

WeatherKind = Literal["rain", "snow", "ash"]

VPCF66_HEADER = (
    "<!-- kv3 encoding:text:version{e21c7f3c-8a33-41c5-9977-a76d3a32aa0d} "
    "format:vpcf66:version{326b1595-45e8-4004-aa5a-3e08655ff51f} -->"
)

RAIN_VPCF_REL = "particles/cs2port_weather/cs2port_rain.vpcf"
SNOW_VPCF_REL = "particles/cs2port_weather/cs2port_snow.vpcf"
ASH_VPCF_REL = "particles/cs2port_weather/cs2port_ash.vpcf"


def precipitation_kind(preciptype: int) -> WeatherKind:
    """Map Source 1 `func_precipitation.preciptype` integer to weather particle kind."""
    if preciptype in {1, 3, 7}:
        return "snow"
    if preciptype in {2, 5}:
        return "ash"
    return "rain"


def weather_vpcf_rel(kind: WeatherKind) -> str:
    """Return addon-relative `.vpcf` path for a generated weather particle kind."""
    if kind == "snow":
        return SNOW_VPCF_REL
    if kind == "ash":
        return ASH_VPCF_REL
    return RAIN_VPCF_REL


def build_rain_vpcf_kv3(
    *,
    emit_rate: float = 220.0,
    max_particles: int = 450,
) -> str:
    """Build a native CS2 `vpcf66` falling rain streak particle system (1024x1024u box, roof-colliding)."""
    rate = max(60.0, min(400.0, float(emit_rate)))
    cap = max(180, min(800, int(max_particles)))
    return f"""{VPCF66_HEADER}
{{
\t_class = "CParticleSystemDefinition"
\tm_bShouldHitboxesFallbackToRenderBounds = false
\tm_nMaxParticles = {cap}
\tm_BoundingBoxMin = [ -560.0, -560.0, -1200.0 ]
\tm_BoundingBoxMax = [ 560.0, 560.0, 64.0 ]
\tm_flMaxDrawDistance = 3200.0
\tm_bShouldSort = false
\tm_nBehaviorVersion = 12
\tm_Renderers =
\t[
\t\t{{
\t\t\t_class = "C_OP_RenderTrails"
\t\t\tm_flMinLength = 34.0
\t\t\tm_flMaxLength = 86.0
\t\t\tm_flSelfIllumAmount =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 0.85
\t\t\t}}
\t\t\tm_flDiffuseAmount =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 0.25
\t\t\t}}
\t\t\tm_vecTexturesInput =
\t\t\t[
\t\t\t\t{{
\t\t\t\t\tm_hTexture = resource:"materials/particle/rain_streak.vtex"
\t\t\t\t\tm_TextureControls =
\t\t\t\t\t{{
\t\t\t\t\t\tm_flFinalTextureScaleV =
\t\t\t\t\t\t{{
\t\t\t\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\t\t\t\tm_flLiteralValue = -1.0
\t\t\t\t\t\t}}
\t\t\t\t\t\tm_flFinalTextureOffsetV =
\t\t\t\t\t\t{{
\t\t\t\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\t\t\t\tm_flLiteralValue = 1.0
\t\t\t\t\t\t}}
\t\t\t\t\t}}
\t\t\t\t}},
\t\t\t]
\t\t\tm_nOutputBlendMode = "PARTICLE_OUTPUT_BLEND_MODE_ADD"
\t\t}},
\t]
\tm_Operators =
\t[
\t\t{{
\t\t\t_class = "C_OP_Decay"
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_BasicMovement"
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_FadeIn"
\t\t\tm_flFadeInTimeMin = 0.06
\t\t\tm_flFadeInTimeMax = 0.1
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_FadeOut"
\t\t\tm_flFadeOutTimeMin = 0.08
\t\t\tm_flFadeOutTimeMax = 0.12
\t\t\tm_bProportional = false
\t\t\tm_flFadeBias = 0.75
\t\t}},
\t]
\tm_Initializers =
\t[
\t\t{{
\t\t\t_class = "C_INIT_CreateWithinBox"
\t\t\tm_vecMin =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ -512.0, -512.0, -160.0 ]
\t\t\t}}
\t\t\tm_vecMax =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ 512.0, 512.0, 0.0 ]
\t\t\t}}
\t\t\tm_bLocalSpace = true
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_VelocityRandom"
\t\t\tm_LocalCoordinateSystemSpeedMin =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ -35.0, -25.0, -1080.0 ]
\t\t\t}}
\t\t\tm_LocalCoordinateSystemSpeedMax =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ 15.0, 20.0, -860.0 ]
\t\t\t}}
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 0.36
\t\t\t\tm_flRandomMax = 0.68
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t\tm_nOutputField = 7
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 0.75
\t\t\t\tm_flRandomMax = 1.3
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 1.25
\t\t\t}}
\t\t\tm_nOutputField = 1
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 0.06
\t\t\t\tm_flRandomMax = 0.1
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t\tm_nOutputField = 10
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_RandomColor"
\t\t\tm_ColorMin = [ 155, 174, 192, null ]
\t\t\tm_ColorMax = [ 228, 236, 245, null ]
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_LifespanFromVelocity"
\t\t\tm_nMaxPlanes = 48
\t\t\tm_flMaxTraceLength = 1400.0
\t\t\tm_CollisionGroupName = "DEBRIS"
\t\t}},
\t]
\tm_Emitters =
\t[
\t\t{{
\t\t\t_class = "C_OP_ContinuousEmitter"
\t\t\tm_flEmitRate =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = {rate:.1f}
\t\t\t}}
\t\t}},
\t]
}}
"""


def build_snow_vpcf_kv3(
    *,
    emit_rate: float = 95.0,
    max_particles: int = 550,
) -> str:
    """Build a native CS2 `vpcf66` falling snow particle system (1024x1024u box, roof-colliding)."""
    rate = max(30.0, min(220.0, float(emit_rate)))
    cap = max(180, min(900, int(max_particles)))
    return f"""{VPCF66_HEADER}
{{
\t_class = "CParticleSystemDefinition"
\tm_bShouldHitboxesFallbackToRenderBounds = false
\tm_nMaxParticles = {cap}
\tm_BoundingBoxMin = [ -560.0, -560.0, -1000.0 ]
\tm_BoundingBoxMax = [ 560.0, 560.0, 64.0 ]
\tm_flMaxDrawDistance = 2800.0
\tm_bShouldSort = false
\tm_nBehaviorVersion = 12
\tm_Renderers =
\t[
\t\t{{
\t\t\t_class = "C_OP_RenderSprites"
\t\t\tm_flSelfIllumAmount =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 0.85
\t\t\t}}
\t\t\tm_flDiffuseAmount =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 0.25
\t\t\t}}
\t\t\tm_vecTexturesInput =
\t\t\t[
\t\t\t\t{{
\t\t\t\t\tm_hTexture = resource:"materials/particle/smoke1/smoke1.vtex"
\t\t\t\t}},
\t\t\t]
\t\t\tm_nOutputBlendMode = "PARTICLE_OUTPUT_BLEND_MODE_ADD"
\t\t}},
\t]
\tm_Operators =
\t[
\t\t{{
\t\t\t_class = "C_OP_Decay"
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_BasicMovement"
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_FadeIn"
\t\t\tm_flFadeInTimeMin = 0.25
\t\t\tm_flFadeInTimeMax = 0.45
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_FadeOut"
\t\t\tm_flFadeOutTimeMin = 0.3
\t\t\tm_flFadeOutTimeMax = 0.5
\t\t\tm_bProportional = false
\t\t}},
\t]
\tm_Initializers =
\t[
\t\t{{
\t\t\t_class = "C_INIT_CreateWithinBox"
\t\t\tm_vecMin =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ -512.0, -512.0, -160.0 ]
\t\t\t}}
\t\t\tm_vecMax =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ 512.0, 512.0, 0.0 ]
\t\t\t}}
\t\t\tm_bLocalSpace = true
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_VelocityRandom"
\t\t\tm_LocalCoordinateSystemSpeedMin =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ -45.0, -45.0, -150.0 ]
\t\t\t}}
\t\t\tm_LocalCoordinateSystemSpeedMax =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ 45.0, 45.0, -80.0 ]
\t\t\t}}
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 0.4
\t\t\t\tm_flRandomMax = 0.78
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t\tm_nOutputField = 7
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 2.2
\t\t\t\tm_flRandomMax = 4.4
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 5.5
\t\t\t}}
\t\t\tm_nOutputField = 1
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_RandomColor"
\t\t\tm_ColorMin = [ 210, 224, 240, null ]
\t\t\tm_ColorMax = [ 250, 252, 255, null ]
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_LifespanFromVelocity"
\t\t\tm_nMaxPlanes = 48
\t\t\tm_flMaxTraceLength = 1200.0
\t\t\tm_CollisionGroupName = "DEBRIS"
\t\t}},
\t]
\tm_Emitters =
\t[
\t\t{{
\t\t\t_class = "C_OP_ContinuousEmitter"
\t\t\tm_flEmitRate =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = {rate:.1f}
\t\t\t}}
\t\t}},
\t]
}}
"""


def build_ash_vpcf_kv3(
    *,
    emit_rate: float = 85.0,
    max_particles: int = 450,
) -> str:
    """Build a native CS2 `vpcf66` drifting ash/ember particle system (1024x1024u box)."""
    rate = max(25.0, min(180.0, float(emit_rate)))
    cap = max(150, min(750, int(max_particles)))
    return f"""{VPCF66_HEADER}
{{
\t_class = "CParticleSystemDefinition"
\tm_bShouldHitboxesFallbackToRenderBounds = false
\tm_nMaxParticles = {cap}
\tm_BoundingBoxMin = [ -560.0, -560.0, -1000.0 ]
\tm_BoundingBoxMax = [ 560.0, 560.0, 64.0 ]
\tm_flMaxDrawDistance = 2600.0
\tm_bShouldSort = false
\tm_nBehaviorVersion = 12
\tm_Renderers =
\t[
\t\t{{
\t\t\t_class = "C_OP_RenderSprites"
\t\t\tm_flSelfIllumAmount =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 0.65
\t\t\t}}
\t\t\tm_flDiffuseAmount =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 0.45
\t\t\t}}
\t\t\tm_vecTexturesInput =
\t\t\t[
\t\t\t\t{{
\t\t\t\t\tm_hTexture = resource:"materials/particle/smoke1/smoke1.vtex"
\t\t\t\t}},
\t\t\t]
\t\t\tm_nOutputBlendMode = "PARTICLE_OUTPUT_BLEND_MODE_ADD"
\t\t}},
\t]
\tm_Operators =
\t[
\t\t{{
\t\t\t_class = "C_OP_Decay"
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_BasicMovement"
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_FadeIn"
\t\t\tm_flFadeInTimeMin = 0.3
\t\t\tm_flFadeInTimeMax = 0.5
\t\t}},
\t\t{{
\t\t\t_class = "C_OP_FadeOut"
\t\t\tm_flFadeOutTimeMin = 0.35
\t\t\tm_flFadeOutTimeMax = 0.6
\t\t\tm_bProportional = false
\t\t}},
\t]
\tm_Initializers =
\t[
\t\t{{
\t\t\t_class = "C_INIT_CreateWithinBox"
\t\t\tm_vecMin =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ -512.0, -512.0, -160.0 ]
\t\t\t}}
\t\t\tm_vecMax =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ 512.0, 512.0, 0.0 ]
\t\t\t}}
\t\t\tm_bLocalSpace = true
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_VelocityRandom"
\t\t\tm_LocalCoordinateSystemSpeedMin =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ -55.0, -55.0, -110.0 ]
\t\t\t}}
\t\t\tm_LocalCoordinateSystemSpeedMax =
\t\t\t{{
\t\t\t\tm_nType = "PVEC_TYPE_LITERAL"
\t\t\t\tm_vLiteralValue = [ 55.0, 55.0, -45.0 ]
\t\t\t}}
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 0.32
\t\t\t\tm_flRandomMax = 0.65
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t\tm_nOutputField = 7
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_RANDOM_UNIFORM"
\t\t\t\tm_flRandomMin = 1.8
\t\t\t\tm_flRandomMax = 3.8
\t\t\t\tm_nRandomMode = "PF_RANDOM_MODE_CONSTANT"
\t\t\t}}
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_InitFloat"
\t\t\tm_InputValue =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = 6.5
\t\t\t}}
\t\t\tm_nOutputField = 1
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_RandomColor"
\t\t\tm_ColorMin = [ 145, 130, 125, null ]
\t\t\tm_ColorMax = [ 215, 165, 135, null ]
\t\t}},
\t\t{{
\t\t\t_class = "C_INIT_LifespanFromVelocity"
\t\t\tm_nMaxPlanes = 48
\t\t\tm_flMaxTraceLength = 1200.0
\t\t\tm_CollisionGroupName = "DEBRIS"
\t\t}},
\t]
\tm_Emitters =
\t[
\t\t{{
\t\t\t_class = "C_OP_ContinuousEmitter"
\t\t\tm_flEmitRate =
\t\t\t{{
\t\t\t\tm_nType = "PF_TYPE_LITERAL"
\t\t\t\tm_flLiteralValue = {rate:.1f}
\t\t\t}}
\t\t}},
\t]
}}
"""


def emit_weather_particles(
    addon_content_root: Path,
    precipitations: list[dict[str, Any]],
) -> list[Path]:
    """Generate needed addon-local `.vpcf` weather systems for Source 1 `func_precipitation` volumes."""
    if not precipitations:
        return []

    kinds_needed: dict[WeatherKind, list[float]] = {}
    for p in precipitations:
        kind = precipitation_kind(int(p.get("preciptype", 0)))
        try:
            density = float(p.get("density", 100.0))
        except (TypeError, ValueError):
            density = 100.0
        kinds_needed.setdefault(kind, []).append(density)

    written: list[Path] = []
    for kind in ("rain", "snow", "ash"):
        if kind not in kinds_needed:
            continue
        densities = kinds_needed[kind]
        avg_density = sum(densities) / max(1, len(densities))
        scale = max(0.75, min(1.3, avg_density / 100.0))
        rel = weather_vpcf_rel(kind)
        dst = addon_content_root / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        if kind == "rain":
            content = build_rain_vpcf_kv3(emit_rate=220.0 * scale, max_particles=int(450 * scale))
        elif kind == "snow":
            content = build_snow_vpcf_kv3(emit_rate=95.0 * scale, max_particles=int(550 * scale))
        else:
            content = build_ash_vpcf_kv3(emit_rate=85.0 * scale, max_particles=int(450 * scale))
        dst.write_text(content, encoding="utf-8")
        written.append(dst)

    return written
