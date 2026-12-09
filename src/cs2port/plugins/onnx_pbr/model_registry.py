"""On-demand open-source pretrained ONNX PBR weight registry & SHA-256 verified downloader.

Weights are downloaded on demand into the local cache directory (`work/cache/models/`) and are
NEVER bundled into the MIT-licensed `cs2port` repository.
"""

from __future__ import annotations

import hashlib
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class PretrainedPbrModelSpec:
    """Metadata for a downloadable open-source ONNX normal/PBR prediction model."""

    key: str
    filename: str
    url: str
    sha256: str
    size_mb: float
    license_name: str
    author: str
    normal_convention: Literal["opengl", "directx"]
    description: str


PRETRAINED_PBR_MODELS: dict[str, PretrainedPbrModelSpec] = {
    "deepbump": PretrainedPbrModelSpec(
        key="deepbump",
        filename="deepbump256.onnx",
        url="https://raw.githubusercontent.com/HugoTini/DeepBump/master/deepbump256.onnx",
        sha256="3a2ababc5fa652b19040a0f3d639b71826368e52ad805cf70ffb0e7c96a54d67",
        size_mb=26.7,
        license_name="GPL-3.0",
        author="HugoTini/DeepBump",
        normal_convention="opengl",
        description="MobileNetV2 U-Net color-to-normal ONNX model (256x256 grayscale -> tangent normal).",
    ),
}


def compute_sha256(path: Path) -> str:
    """Compute hex SHA-256 checksum of a file in streaming 1 MB chunks."""
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(1024 * 1024)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def get_pretrained_model_spec(model_key: str) -> PretrainedPbrModelSpec:
    key = model_key.strip().lower()
    if key not in PRETRAINED_PBR_MODELS:
        avail = ", ".join(sorted(PRETRAINED_PBR_MODELS))
        raise ValueError(f"未知的预训练 PBR 模型 '{model_key}'（可用：{avail}）。")
    return PRETRAINED_PBR_MODELS[key]


def find_cached_pretrained_pbr_model(
    model_key: str = "deepbump",
    *,
    cache_dir: Path | None = None,
    verify_checksum: bool = False,
) -> Path | None:
    """Return local cached path for `model_key` if present (and optionally checksum-verified)."""
    spec = get_pretrained_model_spec(model_key)
    root = Path(cache_dir) if cache_dir is not None else (Path("work") / "cache" / "models")
    cand = root / spec.filename
    if not cand.is_file() or cand.stat().st_size == 0:
        return None
    if verify_checksum and compute_sha256(cand) != spec.sha256:
        return None
    return cand.resolve()


def download_pretrained_pbr_model(
    model_key: str = "deepbump",
    *,
    cache_dir: Path | None = None,
    force: bool = False,
    timeout_sec: int = 120,
) -> Path:
    """Download and SHA-256 verify an open-source pretrained ONNX PBR model into `cache_dir`."""
    spec = get_pretrained_model_spec(model_key)
    root = (Path(cache_dir) if cache_dir is not None else (Path("work") / "cache" / "models")).resolve()
    root.mkdir(parents=True, exist_ok=True)
    dst = root / spec.filename

    if not force and dst.is_file() and dst.stat().st_size > 0:
        if compute_sha256(dst) == spec.sha256:
            return dst

    tmp = dst.with_suffix(".onnx.part")
    req = urllib.request.Request(spec.url, headers={"User-Agent": "cs2port/0.1"})
    try:
        with urllib.request.urlopen(req, timeout=timeout_sec) as resp, tmp.open("wb") as out_f:
            while True:
                buf = resp.read(256 * 1024)
                if not buf:
                    break
                out_f.write(buf)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(f"下载预训练 PBR 模型 `{spec.key}` 失败（{spec.url}）：{exc}") from exc

    got_sha = compute_sha256(tmp)
    if got_sha != spec.sha256:
        tmp.unlink(missing_ok=True)
        raise RuntimeError(
            f"预训练模型 `{spec.filename}` SHA-256 校验失败："
            f"期望 {spec.sha256[:16]}...，实得 {got_sha[:16]}..."
        )
    tmp.replace(dst)
    return dst
