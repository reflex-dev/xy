"""Use #632 at 0234117 for before and its next revision for after.

Run each checkout's Python with this script's absolute path and the side name.
"""

import sys
from pathlib import Path

import numpy as np

import xy

(side,) = sys.argv[1:]
assert side in ("before", "after")

samples = np.arange(10.0)
x = samples[:5]
x.flags.writeable = False
chart = xy.chart(
    xy.scatter(x, [1, 3, 2, 4, 3], color=samples[::2], size=30, colormap="viridis"),
    xy.x_axis(domain=(-0.5, 4.5)),
    xy.y_axis(domain=(0, 5)),
    width=520,
    height=270,
    title="Every second sample controls the color",
)
print(chart.figure().traces[0].color_ch.values)
Path(__file__).with_name(f"stride-{side}.png").write_bytes(chart.to_png(scale=1))
