"""Optional local ONNX Runtime PBR normal/roughness enhancement plugin."""

from cs2port.plugins.onnx_pbr.enhancer import (
    OnnxPbrEnhancer,
    create_pbr_enhancer,
    is_onnxruntime_available,
    select_execution_providers,
)
from cs2port.plugins.onnx_pbr.graph_builder import (
    build_multiscale_pbr_onnx_bytes,
    ensure_builtin_pbr_onnx,
)
from cs2port.plugins.onnx_pbr.model_registry import (
    PRETRAINED_PBR_MODELS,
    PretrainedPbrModelSpec,
    download_pretrained_pbr_model,
    find_cached_pretrained_pbr_model,
    get_pretrained_model_spec,
)

__all__ = [
    "PRETRAINED_PBR_MODELS",
    "OnnxPbrEnhancer",
    "PretrainedPbrModelSpec",
    "build_multiscale_pbr_onnx_bytes",
    "create_pbr_enhancer",
    "download_pretrained_pbr_model",
    "ensure_builtin_pbr_onnx",
    "find_cached_pretrained_pbr_model",
    "get_pretrained_model_spec",
    "is_onnxruntime_available",
    "select_execution_providers",
]
