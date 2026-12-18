"""Capture the generated pi/2 ladder before and after the precision follow-up."""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np

from xy import pyplot as plt

fig, ax = plt.subplots()
x = np.linspace(0, 10, 100)
ax.plot(x, np.sin(x))
ax.xaxis.set_major_locator(plt.MultipleLocator(np.pi / 2))
Path(__file__).with_name(f"locator-{sys.argv[1]}.png").write_bytes(
    ax._build_chart(640, 290).to_png(scale=1)
)
plt.close(fig)
