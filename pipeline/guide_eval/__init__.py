"""Guide evaluation, semantic diffing, invariant checking, and reporting tools."""

from .normalize import (
    NormalizedGuide,
    NormalizedStep,
    NormalizedTask,
    diff_ir_shapes,
    extract_ir_shape,
    normalize_guide,
)

__all__ = [
    "NormalizedGuide",
    "NormalizedStep",
    "NormalizedTask",
    "diff_ir_shapes",
    "extract_ir_shape",
    "normalize_guide",
]
