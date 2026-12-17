"""Per-row mark metadata: identity, links, accessible names, text, value labels.

The declarative half of spec/api/interaction.md §11 and the bar value-label
contract in spec/api/chart-kind-contract.md. `components.Chart.figure()`
resolves a mark's columns and hands the raw per-row values here; this module
validates them, converts them to their JSON-safe or text form, and attaches
them to the traces the mark emitted. It never imports the widget or Reflex
stacks.

Row values come in one of two shapes:

* one value per row (a column name or a 1-D sequence), shared by every series
  trace the mark emits — a stacked bar's category id, say;
* for multi-series bars, one sequence per series (``n_series`` rows of
  ``n_items`` values), so each stacked segment can carry its own link or name.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any, Optional

import numpy as np

if TYPE_CHECKING:
    from ._figure import Figure
    from ._trace import Trace

# Link schemes a chart may open. Everything else with an explicit scheme —
# `javascript:`, `data:`, `vbscript:`, `file:` — is refused at build time, and
# the client re-checks before navigating (an HTML export can be edited).
SAFE_HREF_SCHEMES = frozenset({"http", "https", "mailto", "tel"})
DEFAULT_HREF_TARGET = "_blank"
HREF_TARGETS = (DEFAULT_HREF_TARGET, "_self")
BAR_LABEL_POSITIONS = ("auto", "inside", "outside", "center")

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):")
# Browsers drop ASCII whitespace and control characters inside a scheme
# ("java\tscript:"), so the scheme check runs on the stripped form.
_IGNORED_IN_SCHEME = re.compile(r"[\x00-\x20\x7f]")

# Pixel gap between a value label and the bar edge it describes.
BAR_LABEL_PAD_PX = 4.0
# Value-axis margin reserved for outside labels when the author set neither a
# domain nor a margin: the zero edge stays flush (`_zero_baseline_anchor`), so
# this only widens the open end, where the labels hang.
BAR_LABEL_OUTSIDE_MARGIN = 0.12


def _is_missing(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, np.floating) and np.isnan(value):
        return True
    if isinstance(value, np.datetime64) and np.isnat(value):
        return True
    # pandas NA/NaT without importing pandas.
    return type(value).__name__ in {"NAType", "NaTType"}


def json_value(value: Any) -> Any:
    """A JSON-safe scalar for event payloads (`key`, `fields`)."""
    if _is_missing(value):
        return None
    if isinstance(value, np.datetime64):
        return str(value)
    item = getattr(value, "item", None)
    if isinstance(value, np.generic) and callable(item):
        value = item()
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, str)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, (dt.datetime, dt.date, dt.time)) or hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _plain_number(value: float) -> str:
    """Default number text: integers bare, otherwise up to four decimals."""
    if not math.isfinite(value):
        return ""
    if value == int(value) and abs(value) < 1e15:
        return f"{int(value):,}"
    text = f"{value:,.4f}".rstrip("0").rstrip(".")
    return text or "0"


def number_text(value: float, spec: Optional[str]) -> Optional[str]:
    """Format `value` with the tooltip/axis number grammar, else plainly."""
    from ._svg import _fmt_number_spec

    if spec is not None:
        formatted = _fmt_number_spec(float(value), spec)
        if formatted is not None:
            return formatted
    return _plain_number(float(value))


def is_number_spec(spec: str) -> bool:
    """Whether `spec` is the `[prefix][,].N[f][%][suffix]` number grammar."""
    from ._svg import _fmt_number_spec

    return _fmt_number_spec(1.0, spec) is not None


def cell_text(value: Any, number_format: Optional[str] = None) -> Optional[str]:
    """One cell as display text; `None` for missing values.

    Strings stay verbatim (the client inserts them as text, never markup).
    Numbers use the tooltip number grammar when a format is given.
    """
    if _is_missing(value):
        return None
    if isinstance(value, np.generic):
        value = value.item()
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, (int, float)):
        return number_text(float(value), number_format)
    if isinstance(value, (dt.datetime, dt.date)) or hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value)


def _row_list(raw: Any) -> list[Any]:
    if hasattr(raw, "to_pylist"):
        return raw.to_pylist()
    if hasattr(raw, "to_list"):
        return list(raw.to_list())
    dtype = getattr(raw, "dtype", None)
    if isinstance(raw, np.ndarray) and dtype is not None and dtype.kind in "mM":
        # `tolist()` turns datetime64[ns]/timedelta64[ns] into bare integers;
        # keep the NumPy scalars so `json_value` renders ISO strings.
        return list(raw.reshape(-1)) if raw.ndim else [raw[()]]
    if hasattr(raw, "tolist") and not isinstance(raw, (str, bytes)):
        out = raw.tolist()
        return out if isinstance(out, list) else [out]
    if isinstance(raw, (str, bytes)) or not isinstance(raw, Sequence):
        raise ValueError("expected a sequence of per-row values")
    return list(raw)


def per_series_rows(raw: Any, n_series: int, n_items: int, label: str) -> list[list[Any]]:
    """Broadcast per-row values to one list per emitted series trace.

    Accepts one value per row (shared by every series) or, for a mark that
    emits several series, one sequence of `n_items` values per series.
    """
    try:
        rows = _row_list(raw)
    except ValueError:
        raise ValueError(
            f"{label} must be a column name or a sequence with one value per row"
        ) from None
    if (
        n_series > 1
        and len(rows) == n_series
        and all(
            not isinstance(row, (str, bytes)) and hasattr(row, "__len__") and len(row) == n_items
            for row in rows
        )
    ):
        return [_row_list(row) for row in rows]
    # Any length-bearing, non-string row is a sequence (the matrix test
    # above uses the same rule); one that failed the matrix shape is malformed.
    if n_series > 1 and any(
        not isinstance(row, (str, bytes)) and hasattr(row, "__len__") for row in rows
    ):
        raise ValueError(
            f"{label} must be one value per row, or {n_series} sequences of "
            f"{n_items} values (one per series)"
        )
    if len(rows) != n_items:
        shape = f"{n_items} rows" if n_series == 1 else f"{n_items} rows or {n_series} series"
        raise ValueError(f"{label} has {len(rows)} values but the mark has {shape}")
    return [rows] * n_series


def safe_href(value: Any, label: str) -> Optional[str]:
    """Validate one link. Missing values mean "no link on this mark"."""
    if _is_missing(value):
        return None
    if not isinstance(value, str):
        raise ValueError(f"{label} values must be strings, got {type(value).__name__}")
    text = value.strip()
    if not text:
        return None
    match = _SCHEME.match(_IGNORED_IN_SCHEME.sub("", text))
    if match is not None and match.group(1).lower() not in SAFE_HREF_SCHEMES:
        allowed = ", ".join(sorted(SAFE_HREF_SCHEMES))
        raise ValueError(
            f"{label} {text!r} uses the {match.group(1)!r} scheme; only {allowed} "
            "and relative URLs may be opened from a chart"
        )
    return text


def href_target(value: Any, label: str) -> str:
    if value not in HREF_TARGETS:
        raise ValueError(f"{label} must be one of {list(HREF_TARGETS)}, got {value!r}")
    return str(value)


def attach_row_keys(traces: list[Trace], raw: Any, order: Optional[np.ndarray]) -> None:
    """Keep the author's `key=` values per canonical row for exact picks."""
    values = [json_value(v) for v in _row_list(raw)]
    if order is not None:
        values = [values[int(i)] for i in order]
    for trace in traces:
        if trace.n_points == len(values):
            # Each trace owns its list: `append` extends it in place.
            trace.row_keys = list(values)


def attach_event_fields(traces: list[Trace], columns: dict[str, Any], label: str) -> None:
    n_items = traces[0].n_points
    per_trace: list[dict[str, list[Any]]] = [{} for _ in traces]
    for name, raw in columns.items():
        rows = per_series_rows(raw, len(traces), n_items, f"{label} {name!r}")
        for index, values in enumerate(rows):
            per_trace[index][name] = [json_value(v) for v in values]
    for trace, fields in zip(traces, per_trace, strict=True):
        trace.event_fields = fields


def attach_text_rows(
    traces: list[Trace],
    raw: Any,
    label: str,
    *,
    attr: str,
    href: bool = False,
) -> None:
    rows = per_series_rows(raw, len(traces), traces[0].n_points, label)
    for trace, values in zip(traces, rows, strict=True):
        texts = [safe_href(v, label) if href else cell_text(v) for v in values]
        setattr(trace, attr, texts)


def attach_tooltip_text(
    traces: list[Trace], name: str, raw: Any, number_format: Optional[str]
) -> None:
    rows = per_series_rows(raw, len(traces), traces[0].n_points, f"tooltip field {name!r}")
    for trace, values in zip(traces, rows, strict=True):
        if trace.row_text is None:
            trace.row_text = {}
        trace.row_text[name] = [cell_text(v, number_format) for v in values]


# ---------------------------------------------------------------------------
# Bar value labels
# ---------------------------------------------------------------------------


def bar_geometry(trace: Trace) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(position centre, base, tip) per bar of one bar trace."""
    assert trace.x0 is not None and trace.x1 is not None
    assert trace.y0 is not None and trace.y1 is not None
    if str(trace.style.get("orientation", "vertical")) == "horizontal":
        pos = (trace.y0.values + trace.y1.values) / 2.0
        return pos, trace.x0.values, trace.x1.values
    pos = (trace.x0.values + trace.x1.values) / 2.0
    return pos, trace.y0.values, trace.y1.values


def resolve_bar_label_position(position: str, mode: str, n_series: int) -> str:
    if position not in BAR_LABEL_POSITIONS:
        raise ValueError(
            f"bar label_position must be one of {list(BAR_LABEL_POSITIONS)}, got {position!r}"
        )
    if position != "auto":
        return position
    # A stacked segment has no free outer end except the top one, so a stack's
    # labels sit in the segment; a lone or grouped bar reads its value past
    # the tip, where it never fights the fill for contrast.
    return "center" if mode in {"stacked", "normalized"} and n_series > 1 else "outside"


def segment_shares(traces: list[Trace]) -> list[np.ndarray]:
    """Each bar's fraction of its category's total across the mark's series."""
    lengths = []
    for trace in traces:
        _pos, base, tip = bar_geometry(trace)
        lengths.append(np.nan_to_num(np.abs(tip - base), nan=0.0))
    total = np.sum(lengths, axis=0) if lengths else np.zeros(0)
    safe = np.where(total > 0.0, total, 1.0)
    return [np.where(total > 0.0, length / safe, 0.0) for length in lengths]


def contrast_text_color(css: Any) -> Optional[str]:
    """Readable label color on a fill, or None (theme text) when unknown."""
    if not isinstance(css, str):
        return None
    from .marks import _funnel_label_color

    return _funnel_label_color(css)


def _scale_midpoint(fig: Figure, axis_id: str, lo: float, hi: float) -> float:
    """The data value drawn halfway between `lo` and `hi` on `axis_id`.

    On a log axis a bar from 1 to 100 is centred at 10, not 50.5; symlog
    likewise. Linear axes keep the arithmetic midpoint.
    """
    scale = fig._axis_scale(axis_id)
    if scale == "log" and lo > 0.0 and hi > 0.0:
        return float(10.0 ** ((math.log10(lo) + math.log10(hi)) / 2.0))
    if scale == "symlog":
        constant = float(fig.axis_options.get(axis_id, {}).get("constant") or 1.0)

        def forward(v: float) -> float:
            return math.copysign(math.log1p(abs(v) / constant), v)

        mid = (forward(lo) + forward(hi)) / 2.0
        return math.copysign(constant * math.expm1(abs(mid)), mid)
    return (lo + hi) / 2.0


def add_bar_labels(
    fig: Figure,
    traces: list[Trace],
    texts: list[list[Optional[str]]],
    *,
    position: str,
    min_share: float,
    color: Optional[str],
    size: float,
) -> None:
    """Emit one owned text annotation per labelled bar.

    Labels are ordinary text annotations, so the browser, SVG and native PNG
    renderers draw them the same way and a legend toggle hides them with
    their series (`owner`). `texts` holds the final string per bar (None to
    skip); this function only places them.
    """
    shares = segment_shares(traces)
    for trace, labels, share in zip(traces, texts, shares, strict=True):
        horizontal = str(trace.style.get("orientation", "vertical")) == "horizontal"
        value_axis = trace.x_axis if horizontal else trace.y_axis
        reversed_axis = bool(fig.axis_options.get(value_axis, {}).get("reverse"))
        pos, base, tip = bar_geometry(trace)
        assert trace.x0 is not None and trace.x1 is not None
        assert trace.y0 is not None and trace.y1 is not None
        # A zero-width bar draws nothing, so it gets no label either.
        band = (
            trace.y1.values - trace.y0.values if horizontal else trace.x1.values - trace.x0.values
        )
        fill = trace.style.get("color")
        inside_color = color if color is not None else contrast_text_color(fill)
        for i, text in enumerate(labels):
            if text is None or text == "":
                continue
            lo, hi, p = float(base[i]), float(tip[i]), float(pos[i])
            if not (math.isfinite(lo) and math.isfinite(hi) and math.isfinite(p)) or lo == hi:
                continue
            if not band[i] or not math.isfinite(float(band[i])):
                continue
            # Shares come from drawn geometry (tip - base), so 2/20 of a
            # normalized stack reads 0.0999…; a 1e-9 tolerance keeps a segment
            # that is exactly at the floor.
            if share[i] < min_share - 1e-9:
                continue
            # +1 when the tip is further along the axis's screen direction
            # than the base (right for x, up for y).
            d = 1.0 if (hi >= lo) != reversed_axis else -1.0
            pad = BAR_LABEL_PAD_PX
            if position == "center":
                at = _scale_midpoint(fig, value_axis, lo, hi)
                anchor, dx, dy, va = "middle", 0.0, 0.0, "center"
            elif horizontal:
                at = hi
                outside = position == "outside"
                start = (d > 0) == outside
                anchor = "start" if start else "end"
                dx, dy, va = pad * d * (1.0 if outside else -1.0), 0.0, "center"
            else:
                at = hi
                outside = position == "outside"
                # Screen y grows downward: "up" is a negative offset.
                dy = -pad * d if outside else pad * d
                anchor, dx = "middle", 0.0
                va = ("bottom" if d > 0 else "top") if outside else ("top" if d > 0 else "bottom")
            x, y = (at, p) if horizontal else (p, at)
            fig.text(
                x,
                y,
                text,
                dx=dx,
                dy=dy,
                anchor=anchor,
                color=color if position == "outside" else inside_color,
                style={"font_size": size, "vertical_align": va},
                # Mark-owned: a legend toggle hides the label with its bar.
                owner={"trace": trace.id, "category": -1},
                # A bar on x2/y2 labels itself on x2/y2.
                axes=(trace.x_axis, trace.y_axis),
            )
