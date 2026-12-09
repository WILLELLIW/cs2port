"""Optional local ONNX Runtime PBR enhancer plugin (CUDA / DirectML / CPU)."""

from __future__ import annotations

import importlib
import os
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

from cs2port.plugins.base import PbrEnhancerPlugin
from cs2port.plugins.onnx_pbr.graph_builder import ensure_builtin_pbr_onnx
from cs2port.plugins.onnx_pbr.model_registry import (
    download_pretrained_pbr_model,
    find_cached_pretrained_pbr_model,
)

_PROVIDER_ORDER = (
    "CUDAExecutionProvider",
    "DmlExecutionProvider",
    "CPUExecutionProvider",
)


def is_onnxruntime_available() -> bool:
    """Return True if `onnxruntime` can be imported."""
    try:
        importlib.import_module("onnxruntime")
        return True
    except ImportError:
        return False


def select_execution_providers(available: list[str], device: str = "auto") -> list[str]:
    """Select ONNX Runtime execution providers based on requested device & machine capability."""
    dev = device.strip().lower()
    if dev == "cpu":
        return ["CPUExecutionProvider"]
    if dev == "cuda":
        if "CUDAExecutionProvider" in available:
            return ["CUDAExecutionProvider", "CPUExecutionProvider"]
        return ["CPUExecutionProvider"]
    if dev in {"dml", "directml"}:
        if "DmlExecutionProvider" in available:
            return ["DmlExecutionProvider", "CPUExecutionProvider"]
        return ["CPUExecutionProvider"]

    selected = [p for p in _PROVIDER_ORDER if p in available]
    return selected or ["CPUExecutionProvider"]


class OnnxPbrEnhancer:
    """Local ONNX Runtime normal + roughness PBR synthesizer with tiled inference."""

    name: str = "onnx_pbr"

    def __init__(
        self,
        model_path: Path,
        *,
        device: str = "auto",
        normal_strength: float = 2.4,
        tile_size: int = 512,
        tile_overlap: int = 32,
        flip_green: bool | None = None,
    ) -> None:
        try:
            ort: Any = importlib.import_module("onnxruntime")
        except ImportError as exc:
            raise RuntimeError(
                '未安装可选依赖 onnxruntime。请运行 `pip install "cs2port[onnx]"` '
                '或 GPU 版 `pip install "cs2port[onnx-gpu]"` 后再启用 `--pbr-mode onnx`。'
            ) from exc

        self.model_path = Path(model_path).resolve()
        if not self.model_path.exists():
            raise FileNotFoundError(f"ONNX PBR 模型不存在：{self.model_path}")

        available = list(ort.get_available_providers())
        providers = select_execution_providers(available, device=device)
        sess_opts = ort.SessionOptions()
        sess_opts.intra_op_num_threads = max(1, min(8, (os.cpu_count() or 4) // 2))
        self._session = ort.InferenceSession(
            str(self.model_path),
            sess_options=sess_opts,
            providers=providers,
        )
        active = list(self._session.get_providers())
        self.provider = active[0] if active else "CPUExecutionProvider"
        self.normal_strength = normal_strength

        inp = self._session.get_inputs()[0]
        self._input_name: str = str(inp.name)
        self._input_shape = list(inp.shape)
        self._output_names: list[str] = [str(o.name) for o in self._session.get_outputs()]
        self._is_nhwc = (
            len(self._input_shape) == 4
            and self._input_shape[-1] in {1, 3}
            and self._input_shape[1] not in {1, 3}
        )
        self._is_grayscale = (
            len(self._input_shape) == 4
            and ((self._input_shape[-1] == 1) if self._is_nhwc else (self._input_shape[1] == 1))
        )
        # Detect fixed spatial dimensions (e.g. DeepBump [1, 1, 256, 256])
        spatial_h = self._input_shape[1] if self._is_nhwc else (
            self._input_shape[2] if len(self._input_shape) == 4 else None
        )
        spatial_w = self._input_shape[2] if self._is_nhwc else (
            self._input_shape[3] if len(self._input_shape) == 4 else None
        )
        self._fixed_hw: tuple[int, int] | None = (
            (int(spatial_h), int(spatial_w))
            if isinstance(spatial_h, int) and isinstance(spatial_w, int) and spatial_h > 0 and spatial_w > 0
            else None
        )
        if self._fixed_hw is not None:
            self.tile_size = min(self._fixed_hw[0], self._fixed_hw[1])
            self.tile_overlap = max(16, min(tile_overlap, self.tile_size // 4))
        else:
            self.tile_size = max(128, tile_size)
            self.tile_overlap = max(8, min(tile_overlap, self.tile_size // 4))

        # Auto-flip OpenGL +Y green channel -> Source 2 DirectX -Y for DeepBump models
        if flip_green is None:
            self.flip_green = "deepbump" in self.model_path.name.lower()
        else:
            self.flip_green = flip_green

    @staticmethod
    def _derive_roughness_from_normals(
        tile_rgb: np.ndarray,
        norm_rgb: np.ndarray,
        base_roughness: float,
    ) -> np.ndarray:
        """Synthesize curvature & micro-slope modulated roughness from a predicted normal map."""
        lum = 0.299 * tile_rgb[..., 0] + 0.587 * tile_rgb[..., 1] + 0.114 * tile_rgb[..., 2]
        centered_lum = lum - float(np.mean(lum))
        nx = norm_rgb[..., 0] * 2.0 - 1.0
        ny = norm_rgb[..., 1] * 2.0 - 1.0
        slope = np.sqrt(nx * nx + ny * ny)
        # Normal divergence approximates local surface concavity (crevices trap matte dust/wear)
        dnx_dx = np.gradient(nx, axis=1)
        dny_dy = np.gradient(ny, axis=0)
        crevice = np.clip(np.abs(dnx_dx + dny_dy), 0.0, 1.0)
        rough = base_roughness - centered_lum * 0.16 + slope * 0.22 + crevice * 0.18
        return np.clip(rough, 0.05, 0.98).astype(np.float32)

    def _run_tile(
        self,
        tile_rgb: np.ndarray,
        base_roughness: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Run one float32 [H, W, 3] tile in [0, 1] -> (normal_rgb_f32 [H,W,3], rough_f32 [H,W])."""
        orig_h, orig_w, _ = tile_rgb.shape
        work_rgb = tile_rgb
        if self._fixed_hw is not None:
            fh, fw = self._fixed_hw
            pad_h = max(0, fh - orig_h)
            pad_w = max(0, fw - orig_w)
            if pad_h > 0 or pad_w > 0:
                work_rgb = np.pad(work_rgb, ((0, pad_h), (0, pad_w), (0, 0)), mode="wrap")
            if work_rgb.shape[0] > fh or work_rgb.shape[1] > fw:
                work_rgb = work_rgb[:fh, :fw, :]

        h, w, _ = work_rgb.shape
        if self._is_grayscale:
            gray = np.mean(work_rgb, axis=-1, keepdims=True).astype(np.float32)
            feed = gray[None, :, :, :] if self._is_nhwc else np.transpose(gray, (2, 0, 1))[None, ...]
        elif self._is_nhwc:
            feed = work_rgb[None, :, :, :].astype(np.float32)
        else:
            feed = np.transpose(work_rgb, (2, 0, 1))[None, :, :, :].astype(np.float32)

        outputs = self._session.run(self._output_names, {self._input_name: feed})

        # Mode A: Built-in multi-scale graph (`grad_xy` [1,2,H,W] + `micro_detail` [1,1,H,W])
        if (
            len(outputs) >= 2
            and outputs[0].ndim == 4
            and outputs[0].shape[1] == 2
            and outputs[1].ndim == 4
        ):
            grad = outputs[0][0]  # [2, H, W]
            micro = outputs[1][0, 0]  # [H, W]
            nx = -grad[0] * self.normal_strength
            ny = grad[1] * self.normal_strength  # Source 2 DirectX Y-down
            nz = np.ones((h, w), dtype=np.float32)
            inv = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-8)
            norm_rgb = np.stack(
                [nx * inv * 0.5 + 0.5, ny * inv * 0.5 + 0.5, nz * inv * 0.5 + 0.5],
                axis=-1,
            )
            lum = 0.299 * work_rgb[..., 0] + 0.587 * work_rgb[..., 1] + 0.114 * work_rgb[..., 2]
            centered = lum - float(np.mean(lum))
            rough = np.clip(base_roughness - centered * 0.16 + micro * 0.55, 0.05, 0.98)
            return (
                np.clip(norm_rgb[:orig_h, :orig_w], 0.0, 1.0),
                rough[:orig_h, :orig_w].astype(np.float32),
            )

        # Mode B: Pretrained neural normal/PBR ONNX model (e.g. DeepBump [1,3,256,256] or custom)
        out0 = np.asarray(outputs[0][0], dtype=np.float32)
        if out0.ndim == 3 and out0.shape[0] in {3, 4} and out0.shape[-1] not in {3, 4}:
            out0 = np.transpose(out0, (1, 2, 0))
        if out0.shape[0] != h or out0.shape[1] != w:
            pil_n = Image.fromarray(np.clip(out0[..., :3] * 255.0, 0, 255).astype(np.uint8))
            norm_rgb = np.asarray(pil_n.resize((w, h), Image.Resampling.BILINEAR), dtype=np.float32) / 255.0
        else:
            norm_rgb = out0[..., :3].copy()
            if float(norm_rgb.min()) < -0.05:
                norm_rgb = norm_rgb * 0.5 + 0.5

        if self.flip_green:
            # Convert OpenGL (+Y up) predicted normal to Source 2 DirectX (-Y down)
            norm_rgb[..., 1] = 1.0 - norm_rgb[..., 1]

        # Re-normalize tangent-space vectors cleanly so ||N|| == 1.0
        vec = norm_rgb * 2.0 - 1.0
        vec[..., 2] = np.maximum(vec[..., 2], 0.05)
        vlen = np.sqrt(np.sum(vec * vec, axis=-1, keepdims=True) + 1e-8)
        norm_rgb = np.clip((vec / vlen) * 0.5 + 0.5, 0.0, 1.0)

        if out0.shape[-1] >= 4 and out0.shape[0] == h and out0.shape[1] == w:
            rough = np.clip(out0[..., 3], 0.05, 0.98).astype(np.float32)
        else:
            rough = self._derive_roughness_from_normals(work_rgb, norm_rgb, base_roughness)
        return norm_rgb[:orig_h, :orig_w], rough[:orig_h, :orig_w]

    def enhance(
        self,
        color_img: Image.Image,
        *,
        material_path: str,
        base_roughness: float,
    ) -> tuple[Image.Image, Image.Image]:
        """Synthesize normal (DirectX Y-down RGB) and roughness (L) maps via ONNX Runtime."""
        _ = material_path
        rgb = np.asarray(color_img.convert("RGB"), dtype=np.float32) / 255.0
        h, w, _ = rgb.shape

        if h <= self.tile_size and w <= self.tile_size:
            norm_f, rough_f = self._run_tile(rgb, base_roughness)
        else:
            norm_acc = np.zeros((h, w, 3), dtype=np.float32)
            rough_acc = np.zeros((h, w), dtype=np.float32)
            weight_acc = np.zeros((h, w), dtype=np.float32)
            step = self.tile_size - self.tile_overlap

            y_starts = list(range(0, max(1, h - self.tile_overlap), step))
            x_starts = list(range(0, max(1, w - self.tile_overlap), step))
            for y0 in y_starts:
                y1 = min(h, y0 + self.tile_size)
                for x0 in x_starts:
                    x1 = min(w, x0 + self.tile_size)
                    tn, tr = self._run_tile(rgb[y0:y1, x0:x1], base_roughness)
                    th, tw = y1 - y0, x1 - x0
                    wy = np.ones(th, dtype=np.float32)
                    wx = np.ones(tw, dtype=np.float32)
                    ov = min(self.tile_overlap, th // 2, tw // 2)
                    if ov > 1:
                        ramp = np.linspace(0.1, 1.0, ov, dtype=np.float32)
                        if y0 > 0:
                            wy[:ov] = ramp
                        if y1 < h:
                            wy[-ov:] = ramp[::-1]
                        if x0 > 0:
                            wx[:ov] = ramp
                        if x1 < w:
                            wx[-ov:] = ramp[::-1]
                    w2d = np.outer(wy, wx)
                    norm_acc[y0:y1, x0:x1] += tn * w2d[..., None]
                    rough_acc[y0:y1, x0:x1] += tr * w2d
                    weight_acc[y0:y1, x0:x1] += w2d

            safe_w = np.maximum(weight_acc, 1e-6)
            norm_f = np.clip(norm_acc / safe_w[..., None], 0.0, 1.0)
            rough_f = np.clip(rough_acc / safe_w, 0.05, 0.98)

        normal_img = Image.fromarray((norm_f * 255.0).astype(np.uint8), mode="RGB")
        rough_img = Image.fromarray((rough_f * 255.0).astype(np.uint8), mode="L")
        return normal_img, rough_img


def create_pbr_enhancer(
    mode: str = "heuristic",
    *,
    model_path: Path | None = None,
    cache_dir: Path | None = None,
    device: str = "auto",
) -> PbrEnhancerPlugin | None:
    """Factory returning an optional ONNX/DeepBump PBR enhancer, or None for CPU Sobel heuristic."""
    norm_mode = mode.strip().lower()
    if norm_mode == "heuristic":
        return None
    if norm_mode not in {"onnx", "deepbump", "auto"}:
        raise ValueError(f"无效的 pbr-mode: '{mode}'（可选 heuristic / onnx / deepbump / auto）。")

    if not is_onnxruntime_available():
        if norm_mode == "auto":
            return None
        raise RuntimeError(
            '未安装可选依赖 onnxruntime。请运行 `pip install "cs2port[onnx]"` '
            '或 GPU 版 `pip install "cs2port[onnx-gpu]"`，或改用 `--pbr-mode heuristic`。'
        )

    eff_cache = cache_dir or (Path("work") / "cache" / "models")
    env_model = os.environ.get("CS2PORT_ONNX_PBR_MODEL")
    resolved_model = (
        Path(model_path).resolve()
        if model_path is not None
        else (Path(env_model).resolve() if env_model else None)
    )
    if resolved_model is None:
        if norm_mode == "deepbump":
            resolved_model = download_pretrained_pbr_model("deepbump", cache_dir=eff_cache)
        else:
            # Automatically prefer cached DeepBump neural weights over builtin filter baseline
            cached_db = find_cached_pretrained_pbr_model("deepbump", cache_dir=eff_cache)
            resolved_model = cached_db or ensure_builtin_pbr_onnx(eff_cache)
    return OnnxPbrEnhancer(resolved_model, device=device)
