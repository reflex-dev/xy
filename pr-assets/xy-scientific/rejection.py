"""Compare the result of rejecting a scale change on 1a959aac and the fix."""

import sys
from pathlib import Path

import xy.pyplot as plt

(side,) = sys.argv[1:]
assert side in ("before", "after")
fig, ax = plt.subplots(figsize=(5.2, 3.2))
ax.plot([0.2, 0.4, 0.8], [0.4, 0.85, 0.55], color="#dc4223", linewidth=3)
ax.tripcolor([0, 0.75, 0], [0, 0, 0.6], [0, 1, 0.5], triangles=[[0, 1, 2]], shading="gouraud")
try:
    ax.set_xscale("logit")
except ValueError as error:
    assert "finite vertex coordinates" in str(error)
else:
    raise AssertionError("logit accepted a vertex at zero")
ax.set_xscale("linear")
ax.set_title("Linear axis after rejected logit scale")
fig.savefig(Path(__file__).with_name(f"rejection-{side}.png"))
plt.close(fig)
