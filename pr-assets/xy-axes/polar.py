"""Render the same angular locator with each revision of the axis patch."""

import sys
from pathlib import Path

import numpy as np

from xy import pyplot as plt

(side,) = sys.argv[1:]
assert side in ("before", "after")
fig, ax = plt.subplots(subplot_kw={"projection": "polar"})
theta = np.linspace(0, 2 * np.pi, 120)
ax.plot(theta, 1 + 0.3 * np.sin(3 * theta))
ax.xaxis.set_major_locator(plt.MultipleLocator(np.pi / 2))
Path(__file__).with_name(f"polar-{side}.png").write_bytes(ax._build_chart(420, 320).to_png(scale=1))
plt.close(fig)
