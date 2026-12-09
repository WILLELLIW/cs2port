"""Pure-Python ONNX protobuf builder for the built-in multi-scale PBR enhancer graph.

Generates a valid ONNX (ir_version=8, opset=17) convolutional graph with zero dependency on the
`onnx` or `torch` packages, executable directly by `onnxruntime` (CUDA / DirectML / CPU).
"""

from __future__ import annotations

import struct
from pathlib import Path

import numpy as np


def _pb_varint(val: int) -> bytes:
    if val < 0:
        val &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = val & 0x7F
        val >>= 7
        if val:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def _pb_tag(field_no: int, wire_type: int) -> bytes:
    return _pb_varint((field_no << 3) | wire_type)


def _pb_int(field_no: int, val: int) -> bytes:
    return _pb_tag(field_no, 0) + _pb_varint(val)


def _pb_bytes(field_no: int, data: bytes) -> bytes:
    return _pb_tag(field_no, 2) + _pb_varint(len(data)) + data


def _pb_str(field_no: int, text: str) -> bytes:
    return _pb_bytes(field_no, text.encode("utf-8"))


def _pb_attr_ints(name: str, values: list[int]) -> bytes:
    # AttributeProto: name=1(str), ints=8(repeated int64), type=20(INTS=7)
    parts = [_pb_str(1, name), _pb_int(20, 7)]
    for v in values:
        parts.append(_pb_int(8, v))
    return b"".join(parts)


def _pb_tensor_f32(name: str, arr: np.ndarray) -> bytes:
    # TensorProto: dims=1(repeated int64), data_type=2(FLOAT=1), name=8(str), raw_data=9(bytes)
    a = np.ascontiguousarray(arr, dtype="<f4")
    parts = [_pb_int(1, int(d)) for d in a.shape]
    parts.append(_pb_int(2, 1))
    parts.append(_pb_str(8, name))
    parts.append(_pb_bytes(9, a.tobytes()))
    return b"".join(parts)


def _pb_tensor_shape_dim(dim: int | str) -> bytes:
    # TensorShapeProto.Dimension: dim_value=1(int64), dim_param=2(str)
    if isinstance(dim, int):
        return _pb_int(1, dim)
    return _pb_str(2, dim)


def _pb_value_info_f32(name: str, dims: list[int | str]) -> bytes:
    # ValueInfoProto: name=1(str), type=2(TypeProto{tensor_type=1{elem_type=1(FLOAT), shape=2{dim=1}}})
    shape_msg = b"".join(_pb_bytes(1, _pb_tensor_shape_dim(d)) for d in dims)
    tensor_type = _pb_int(1, 1) + _pb_bytes(2, shape_msg)
    type_proto = _pb_bytes(1, tensor_type)
    return _pb_str(1, name) + _pb_bytes(2, type_proto)


def _pb_node(
    op_type: str,
    inputs: list[str],
    outputs: list[str],
    name: str,
    attrs: list[bytes] | None = None,
) -> bytes:
    # NodeProto: input=1, output=2, name=3, op_type=4, attribute=5
    parts: list[bytes] = []
    for inp in inputs:
        parts.append(_pb_str(1, inp))
    for out in outputs:
        parts.append(_pb_str(2, out))
    parts.append(_pb_str(3, name))
    parts.append(_pb_str(4, op_type))
    for attr in attrs or []:
        parts.append(_pb_bytes(5, attr))
    return b"".join(parts)


def _gaussian_5x5() -> np.ndarray:
    k1 = np.array([1.0, 4.0, 6.0, 4.0, 1.0], dtype=np.float32)
    k2 = np.outer(k1, k1)
    k2 /= float(k2.sum())
    return k2.reshape(1, 1, 5, 5)


def _scharr_kernels() -> np.ndarray:
    gx = np.array(
        [[-3.0, 0.0, 3.0], [-10.0, 0.0, 10.0], [-3.0, 0.0, 3.0]],
        dtype=np.float32,
    ) / 16.0
    gy = np.array(
        [[-3.0, -10.0, -3.0], [0.0, 0.0, 0.0], [3.0, 10.0, 3.0]],
        dtype=np.float32,
    ) / 16.0
    return np.stack([gx, gy], axis=0).reshape(2, 1, 3, 3)


def build_multiscale_pbr_onnx_bytes() -> bytes:
    """Build raw bytes of a multi-scale Scharr + micro-detail ONNX model (opset 17)."""
    w_luma = np.array([0.299, 0.587, 0.114], dtype=np.float32).reshape(1, 3, 1, 1)
    w_scharr = _scharr_kernels()
    w_gauss5 = _gaussian_5x5()
    w_box5 = np.full((1, 1, 5, 5), 1.0 / 25.0, dtype=np.float32)
    w_eps = np.array([1e-6], dtype=np.float32)
    # Fuse fine (0.65) + macro-bevel (0.55) gradients along X and Y channels
    w_fuse = np.array(
        [
            [0.65, 0.0, 0.55, 0.0],
            [0.0, 0.65, 0.0, 0.55],
        ],
        dtype=np.float32,
    ).reshape(2, 4, 1, 1)

    initializers = [
        _pb_tensor_f32("w_luma", w_luma),
        _pb_tensor_f32("w_scharr", w_scharr),
        _pb_tensor_f32("w_gauss5", w_gauss5),
        _pb_tensor_f32("w_box5", w_box5),
        _pb_tensor_f32("w_fuse", w_fuse),
        _pb_tensor_f32("w_eps", w_eps),
    ]

    nodes = [
        _pb_node("Conv", ["albedo", "w_luma"], ["luma"], "n_luma"),
        _pb_node(
            "Conv",
            ["luma", "w_scharr"],
            ["grad_fine"],
            "n_grad_fine",
            [_pb_attr_ints("pads", [1, 1, 1, 1])],
        ),
        _pb_node(
            "Conv",
            ["luma", "w_gauss5"],
            ["luma_blur"],
            "n_luma_blur",
            [_pb_attr_ints("pads", [2, 2, 2, 2])],
        ),
        _pb_node(
            "Conv",
            ["luma_blur", "w_scharr"],
            ["grad_broad"],
            "n_grad_broad",
            [_pb_attr_ints("pads", [1, 1, 1, 1])],
        ),
        _pb_node(
            "Concat",
            ["grad_fine", "grad_broad"],
            ["grad_cat"],
            "n_grad_cat",
            [_pb_int(1, 0) if False else _pb_str(1, "axis") + _pb_int(3, 1) + _pb_int(20, 2)],
        ),
        _pb_node("Conv", ["grad_cat", "w_fuse"], ["grad_xy"], "n_grad_fuse"),
        _pb_node("Sub", ["luma", "luma_blur"], ["hp"], "n_hp"),
        _pb_node("Mul", ["hp", "hp"], ["hp_sq"], "n_hp_sq"),
        _pb_node(
            "Conv",
            ["hp_sq", "w_box5"],
            ["hp_var"],
            "n_hp_var",
            [_pb_attr_ints("pads", [2, 2, 2, 2])],
        ),
        _pb_node("Add", ["hp_var", "w_eps"], ["hp_var_safe"], "n_hp_safe"),
        _pb_node("Sqrt", ["hp_var_safe"], ["micro_detail"], "n_micro_detail"),
    ]

    # GraphProto: node=1, name=2, initializer=5, input=11, output=12
    graph_parts: list[bytes] = []
    for n in nodes:
        graph_parts.append(_pb_bytes(1, n))
    graph_parts.append(_pb_str(2, "cs2port_multiscale_pbr_v1"))
    for init in initializers:
        graph_parts.append(_pb_bytes(5, init))
    graph_parts.append(_pb_bytes(11, _pb_value_info_f32("albedo", [1, 3, "H", "W"])))
    graph_parts.append(_pb_bytes(12, _pb_value_info_f32("grad_xy", [1, 2, "H", "W"])))
    graph_parts.append(_pb_bytes(12, _pb_value_info_f32("micro_detail", [1, 1, "H", "W"])))
    graph_bytes = b"".join(graph_parts)

    # OperatorSetIdProto: domain=1(str=""), version=2(int64=17)
    opset = _pb_str(1, "") + _pb_int(2, 17)

    # ModelProto: ir_version=1(int64=8), producer_name=2, graph=7, opset_import=8
    _ = struct  # keep stdlib import clean if extended
    return b"".join(
        [
            _pb_int(1, 8),
            _pb_str(2, "cs2port"),
            _pb_bytes(7, graph_bytes),
            _pb_bytes(8, opset),
        ]
    )


def ensure_builtin_pbr_onnx(cache_dir: Path) -> Path:
    """Create (or reuse) the built-in multi-scale PBR ONNX model under `cache_dir`."""
    target = Path(cache_dir).resolve() / "cs2port_multiscale_pbr_v1.onnx"
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(build_multiscale_pbr_onnx_bytes())
    return target
