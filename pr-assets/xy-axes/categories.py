"""Run with before on b436bc9 and after once categories have been resolved."""

import sys
from pathlib import Path

from xy import pyplot as plt

(side,) = sys.argv[1:]
assert side in ("before", "after")
fig, ax = plt.subplots()
ax.bar(["Apples", "Oranges", "Berries"], [2, 3, 1], color="#1969b4")
ax.minorticks_on()
ax.set_title("Categories with minor ticks enabled")
Path(__file__).with_name(f"categories-{side}.png").write_bytes(
    ax._build_chart(500, 290).to_png(scale=1)
)
plt.close(fig)
