"""CS2 addon asset emitters and resourcecompiler wrappers."""

from cs2port.emitters.compiler import CompileResult, compile_resources
from cs2port.emitters.map_import import (
    MapImportResult,
    compile_vmap,
    decide_compile_vis,
    import_vmf_to_vmap,
    write_addon_info,
    write_tour_config,
)
from cs2port.emitters.materials import MaterialExportSummary, export_map_assets_and_materials
from cs2port.emitters.models import (
    ModelImportSummary,
    import_custom_models,
    patch_vmdl_missing_materials,
)
from cs2port.emitters.s1_vpk_extract import (
    S1VpkExtractSummary,
    Source1VpkBank,
    extract_s1_vpk_assets,
)
from cs2port.emitters.skybox3d import Skybox3DSummary, extract_3d_skybox_from_vmf
from cs2port.emitters.sounds import (
    SoundEventSpec,
    SoundExportSummary,
    export_sounds_and_soundevents,
)
from cs2port.emitters.vmap_patch import (
    AtmosphereMode,
    AtmosphereProfile,
    VmapPatchSummary,
    patch_imported_vmap_lighting_and_probes,
    patch_skybox3d_vmap_kv2,
    resolve_atmosphere_profile,
    select_cs2_sky_material,
)
from cs2port.emitters.vscript_ts import VScriptExportSummary, export_vscripts_to_cs_script
from cs2port.emitters.weather import (
    ASH_VPCF_REL,
    RAIN_VPCF_REL,
    SNOW_VPCF_REL,
    emit_weather_particles,
    precipitation_kind,
    weather_vpcf_rel,
)
from cs2port.emitters.ze_bridge import ZeBridgeSummary, export_ze_bridge

__all__ = [
    "ASH_VPCF_REL",
    "AtmosphereMode",
    "AtmosphereProfile",
    "CompileResult",
    "MapImportResult",
    "MaterialExportSummary",
    "ModelImportSummary",
    "RAIN_VPCF_REL",
    "S1VpkExtractSummary",
    "SNOW_VPCF_REL",
    "Skybox3DSummary",
    "SoundEventSpec",
    "SoundExportSummary",
    "Source1VpkBank",
    "VScriptExportSummary",
    "VmapPatchSummary",
    "ZeBridgeSummary",
    "compile_resources",
    "compile_vmap",
    "decide_compile_vis",
    "emit_weather_particles",
    "export_map_assets_and_materials",
    "export_sounds_and_soundevents",
    "export_vscripts_to_cs_script",
    "export_ze_bridge",
    "extract_3d_skybox_from_vmf",
    "extract_s1_vpk_assets",
    "import_custom_models",
    "import_vmf_to_vmap",
    "patch_imported_vmap_lighting_and_probes",
    "patch_skybox3d_vmap_kv2",
    "patch_vmdl_missing_materials",
    "precipitation_kind",
    "resolve_atmosphere_profile",
    "select_cs2_sky_material",
    "weather_vpcf_rel",
    "write_addon_info",
    "write_tour_config",
]
