"""Ownership boundaries between caller data and long-lived Reflex figures."""

from __future__ import annotations

import copy
import hashlib
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any

import numpy as np

if TYPE_CHECKING:
    from xy._figure import Figure


def copy_input(value: Any) -> Any:
    """Detach columns and queued tails, preserving datetime and categorical types."""
    if isinstance(value, memoryview):
        return np.array(value, copy=True)
    return copy.deepcopy(value)


def fixed_figure(figure: Figure) -> Figure:
    """Detach mutable storage without duplicating a live widget or native handles."""
    snapshot = copy.copy(figure)
    snapshot._widget = None
    # replace() resets init=False fields including pyramid handles, finalizers
    # and selection caches. A new mount starts with every series visible.
    snapshot.traces = [
        replace(
            t,
            hidden=False,
            hidden_categories=set(),
            shipped_sel=None,
            drill_mode=False,
            drill_seq=0,
        )
        for t in figure.traces
    ]
    # A single memo preserves the aliases between a trace and its ColumnStore.
    return copy.deepcopy(snapshot)


def inline_digest(figure: Figure) -> str:
    """Address both rendered content and exact server-side rows across workers."""
    spec, blob = figure.build_payload()
    digest = hashlib.sha256()

    def metadata(value: Any) -> None:
        encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode()
        digest.update(len(encoded).to_bytes(8, "big"))
        digest.update(encoded)

    def array(values: np.ndarray | None) -> None:
        if values is None:
            metadata(None)
            return
        metadata((values.dtype.str, values.shape))
        # Hash the numeric bytes directly. Rendering can quantize, filter or
        # decimate values which are still observable through an exact pick.
        digest.update(memoryview(np.ascontiguousarray(values)).cast("B"))

    metadata(spec)
    metadata(len(blob))
    digest.update(blob)
    for trace in figure.traces:
        metadata((trace.row_keys, trace.event_fields, trace.tooltip_rows))
        for column in (
            trace.x,
            trace.y,
            trace.base,
            trace.grid,
            trace.x0,
            trace.x1,
            trace.y0,
            trace.y1,
        ):
            metadata(None if column is None else column.kind)
            if column is not None:
                array(column.values)
        color = trace.color_ch
        if color is not None:
            metadata(color.categories)
            array(color.codes)
            array(color.values)
            array(color.rgba)
        if trace.size_ch is not None:
            array(trace.size_ch.values)
    return digest.hexdigest()[:20]
