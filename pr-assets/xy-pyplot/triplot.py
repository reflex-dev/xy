"""Compare e8334c1 and the marker ownership fix with the same triplot edits."""

import sys
from pathlib import Path

import xy.pyplot as plt

(side,) = sys.argv[1:]
assert side in ("before", "after")
fig, ax = plt.subplots(figsize=(5.6, 3.3))
(line,) = ax.triplot(
    [0, 1, 2, 1.6], [0, 2, 0, 1], "o-", triangles=[[0, 1, 2], [1, 2, 3]], color="#126aa2"
)
line.set_markerfacecolor("#da3261")
line.set_markeredgecolor("#342052")
line.set_markersize(14)
ax.set_xlim(-0.25, 2.25)
ax.set_ylim(-0.25, 2.25)
ax.set_title("Triangle vertices after marker edits")
fig.savefig(Path(__file__).with_name(f"triplot-{side}.png"))
plt.close(fig)
