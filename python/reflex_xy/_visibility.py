"""Mount-local legend predicates on a shared Reflex kernel."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from xy._figure import Figure

HIDDEN_KEY = "hidden"


@contextmanager
def mount_visibility(figure: Figure, hidden: Any) -> Iterator[None]:
    """Apply one request's exclusions under the caller's figure lock.

    Keep no per-viewer state on the registry entry. Reuse the kernel's
    validation and aggregation paths, restoring even after malformed input.
    """
    if hidden is None:
        yield
        return
    if not isinstance(hidden, list):
        raise ValueError("expected a list of legend exclusions")
    previous = {}
    try:
        for item in hidden:
            if not isinstance(item, dict) or item.keys() - {"trace", "category"}:
                raise ValueError("expected a legend exclusion")
            if "category" in item and type(item["category"]) is not int:
                raise ValueError("expected a category index")
            tid = item.get("trace")
            if type(tid) is not int or not 0 <= tid < len(figure.traces):
                raise ValueError("invalid legend trace")
            trace = figure.traces[tid]
            if tid not in previous:
                previous[tid] = (trace.hidden, trace.hidden_categories)
                trace.hidden_categories = trace.hidden_categories.copy()
            figure.legend_toggle(tid, True, item.get("category"))
        yield
    finally:
        for tid, (flag, categories) in previous.items():
            trace = figure.traces[tid]
            trace.hidden, trace.hidden_categories = flag, categories
