"""The link geometry contract's single reference implementation.

A link is one cubic Bézier per row from (x0, y0) to (x1, y1). The curve is
normative in **axis-transformed space** (exactly like the ribbon cubic, and
for the same reason): an SVG ``C`` is a cubic in pixel space, and pixel space
is an affine image of transformed space, where cubics are invariant — so the
SVG exporter's true curve, the raster's flattening, and the client's segments
all draw the same curve on linear, time, category, log and symlog axes, up to
flattening error (the client draws `LINK_STEPS` chords, the raster its own
finer flattening, SVG the exact cubic). See spec/api/chart-kind-contract.md, "The link geometry contract".

Pure arithmetic with no opinion about units: callers pass transformed (or
pixel) endpoints and get the same kind of coordinates back.
"""

from __future__ import annotations

import numpy as np

# Segments per link on the wire. Fixed rather than view-adaptive, like
# RIBBON_STEPS: a view-dependent count would need recording per §28. 48 chords
# keep a lane-to-lane curve across a 1000 px plot visually smooth at 2x DPR
# for 768 wire bytes per link.
LINK_STEPS = 48

# The native raster has no curve opcode and pays nothing on the wire, so it
# flattens the true cubic this many times finer than the shipped count.
RASTER_REFINE = 4


def link_controls(
    x0: np.ndarray,
    y0: np.ndarray,
    x1: np.ndarray,
    y1: np.ndarray,
    *,
    curve: str,
    bend: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """The two inner control points ``(c1x, c1y, c2x, c2y)`` of each link.

    ``vertical``: ``(x0, y0 + bend·Δy)`` and ``(x1, y1 − bend·Δy)`` — the
    curve leaves and arrives vertically. ``horizontal``: the transpose.
    ``straight``: the endpoints themselves (the cubic degenerates to the
    chord).
    """
    x0, y0, x1, y1 = (np.asarray(v, dtype=np.float64) for v in (x0, y0, x1, y1))
    if curve == "vertical":
        dy = (y1 - y0) * bend
        return x0, y0 + dy, x1, y1 - dy
    if curve == "horizontal":
        dx = (x1 - x0) * bend
        return x0 + dx, y0, x1 - dx, y1
    if curve == "straight":
        return x0, y0, x1, y1
    raise ValueError(f"unknown link curve {curve!r}")


def link_points(
    x0: np.ndarray,
    y0: np.ndarray,
    x1: np.ndarray,
    y1: np.ndarray,
    *,
    curve: str,
    bend: float,
    steps: int = LINK_STEPS,
) -> tuple[np.ndarray, np.ndarray]:
    """Flatten every link to ``steps + 1`` points: two ``(rows, steps + 1)`` arrays."""
    x0, y0, x1, y1 = (np.asarray(v, dtype=np.float64) for v in (x0, y0, x1, y1))
    c1x, c1y, c2x, c2y = link_controls(x0, y0, x1, y1, curve=curve, bend=bend)
    t = np.linspace(0.0, 1.0, int(steps) + 1)[None, :]
    u = 1.0 - t
    b0, b1, b2, b3 = u**3, 3 * u**2 * t, 3 * u * t**2, t**3
    xs = b0 * x0[:, None] + b1 * c1x[:, None] + b2 * c2x[:, None] + b3 * x1[:, None]
    ys = b0 * y0[:, None] + b1 * c1y[:, None] + b2 * c2y[:, None] + b3 * y1[:, None]
    # Pin the endpoints. For finite control points the Bernstein weights at
    # t=0 and t=1 are exactly (1,0,0,0) and (0,0,0,1), so this changes
    # nothing; it matters when a control point is non-finite (0 * inf = NaN),
    # where dodge anchoring and hover still need the endpoints themselves.
    xs[:, 0], ys[:, 0], xs[:, -1], ys[:, -1] = x0, y0, x1, y1
    return xs, ys
