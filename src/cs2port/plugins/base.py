"""Protocol boundaries for optional AI/ML plugins (kept strictly opt-in)."""

from __future__ import annotations

from typing import Protocol

from PIL import Image
from pydantic import BaseModel, Field


class PbrEnhancerPlugin(Protocol):
    """Optional plugin protocol for local ML/ONNX normal & roughness synthesis."""

    name: str
    provider: str

    def enhance(
        self,
        color_img: Image.Image,
        *,
        material_path: str,
        base_roughness: float,
    ) -> tuple[Image.Image, Image.Image]:
        """Return (normal_rgb_dx, roughness_l) images matching `color_img` dimensions."""
        ...


class VScriptTranslationRequest(BaseModel):
    """Context passed to an optional LLM VScript -> TypeScript cs_script plugin."""

    script_path: str
    squirrel_source: str
    attached_entities: list[str] = Field(default_factory=list)
    detected_apis: list[str] = Field(default_factory=list)
    deterministic_ts_draft: str
    point_script_dts_excerpt: str = ""
    previous_tsc_error: str | None = None


class VScriptTranslatorPlugin(Protocol):
    """Optional plugin protocol for LLM-assisted Squirrel -> TypeScript translation."""

    name: str

    def translate(self, request: VScriptTranslationRequest) -> str:
        """Return candidate TypeScript source targeting `cs_script/point_script`."""
        ...
