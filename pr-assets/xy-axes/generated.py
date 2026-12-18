"""Run with before on 20e774df and after on the updated axis revision."""

import sys
from pathlib import Path

from xy import pyplot as plt

(side,) = sys.argv[1:]
assert side in ("before", "after")
fig, ax = plt.subplots()
ax.plot([0.0, 0.2, 0.4, 0.6, 0.8, 1], [2, 3, 2.5, 4, 3, 4])
ax.set_xlim(0, 1)
ax.xaxis.set_major_locator(plt.LinearLocator(6))
ax.set_title("LinearLocator over 0 to 1")
Path(__file__).with_name(f"generated-{side}.png").write_bytes(
    ax._build_chart(640, 240).to_png(scale=1)
)
plt.close(fig)
