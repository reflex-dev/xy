"""Render with #632 at 1278593 (before) and the revised checkout (after).

Run each checkout's Python with this script's absolute path and the side name.
"""

import sys
from pathlib import Path

import numpy as np

import xy

(side,) = sys.argv[1:]
assert side in ("before", "after")
dates = np.arange("2026-01-01", "2026-01-04", dtype="datetime64[D]")
chart = xy.chart(
    xy.bar(dates, [1, 2, 3], color="#6e56cf"), width=540, height=280, title="Daily orders"
)
Path(__file__).with_name(f"default-dates-{side}.png").write_bytes(chart.to_png(scale=1))
