"""Estimate classifier compute from ONNX graph shapes without running inference."""

from __future__ import annotations

from functools import lru_cache
from math import prod
from pathlib import Path
from typing import TYPE_CHECKING, TypedDict

from google.protobuf.message import DecodeError  # type: ignore[import-untyped]

if TYPE_CHECKING:
    from onnx import GraphProto

from xupon.voice_interaction.wake_word.models import MAX_UPLOAD_BYTES

_ELEMENTWISE = {
    "Add",
    "Cast",
    "Clip",
    "Concat",
    "Constant",
    "Div",
    "Flatten",
    "Gather",
    "GreaterOrEqual",
    "Identity",
    "LayerNormalization",
    "Mul",
    "Pow",
    "ReduceMean",
    "Relu",
    "Reshape",
    "Shape",
    "Sigmoid",
    "Slice",
    "Softmax",
    "Sqrt",
    "Squeeze",
    "Sub",
    "Tanh",
    "Transpose",
    "Unsqueeze",
}


class ModelMetrics(TypedDict):
    """File size, stored parameter count and estimated multiply-accumulate operations."""

    bytes: int | None
    parameters: int | None
    macs: int | None


def inspect_model(path: Path) -> ModelMetrics:
    """Return available file metrics and cache graph inspection until the file changes."""
    try:
        info = path.stat()
        size = info.st_size
        parameters, macs = _inspect(path, size, info.st_mtime_ns, info.st_ctime_ns)
    except OSError:
        return {"bytes": None, "parameters": None, "macs": None}
    return {"bytes": size, "parameters": parameters, "macs": macs}


def _graph_macs(graph: GraphProto, inherited: dict[str, list[int]]) -> int | None:
    """Count matrix and convolution MACs, taking the more expensive conditional branch."""
    shapes = {
        **inherited,
        **{weight.name: list(weight.dims) for weight in graph.initializer},
    }
    for value in (*graph.input, *graph.value_info, *graph.output):
        shape = [dim.dim_value for dim in value.type.tensor_type.shape.dim]
        if shape and all(dim > 0 for dim in shape):
            shapes[value.name] = shape
    total = 0
    for node in graph.node:
        if node.domain not in ("", "ai.onnx"):
            return None
        if node.op_type in _ELEMENTWISE:
            continue
        if node.op_type == "If":
            branches = [
                _graph_macs(attribute.g, shapes)
                for attribute in node.attribute
                if attribute.HasField("g")
            ]
            if len(branches) != 2 or any(branch is None for branch in branches):
                return None
            total += max(branch for branch in branches if branch is not None)
            continue
        if (
            node.op_type not in ("Conv", "Gemm", "MatMul")
            or len(node.input) < 2
            or not node.output
        ):
            return None
        output = shapes.get(node.output[0], [])
        if not output:
            return None
        if node.op_type == "Conv":
            weight = shapes.get(node.input[1], [])
            if len(weight) < 3:
                return None
            terms = prod(weight[1:])
        else:
            left = shapes.get(node.input[0], [])
            if len(left) < 2:
                return None
            transpose = any(attr.name == "transA" and attr.i for attr in node.attribute)
            terms = left[-2] if transpose else left[-1]
        total += prod(output) * terms
    return total


@lru_cache(maxsize=128)
def _inspect(
    path: Path, size: int, modified_ns: int, changed_ns: int
) -> tuple[int | None, int | None]:
    """Read bounded protobuf bytes and infer tensor shapes for one embedding window."""
    if not 0 < size <= MAX_UPLOAD_BYTES:
        return None, None
    try:
        from onnx import load_model_from_string, shape_inference

        with path.open("rb") as source:
            raw = source.read(MAX_UPLOAD_BYTES + 1)
        if len(raw) != size:
            return None, None
        model = load_model_from_string(raw)
    except (DecodeError, ImportError, ValueError):
        return None, None
    parameters = sum(prod(weight.dims) for weight in model.graph.initializer)
    for value in model.graph.input:
        dimensions = value.type.tensor_type.shape.dim
        if len(dimensions) == 3 and not dimensions[0].dim_value:
            dimensions[0].dim_value = 1
    try:
        graph = shape_inference.infer_shapes(model).graph
        macs = _graph_macs(graph, {})
    except (shape_inference.InferenceError, ValueError, RuntimeError):
        macs = None
    return (
        parameters if 0 <= parameters < 2**53 else None
    ), macs if macs is not None and macs < 2**53 else None
