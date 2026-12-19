"""Native exports from each checkout, run with before or after."""

import sys
import tempfile
from pathlib import Path

import numpy as np

import xy


def save(name, chart):
    Path(__file__).with_name(f"{name}-{side}.png").write_bytes(chart.to_png(scale=1))


(side,) = sys.argv[1:]
assert side in ("before", "after")
x = np.arange(1.0, 4.0)
chart = xy.chart(xy.scatter(x, [1, 2, 3], size=22), width=420, height=230)
chart.figure().build_payload()
x[1] = 100
save("ownership", chart)
dates = np.arange("2026-01-01", "2026-01-04", dtype="datetime64[D]")
save(
    "dates",
    xy.chart(
        xy.bar(dates, [1, 2, 3], width=50_000_000),
        xy.line(dates, [4, 5, 4], width=4, color="#ba361e"),
        width=420,
        height=240,
    ),
)
save(
    "mask",
    xy.chart(
        xy.scatter(np.ma.array([1.0, 2.0, 3.0], mask=[False, True, False]), [1, 2, 3], size=24),
        width=420,
        height=230,
    ),
)
save(
    "bars",
    xy.chart(
        xy.bar([1, 2, 3, 4], np.ma.array([3, 99, 5, 4], mask=[False, True, False, False])),
        width=420,
        height=230,
    ),
)
save(
    "durations",
    xy.chart(
        xy.histogram(np.array([1, 2, 2, "NaT", 3, 4, 4, 4, 5], dtype="timedelta64[s]"), bins=4),
        xy.x_axis(label="Duration (seconds)"),
        width=420,
        height=230,
    ),
)
with tempfile.TemporaryDirectory() as folder:
    path = Path(folder) / "values"
    np.arange(3.0).tofile(path)
    private = np.memmap(path, mode="c", dtype="d")
    private += 100
    xy.chart(xy.scatter(private, [1, 2, 3])).figure()
    read = np.memmap(path, mode="r", dtype="d")
    save("mapping", xy.chart(xy.scatter(read, [1, 2, 3], size=22), width=420, height=230))
