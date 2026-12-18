"""Closed chart windows over the native half-open density kernels (§5/§28)."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING, Any

import numpy as np

from . import channels, kernels
from .config import MAX_SCREEN_DIM

if TYPE_CHECKING:
    from ._payload import PayloadMixin
    from ._trace import Trace

# Keep transformed coordinates and channel quantization bounded even for
# columns larger than the u32 limit of the visible-row kernels.
SCAN_ROWS = 1 << 20
_NARROW = math.sqrt(math.ulp(1.0))


def coordinates(
    fig: PayloadMixin,
    axis: str,
    values: np.ndarray,
    bounds: tuple[float, float],
    maximum: float,
    *,
    owned_window: bool = False,
) -> tuple[np.ndarray, tuple[float, float]]:
    """Place the closed upper endpoint inside the last bin, preserving interior edges.

    The fused scan tests membership inclusively but bins half-open. Simply
    padding both predicates by a ULP would also select the first point
    *outside* the chart. Keep raw membership exact even when a nonlinear
    transform rounds two neighbours to the same coordinate.
    """
    # Near a large offset, two absolute logarithms can round to the same
    # f64. Compute log(x / start) as log1p((x - start) / start) instead.
    # On either symlog branch, shift the origin by the signed constant.
    start, end = map(float, bounds)
    if 0 < end - start <= abs(start) * _NARROW and (scale := fig._axis_scale(axis)) != "linear":
        shift = float(fig.axis_options[axis].get("constant") or 1.0) if scale == "symlog" else 0.0
        divisor = start + math.copysign(shift, start)
        span = math.log1p((end - start) / divisor)
        with np.errstate(over="ignore", divide="ignore", invalid="ignore"):
            coords = values - start
            if span:
                coords /= divisor
                np.log1p(coords, out=coords)
            coords /= span or (end - start)
        lo, hi = 0.0, 1.0
    else:
        coords, (lo, hi) = fig._binning_coords(axis, values, bounds)
    if not math.isfinite(hi - lo):
        coords, lo, hi = coords * 0.5, lo * 0.5, hi * 0.5
    # If moving the high sample by one ULP changes its output cell, work
    # relative to the lower endpoint first. This also keeps the inverse
    # cell width finite for subnormal spans.
    if math.ulp(hi) * MAX_SCREEN_DIM >= hi - lo or hi - lo < np.finfo(float).tiny * MAX_SCREEN_DIM:
        with np.errstate(over="ignore"):
            coords = (coords - lo) / (hi - lo)
        lo, hi = 0.0, 1.0
    if owned_window:
        # Already selected and encoded. Reuse the gathered scratch columns
        # for the handoff without allocating edge masks or another copy.
        np.minimum(coords, math.nextafter(hi, lo), out=coords)
    elif coords is not values:
        np.clip(coords, lo, math.nextafter(hi, lo), out=coords)
        coords[(values < bounds[0]) | (values > bounds[1])] = np.nan
    elif maximum >= hi:
        edge = values == hi
        if edge.any():
            coords = values.copy()
            coords[edge] = math.nextafter(hi, lo)
    return coords, (lo, hi)


def spatial_grid(
    fig: PayloadMixin,
    t: Trace,
    lon: np.ndarray,
    lat: np.ndarray,
    inside: np.ndarray,
    xr: tuple[float, float],
    yr: tuple[float, float],
    w: int,
    h: int,
) -> np.ndarray:
    """Use the native f32 path and include the chart's exact upper limits."""
    grid = kernels.bin_2d_f32(lon, lat, *xr, *yr, w, h)
    # Widening the whole window by one ULP would shift interior bin
    # boundaries. Only widen points on the top or right edge to f64.
    for start in range(0, len(lon), SCAN_ROWS):
        block = slice(start, start + SCAN_ROWS)
        edge = inside[block] & (
            np.equal(lon[block], xr[1], signature="dd->?")
            | np.equal(lat[block], yr[1], signature="dd->?")
        )
        if not edge.any():
            continue
        x, xx = coordinates(fig, t.x_axis, lon[block][edge].astype(float), xr, xr[1])
        y, yy = coordinates(fig, t.y_axis, lat[block][edge].astype(float), yr, yr[1])
        grid += kernels.bin_2d(x, y, *xx, *yy, w, h)
    return grid


def window_count(
    t: Trace,
    xv: np.ndarray,
    yv: np.ndarray,
    xr: tuple[float, float],
    yr: tuple[float, float],
) -> int:
    """Size an exact grid like the RAM path, without collecting point indices."""
    if (
        not (t.x.zone.null_count or t.y.zone.null_count)
        and t.x.min >= xr[0]
        and t.x.max <= xr[1]
        and t.y.min >= yr[0]
        and t.y.max <= yr[1]
    ):
        return len(xv)
    visible = 0
    for start in range(0, len(xv), SCAN_ROWS):
        x = xv[start : start + SCAN_ROWS]
        y = yv[start : start + SCAN_ROWS]
        visible += int(np.count_nonzero((x >= xr[0]) & (x <= xr[1]) & (y >= yr[0]) & (y <= yr[1])))
    return visible


def scan(
    fig: PayloadMixin,
    t: Trace,
    xv: np.ndarray,
    yv: np.ndarray,
    xr: tuple[float, float],
    yr: tuple[float, float],
    w: int,
    h: int,
    rows: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray | None, int]:
    """Exact density for a disk-backed or oversized trace without a usable pyramid."""
    counts = np.zeros((h, w), dtype=np.uint64)
    sums = None
    rgba = None
    max_x, max_y = t.x.max, t.y.max
    for start in range(0, len(xv), SCAN_ROWS):
        block = slice(start, start + SCAN_ROWS)
        x, (x0, x1) = coordinates(fig, t.x_axis, xv[block], xr, max_x)
        y, (y0, y1) = coordinates(fig, t.y_axis, yv[block], yr, max_y)
        counts += kernels.bin_2d(x, y, x0, x1, y0, y1, w, h).astype(np.uint64)
        colors = channels.resolve_bin_colors(t.color_ch, block if rows is None else rows[block])
        if colors is None:
            continue
        if len(xv) <= SCAN_ROWS:
            rgba = kernels.bin_2d_mean_color(x, y, x0, x1, y0, y1, w, h, **colors)
            continue
        if sums is None:
            sums = np.zeros((w * h, 4), dtype=np.uint64)
        keep = (x >= x0) & (x < x1) & (y >= y0) & (y < y1)
        col = np.minimum(((x[keep] - x0) * (w / (x1 - x0))).astype(np.intp), w - 1)
        row = np.minimum(((y[keep] - y0) * (h / (y1 - y0))).astype(np.intp), h - 1)
        _add_colors(sums, colors, keep, row * w + col)
    if sums is not None:
        rgba = _mean_colors(sums, counts)
    return counts.astype(np.float32), rgba, int(counts.sum())


def _linear_u16() -> np.ndarray:
    """Linear-light sRGB table used by the native MeanColorCell (§5)."""
    c = np.arange(256) / 255
    linear = np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)
    return np.rint(linear * 65535).astype(np.uint64)


def _add_colors(
    sums: np.ndarray, colors: dict[str, Any], keep: np.ndarray, cell: np.ndarray
) -> None:
    """Merge exact sums. Averaging the rounded RGBA8 output of each block loses hue."""
    if "rgba" in colors:
        rgba = colors["rgba"][keep]
    else:
        lut = colors["lut"]
        rgba = lut[colors["idx"][keep].astype(np.intp) % len(lut)]
    alpha = rgba[:, 3].astype(np.uint64)
    linear = _linear_u16()
    np.add.at(sums[:, 3], cell, alpha)
    for i in range(3):
        np.add.at(sums[:, i], cell, alpha * linear[rgba[:, i]])


def _mean_colors(sums: np.ndarray, counts: np.ndarray) -> np.ndarray:
    """Round once, following MeanColorCell's nearest sRGB and darker tie rule."""
    out = np.zeros(sums.shape, dtype=np.uint8)
    lit = sums[:, 3] > 0
    weight = sums[lit, 3]
    n = counts.ravel()[lit]
    out[lit, 3] = (weight + n // 2) // n
    linear = _linear_u16()
    limits = (linear[1:] + linear[:-1]) // 2
    for i in range(3):
        mean = (sums[lit, i] + weight // 2) // weight
        out[lit, i] = np.searchsorted(limits, mean)
    return out.reshape((*counts.shape, 4))
