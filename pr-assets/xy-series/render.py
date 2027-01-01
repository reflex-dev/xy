"""Run with each checkout's interpreter and the argument before or after."""

import sys
from pathlib import Path

import numpy as np

import xy


def examples():
    shared = np.array([0.0, 1.0, 2.0])
    chart = xy.chart(xy.scatter(shared, shared, size=15), width=460, height=255)
    chart.append(0, [3], [42])
    yield "aliased", chart
    for domain in (None, (1, 2)):
        chart = xy.chart(
            xy.scatter([1.0, 2.0], [1.0, 2.0], size=25, color=[1.0, 2.0], color_domain=domain),
            xy.colorbar(),
            width=460,
            height=255,
        )
        chart.append(0, [3], [3], color=[100])
        yield "fixed" if domain else "auto", chart
    d = np.arange("2025-01-01", "2025-01-05", dtype="datetime64[D]")
    yield "dates", xy.chart(xy.line(d[[2, 0, 3, 1]], [3, 1, 2, 4], width=4), width=460, height=255)


if __name__ == "__main__":
    (side,) = sys.argv[1:]
    assert side in ("before", "after")
    for name, chart in examples():
        Path(__file__).with_name(f"{name}-{side}.png").write_bytes(chart.to_png(scale=1))
