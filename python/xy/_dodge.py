"""Dodge layout for scatter points that share a categorical lane.

Points close together along the run axis of one lane hide each other. The
dodge layout spreads every such cluster across the lane's band, symmetric about
the lane centre, so each marker stays visible (spec/api/chart-kind-contract.md,
"The scatter dodge contract").

The layout is a pure function of the canonical rows, the marker diameters and
one pixel scale per axis. The payload builder resolves it once per build, in
data units, and ships the dodged positions: the browser, SVG, PDF and native
PNG all draw the same shipped column, so the renderers agree by construction
rather than by re-implementing this module.
"""

from __future__ import annotations

from typing import Optional

import numpy as np

from .channels import SizeChannel

# Fraction of a category band a cluster may occupy (centre to centre) when the
# caller does not choose one. 0.8 leaves a visible gap between adjacent lanes.
DEFAULT_SPREAD = 0.8


# Fraction of a lane a full-band cluster (`dodge_spread=1`) gives up so its
# outermost members never encode to exactly half a lane out.
FULL_BAND_INSET = 1e-3


def dodge_offsets(
    run: np.ndarray,
    lane: np.ndarray,
    diameter_px: np.ndarray,
    *,
    run_px_per_unit: float,
    lane_px_per_unit: float,
    spread: float = DEFAULT_SPREAD,
    lane_screen_sign: float = 1.0,
) -> np.ndarray:
    """Per-row offsets along the lane axis, in lane data units.

    `run` is each row's position along the axis the cluster runs on (x for
    ``dodge="y"``), `lane` its category position on the dodge axis, and
    `diameter_px` the drawn marker diameter. A marker joins the cluster in
    progress when its run-axis extent overlaps the extent of ANY marker
    already in it (not only the previous one): one large marker can reach past
    several small ones, and every disc it covers must move with it.

    A cluster of ``m`` members is stacked about the lane centre in run order.
    Neighbours sit ``r_j + r_{j+1}`` pixels apart (just touching) when the
    whole stack fits in ``spread`` of the band; otherwise every gap becomes
    ``spread * band / (m - 1)`` so the cluster never leaves its band.
    `lane_screen_sign` is +1 when larger lane values are drawn further along
    the screen's increasing direction for the lane axis (down for y, right
    for x) and -1 otherwise, so the earliest member always lands first on
    screen (top for a y dodge, left for an x dodge) whatever the axis
    orientation.

    Rows with a non-finite run, lane or diameter keep offset 0. Ties in run
    position keep input order, so the layout is deterministic.
    """
    run = np.asarray(run, dtype=np.float64)
    lane = np.asarray(lane, dtype=np.float64)
    diameter = np.asarray(diameter_px, dtype=np.float64)
    n = len(run)
    out = np.zeros(n, dtype=np.float64)
    if n < 2 or not (run_px_per_unit > 0 and lane_px_per_unit > 0):
        return out
    finite = np.isfinite(run) & np.isfinite(lane) & np.isfinite(diameter)
    rows = np.flatnonzero(finite)
    if len(rows) < 2:
        return out
    radius = np.maximum(diameter[rows], 0.0) / 2.0
    run_px = run[rows] * run_px_per_unit
    lane_values = lane[rows]
    left = run_px - radius
    # Clusters are runs of overlapping discs. Sweep each lane by LEFT edge,
    # not centre: a large marker that comes later in run order can still
    # reach back over earlier ones. Stable: lane, left edge, input order.
    order = np.lexsort((np.arange(len(rows)), left, lane_values))
    # A full-band cluster (spread=1) would put its outermost members exactly
    # half a lane from the centre, where category readouts round into the
    # NEIGHBOURING lane. An inset of 1/1000 lane keeps every member inside its
    # own: sub-pixel for lanes under 1000 px, and above the f32 resolution of
    # an offset-encoded lane column up to ~16k lanes (a 1e-6 inset was erased
    # by the encoding, so standalone readouts still rounded over).
    band_px = lane_px_per_unit * min(float(spread), 1.0 - FULL_BAND_INSET)
    start = 0
    while start < len(order):
        end = start + 1
        # The cluster's far run-axis edge so far: the furthest any member's
        # disc reaches, which a large marker can set for many rows.
        reach = run_px[order[start]] + radius[order[start]]
        while (
            end < len(order)
            and lane_values[order[end]] == lane_values[order[start]]
            and left[order[end]] < reach
        ):
            reach = max(reach, run_px[order[end]] + radius[order[end]])
            end += 1
        members = order[start:end]
        m = len(members)
        if m > 1:
            # Within a cluster, stack in run order (ties keep input order).
            members = members[np.lexsort((members, run_px[members]))]
            touching = radius[members[:-1]] + radius[members[1:]]
            if float(touching.sum()) <= band_px:
                gaps = touching
            else:
                gaps = np.full(m - 1, band_px / (m - 1))
            # Stack in run order, then centre the stack on the lane.
            position = np.concatenate([[0.0], np.cumsum(gaps)])
            position -= (position[0] + position[-1]) / 2.0
            out[rows[members]] = position * lane_screen_sign / lane_px_per_unit
        start = end
    return out


def size_diameters(size_ch: Optional[SizeChannel], n: int) -> np.ndarray:
    """Drawn marker diameters in CSS pixels for a scatter size channel.

    Mirrors the renderers: a constant `size` is the diameter, a continuous
    channel maps its domain linearly onto `range_px`."""
    if size_ch is None:
        return np.full(n, 4.0)
    if size_ch.mode != "continuous" or size_ch.values is None:
        return np.full(n, float(size_ch.constant))
    values = np.asarray(size_ch.values, dtype=np.float64)
    lo, hi = size_ch.domain or (0.0, 1.0)
    # Non-finite sizes ship as the domain floor (the minimum diameter), so
    # the layout must reserve that, not the clipped maximum a +inf gives.
    values = np.where(np.isfinite(values), values, lo)
    r0, r1 = size_ch.range_px
    span = hi - lo
    unit = np.zeros(n) if span == 0 else np.clip((values - lo) / span, 0.0, 1.0)
    unit = np.where(np.isfinite(unit), unit, 0.0)
    return r0 + (r1 - r0) * unit
