"""Run from each checkout via its virtualenv: capture.py before|after path/to/ux.json."""

from __future__ import annotations

import base64
import json
import subprocess
import sys
from pathlib import Path

import numpy as np

import xy

sys.path.insert(0, str(Path.cwd()))

from benchmarks import bench_pyplot_vs_matplotlib as bench  # noqa: E402
from benchmarks.bench_vs import make_xy  # noqa: E402

HERE = Path(__file__).resolve().parent
TAG = sys.argv[1]
REPORT = Path(sys.argv[2])


def png_img(png: bytes, width: float) -> str:
    src = base64.b64encode(png).decode()
    return f'<img style="width:{width}px" src="data:image/png;base64,{src}">'


def exports() -> str:
    cases, plt, _ = bench.make_cases("smoke")
    html = "<main>"
    for case in cases:
        fig = case.xy_build()
        png = bench._xy_render(fig)
        plt.close(fig)
        w, h = bench._png_dimensions(png)
        html += f"<article><b>{case.family} · {w} &times; {h}</b>"
        html += f"<section>{png_img(png, w * 0.24)}</section></article>"
    return html + "</main>"


def density() -> str:
    x, y = (np.repeat(pair, 150_000) for pair in ((0.0, 1.0), (0.2, 0.8)))
    fig = xy.scatter_chart(
        xy.scatter(x, y), xy.x_axis(domain=(0, 1)), xy.y_axis(domain=(0, 1))
    ).figure()
    spec, blob = fig.build_payload()
    d = spec["traces"][0]["density"]
    col = spec["columns"][d["buf"]]
    grid = np.frombuffer(blob, np.uint8, col["len"], col["byte_offset"]).reshape(d["h"], d["w"])
    try:
        result = make_xy(x, y)[1](fig)["oracle_status"]
    except AssertionError as exc:
        result = str(exc)
    html = "<main>"
    for side, cy, start in (("0", 0.2, 0), ("1", 0.8, d["w"] - 7)):
        row = int(cy * d["h"])
        sample = grid[row - 3 : row + 4, start : start + 7]
        html += f"<article><b>150,000 points at ({side}, {cy})</b><aside>"
        for value in sample[::-1].ravel():
            html += f'<i style="background:rgba(21,104,201,{float(value) / 255})">{value}</i>'
        html += "</aside></article>"
    return html + f"</main><footer>Density oracle &nbsp; · &nbsp; {result}</footer>"


def live() -> str:
    report = json.loads(REPORT.read_text())
    row = next(r for r in report["results"] if r["arm"] == "xy" and r["n"] == 300_000)
    html = "<main>"
    for name, label in (("visible", "Home view"), ("settle", "After zoom")):
        path = REPORT.with_name(REPORT.stem + "-shots") / f"xy-300000-{name}-complete.png"
        html += (
            f"<article><b>{label}</b><section>{png_img(path.read_bytes(), 436)}</section></article>"
        )
    detail = "Preparation unreported · Final count unchecked"
    if "count_status" in row:
        detail = (
            f"Preparation {row['python_build_ms']:.2f} ms · Final count {row['final_visible']}"
            f" · Expected {row['oracle_count']} · {row['count_status']}"
        )
    return html + f"</main><footer>XY 300k &nbsp; · &nbsp; {detail}</footer>"


CSS = """
body{margin:0;padding:10px;font:16px system-ui;color:#13314a;background:#e9eff4}
main{display:grid;grid-template-columns:1fr 1fr;gap:10px}
article{background:#fff;padding:10px;text-align:center}
section{height:212px;display:grid;place-items:center}
aside{width:231px;display:grid;grid-template-columns:repeat(7,1fr);gap:2px;background:#edf2f8;
margin:14px auto 4px}
i{line-height:31px;font:12px/31px monospace;border:1px solid #d4e0eb;color:#567;}
i[style$=",1.0)"]{color:white}
footer{font-weight:600;text-align:center;padding:14px 0 6px}
"""
NODE = """
const { chromium } = require('playwright');
(async () => {
 const browser = await chromium.launch();
 const page = await browser.newPage({ viewport:{width:950,height:100} });
 for (const [path, html] of Object.entries(JSON.parse(require('fs').readFileSync(0)))) {
   await page.setContent(html);
   await page.screenshot({ path, fullPage:true });
 }
 await browser.close();
})();
"""
jobs = {
    str(HERE / f"{key}-{TAG}.png"): f"<style>{CSS}</style>{html}"
    for key, html in (("dpi", exports()), ("grid", density()), ("ux", live()))
}
subprocess.run(["node", "-e", NODE], input=json.dumps(jobs), text=True, check=True)
