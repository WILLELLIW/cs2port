"""Pydantic v2 data models for the Canonical Map IR."""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

SourceEngine = Literal["csgo", "css", "source1", "goldsrc"]
MapArchetype = Literal["competitive", "aim", "surf_kz", "ze", "unknown"]
Severity = Literal["error", "warn", "info"]
AssetKind = Literal[
    "texture",
    "material",
    "model",
    "sound",
    "particle",
    "script",
    "compiled_junk",
    "other",
]
AssetOrigin = Literal["pakfile", "csgo_vpk", "cs2_native", "loose", "missing"]
ResolutionStrategy = Literal[
    "map_to_cs2_native",
    "convert_custom",
    "keep_embedded",
    "drop",
    "unresolved",
]
DiagnosticCategory = Literal[
    "env",
    "asset",
    "material",
    "lighting",
    "entity",
    "ze",
    "surf",
    "vscript",
    "geometry",
]


class AABB(BaseModel):
    """Axis-aligned bounding box in Source world units."""

    min_xyz: tuple[float, float, float]
    max_xyz: tuple[float, float, float]

    @property
    def size(self) -> tuple[float, float, float]:
        return (
            self.max_xyz[0] - self.min_xyz[0],
            self.max_xyz[1] - self.min_xyz[1],
            self.max_xyz[2] - self.min_xyz[2],
        )


class MapMeta(BaseModel):
    """Top-level map metadata extracted at ingest."""

    schema_version: str = "0.1.0"
    source_path: str
    source_format: Literal["bsp", "vmf"]
    source_engine: SourceEngine = "source1"
    bsp_version: int | None = None
    map_name: str
    map_archetype: MapArchetype = "unknown"
    world_bounds: AABB | None = None
    brush_count: int = 0
    static_prop_count: int = 0
    pakfile_entry_count: int = 0


class AssetEntry(BaseModel):
    """Single asset discovered in map references or embedded pakfile."""

    path: str
    kind: AssetKind
    origin: AssetOrigin = "missing"
    size_bytes: int | None = None
    referenced_by: list[str] = Field(default_factory=list)
    strategy: ResolutionStrategy = "unresolved"
    target_path: str | None = None


class MaterialIR(BaseModel):
    """Source 1 material description prepared for CS2 .vmat conversion."""

    path: str
    shader: str | None = None
    origin: AssetOrigin = "missing"
    base_texture: str | None = None
    bump_map: str | None = None
    envmap_mask: str | None = None
    self_illum: bool = False
    alpha_test: bool = False
    translucent: bool = False
    is_water: bool = False
    is_tool_material: bool = False
    patch_of: str | None = None
    pbr_plan: Literal["rule_only", "onnx_enhance", "native_replace", "unresolved"] = "unresolved"
    params: dict[str, str] = Field(default_factory=dict)


class LightProbeVolume(BaseModel):
    """Generated or migrated CS2 combined light probe volume."""

    name: str
    origin: tuple[float, float, float]
    box_mins: tuple[float, float, float]
    box_maxs: tuple[float, float, float]
    source: Literal["cubemap", "auto_grid"] = "auto_grid"


class LightingIR(BaseModel):
    """Lighting summary extracted from Source 1 entities."""

    has_light_environment: bool = False
    sun_angles: str | None = None
    sun_pitch: float | None = None
    sun_color: str | None = None
    ambient_color: str | None = None
    skybox_name: str | None = None
    point_light_count: int = 0
    spot_light_count: int = 0
    cubemap_count: int = 0
    cubemap_source: Literal["entity", "bsp_lump", "none"] = "none"
    lightmap_bytes: int = 0
    generated_probes: list[LightProbeVolume] = Field(default_factory=list)


class EntityConnection(BaseModel):
    """Directed Source I/O connection edge between entities."""

    src_index: int
    src_classname: str
    src_targetname: str | None = None
    output: str
    target: str
    input: str
    param: str = ""
    delay: float = 0.0
    times: int = -1
    resolved_target_indices: list[int] = Field(default_factory=list)
    is_dangling: bool = False


class EntityNode(BaseModel):
    """Normalized map entity node."""

    index: int
    classname: str
    targetname: str | None = None
    hammerid: str | None = None
    origin: tuple[float, float, float] | None = None
    model: str | None = None
    vscripts: list[str] = Field(default_factory=list)
    kv: dict[str, str] = Field(default_factory=dict)


class EntityRewriteAction(BaseModel):
    """Planned or recommended entity rewrite action."""

    entity_index: int
    classname: str
    targetname: str | None = None
    action: Literal["remove", "replace_class", "rewrite_kv", "manual_review"]
    target_classname: str | None = None
    reason: str
    rule_id: str


class EntityGraphIR(BaseModel):
    """Complete map entity list, directed I/O edges, and rewrite plan."""

    nodes: list[EntityNode] = Field(default_factory=list)
    connections: list[EntityConnection] = Field(default_factory=list)
    classname_counts: dict[str, int] = Field(default_factory=dict)
    rewrite_actions: list[EntityRewriteAction] = Field(default_factory=list)
    dangling_connection_count: int = 0
    ze_indicator_score: int = 0


class VScriptUnit(BaseModel):
    """Squirrel VScript unit tracked for cs_script (TypeScript) migration."""

    path: str
    origin: AssetOrigin = "missing"
    attached_entities: list[str] = Field(default_factory=list)
    line_count: int = 0
    detected_apis: list[str] = Field(default_factory=list)
    detected_functions: list[str] = Field(default_factory=list)
    risk_level: Literal["low", "medium", "high"] = "low"
    generated_ts_path: str | None = None
    tsc_status: Literal["skipped", "passed", "needs_manual_fix"] = "skipped"


class DiagnosticItem(BaseModel):
    """Structured diagnostic emitted by any pipeline stage or pass."""

    severity: Severity
    code: str
    category: DiagnosticCategory
    message: str
    entity_ref: str | None = None
    asset_ref: str | None = None
    fix_hint: str | None = None


class MapProjectIR(BaseModel):
    """Canonical map IR persisted between every pipeline stage."""

    meta: MapMeta
    assets: dict[str, AssetEntry] = Field(default_factory=dict)
    materials: dict[str, MaterialIR] = Field(default_factory=dict)
    lighting: LightingIR = Field(default_factory=LightingIR)
    entities: EntityGraphIR = Field(default_factory=EntityGraphIR)
    scripts: list[VScriptUnit] = Field(default_factory=list)
    diagnostics: list[DiagnosticItem] = Field(default_factory=list)

    def add_diagnostic(
        self,
        *,
        severity: Severity,
        code: str,
        category: DiagnosticCategory,
        message: str,
        entity_ref: str | None = None,
        asset_ref: str | None = None,
        fix_hint: str | None = None,
    ) -> None:
        self.diagnostics.append(
            DiagnosticItem(
                severity=severity,
                code=code,
                category=category,
                message=message,
                entity_ref=entity_ref,
                asset_ref=asset_ref,
                fix_hint=fix_hint,
            )
        )

    def diagnostic_summary(self) -> dict[str, int]:
        counts = {"error": 0, "warn": 0, "info": 0}
        for item in self.diagnostics:
            counts[item.severity] += 1
        return counts

    def save_json(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(self.model_dump_json(indent=2), encoding="utf-8")

    @classmethod
    def load_json(cls, path: Path) -> MapProjectIR:
        return cls.model_validate_json(path.read_text(encoding="utf-8"))
