"""From each built checkout run this file with before or after."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

import xy

(side,) = sys.argv[1:]
assert side in ("before", "after")

size = dict(width=380, height=234)
colors = np.array(
    [[[239, 72, 64], [38, 187, 122]], [[44, 112, 239], [248, 179, 36]]], dtype="uint8"
)
rng = np.random.default_rng(201)

examples = [
    (
        "Both axes reversed",
        xy.chart(
            xy.heatmap(colors, opacity=1),
            xy.x_axis(reverse=True, domain=(-0.5, 1.5)),
            xy.y_axis(reverse=True, domain=(-0.5, 1.5)),
            **size,
        ),
    ),
    (
        "Centers at 0, 1 and 100",
        xy.chart(
            xy.heatmap([[0, 1, 0]], x=[0, 1, 100], opacity=1, colormap=["#123757", "#f8b324"]),
            xy.x_axis(domain=(-0.5, 149.5)),
            **size,
        ),
    ),
    (
        "Byte alpha 255, 128 and 1",
        xy.chart(
            xy.heatmap(
                np.array([[[14, 125, 191, a] for a in [255, 128, 1]]], dtype="uint8"), opacity=1
            ),
            xy.x_axis(),
            **size,
        ),
    ),
    (
        "Density at (1, 8) with reversed axes",
        xy.chart(
            xy.scatter(
                rng.normal(1, 0.28, 80000),
                rng.normal(8, 0.45, 80000),
                density=True,
                color="#a13432",
            ),
            xy.x_axis(reverse=True, domain=(0, 10)),
            xy.y_axis(reverse=True, domain=(0, 10)),
            **size,
        ),
    ),
]

jobs = []
for index, (title, chart) in enumerate(examples):
    spec, blob = chart.figure().build_payload()
    jobs.append(
        [
            title,
            base64.b64encode(chart.to_png(scale=1)).decode(),
            spec,
            base64.b64encode(blob).decode(),
            str(Path(__file__).with_name(f"grid-{index}-{side}.png")),
        ]
    )
subprocess.run(
    [
        "node",
        "-e",
        """
const {chromium} = require("playwright");
(async()=>{
  const browser = await chromium.launch({args:["--enable-unsafe-swiftshader"]});
  for (const [title,png,spec,b,path] of JSON.parse(require("fs").readFileSync(0,"utf8"))) {
    const page = await browser.newPage({viewport:{width:788,height:294}});
    await page.setContent(`<style>body{margin:0;background:white;font:14px system-ui;color:#254360;
        display:flex;text-align:center;gap:12px;padding:8px}b{line-height:36px}
        section>div{width:380px;height:234px;position:relative;overflow:hidden}</style>
        <section><b>${title} · PNG</b><div><img src="data:image/png;base64,${png}"></div></section>
        <section><b>${title} · WebGL</b><div id="live"></div></section>`);
    await page.addScriptTag({path:"python/xy/static/standalone.js"});
    await page.evaluate(([spec,b])=>{
      window.view=window.xy.renderStandalone(document.querySelector("#live"),spec,
          Uint8Array.from(atob(b),c=>c.charCodeAt(0)));
      window.view._drawNow();
    },[spec,b]);
    await page.screenshot({path});
    await page.close();
  }
  await browser.close();
})().catch(e=>{console.error(e);process.exit(1)});
""",
    ],
    text=True,
    input=json.dumps(jobs),
    check=True,
)
