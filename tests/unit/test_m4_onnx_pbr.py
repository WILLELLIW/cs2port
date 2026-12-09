"""Tests for optional local ONNX Runtime PBR enhancer plugin (Milestone 4)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from cs2port.plugins.onnx_pbr import (
    OnnxPbrEnhancer,
    build_multiscale_pbr_onnx_bytes,
    create_pbr_enhancer,
    ensure_builtin_pbr_onnx,
    is_onnxruntime_available,
    select_execution_providers,
)


def test_select_execution_providers_priority_and_overrides() -> None:
    avail = ["CPUExecutionProvider", "DmlExecutionProvider", "CUDAExecutionProvider"]
    assert select_execution_providers(avail, "auto") == [
        "CUDAExecutionProvider",
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert select_execution_providers(avail, "cpu") == ["CPUExecutionProvider"]
    assert select_execution_providers(avail, "dml") == [
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    ]
    assert select_execution_providers(["CPUExecutionProvider"], "cuda") == ["CPUExecutionProvider"]


def test_create_pbr_enhancer_heuristic_returns_none() -> None:
    assert create_pbr_enhancer("heuristic") is None
    with pytest.raises(ValueError, match="无效的 pbr-mode"):
        create_pbr_enhancer("invalid_mode")


@pytest.mark.skipif(not is_onnxruntime_available(), reason="onnxruntime not installed")
def test_builtin_multiscale_onnx_pbr_inference_and_tiling(tmp_path: Path) -> None:
    raw = build_multiscale_pbr_onnx_bytes()
    assert len(raw) > 200

    model_path = ensure_builtin_pbr_onnx(tmp_path)
    assert model_path.exists()

    enhancer = OnnxPbrEnhancer(model_path, device="cpu", tile_size=128, tile_overlap=16)
    assert enhancer.name == "onnx_pbr"
    assert enhancer.provider == "CPUExecutionProvider"

    # Synthetic brick-like albedo with clear edges (tests both single-pass and tiled path)
    for size in ((64, 64), (192, 160)):
        w, h = size
        yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
        pat = ((xx // 16 + yy // 8) % 2) * 140.0 + 60.0
        rgb = np.stack([pat, pat * 0.8, pat * 0.7], axis=-1).clip(0, 255).astype(np.uint8)
        albedo = Image.fromarray(rgb, mode="RGB")

        n_img, r_img = enhancer.enhance(
            albedo,
            material_path="materials/brick/test_brick.vmt",
            base_roughness=0.85,
        )
        assert n_img.size == (w, h)
        assert n_img.mode == "RGB"
        assert r_img.size == (w, h)
        assert r_img.mode == "L"

        n_arr = np.asarray(n_img, dtype=np.float32)
        # Tangent-space normal map must point outward (+Z blue channel high) and show real edge detail
        assert float(n_arr[..., 2].mean()) > 180.0
        assert float(n_arr[..., 0].std()) > 5.0
        assert float(n_arr[..., 1].std()) > 5.0
        r_arr = np.asarray(r_img, dtype=np.float32) / 255.0
        assert 0.50 < float(r_arr.mean()) < 0.98


def test_pretrained_pbr_model_registry_and_deepbump_directx_polarity() -> None:
    from cs2port.plugins.onnx_pbr import (
        find_cached_pretrained_pbr_model,
        get_pretrained_model_spec,
    )

    spec = get_pretrained_model_spec("deepbump")
    assert spec.filename == "deepbump256.onnx"
    assert spec.normal_convention == "opengl"
    assert len(spec.sha256) == 64

    with pytest.raises(ValueError, match="未知的预训练 PBR 模型"):
        get_pretrained_model_spec("nonexistent_model")

    # If deepbump256.onnx is already cached locally, verify real neural inference + DirectX -Y flip!
    repo_cache = Path(__file__).resolve().parents[2] / "work" / "cache" / "models"
    cached = find_cached_pretrained_pbr_model("deepbump", cache_dir=repo_cache, verify_checksum=True)
    if cached is not None and is_onnxruntime_available():
        enhancer = OnnxPbrEnhancer(cached, device="cpu")
        assert enhancer.flip_green is True
        assert enhancer.tile_size == 256

        # Raised bright disk -> DirectX (-Y down) must have LOWER green at top edge than bottom edge!
        yy, xx = np.mgrid[0:320, 0:320].astype(np.float32)
        dist = np.sqrt((xx - 160.0) ** 2 + (yy - 160.0) ** 2)
        disk = np.clip((80.0 - dist) / 16.0 * 255.0, 0, 255).astype(np.uint8)
        albedo = Image.fromarray(np.stack([disk, disk, disk], axis=-1), mode="RGB")

        n_img, r_img = enhancer.enhance(
            albedo,
            material_path="materials/concrete/test.vmt",
            base_roughness=0.8,
        )
        assert n_img.size == (320, 320)
        assert r_img.size == (320, 320)
        n_arr = np.asarray(n_img, dtype=np.float32)
        # Top edge (y=88, x=160) faces upward -> DirectX -Y means G < 128; bottom edge (y=232) -> G > 128
        assert float(n_arr[88, 160, 1]) < 115.0
        assert float(n_arr[232, 160, 1]) > 140.0
        assert float(n_arr[..., 2].mean()) > 190.0

