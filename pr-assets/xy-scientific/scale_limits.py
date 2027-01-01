"""Run before at ac2fdcd, then after at the updated scientific PR head."""

import sys
from pathlib import Path

import numpy as np

import xy.pyplot as plt

plt.set_mode("native")
(stage,) = sys.argv[1:]
assert stage in ("before", "after")
fig, (mesh, image) = plt.subplots(1, 2, figsize=(9, 3.5))
fig.subplots_adjust(left=0.06, right=0.96, top=0.86, bottom=0.14, wspace=0.25)
x = [0, 10, 1]
y = [0, 0, 10]
mesh.tripcolor(x, y, [0, 1, 0.5], triangles=[[0, 1, 2]], shading="gouraud", cmap="viridis")
mesh.plot([*x, x[0]], [*y, y[0]], color="#dc4223", linewidth=2.5)
mesh.set_xscale("symlog", linthresh=1)
mesh.set_xlim(-0.1, 16)
mesh.set_ylim(-0.5, 11)
mesh.set_title("Symlog mesh and outline")
im = image.imshow(np.arange(9).reshape(3, 3), vmin=-8, interpolation="nearest")
im.set_clim(0, 10)
fig.colorbar(im)
image.set_title("Updated color limits of 0 to 10")
fig.savefig(Path(__file__).with_name(f"scale-limits-{stage}.png"))
