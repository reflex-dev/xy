"""Run with before or after on the two revisions of the grid PR."""

import sys
from pathlib import Path

import numpy as np

from xy import pyplot as plt

(side,) = sys.argv[1:]
assert side in ("before", "after")
fig, ax = plt.subplots()
try:
    ax.imshow(np.array([[[300, 128, 0], [-20, 128, 255]]]), interpolation="nearest")
    ax.set_title("Integer RGB with out-of-range channels")
    Path(__file__).with_name(f"clipping-{side}.png").write_bytes(
        ax._build_chart(416, 248).to_png(scale=1)
    )
finally:
    plt.close(fig)
