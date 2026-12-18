"""Run from each checkout with before or after and add followup for the second set."""

import json
import subprocess
import sys
from pathlib import Path

import numpy as np

import xy


def save(case, chart):
    dest = Path(__file__).with_name(f"{case}-{side}.png")
    try:
        html = chart.to_svg()
    except ValueError as error:
        from html import escape

        if case not in ("binding", "override") or side != "before":
            raise
        html = f"<pre>{escape(str(error))}</pre>"
    subprocess.run(
        [
            "node",
            "-e",
            """
const {chromium} = require("playwright");
(async () => {
  const [html, path] = JSON.parse(require("fs").readFileSync(0, "utf8"));
  const browser = await chromium.launch();
  const page = await browser.newPage({viewport: {width: 480, height: 260}});
  await page.setContent(`<style>body{margin:0}pre{margin:32px;white-space:pre-wrap;
    font:16px/1.5 monospace;color:#8e2020}</style>${html}`);
  await page.screenshot({path});
  await browser.close();
})().catch(e => {console.error(e); process.exit(1)});
""",
        ],
        input=json.dumps([html, str(dest)]),
        text=True,
        check=True,
    )


side = sys.argv[1]
assert side in ("before", "after")
size = {"width": 480, "height": 260}
if sys.argv[2:] == ["followup"]:
    save(
        "corners",
        xy.chart(
            xy.contour(
                [[0, 100, 0], [0, 100, np.nan]],
                levels=[0, 10, 100],
                filled=True,
                corner_mask=True,
                colormap=["#000000", "#ffffff"],
            ),
            xy.colorbar(ticks=[0, 10, 100]),
            **size,
        ),
    )
    save(
        "override",
        xy.chart(
            xy.bar("x", "y", data=dict(x=[1, 2], y=[1, 2]), color="paint", style={"fill": "red"}),
            **size,
        ),
    )
    sys.exit(0)

save(
    "bands",
    xy.chart(
        xy.contour(
            [[0, 100], [0, 100]],
            filled=True,
            levels=[0, 10, 100],
            colormap=["#000000", "#ffffff"],
        ),
        xy.colorbar(ticks=[0, 10, 100]),
        **size,
    ),
)
save(
    "legend",
    xy.chart(
        xy.scatter([1, 2, 3], [1, 3, 2], color=["#ff0000"] * 3, size=23, name="Direct RGBA"),
        xy.scatter(
            [1, 2, 3], [2, 4, 3], color=[0, 1, 2], colormap=["#ff0000"] * 2, size=23, name="Ramp"
        ),
        xy.scatter([1, 2, 3], [3, 5, 4], color="#ff0000", density=True, name="Density"),
        xy.legend(loc="upper right"),
        xy.x_axis(domain=(0, 5)),
        **size,
    ),
)
save(
    "binding",
    xy.chart(
        xy.column(
            "x", "y", data=dict(x=["A", "B", "C"], y=[1, 3, 2], paint=np.eye(3)), color="paint"
        ),
        xy.x_axis(),
        xy.y_axis(),
        **size,
    ),
)
